"""Testes da busca geográfica e dos provedores de localidades."""
import base64

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import auth
import places
from database import Base, Hotel, get_db


@pytest.fixture
def client(monkeypatch):
    places._cache.clear()
    places.geocoder.record_success()
    places.overpass.record_success()
    places._next_geocode = 0.0

    class _Traveler:
        id, username, role, disabled = 1, "viajante", "traveler", False

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    test_sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db():
        db = test_sessions()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()
    app.include_router(places.router)
    app.dependency_overrides[auth.current_user] = lambda: _Traveler()
    app.dependency_overrides[get_db] = override_get_db
    app.state.test_sessions = test_sessions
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


def test_coordinate_query_is_local_and_geocoder_is_global(client, monkeypatch):
    response = client.get("/api/places/geocode?q=48.8566%2C%202.3522")
    assert response.status_code == 200
    assert response.json()[0]["lat"] == 48.8566
    assert response.json()[0]["lon"] == 2.3522

    captured = {}

    async def fake_nominatim(params):
        captured.update(params)
        return [{"lat": "48.8566", "lon": "2.3522", "display_name": "Paris, France"}]

    monkeypatch.setattr(places, "_nominatim_get", fake_nominatim)
    response = client.get("/api/places/geocode?q=Paris%2C%20France")
    assert response.status_code == 200
    assert response.json()[0]["display_name"] == "Paris, France"
    assert "countrycodes" not in captured


