#!/usr/bin/env python3
"""Offline ingress-policy auditor for the HospedaSync AWS template."""

from __future__ import annotations

import argparse
import ipaddress
import json
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
PROVISION_SCRIPT = ROOT / "deploy" / "aws" / "provision.sh"
DEFAULT_EDGE_NAME = "hospeda-edge-sg"
DEFAULT_WORKERS_NAME = "hospeda-workers-sg"
DEFAULT_ADMIN_CIDR = "203.0.113.7/32"

Rule = tuple[str, int | None, int | None, str, str]


@dataclass
class AuditResult:
    status: str
    messages: list[str]

    @property
    def exit_code(self) -> int:
        return {"APROVADO": 0, "REPROVADO": 1, "ERRO": 2}[self.status]


def _admin_network(value: str) -> ipaddress.IPv4Network:
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        raise ValueError("MY_IP deve ser um IPv4 individual no formato x.x.x.x/32.") from exc
    if not isinstance(network, ipaddress.IPv4Network) or network.prefixlen != 32:
        raise ValueError("MY_IP deve ser um IPv4 individual no formato x.x.x.x/32.")
    return network


def _expected_rules(
    admin_cidr: str, edge_id: str | None, workers_id: str | None
) -> dict[str, Counter[Rule]]:
    admin = str(_admin_network(admin_cidr))
    expected: dict[str, Counter[Rule]] = {"edge": Counter(), "workers": Counter()}

    if edge_id:
        expected["edge"].update(
            [
                ("tcp", 80, 80, "ipv4", "0.0.0.0/0"),
                ("tcp", 443, 443, "ipv4", "0.0.0.0/0"),
                ("tcp", 22, 22, "ipv4", admin),
            ]
        )
        if workers_id:
            expected["edge"].update(
                ("tcp", port, port, "security-group", workers_id)
                for port in (8000, 5672, 6379)
            )

    if workers_id:
        expected["workers"].update(
            [("tcp", 22, 22, "ipv4", admin)]
        )
        sources = [workers_id]
        if edge_id:
            sources.append(edge_id)
        for source_id in sources:
            expected["workers"].update(
                [
                    ("tcp", 8001, 8003, "security-group", source_id),
                    ("tcp", 5432, 5432, "security-group", source_id),
                ]
            )
    return expected


