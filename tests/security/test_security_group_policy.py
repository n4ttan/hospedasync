import json
import sys
from pathlib import Path
from subprocess import CompletedProcess

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import security_group_policy as policy  # noqa: E402


ADMIN_CIDR = "198.51.100.27/32"
EDGE_NAME = policy.DEFAULT_EDGE_NAME
WORKERS_NAME = policy.DEFAULT_WORKERS_NAME
EDGE_ID = "sg-edge"
WORKERS_ID = "sg-workers"
VPC_ID = "vpc-test"


def _permission(protocol, start, end, *, cidr=None, ipv6=None, group_id=None):
    permission = {"IpProtocol": protocol}
    if start is not None:
        permission.update(FromPort=start, ToPort=end)
    if cidr:
        permission["IpRanges"] = [{"CidrIp": cidr}]
    if ipv6:
        permission["Ipv6Ranges"] = [{"CidrIpv6": ipv6}]
    if group_id:
        permission["UserIdGroupPairs"] = [{"GroupId": group_id, "VpcId": VPC_ID}]
    return permission


def _snapshot():
    return {
        "SecurityGroups": [
            {
                "GroupId": EDGE_ID,
                "GroupName": EDGE_NAME,
                "VpcId": VPC_ID,
                "IpPermissions": [
                    _permission("tcp", 80, 80, cidr="0.0.0.0/0"),
                    _permission("tcp", 443, 443, cidr="0.0.0.0/0"),
                    _permission("tcp", 22, 22, cidr=ADMIN_CIDR),
                    *[
                        _permission("tcp", port, port, group_id=WORKERS_ID)
                        for port in (8000, 5672, 6379)
                    ],
                ],
            },
            {
                "GroupId": WORKERS_ID,
                "GroupName": WORKERS_NAME,
                "VpcId": VPC_ID,
                "IpPermissions": [
                    _permission("tcp", 22, 22, cidr=ADMIN_CIDR),
                    _permission("tcp", 8001, 8003, group_id=EDGE_ID),
                    _permission("tcp", 8001, 8003, group_id=WORKERS_ID),
                    _permission("tcp", 5432, 5432, group_id=EDGE_ID),
                    _permission("tcp", 5432, 5432, group_id=WORKERS_ID),
                ],
            },
        ]
    }


def _group(snapshot, name):
    return next(group for group in snapshot["SecurityGroups"] if group["GroupName"] == name)


def test_approved_internal_security_group_references():
    result = policy.audit_snapshot(_snapshot(), ADMIN_CIDR)
    assert result.status == "APROVADO"


@pytest.mark.parametrize(
    ("group_name", "port"),
    [
        (EDGE_NAME, 8000),
        (EDGE_NAME, 5672),
        (EDGE_NAME, 6379),
        (WORKERS_NAME, 5432),
    ],
)
def test_public_internal_ports_are_rejected(group_name, port):
    snapshot = _snapshot()
    _group(snapshot, group_name)["IpPermissions"].append(
        _permission("tcp", port, port, cidr="0.0.0.0/0")
    )
    result = policy.audit_snapshot(snapshot, ADMIN_CIDR)
    assert result.status == "REPROVADO"
    assert any("0.0.0.0/0" in message for message in result.messages)


def test_admin_ssh_cidr_must_be_one_ipv4_address():
    snapshot = _snapshot()
    edge = _group(snapshot, EDGE_NAME)
    edge["IpPermissions"][2] = _permission("tcp", 22, 22, cidr="198.51.100.0/24")
    result = policy.audit_snapshot(snapshot, ADMIN_CIDR)
    assert result.status == "REPROVADO"
    assert any("22" in message for message in result.messages)


def test_public_ipv6_ingress_is_rejected():
    snapshot = _snapshot()
    _group(snapshot, EDGE_NAME)["IpPermissions"].append(
        _permission("tcp", 6379, 6379, ipv6="::/0")
    )
    result = policy.audit_snapshot(snapshot, ADMIN_CIDR)
    assert result.status == "REPROVADO"
    assert any("ipv6 ::/0" in message for message in result.messages)


def test_unexpected_port_range_and_extra_rule_are_rejected():
    snapshot = _snapshot()
    _group(snapshot, EDGE_NAME)["IpPermissions"].append(
        _permission("tcp", 8000, 8003, group_id=WORKERS_ID)
    )
    _group(snapshot, WORKERS_NAME)["IpPermissions"].append(
        _permission("tcp", 8443, 8443, cidr="203.0.113.8/32")
    )
    result = policy.audit_snapshot(snapshot, ADMIN_CIDR)
    assert result.status == "REPROVADO"
    assert any("8000-8003" in message for message in result.messages)
    assert any("8443" in message for message in result.messages)


def test_missing_expected_rule_fails_complete_snapshot():
    snapshot = _snapshot()
    edge = _group(snapshot, EDGE_NAME)
    edge["IpPermissions"] = [
        permission for permission in edge["IpPermissions"] if permission["FromPort"] != 443
    ]
    result = policy.audit_snapshot(snapshot, ADMIN_CIDR)
    assert result.status == "REPROVADO"
    assert any("443" in message for message in result.messages)


def test_failed_aws_query_returns_error_not_approval(monkeypatch):
    def failed_query(*args, **kwargs):
        return CompletedProcess(args[0], 1, stdout="", stderr="mocked failure")

    monkeypatch.setattr(policy.subprocess, "run", failed_query)
    snapshot, error = policy._query_aws_snapshot(VPC_ID, EDGE_NAME, WORKERS_NAME)
    assert snapshot is None
    assert error
    assert "credenciais" not in error.lower()


def test_preflight_query_failure_returns_error_not_approval(monkeypatch, capsys):
    monkeypatch.setattr(
        policy,
        "_query_aws_snapshot",
        lambda *args: (None, "consulta simulada falhou"),
    )
    result = policy.main(
        ["--preflight", "--vpc-id", VPC_ID, "--admin-cidr", ADMIN_CIDR]
    )
    assert result == 2
    output = capsys.readouterr().out
    assert output.startswith("ERRO")
    assert "APROVADO" not in output


def test_local_template_validation_does_not_call_aws(monkeypatch, capsys):
    def unexpected_query(*args, **kwargs):
        pytest.fail("a auditoria local não deve chamar a AWS")

    monkeypatch.setattr(policy.subprocess, "run", unexpected_query)
    assert policy.main(["--template"]) == 0
    output = capsys.readouterr().out
    assert "APROVADO" in output
    assert "nenhuma consulta AWS" in output


def test_snapshot_query_or_schema_failure_is_not_approved():
    result = policy.audit_snapshot({"not_security_groups": []}, ADMIN_CIDR)
    assert result.status == "ERRO"
    assert result.exit_code == 2


def test_snapshot_from_another_vpc_is_not_approved():
    result = policy.audit_snapshot(
        _snapshot(),
        ADMIN_CIDR,
        expected_vpc_id="vpc-other",
    )
    assert result.status == "ERRO"