def test_geographic_search_filters_by_radius_and_category_without_fabrication(client, monkeypatch):
    db = client.app.state.test_sessions()
    db.add(Hotel(
        hotel_key="xotelo-real-1",
        name="Hotel Real OSM",
        latitude=-21.7875,
        longitude=-46.5612,
        rating=8.2,
        review_count=55,
        tripadvisor_url="https://www.tripadvisor.com/Hotel_Review",
    ))
    db.commit()
    db.close()

    async def fake_fetch(url, *, params=None, query=None):
        assert query is not None
        return {
            "elements": [
                {
                    "type": "node",
                    "id": 101,
                    "lat": -21.7875,
                    "lon": -46.5612,
                    "tags": {"tourism": "hotel", "name": "Hotel Real OSM", "addr:street": "Rua A"},
                },
                {
                    "type": "node",
                    "id": 102,
                    "lat": -21.788,
                    "lon": -46.562,
                    "tags": {"tourism": "resort", "name": "Filtered Resort"},
                },
                {
                    "type": "node",
                    "id": 103,
                    "lat": -22.1,
                    "lon": -46.5612,
                    "tags": {"tourism": "hotel", "name": "Outside Radius Hotel"},
                },
            ]
        }

    monkeypatch.setattr(places, "fetch_json", fake_fetch)
    response = client.get(
        "/api/hotels/within?lat=-21.787&lon=-46.561&radius_km=5"
        "&categories=hotel&checkin=2026-12-10&checkout=2026-12-12"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["catalog_count"] == 1
    assert body["hotels"][0]["name"] == "Hotel Real OSM"
    assert body["hotels"][0]["lat"] == -21.7875
    assert body["hotels"][0]["lon"] == -46.5612
    assert body["hotels"][0]["hotel_key"] == "xotelo-real-1"
    assert body["hotels"][0]["price_available"] is False
    assert body["hotels"][0]["price_status"] == "not_queried"
    assert body["hotels"][0]["availability_status"] == "not_confirmed"
    assert "price" not in body["hotels"][0]
    assert "image" not in body["hotels"][0]

    places._cache.clear()

    async def empty_fetch(url, *, params=None, query=None):
        return {"elements": []}

    monkeypatch.setattr(places, "fetch_json", empty_fetch)
    empty = client.get("/api/hotels/within?lat=48.8566&lon=2.3522&radius_km=2")
    assert empty.status_code == 200
    assert empty.json()["hotels"] == []
    assert empty.json()["count"] == 0


def test_geographic_search_includes_registered_catalog_hotels_without_osm_match(client, monkeypatch):
    db = client.app.state.test_sessions()
    db.add(Hotel(
        hotel_key="xotelo-catalog-1",
        name="Hotel Cadastrado",
        latitude=-21.7875,
        longitude=-46.5612,
        rating=8.1,
        review_count=42,
        tripadvisor_url="https://www.tripadvisor.com/Hotel_Review",
        accommodation_type="Hotel",
    ))
    db.commit()
    db.close()

    async def empty_fetch(url, *, params=None, query=None):
        return {"elements": []}

    monkeypatch.setattr(places, "fetch_json", empty_fetch)
    response = client.get("/api/hotels/within?lat=-21.787&lon=-46.561&radius_km=5&categories=hotel")

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["catalog_count"] == 1
    assert body["osm_available"] is True
    assert body["hotels"][0]["id"] == "xotelo/xotelo-catalog-1"
    assert body["hotels"][0]["name"] == "Hotel Cadastrado"
    assert body["hotels"][0]["listing_status"] == "registered_catalog"
    assert body["hotels"][0]["hotel_key"] == "xotelo-catalog-1"
    assert body["hotels"][0]["tripadvisor_url"] == "https://www.tripadvisor.com/Hotel_Review"


def test_geographic_search_uses_registered_catalog_when_overpass_is_unavailable(client, monkeypatch):
    db = client.app.state.test_sessions()
    db.add(Hotel(
        hotel_key="xotelo-fallback-1",
        name="Hotel Local",
        latitude=-21.7875,
        longitude=-46.5612,
        accommodation_type="Hotel",
    ))
    db.commit()
    db.close()

    async def fail_fetch(url, *, params=None, query=None):
        raise httpx.ConnectTimeout("Overpass indisponível")

    monkeypatch.setattr(places, "fetch_json", fail_fetch)
    response = client.get("/api/hotels/within?lat=-21.787&lon=-46.561&radius_km=5&categories=hotel")

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["catalog_count"] == 1
    assert body["osm_available"] is False
    assert body["source"] == "Xotelo catalog"
    assert body["hotels"][0]["name"] == "Hotel Local"


def test_geographic_search_reports_provider_failure_when_catalog_has_no_nearby_hotels(client, monkeypatch):
    async def fail_fetch(url, *, params=None, query=None):
        raise httpx.ConnectTimeout("Overpass indisponível")

    monkeypatch.setattr(places, "fetch_json", fail_fetch)
    response = client.get("/api/hotels/within?lat=48.8566&lon=2.3522&radius_km=5&categories=hotel")

    assert response.status_code == 503


def test_geographic_search_does_not_truncate_provider_results(client, monkeypatch):
    captured_query = {}
    elements = [
        {
            "type": "node",
            "id": index,
            "lat": 0.0,
            "lon": 0.0,
            "tags": {"tourism": "hotel", **({"name": f"Hotel {index}"} if index < 301 else {})},
        }
        for index in range(1, 302)
    ]

    async def fake_fetch(url, *, params=None, query=None):
        captured_query["value"] = query
        return {"elements": elements}

    monkeypatch.setattr(places, "fetch_json", fake_fetch)
    response = client.get("/api/hotels/within?lat=0&lon=0&radius_km=1&categories=hotel")
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 301
    assert body["hotels"][0]["name"] is None
    assert body["hotels"][0]["osm_url"] == "https://www.openstreetmap.org/node/301"
    assert "out center;" in captured_query["value"]
    assert "300" not in captured_query["value"]


def test_geographic_search_rejects_invalid_radius_category_and_dates(client):
    assert client.get("/api/hotels/within?lat=0&lon=0&radius_km=101").status_code == 422
    assert client.get("/api/hotels/within?lat=0&lon=0&categories=unknown").status_code == 422
    assert client.get(
        "/api/hotels/within?lat=0&lon=0&checkin=2026-12-12&checkout=2026-12-10"
    ).status_code == 422


def test_google_photo_requires_server_side_api_key(client, monkeypatch):
    monkeypatch.setattr(places, "GOOGLE_PLACES_API_KEY", "")
    response = client.get("/api/places/photo?name=Hotel%20Teste&lat=0&lon=0")
    assert response.status_code == 503
    assert response.json()["status"] == "not_configured"
    assert response.headers["cache-control"] == "no-store"


def test_google_place_matching_requires_exact_name_close_location_and_unique_result():
    place = {
        "id": "place-1",
        "displayName": {"text": "Hotel Central"},
        "location": {"latitude": 0.0, "longitude": 0.0},
    }
    assert places.match_google_place("Hotel Central", 0, 0, None, [place]) == place
    assert places.match_google_place("Hotel Central Annex", 0, 0, None, [place]) is None
    assert places.match_google_place("Hotel Central", 1, 1, None, [place]) is None
    assert places.match_google_place(
        "Hotel Central", 0, 0, None,
        [place, {**place, "id": "place-2"}],
    ) is None
    japanese_place = {
        "id": "place-jp",
        "displayName": {"text": "ホテル東京"},
        "location": {"latitude": 0.0, "longitude": 0.0},
    }
    assert places.match_google_place("ホテル東京", 0, 0, None, [japanese_place]) == japanese_place


@pytest.mark.parametrize(
    ("name", "lat", "lon"),
    [
        ("Hotel Paulista", -23.5505, -46.6333),
        ("Hotel Paris", 48.8566, 2.3522),
        ("Hotel Bruxelles", 50.8503, 4.3517),
        ("ホテル東京", 35.6762, 139.6503),
        ("فندق القاهرة", 30.0444, 31.2357),
    ],
)
def test_google_place_matching_works_across_world_regions(name, lat, lon):
    place = {
        "id": f"place-{name}",
        "displayName": {"text": name},
        "location": {"latitude": lat + 0.0001, "longitude": lon + 0.0001},
    }
    assert places.match_google_place(name, lat, lon, None, [place]) == place


def test_google_photo_returns_image_and_required_attribution_without_photo_name(client, monkeypatch):
    monkeypatch.setattr(places, "GOOGLE_PLACES_API_KEY", "server-only-key")
    photo_name = "places/place-1/photos/temporary-photo-token"
    place = {
        "id": "place-1",
        "displayName": {"text": "Hotel Central"},
        "location": {"latitude": 0.0, "longitude": 0.0},
        "photos": [{
            "name": photo_name,
            "googleMapsUri": "https://maps.google.com/photo/source",
            "flagContentUri": "https://www.google.com/local/contribute/report?photo=1",
            "authorAttributions": [{
                "displayName": "Photo Author",
                "uri": "//maps.google.com/maps/contrib/123",
                "photoUri": "//lh3.googleusercontent.com/author",
            }],
        }],
    }
    calls = {}

    async def fake_search(name, address, lat, lon):
        calls["search"] = (name, address, lat, lon)
        return [place]

    async def fake_photo(name):
        calls["photo"] = name
        return b"real image bytes", "image/jpeg"

    monkeypatch.setattr(places, "search_google_places", fake_search)
    monkeypatch.setattr(places, "fetch_google_photo", fake_photo)
    response = client.get(
        "/api/places/photo?name=Hotel%20Central&address=Street%201&lat=0&lon=0"
    )

    assert response.status_code == 200
    body = response.json()
    assert base64.b64decode(body["image_base64"]) == b"real image bytes"
    assert body["mime_type"] == "image/jpeg"
    assert body["google_maps_uri"] == "https://maps.google.com/photo/source"
    assert body["author_attributions"] == [{
        "display_name": "Photo Author",
        "uri": "https://maps.google.com/maps/contrib/123",
        "photo_uri": "https://lh3.googleusercontent.com/author",
    }]
    assert body["flag_content_uri"] == "https://www.google.com/local/contribute/report?photo=1"
    assert body["photo_count"] == 1
    assert photo_name not in response.text
    assert calls["photo"] == photo_name
    assert response.headers["cache-control"] == "no-store"


def test_google_photo_fails_closed_for_ambiguous_places(client, monkeypatch):
    monkeypatch.setattr(places, "GOOGLE_PLACES_API_KEY", "server-only-key")
    place = {
        "id": "place-1",
        "displayName": {"text": "Hotel Central"},
        "location": {"latitude": 0.0, "longitude": 0.0},
        "photos": [{"name": "places/place-1/photos/photo-1"}],
    }
    async def fake_search(name, address, lat, lon):
        return [place, {**place, "id": "place-2"}]

    async def unexpected_photo(name):
        pytest.fail("A photo must not be fetched for an ambiguous place match")

    monkeypatch.setattr(places, "search_google_places", fake_search)
    monkeypatch.setattr(places, "fetch_google_photo", unexpected_photo)
    response = client.get("/api/places/photo?name=Hotel%20Central&lat=0&lon=0")
    assert response.status_code == 404
    assert response.json()["status"] == "no_match"


def test_google_photo_requires_google_source_link(client, monkeypatch):
    monkeypatch.setattr(places, "GOOGLE_PLACES_API_KEY", "server-only-key")
    place = {
        "id": "place-1",
        "displayName": {"text": "Hotel Central"},
        "location": {"latitude": 0.0, "longitude": 0.0},
        "photos": [{"name": "places/place-1/photos/photo-1"}],
    }

    async def fake_search(name, address, lat, lon):
        return [place]

    async def unexpected_photo(name):
        pytest.fail("A photo without its Google Maps source link must not be displayed")

    monkeypatch.setattr(places, "search_google_places", fake_search)
    monkeypatch.setattr(places, "fetch_google_photo", unexpected_photo)
    response = client.get("/api/places/photo?name=Hotel%20Central&lat=0&lon=0")
    assert response.status_code == 404
    assert response.json()["status"] == "no_photos"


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
