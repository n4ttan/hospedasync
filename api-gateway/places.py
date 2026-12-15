"""Portal do viajante: descoberta de hotéis e pontos de interesse do OpenStreetMap."""
import asyncio
import base64
import difflib
import json
import math
import os
import re
import time
import unicodedata
from collections import OrderedDict
from datetime import date, datetime, timezone
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from auth import current_user
from database import Hotel, get_db
from resilience import CircuitBreaker, CircuitOpenError


router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])
NOMINATIM_URL = os.getenv("NOMINATIM_URL", "https://nominatim.openstreetmap.org/search")
OVERPASS_URL = os.getenv("OVERPASS_URL", "https://overpass-api.de/api/interpreter")
OVERPASS_FALLBACK_URLS = tuple(
    url.strip()
    for url in os.getenv(
        "OVERPASS_FALLBACK_URLS",
        "https://overpass.kumi.systems/api/interpreter,"
        "https://overpass.nchc.org.tw/api/interpreter",
    ).split(",")
    if url.strip()
)
GOOGLE_PLACES_API_KEY = os.getenv("GOOGLE_PLACES_API_KEY", "").strip()
GOOGLE_PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
GOOGLE_PLACES_PHOTO_URL = "https://places.googleapis.com/v1"
USER_AGENT = "HospedaSync/4 (https://github.com/n4ttan/hospedasync)"
RADII = (500, 1000, 2000, 5000)
GOOGLE_PHOTO_MAX_BYTES = 8 * 1024 * 1024
GOOGLE_PHOTO_MIME_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
FRESH_SECONDS = 900
MAX_STALE_SECONDS = 86400
_cache = OrderedDict()
_concurrent = asyncio.Semaphore(3)
_geocoding_lock = asyncio.Lock()
_next_geocode = 0.0
geocoder = CircuitBreaker("nominatim", failure_threshold=3)
overpass = CircuitBreaker("overpass", failure_threshold=3)

CATEGORY_TAGS = {
    "hotel": ("hotel", "motel"),
    "guest_house": ("guest_house", "bed_and_breakfast"),
    "resort": ("resort",),
    "apartment": ("apartment", "holiday_home"),
    "hostel": ("hostel",),
    "cabin": ("chalet", "alpine_hut", "wilderness_hut", "lodge"),
    "camping": ("camp_site", "caravan_site"),
}
CATEGORY_LABELS = {
    "hotel": "Hotéis e motéis",
    "guest_house": "Pousadas e B&B",
    "resort": "Resorts",
    "apartment": "Apartamentos e casas de temporada",
    "hostel": "Hostels",
    "cabin": "Chalés e cabanas",
    "camping": "Campings",
}

def provider_status():
    return [geocoder.snapshot(), overpass.snapshot()]


class ProviderUnavailable(Exception):
    pass


async def cached(key, load):
    entry = _cache.get(key)
    if entry:
        _cache.move_to_end(key)
        if time.monotonic() - entry[0] < FRESH_SECONDS:
            return entry[2], entry[1], False
    try:
        if _concurrent.locked():
            raise ProviderUnavailable("Capacidade de consulta atingida")
        async with _concurrent:
            value = await asyncio.wait_for(load(), timeout=20)
    except (httpx.HTTPError, TimeoutError, ValueError, CircuitOpenError, ProviderUnavailable) as exc:
        if entry and time.monotonic() - entry[0] <= MAX_STALE_SECONDS:
            return entry[2], entry[1], True
        raise ProviderUnavailable("Serviço de localização indisponível") from exc
    timestamp = datetime.now(timezone.utc).isoformat()
    _cache[key] = (time.monotonic(), timestamp, value)
    if len(_cache) > 128:
        _cache.popitem(last=False)
    return value, timestamp, False