def _port(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("boolean port")
    return int(value)


def _ipv4_source(value: str) -> str:
    return str(ipaddress.ip_network(value, strict=False))


def _actual_rules(group: dict[str, Any]) -> Counter[Rule]:
    permissions = group.get("IpPermissions")
    if not isinstance(permissions, list):
        raise ValueError("IpPermissions não é uma lista")

    actual: Counter[Rule] = Counter()
    for permission in permissions:
        if not isinstance(permission, dict):
            raise ValueError("permissão de ingresso inválida")
        protocol = permission.get("IpProtocol")
        if not isinstance(protocol, str):
            raise ValueError("protocolo de ingresso ausente")
        from_port = _port(permission.get("FromPort"))
        to_port = _port(permission.get("ToPort"))
        sources: list[tuple[str, str]] = []

        for item in permission.get("IpRanges", []):
            sources.append(("ipv4", _ipv4_source(item["CidrIp"])))
        for item in permission.get("Ipv6Ranges", []):
            sources.append(("ipv6", str(ipaddress.ip_network(item["CidrIpv6"], strict=False))))
        for item in permission.get("UserIdGroupPairs", []):
            group_id = item.get("GroupId")
            peering_id = item.get("VpcPeeringConnectionId")
            vpc_id = item.get("VpcId")
            if not isinstance(group_id, str) or not group_id:
                sources.append(("invalid-security-group-reference", str(item.get("GroupName", ""))))
            elif peering_id or (vpc_id and group.get("VpcId") and vpc_id != group.get("VpcId")):
                sources.append(("peered-security-group", f"{group_id}:{peering_id or vpc_id}"))
            else:
                sources.append(("security-group", group_id))
        for item in permission.get("PrefixListIds", []):
            sources.append(("prefix-list", str(item.get("PrefixListId", ""))))
        if not sources:
            sources.append(("missing-source", ""))

        for source_type, source_value in sources:
            actual[(protocol, from_port, to_port, source_type, source_value)] += 1
    return actual


def audit_snapshot(
    snapshot: Any,
    admin_cidr: str,
    edge_name: str = DEFAULT_EDGE_NAME,
    workers_name: str = DEFAULT_WORKERS_NAME,
    allow_missing_groups: bool = False,
    allow_missing_rules: bool = False,
    expected_vpc_id: str | None = None,
) -> AuditResult:
    try:
        _admin_network(admin_cidr)
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("SecurityGroups"), list):
            raise ValueError("snapshot deve conter a lista SecurityGroups")

        groups_by_name: dict[str, dict[str, Any]] = {}
        for group in snapshot["SecurityGroups"]:
            if not isinstance(group, dict):
                raise ValueError("grupo de segurança inválido")
            name = group.get("GroupName")
            if name in (edge_name, workers_name):
                if name in groups_by_name:
                    raise ValueError(f"mais de um grupo com o nome {name}")
                if not isinstance(group.get("GroupId"), str) or not group["GroupId"]:
                    raise ValueError(f"GroupId ausente para {name}")
                groups_by_name[name] = group

        edge = groups_by_name.get(edge_name)
        workers = groups_by_name.get(workers_name)
        if not allow_missing_groups and (edge is None or workers is None):
            missing = [name for name, group in ((edge_name, edge), (workers_name, workers)) if group is None]
            return AuditResult("REPROVADO", [f"Security Group ausente no snapshot: {', '.join(missing)}"])

        if edge and workers and edge["GroupId"] == workers["GroupId"]:
            raise ValueError("EDGE e WORKERS apontam para o mesmo GroupId")
        vpc_ids = {group.get("VpcId") for group in (edge, workers) if group}
        if None in vpc_ids or len(vpc_ids) > 1:
            raise ValueError("grupos ausentes de VpcId ou em VPCs diferentes")
        if expected_vpc_id and vpc_ids and vpc_ids != {expected_vpc_id}:
            raise ValueError("snapshot não corresponde à VPC solicitada")

        expected = _expected_rules(
            admin_cidr,
            edge["GroupId"] if edge else None,
            workers["GroupId"] if workers else None,
        )
        unexpected: list[str] = []
        missing_rules: list[str] = []
        for role, group in (("EDGE", edge), ("WORKERS", workers)):
            if not group:
                continue
            actual = _actual_rules(group)
            extra = actual - expected[role.lower()]
            missing = expected[role.lower()] - actual
            for rule, count in sorted(extra.items(), key=lambda item: repr(item[0])):
                unexpected.append(f"{role}: {count} regra(s) inesperada(s): {_format_rule(rule)}")
            for rule, count in sorted(missing.items(), key=lambda item: repr(item[0])):
                missing_rules.append(f"{role}: regra esperada ausente: {_format_rule(rule)}")

        if unexpected:
            return AuditResult("REPROVADO", unexpected + (missing_rules if not allow_missing_rules else []))
        if missing_rules and not allow_missing_rules:
            return AuditResult("REPROVADO", missing_rules)
        messages = ["as regras de ingresso existentes não excedem a política."]
        if missing_rules:
            messages.append("Regras esperadas ausentes serão adicionadas pelo provisionamento.")
        return AuditResult("APROVADO", messages)
    except (KeyError, TypeError, ValueError) as exc:
        return AuditResult("ERRO", [f"snapshot inválido ou incompleto: {exc}"])


def _format_rule(rule: Rule) -> str:
    protocol, start, end, source_type, source = rule
    if start is None and end is None:
        ports = "todas as portas"
    elif start == end:
        ports = str(start)
    else:
        ports = f"{start}-{end}"
    return f"{protocol}/{ports} de {source_type} {source or '(ausente)'}"


def _template_check(provision_path: Path = PROVISION_SCRIPT) -> AuditResult:
    try:
        source = provision_path.read_text(encoding="utf-8")
        required_fragments = [
            'allow --group-id "$SG_EDGE" --protocol tcp --port 80  --cidr 0.0.0.0/0',
            'allow --group-id "$SG_EDGE" --protocol tcp --port 443 --cidr 0.0.0.0/0',
            'allow --group-id "$SG_EDGE" --protocol tcp --port 22  --cidr "$MY_IP"',
            'for p in 8000 5672 6379; do',
            'allow --group-id "$SG_EDGE" --protocol tcp --port "$p" --source-group "$SG_WORKERS"',
            'allow --group-id "$SG_WORKERS" --protocol tcp --port 22 --cidr "$MY_IP"',
            'for src in "$SG_EDGE" "$SG_WORKERS"; do',
            'allow --group-id "$SG_WORKERS" --protocol tcp --port 8001-8003 --source-group "$src"',
            'allow --group-id "$SG_WORKERS" --protocol tcp --port 5432      --source-group "$src"',
        ]
        absent = [fragment for fragment in required_fragments if fragment not in source]
        if absent:
            return AuditResult("REPROVADO", ["as regras declaradas em provision.sh divergem da política local."])

        if source.count("allow --group-id") != 7:
            return AuditResult("REPROVADO", ["quantidade inesperada de chamadas allow em provision.sh."])
        if (
            source.count("run ec2 authorize-security-group-ingress") != 1
            or source.count("out=$(aws ec2 authorize-security-group-ingress") != 1
            or source.count('echo "+ aws ec2 authorize-security-group-ingress') != 1
        ):
            return AuditResult("REPROVADO", ["chamada de autorização de ingresso fora do helper auditado."])
        if "revoke-security-group-ingress" in source:
            return AuditResult("REPROVADO", ["o template não pode remover regras automaticamente."])

        sample = {
            "SecurityGroups": [
                {
                    "GroupId": "sg-template-edge",
                    "GroupName": DEFAULT_EDGE_NAME,
                    "VpcId": "vpc-template",
                    "IpPermissions": _sample_permissions(
                        _expected_rules(DEFAULT_ADMIN_CIDR, "sg-template-edge", "sg-template-workers")["edge"]
                    ),
                },
                {
                    "GroupId": "sg-template-workers",
                    "GroupName": DEFAULT_WORKERS_NAME,
                    "VpcId": "vpc-template",
                    "IpPermissions": _sample_permissions(
                        _expected_rules(DEFAULT_ADMIN_CIDR, "sg-template-edge", "sg-template-workers")["workers"]
                    ),
                },
            ]
        }
        result = audit_snapshot(sample, DEFAULT_ADMIN_CIDR)
        if result.status != "APROVADO":
            return result
        return AuditResult("APROVADO", ["política local do template consistente; nenhuma consulta AWS foi feita."])
    except OSError as exc:
        return AuditResult("ERRO", [f"não foi possível ler provision.sh: {exc}"])


