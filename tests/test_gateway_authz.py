"""Prova que as rotas REAIS do gateway exigem autenticacao (sem o override de auth dos outros testes)."""
import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import signed_headers

GATEWAY = Path(__file__).resolve().parent.parent / "api-gateway" / "main.py"

ANALYST_ROUTES = [("GET", "/hotels"), ("GET", "/history"), ("GET", "/registry/nodes"),
                  ("POST", "/jobs/dispatch"), ("POST", "/sweeps"), ("GET", "/sweeps/x"),
                  ("GET", "/api/system/status")]
TRAVELER_ROUTES = [("GET", "/api/hotels/search?checkin=2026-12-10&checkout=2026-12-12"),
                   ("GET", "/api/places/geocode?q=Paris"),
                   ("GET", "/api/hotels/within?lat=48.8566&lon=2.3522&radius_km=5"),
                   ("GET", "/api/nearby?lat=-21.787&lon=-46.561&radius=1000")]
ADMIN_ROUTES = [("GET", "/locks"), ("GET", "/locks/abc"), ("GET", "/coordination/status"),
                ("GET", "/coordination/events"), ("POST", "/hotels/refresh")]


@pytest.fixture
def real_app(monkeypatch):
    import auth
    import sweeps
    spec = importlib.util.spec_from_file_location("hs_gateway_authz", GATEWAY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "init_db", lambda: None)

    async def no_consumer():
        return None
    monkeypatch.setattr(sweeps, "run_results_consumer", no_consumer)
    mod.app.dependency_overrides.pop(auth.current_user, None)  # auth REAL
    return mod


@pytest.mark.parametrize("method,path", ANALYST_ROUTES + ADMIN_ROUTES + TRAVELER_ROUTES)
def test_protected_routes_reject_anonymous(real_app, method, path):
    with TestClient(real_app.app) as c:
        r = c.request(method, path, json={} if method == "POST" else None)
    assert r.status_code == 401, f"{method} {path} deveria exigir token"


@pytest.mark.parametrize("path", ["/health", "/", "/login"])
def test_public_routes_stay_public(real_app, path):
    with TestClient(real_app.app) as c:
        assert c.get(path).status_code == 200


def test_traveler_forbidden_on_ops_routes(real_app):
    import auth
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    auth.User.__table__.create(bind=eng)
    S = sessionmaker(bind=eng)

    def _sess():
        s = S()
        try:
            yield s
        finally:
            s.close()

    real_app.app.dependency_overrides[auth.get_session] = _sess
    try:
        with TestClient(real_app.app) as c:
            reg = c.post("/auth/register", json={"username": "viajante_ro", "password": "senha-segura-123"})
            assert reg.status_code == 201
            hdrs = {"Authorization": f"Bearer {reg.json()['access_token']}"}
            for method, path in ANALYST_ROUTES + ADMIN_ROUTES:
                r = c.request(method, path, headers=hdrs, json={} if method == "POST" else None)
                assert r.status_code == 403, f"traveler deveria receber 403 em {method} {path}, recebeu {r.status_code}"
    finally:
        real_app.app.dependency_overrides.pop(auth.get_session, None)


def test_registry_rejects_unsigned_node(real_app):
    body = {"worker_id": "evil", "endpoint": "http://6.6.6.6:8001"}
    with TestClient(real_app.app) as c:
        assert c.post("/registry/register", json=body).status_code == 401
        bad = signed_headers("outro", "http://6.6.6.6:8001")  # assinatura de outro no
        assert c.post("/registry/register", json=body, headers=bad).status_code == 401
        assert real_app.ACTIVE_WORKERS == {}


def test_registry_accepts_signed_node(real_app):
    body = {"worker_id": "w9", "endpoint": "http://w9:8001"}
    with TestClient(real_app.app) as c:
        r = c.post("/registry/register", json=body, headers=signed_headers("w9", "http://w9:8001"))
    assert r.status_code == 200 and "w9" in real_app.ACTIVE_WORKERS


def test_internal_hotels_requires_service_signature(real_app):
    import database
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    database.Base.metadata.create_all(bind=eng)
    S = sessionmaker(bind=eng)

    def _db():
        s = S()
        try:
            yield s
        finally:
            s.close()

    real_app.app.dependency_overrides[real_app.get_db] = _db
    with TestClient(real_app.app) as c:
        assert c.get("/internal/hotels").status_code == 401                      # anonimo
        assert c.get("/internal/hotels", headers=signed_headers("w1", "outro-endpoint")).status_code == 401
        ok = c.get("/internal/hotels?limit=3", headers=signed_headers("w1", "internal:hotels"))
    assert ok.status_code == 200 and isinstance(ok.json(), list)