def coordinates(element):
    location = element.get("center") or element
    try:
        lat, lon = float(location["lat"]), float(location["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    if -90 <= lat <= 90 and -180 <= lon <= 180:
        return lat, lon
    return None


async def fetch_json(url, *, params=None, query=None):
    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, timeout=8) as client:
        if query is not None:
            response = await client.post(url, data={"data": query})
        else:
            response = await client.get(url, params=params)
        response.raise_for_status()
        return response.json()


async def _nominatim_get(params):
    global _next_geocode
    async with _geocoding_lock:
        delay = _next_geocode - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        _next_geocode = time.monotonic() + 1
        records = await fetch_json(NOMINATIM_URL, params=params)
    if not isinstance(records, list):
        raise ValueError("Resposta inválida do geocodificador")
    return records


async def locate_city(region):
    records = await _nominatim_get({
        "q": region, "format": "jsonv2", "limit": 1,
    })
    if not records:
        return None
    result = coordinates(records[0])
    if result is None:
        raise ValueError("Coordenadas inválidas do geocodificador")
    return result


async def query_elements(query):
    urls = tuple(dict.fromkeys((OVERPASS_URL, *OVERPASS_FALLBACK_URLS)))
    last_error = None
    for url in urls:
        try:
            payload = await fetch_json(url, query=query)
            if not isinstance(payload, dict) or payload.get("remark") or not isinstance(payload.get("elements"), list):
                raise ValueError("Resposta incompleta do Overpass")
            return payload["elements"]
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            last_error = exc
    raise last_error or ProviderUnavailable("Todos os provedores Overpass estão indisponíveis")


def parse_coordinate_query(query):
    match = re.fullmatch(
        r"\s*(-?\d{1,2}(?:\.\d+)?)\s*[, ]\s*(-?\d{1,3}(?:\.\d+)?)\s*",
        query,
    )
    if not match:
        return None
    lat, lon = map(float, match.groups())
    if -90 <= lat <= 90 and -180 <= lon <= 180:
        return lat, lon
    raise HTTPException(422, "Latitude ou longitude fora dos limites permitidos.")


@router.get("/places/geocode")
async def geocode_destination(q: str = Query(min_length=2, max_length=200)):
    query = " ".join(q.split())
    point = parse_coordinate_query(query)
    if point:
        return [{
            "display_name": f"{point[0]:.6f}, {point[1]:.6f}",
            "lat": point[0],
            "lon": point[1],
            "source": "coordinates",
        }]
    try:
        records, _, _ = await cached(
            ("geocode", query.casefold()),
            lambda: geocoder.call(_nominatim_get, {
                "q": query,
                "format": "jsonv2",
                "addressdetails": 1,
                "limit": 5,
            }),
        )
    except ProviderUnavailable as exc:
        raise HTTPException(503, "Serviço de geocodificação indisponível.",
                            headers={"Retry-After": "30"}) from exc
    results = []
    for record in records:
        point = coordinates(record)
        if point is None:
            continue
        results.append({
            "display_name": record.get("display_name", query),
            "lat": point[0],
            "lon": point[1],
            "source": "OpenStreetMap",
        })
    return results


def _normalize_name(value):
    normalized = unicodedata.normalize("NFKD", value or "")
    ascii_name = "".join(char for char in normalized if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", ascii_name.casefold()).strip()


def _normalize_google_name(value):
    normalized = unicodedata.normalize("NFKC", value or "").casefold()
    return "".join(char for char in normalized if char.isalnum())


def _safe_https_url(value, *, google_only=False):
    if not isinstance(value, str) or not value:
        return None
    normalized = f"https:{value}" if value.startswith("//") else value
    try:
        parsed = urlsplit(normalized)
    except ValueError:
        return None
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    if google_only and parsed.hostname != "google.com" and not parsed.hostname.endswith(".google.com"):
        return None
    return normalized


def match_google_place(name, lat, lon, address, places):
    expected_name = _normalize_google_name(name)
    if not expected_name:
        return None

    address_tokens = set(re.findall(r"[^\W_]+", (address or "").casefold(), flags=re.UNICODE))
    candidates = {}
    for place in places:
        if not isinstance(place, dict):
            continue
        place_id = place.get("id")
        display_name_info = place.get("displayName")
        display_name = display_name_info.get("text", "") if isinstance(display_name_info, dict) else ""
        location = place.get("location") or {}
        if not place_id or _normalize_google_name(display_name) != expected_name:
            continue
        try:
            place_lat = float(location["latitude"])
            place_lon = float(location["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (-90 <= place_lat <= 90 and -180 <= place_lon <= 180):
            continue
        if distance_m(lat, lon, place_lat, place_lon) > 150:
            continue

        google_address = place.get("formattedAddress", "")
        google_address_tokens = set(re.findall(
            r"[^\W_]+", google_address.casefold(), flags=re.UNICODE
        ))
        if address_tokens and google_address_tokens:
            overlap = len(address_tokens & google_address_tokens) / min(
                len(address_tokens), len(google_address_tokens)
            )
            if overlap < 0.5:
                continue
        candidates[place_id] = place

    return next(iter(candidates.values())) if len(candidates) == 1 else None


async def search_google_places(name, address, lat, lon):
    query = ", ".join(part for part in (name, address) if part)
    request_body = {
        "textQuery": query,
        "pageSize": 5,
        "locationBias": {
            "circle": {
                "center": {"latitude": lat, "longitude": lon},
                "radius": 1000,
            }
        },
    }
    headers = {
        "X-Goog-Api-Key": GOOGLE_PLACES_API_KEY,
        "X-Goog-FieldMask": (
            "places.id,places.displayName,places.location,places.formattedAddress,"
            "places.photos.name,places.photos.authorAttributions,"
            "places.photos.googleMapsUri,places.photos.flagContentUri"
        ),
    }
    async with httpx.AsyncClient(timeout=8) as client:
        response = await client.post(
            GOOGLE_PLACES_SEARCH_URL, headers=headers, json=request_body
        )
        response.raise_for_status()
        payload = response.json()
    places = payload.get("places", [])
    if not isinstance(places, list):
        raise ValueError("Resposta inválida do Google Places")
    return places


async def fetch_google_photo(photo_name):
    async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
        response = await client.get(
            f"{GOOGLE_PLACES_PHOTO_URL}/{photo_name}/media",
            params={"maxWidthPx": 800, "key": GOOGLE_PLACES_API_KEY},
        )
        response.raise_for_status()
    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in GOOGLE_PHOTO_MIME_TYPES or len(response.content) > GOOGLE_PHOTO_MAX_BYTES:
        raise ValueError("Resposta de fotografia inválida do Google Places")
    return response.content, content_type


def _photo_json_response(content, status_code):
    return JSONResponse(
        content=content,
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/places/photo")
async def google_place_photo(
    name: str = Query(min_length=1, max_length=200),
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180),
    address: str | None = Query(None, max_length=300),
    index: int = Query(0, ge=0, le=9),
):
    if not GOOGLE_PLACES_API_KEY:
        return _photo_json_response({
            "status": "not_configured",
            "detail": "A integração de fotografias Google Places não está configurada.",
        }, 503)

    try:
        candidates = await search_google_places(name, address, lat, lon)
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, "Não foi possível consultar o Google Places.") from exc

    place = match_google_place(name, lat, lon, address, candidates)
    if place is None:
        return _photo_json_response({
            "status": "no_match",
            "detail": "Não foi encontrada uma correspondência única e próxima no Google Places.",
        }, 404)

    place_id = place["id"]
    place_photos = place.get("photos")
    if not isinstance(place_photos, list):
        place_photos = []
    photos = [
        photo for photo in place_photos
        if isinstance(photo, dict)
        and isinstance(photo.get("name"), str)
        and re.fullmatch(r"places/[^/]+/photos/[^/]+", photo["name"])
        and photo["name"].startswith(f"places/{place_id}/photos/")
        and _safe_https_url(photo.get("googleMapsUri"), google_only=True)
    ]
    if not photos or index >= len(photos):
        return _photo_json_response({
            "status": "no_photos",
            "detail": "O Google Places não forneceu uma fotografia verificável para esta hospedagem.",
        }, 404)

    photo = photos[index]
    try:
        image_bytes, mime_type = await fetch_google_photo(photo["name"])
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, "Não foi possível carregar a fotografia do Google Places.") from exc

    author_attributions = []
    photo_authors = photo.get("authorAttributions")
    if not isinstance(photo_authors, list):
        photo_authors = []
    for author in photo_authors:
        if not isinstance(author, dict):
            continue
        author_attributions.append({
            "display_name": author.get("displayName", ""),
            "uri": _safe_https_url(author.get("uri")),
            "photo_uri": _safe_https_url(author.get("photoUri")),
        })

    return _photo_json_response({
        "status": "available",
        "image_base64": base64.b64encode(image_bytes).decode("ascii"),
        "mime_type": mime_type,
        "place_id": place_id,
        "google_maps_uri": _safe_https_url(photo.get("googleMapsUri"), google_only=True),
        "flag_content_uri": _safe_https_url(photo.get("flagContentUri"), google_only=True),
        "author_attributions": author_attributions,
        "photo_index": index,
        "photo_count": len(photos),
    }, 200)


def match_xotelo_hotel(name, lat, lon, hotels):
    normalized_name = _normalize_name(name)
    candidates = []
    for hotel in hotels:
        if hotel.latitude is None or hotel.longitude is None:
            continue
        distance = distance_m(lat, lon, hotel.latitude, hotel.longitude)
        if distance > 300:
            continue
        score = difflib.SequenceMatcher(
            None, normalized_name, _normalize_name(hotel.name)
        ).ratio()
        if score >= 0.92:
            candidates.append((score, distance, hotel))
    candidates.sort(key=lambda candidate: (-candidate[0], candidate[1]))
    if not candidates or (
        len(candidates) > 1 and candidates[0][0] - candidates[1][0] < 0.08
    ):
        return {}
    best = candidates[0][2]
    return {
        "hotel_key": best.hotel_key,
        "tripadvisor_url": best.tripadvisor_url,
        "rating": best.rating,
        "review_count": best.review_count,
        "rating_source": "Tripadvisor",
    }


def catalog_hotel_category(hotel):
    kind = _normalize_name(hotel.accommodation_type)
    if "hostel" in kind:
        return "hostel"
    if "resort" in kind:
        return "resort"
    if "apartment" in kind or "vacation rental" in kind:
        return "apartment"
    if "guest house" in kind or "bed breakfast" in kind or "pousada" in kind:
        return "guest_house"
    if "camp" in kind:
        return "camping"
    if "cabin" in kind or "chalet" in kind:
        return "cabin"
    return "hotel"


async def discover_hotels_nearby(lat, lon, radius_m, categories):
    tourism_values = sorted({
        tag for category in categories for tag in CATEGORY_TAGS[category]
    })
    tag_expression = "|".join(tourism_values)
    query = (
        f'[out:json][timeout:25];'
        f'(nwr["tourism"~"^({tag_expression})$"]'
        f'(around:{radius_m},{lat},{lon}););out center;'
    )
    return await overpass.call(
        lambda: asyncio.wait_for(query_elements(query), timeout=28)
    )


@router.get("/hotels/within")
async def search_hotels_within(
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180),
    radius_km: float = Query(5, ge=1, le=100),
    categories: list[str] | None = Query(None),
    checkin: date | None = None,
    checkout: date | None = None,
    db: Session = Depends(get_db),
):
    selected_categories = categories or list(CATEGORY_TAGS)
    if not selected_categories or any(item not in CATEGORY_TAGS for item in selected_categories):
        raise HTTPException(422, "Uma ou mais categorias de hospedagem são inválidas.")
    if bool(checkin) != bool(checkout) or (checkin and checkout and checkout <= checkin):
        raise HTTPException(422, "O check-out deve ser posterior ao check-in.")
    radius_m = round(radius_km * 1000)
    cache_key = (
        "hotels-within", round(lat, 6), round(lon, 6), radius_m,
        tuple(sorted(selected_categories)),
    )
    try:
        catalog = db.query(Hotel).filter(
            Hotel.latitude.isnot(None), Hotel.longitude.isnot(None)
        ).all()
    except SQLAlchemyError as exc:
        raise HTTPException(503, "Catálogo de correspondência de tarifas indisponível.") from exc

    try:
        elements, timestamp, stale = await cached(
            cache_key,
            lambda: discover_hotels_nearby(lat, lon, radius_m, selected_categories),
        )
        osm_available = True
    except ProviderUnavailable:
        elements, timestamp, stale = [], None, False
        osm_available = False

    results = {}
    linked_catalog_keys = set()
    allowed_tags = {
        tag: category
        for category in selected_categories
        for tag in CATEGORY_TAGS[category]
    }
    for item in elements:
        tags = item.get("tags", {})
        name = (tags.get("name") or "").strip() or None
        point = coordinates(item)
        tourism_type = tags.get("tourism")
        if point is None or tourism_type not in allowed_tags:
            continue
        distance = distance_m(lat, lon, *point)
        if distance > radius_m:
            continue
        osm_id = f"{item.get('type')}/{item.get('id')}"
        address = tags.get("addr:full") or ", ".join(
            tags[key] for key in ("addr:street", "addr:housenumber", "addr:suburb", "addr:city")
            if tags.get(key)
        )
        website = tags.get("contact:website") or tags.get("website") or ""
        if not website.startswith("https://"):
            website = ""
        result = {
            "id": osm_id,
            "name": name,
            "category": allowed_tags[tourism_type],
            "category_label": CATEGORY_LABELS[allowed_tags[tourism_type]],
            "tourism_type": tourism_type,
            "address": address or None,
            "lat": point[0],
            "lon": point[1],
            "distance_m": round(distance, 2),
            "distance_km": round(distance / 1000, 2),
            "website_url": website or None,
            "source": "OpenStreetMap",
            "osm_url": f"https://www.openstreetmap.org/{item.get('type')}/{item.get('id')}",
            "listing_status": "geographically_identified",
            "price_status": "not_queried",
            "availability_status": "not_confirmed",
            "price_available": False,
            "availability_confirmed": False,
        }
        match = match_xotelo_hotel(name, *point, catalog) if name else {}
        result.update(match)
        if not match:
            result["price_status"] = "no_xotelo_match"
        else:
            linked_catalog_keys.add(match["hotel_key"])
        results[osm_id] = result

    catalog_matches = []
    for hotel in catalog:
        point = coordinates({"lat": hotel.latitude, "lon": hotel.longitude})
        if point is None:
            continue
        category = catalog_hotel_category(hotel)
        if category not in selected_categories:
            continue
        distance = distance_m(lat, lon, *point)
        if distance > radius_m:
            continue
        catalog_matches.append((hotel, point, category, distance))

    if not osm_available and not catalog_matches:
        raise HTTPException(
            503,
            "Busca OpenStreetMap indisponível e nenhum hotel cadastrado foi encontrado neste raio.",
            headers={"Retry-After": "30"},
        )

    for hotel, point, category, distance in catalog_matches:
        if hotel.hotel_key in linked_catalog_keys:
            continue
        osm_id = f"xotelo/{hotel.hotel_key}"
        results[osm_id] = {
            "id": osm_id,
            "name": hotel.name,
            "category": category,
            "category_label": CATEGORY_LABELS[category],
            "tourism_type": None,
            "address": None,
            "lat": point[0],
            "lon": point[1],
            "distance_m": round(distance, 2),
            "distance_km": round(distance / 1000, 2),
            "website_url": None,
            "source": "Xotelo catalog",
            "osm_url": None,
            "listing_status": "registered_catalog",
            "price_status": "not_queried",
            "availability_status": "not_confirmed",
            "price_available": False,
            "availability_confirmed": False,
            "hotel_key": hotel.hotel_key,
            "tripadvisor_url": hotel.tripadvisor_url,
            "rating": hotel.rating,
            "review_count": hotel.review_count,
            "rating_source": "Tripadvisor",
        }
        linked_catalog_keys.add(hotel.hotel_key)

    hotels = sorted(results.values(), key=lambda item: (
        item["distance_km"], (item["name"] or "").casefold(), item["id"]
    ))
    return {
        "center": {"lat": lat, "lon": lon},
        "radius_km": radius_km,
        "count": len(hotels),
        "catalog_count": len(linked_catalog_keys),
        "hotels": hotels,
        "source": "OpenStreetMap" if osm_available else "Xotelo catalog",
        "osm_available": osm_available,
        "google_photos_enabled": bool(GOOGLE_PLACES_API_KEY),
        "stale": stale,
        "cached_at": timestamp,
        "pricing_note": "A lista identifica acomodações no OpenStreetMap. Tarifas e disponibilidade são estados separados; a busca geográfica não confirma reserva.",
    }


def distance_m(lat, lon, other_lat, other_lon):
    delta_lat = math.radians(other_lat - lat)
    delta_lon = math.radians(other_lon - lon)
    a = (math.sin(delta_lat / 2) ** 2 + math.cos(math.radians(lat))
         * math.cos(math.radians(other_lat)) * math.sin(delta_lon / 2) ** 2)
    return 12742000 * math.asin(math.sqrt(min(1, a)))


async def nearby_nominatim(lat, lon, radius):
    """Reserva para o Overpass fora do ar, no mesmo formato de elementos."""
    # shortcut: 40 itens por categoria e turismo só museu/atração; Overpass próprio se precisar de cobertura total.
    dlat = radius / 111320
    dlon = dlat / max(math.cos(math.radians(lat)), 0.01)
    items = []
    for phrase in ("pharmacy", "restaurant", "museum", "attraction"):
        records = await geocoder.call(_nominatim_get, {
            "q": f"[{phrase}]", "format": "jsonv2", "bounded": 1, "limit": 40,
            "viewbox": f"{lon - dlon},{lat + dlat},{lon + dlon},{lat - dlat}",
        })
        items += [{"type": r.get("osm_type"), "id": r.get("osm_id"), "lat": r.get("lat"), "lon": r.get("lon"),
                   "tags": {r.get("category"): r.get("type"), "name": r.get("name")}} for r in records]
    return items


async def nearby_places(lat, lon, radius):
    around = f"(around:{radius},{lat},{lon})"
    query = (f'[out:json][timeout:6];(nwr["amenity"~"^(pharmacy|restaurant)$"]{around};'
             f'nwr["tourism"~"^(attraction|museum|gallery|viewpoint|theme_park|zoo|aquarium|artwork)$"]'
             f'{around};);out center;')
    try:
        # wait_for dentro do breaker: sobra tempo para a reserva e o estouro conta como falha.
        items = await overpass.call(lambda: asyncio.wait_for(query_elements(query), 6))
    except (httpx.HTTPError, TimeoutError, ValueError, CircuitOpenError):
        items = await nearby_nominatim(lat, lon, radius)
    results = {}
    for item in items:
        point = coordinates(item)
        if point is None:
            continue
        distance = distance_m(lat, lon, *point)
        if distance > radius:
            continue
        tags = item.get("tags", {})
        category = {"pharmacy": "Farmácia", "restaurant": "Restaurante"}.get(tags.get("amenity"), "Turismo")
        osm_id = f"{item['type']}/{item['id']}"
        results[osm_id] = {"id": osm_id, "name": tags.get("name") or category,
                           "category": category, "lat": point[0], "lon": point[1],
                           "distance_m": round(distance)}
    return sorted(results.values(), key=lambda place: (place["distance_m"], place["id"]))


@router.get("/nearby")
async def nearby(lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180),
                 radius: int = 1000):
    if radius not in RADII:
        raise HTTPException(422, "Use um raio de 500, 1000, 2000 ou 5000 metros.")
    try:
        places, timestamp, stale = await cached(("nearby", round(lat, 6), round(lon, 6), radius),
                                                lambda: nearby_places(lat, lon, radius))
    except ProviderUnavailable as exc:
        raise HTTPException(503, "Serviço de arredores indisponível.", headers={"Retry-After": "30"}) from exc
    return {"places": places, "cached_at": timestamp, "stale": stale}


