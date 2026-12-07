"""Testes de /api/hotels/search, /api/nearby, cache 15 min, stale e circuit breaker."""
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
import places


@pytest.fixture
def client(monkeypatch):
    places._cache.clear()
    places.geocoder.record_success()
    places.overpass.record_success()
    places._next_geocode = 0.0

    app = FastAPI()
    app.include_router(places.router)

    class _Traveler:
        id, username, role, disabled = 1, "viajante", "traveler", False

    app.dependency_overrides[auth.current_user] = lambda: _Traveler()
    return TestClient(app)


def test_nearby_validates_radius(client):
    assert client.get("/api/nearby?lat=-21.787&lon=-46.561&radius=300").status_code == 422
    assert client.get("/api/nearby?lat=-21.787&lon=-46.561&radius=1500").status_code == 422
    assert client.get("/api/nearby?lat=99&lon=-46.561&radius=1000").status_code == 422


def test_nearby_returns_sorted_categories_and_caches(client, monkeypatch):
    calls = 0

    async def fake_fetch(url, *, params=None, query=None):
        nonlocal calls
        calls += 1
        return {
            "elements": [
                {"type": "node", "id": 10, "lat": -21.7885, "lon": -46.561, "tags": {"amenity": "restaurant", "name": "Bistrô"}},
                {"type": "way", "id": 20, "center": {"lat": -21.7872, "lon": -46.561}, "tags": {"amenity": "pharmacy", "name": "Drogaria Central"}},
                {"type": "node", "id": 30, "lat": -21.7895, "lon": -46.561, "tags": {"tourism": "museum", "name": "Museu"}},
                {"type": "node", "id": 40, "lat": -21.9000, "lon": -46.561, "tags": {"amenity": "pharmacy", "name": "Fora do Raio"}},
            ]
        }

    monkeypatch.setattr(places, "fetch_json", fake_fetch)

    r1 = client.get("/api/nearby?lat=-21.787&lon=-46.561&radius=1000")
    assert r1.status_code == 200
    body = r1.json()
    assert body["stale"] is False
    assert body["cached_at"]
    names = [p["name"] for p in body["places"]]
    assert names == ["Drogaria Central", "Bistrô", "Museu"]
    assert body["places"][0]["category"] == "Farmácia"
    assert body["places"][0]["id"] == "way/20"
    assert body["places"][0]["distance_m"] < body["places"][1]["distance_m"] < body["places"][2]["distance_m"]

    # Segunda chamada no mesmo local/raio usa cache (sem chamar Overpass)
    r2 = client.get("/api/nearby?lat=-21.787&lon=-46.561&radius=1000")
    assert r2.status_code == 200
    assert calls == 1


def test_nearby_stale_fallback_and_503_without_cache(client, monkeypatch):
    async def fail_fetch(url, *, params=None, query=None):
        raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr(places, "fetch_json", fail_fetch)
    r_503 = client.get("/api/nearby?lat=-22.9&lon=-43.2&radius=1000")
    assert r_503.status_code == 503
    assert r_503.headers.get("Retry-After") == "30"

    # Agora popula cache para outra coordenada e simula expiracao + falha
    places._cache[("nearby", -21.787, -46.561, 500)] = (
        0.0,  # muito antigo (> FRESH_SECONDS, dentro de MAX_STALE_SECONDS)
        "2026-12-05T12:00:00+00:00",
        [{"id": "node/1", "name": "Farmácia Cache", "category": "Farmácia", "lat": -21.787, "lon": -46.561, "distance_m": 10}],
    )
    monkeypatch.setattr(places.time, "monotonic", lambda: 1000.0)
    places._next_geocode = 0.0  # relógio falso: sem isso o limite de 1 req/s dormiria por horas
    r_stale = client.get("/api/nearby?lat=-21.787&lon=-46.561&radius=500")
    assert r_stale.status_code == 200
    j = r_stale.json()
    assert j["stale"] is True
    assert j["cached_at"] == "2026-12-05T12:00:00+00:00"
    assert j["places"][0]["name"] == "Farmácia Cache"


def test_hotels_search_preserves_coords_and_demo_has_none(client, monkeypatch):
    async def fake_fetch(url, *, params=None, query=None):
        if params is not None:
            return [{"lat": "-21.787", "lon": "-46.561"}]
        return {
            "elements": [
                {
                    "type": "node",
                    "id": 101,
                    "lat": -21.7875,
                    "lon": -46.5612,
                    "tags": {"tourism": "hotel", "name": "Hotel Real OSM", "addr:street": "Rua A"},
                }
            ]
        }

    monkeypatch.setattr(places, "fetch_json", fake_fetch)
    r = client.get("/api/hotels/search?region=Po%C3%A7os+de+Caldas,+MG&checkin=2026-12-10&checkout=2026-12-12")
    assert r.status_code == 200
    j = r.json()
    assert j["demo"] is False
    assert j["hotels"][0]["name"] == "Hotel Real OSM"
    assert j["hotels"][0]["lat"] == -21.7875
    assert j["hotels"][0]["lon"] == -46.5612

    # Sem resultados / provedor fora: catalogo demo sem coordenadas
    places._cache.clear()

    async def fail_fetch(url, *, params=None, query=None):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(places, "fetch_json", fail_fetch)
    r_demo = client.get("/api/hotels/search?region=Cidade+Teste&checkin=2026-12-10&checkout=2026-12-12")
    assert r_demo.status_code == 200
    j_demo = r_demo.json()
    assert j_demo["demo"] is True
    assert j_demo["hotels"][0]["name"].startswith("Palace Hotel")
    assert j_demo["hotels"][0]["lat"] is None
    assert j_demo["hotels"][0]["lon"] is None


def test_nearby_uses_nominatim_when_overpass_down(client, monkeypatch):
    async def fake_fetch(url, *, params=None, query=None):
        if query is not None:
            raise httpx.ConnectTimeout("overpass fora")
        if params["q"] != "[pharmacy]":
            return []
        return [{"osm_type": "node", "osm_id": 7, "lat": "-21.7875", "lon": "-46.561",
                 "category": "amenity", "type": "pharmacy", "name": "Drogaria Reserva"}]

    monkeypatch.setattr(places, "fetch_json", fake_fetch)
    r = client.get("/api/nearby?lat=-21.787&lon=-46.561&radius=1000")
    assert r.status_code == 200
    assert [(p["name"], p["category"]) for p in r.json()["places"]] == [("Drogaria Reserva", "Farmácia")]