def _sample_permissions(rules: Counter[Rule]) -> list[dict[str, Any]]:
    permissions: list[dict[str, Any]] = []
    for (protocol, start, end, source_type, source), count in rules.items():
        for _ in range(count):
            permission: dict[str, Any] = {"IpProtocol": protocol}
            if start is not None:
                permission["FromPort"] = start
                permission["ToPort"] = end
            if source_type == "ipv4":
                permission["IpRanges"] = [{"CidrIp": source}]
            elif source_type == "security-group":
                permission["UserIdGroupPairs"] = [{"GroupId": source}]
            permissions.append(permission)
    return permissions


def _load_snapshot(path: Path) -> tuple[Any | None, str | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"não foi possível ler o snapshot JSON: {exc}"


def _query_aws_snapshot(vpc_id: str, edge_name: str, workers_name: str) -> tuple[Any | None, str | None]:
    command = [
        "aws",
        "ec2",
        "describe-security-groups",
        "--filters",
        f"Name=vpc-id,Values={vpc_id}",
        f"Name=group-name,Values={edge_name},{workers_name}",
        "--output",
        "json",
    ]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError:
        return None, "AWS CLI indisponível; consulta não executada."
    if completed.returncode != 0:
        return None, "consulta de Security Groups falhou; nenhum resultado foi aprovado."
    try:
        return json.loads(completed.stdout), None
    except json.JSONDecodeError:
        return None, "consulta de Security Groups retornou JSON inválido."


def _print_result(result: AuditResult) -> int:
    print(result.status)
    for message in result.messages:
        print(f"- {message}")
    return result.exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--template", action="store_true", help="valida somente o template local, sem AWS")
    mode.add_argument("--snapshot", type=Path, help="audita um snapshot JSON local do describe-security-groups")
    mode.add_argument("--preflight", action="store_true", help="consulta os grupos antes de provisionar")
    parser.add_argument("--admin-cidr", default=DEFAULT_ADMIN_CIDR)
    parser.add_argument("--edge-name", default=DEFAULT_EDGE_NAME)
    parser.add_argument("--workers-name", default=DEFAULT_WORKERS_NAME)
    parser.add_argument("--vpc-id")
    parser.add_argument("--allow-missing-groups", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--allow-missing-rules", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    try:
        _admin_network(args.admin_cidr)
    except ValueError as exc:
        return _print_result(AuditResult("ERRO", [str(exc)]))

    if args.template:
        result = _template_check()
    elif args.snapshot:
        snapshot, error = _load_snapshot(args.snapshot)
        if error:
            result = AuditResult("ERRO", [error])
        else:
            result = audit_snapshot(
                snapshot,
                args.admin_cidr,
                args.edge_name,
                args.workers_name,
                allow_missing_groups=args.allow_missing_groups,
                allow_missing_rules=args.allow_missing_rules,
                expected_vpc_id=args.vpc_id,
            )
    else:
        if not args.vpc_id:
            return _print_result(AuditResult("ERRO", ["--vpc-id é obrigatório no preflight."]))
        snapshot, error = _query_aws_snapshot(args.vpc_id, args.edge_name, args.workers_name)
        if error:
            result = AuditResult("ERRO", [error])
        else:
            result = audit_snapshot(
                snapshot,
                args.admin_cidr,
                args.edge_name,
                args.workers_name,
                allow_missing_groups=args.allow_missing_groups,
                allow_missing_rules=args.allow_missing_rules,
                expected_vpc_id=args.vpc_id,
            )
    return _print_result(result)


if __name__ == "__main__":
    sys.exit(main())