@router.get("/hotels/search")
async def search_hotels(
    checkin: date,
    checkout: date,
    region: str = Query("São Paulo, Brasil", min_length=1, max_length=200),
    radius_km: float = Query(5, ge=1, le=100),
    db: Session = Depends(get_db),
):
    region = " ".join(region.split())
    if not region or checkout <= checkin:
        raise HTTPException(422, "Informe a região e um check-out posterior ao check-in.")
    try:
        center, geocode_timestamp, geocode_stale = await cached(
            ("geocode", region.casefold()),
            lambda: geocoder.call(locate_city, region),
        )
    except ProviderUnavailable as exc:
        raise HTTPException(503, "Serviço de geocodificação indisponível.",
                            headers={"Retry-After": "30"}) from exc
    if center is None:
        return {
            "region": region, "center": None, "radius_km": radius_km,
            "count": 0, "hotels": [], "source": "OpenStreetMap",
            "stale": geocode_stale, "cached_at": geocode_timestamp,
            "pricing_note": "Tarifas só são consultadas para hotéis com correspondência Xotelo e autorização.",
        }
    result = await search_hotels_within(
        lat=center[0],
        lon=center[1],
        radius_km=radius_km,
        categories=list(CATEGORY_TAGS),
        checkin=checkin,
        checkout=checkout,
        db=db,
    )
    result["region"] = region
    result["geocode_cached_at"] = geocode_timestamp
    result["geocode_stale"] = geocode_stale
    return result
