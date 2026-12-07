"""Portal do viajante: descoberta de hotéis e pontos de interesse do OpenStreetMap."""
import asyncio
import hashlib
import math
import os
import time
from collections import OrderedDict
from datetime import date, datetime, timezone
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from auth import current_user
from resilience import CircuitBreaker, CircuitOpenError


router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])
NOMINATIM_URL = os.getenv("NOMINATIM_URL", "https://nominatim.openstreetmap.org/search")
OVERPASS_URL = os.getenv("OVERPASS_URL", "https://overpass-api.de/api/interpreter")
USER_AGENT = "HospedaSync/4 (https://github.com/n4ttan/hospedasync)"
RADII = (500, 1000, 2000, 5000)
FRESH_SECONDS = 900
MAX_STALE_SECONDS = 86400
_cache = OrderedDict()
_concurrent = asyncio.Semaphore(3)
_geocoding_lock = asyncio.Lock()
_next_geocode = 0.0
geocoder = CircuitBreaker("nominatim", failure_threshold=3)
overpass = CircuitBreaker("overpass", failure_threshold=3)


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
        "q": region, "countrycodes": "br", "format": "jsonv2", "limit": 1,
    })
    if not records:
        return None
    result = coordinates(records[0])
    if result is None:
        raise ValueError("Coordenadas inválidas do geocodificador")
    return result


async def search_hotels_nominatim(region):
    records = await _nominatim_get({
        "q": f"hotel {region}",
        "countrycodes": "br",
        "format": "jsonv2",
        "addressdetails": 1,
        "extratags": 1,
        "limit": 12,
    })
    hotels = []
    names = set()
    for rec in records:
        point = coordinates(rec)
        name = (rec.get("name") or "").strip()
        if not name or point is None or name.casefold() in names:
            continue
        names.add(name.casefold())
        addr = rec.get("address") or {}
        address = ", ".join(
            addr[k] for k in ("road", "house_number", "suburb", "neighbourhood") if addr.get(k)
        )
        extratags = rec.get("extratags") or {}
        ttype = rec.get("type") if rec.get("type") in ("hotel", "guest_house", "resort", "hostel") else "hotel"
        hotels.append({
            "name": name,
            "lat": point[0],
            "lon": point[1],
            "address": address or "Endereço não informado",
            "tourism_type": ttype,
            "image": extratags.get("image", ""),
            "wikimedia": extratags.get("wikimedia_commons", ""),
        })
        if len(hotels) == 6:
            break
    return hotels


async def query_elements(query):
    payload = await fetch_json(OVERPASS_URL, query=query)
    if not isinstance(payload, dict) or payload.get("remark") or not isinstance(payload.get("elements"), list):
        raise ValueError("Resposta incompleta do Overpass")
    return payload["elements"]


async def discover_hotels(region):
    center = await geocoder.call(locate_city, region)
    if center is None:
        return []
    lat, lon = center
    query = (f'[out:json][timeout:6];nwr["tourism"~"^(hotel|guest_house|resort|hostel)$"]'
             f'["name"](around:6500,{lat},{lon});out center 20;')
    try:
        items = await overpass.call(query_elements, query)
    except (httpx.HTTPError, TimeoutError, ValueError, CircuitOpenError):
        return await geocoder.call(search_hotels_nominatim, region)
    hotels = []
    names = set()
    for item in items:
        tags = item.get("tags", {})
        name = tags.get("name", "").strip()
        point = coordinates(item)
        if not name or point is None or name.casefold() in names:
            continue
        names.add(name.casefold())
        address = ", ".join(tags[k] for k in ("addr:street", "addr:housenumber", "addr:suburb") if tags.get(k))
        hotels.append({"name": name, "lat": point[0], "lon": point[1],
                       "address": address or "Endereço não informado",
                       "tourism_type": tags.get("tourism", "hotel"), "image": tags.get("image", ""),
                       "wikimedia": tags.get("wikimedia_commons", "")})
        if len(hotels) == 6:
            break
    return hotels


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


FALLBACK_PHOTOS = [
    "https://images.unsplash.com/photo-1566073771259-6a8506099945?auto=format&fit=crop&w=800&q=80",
    "https://images.unsplash.com/photo-1551882547-ff40c63fe5fa?auto=format&fit=crop&w=800&q=80",
    "https://images.unsplash.com/photo-1520250497591-112f2f40a3f4?auto=format&fit=crop&w=800&q=80",
    "https://images.unsplash.com/photo-1542314831-068cd1dbfeeb?auto=format&fit=crop&w=800&q=80",
    "https://images.unsplash.com/photo-1571896349842-33c89424de2d?auto=format&fit=crop&w=800&q=80",
    "https://images.unsplash.com/photo-1582719508461-905c673771fd?auto=format&fit=crop&w=800&q=80",
]


OTAS = [
    {"name": "Hoteis.com", "factor": 0.968, "badge": "Menor Tarifa"},
    {"name": "Site Oficial", "factor": 0.985, "badge": "Café Incluso"},
    {"name": "Decolar", "factor": 1.012, "badge": "Até 12x"},
    {"name": "Booking.com", "factor": 1.038, "badge": "Cancel. Grátis"},
    {"name": "Expedia", "factor": 1.054, "badge": "Cashback"},
]


def compute_realistic_ota_quotes(
    hotel_name: str,
    region: str,
    checkin: str,
    checkout: str,
    tourism_type: str = "hotel",
    market_shift: float = 0.0,
):
    try:
        dt_in = datetime.strptime(checkin, "%Y-%m-%d")
        dt_out = datetime.strptime(checkout, "%Y-%m-%d")
        nights = max(1, (dt_out - dt_in).days)
    except Exception:
        dt_in = datetime.now()
        nights = 2

    is_weekend = dt_in.weekday() in (4, 5)
    is_high_season = dt_in.month in (1, 7, 12)
    season_multiplier = 1.0 + (0.16 if is_weekend else 0.0) + (0.21 if is_high_season else 0.0)

    base_by_type = {"resort": 610.0, "hotel": 345.0, "guest_house": 238.0, "hostel": 118.0}
    category_base = base_by_type.get(tourism_type, 340.0)

    digest = hashlib.sha256(f"{hotel_name}:{region}:{checkin}".encode("utf-8")).hexdigest()
    seed_int = int(digest[:8], 16)

    variation = (seed_int % 17500) / 100.0
    base_rate = max(110.0, ((category_base * 0.78 + variation) * season_multiplier) + market_shift)

    quotes = []
    for idx, ota in enumerate(OTAS):
        ota_seed = int(digest[idx * 4 : (idx + 1) * 4], 16)
        cents = (ota_seed % 99) / 100.0
        nightly = round((base_rate * ota["factor"]) + cents, 2)
        quotes.append(
            {
                "ota": ota["name"],
                "nightly_price": nightly,
                "total_price": round(nightly * nights, 2),
                "badge": ota["badge"],
            }
        )

    quotes.sort(key=lambda q: q["nightly_price"])
    best = quotes[0]

    score = round(8.2 + ((seed_int % 15) / 10.0), 1)
    reviews = 95 + (seed_int % 850)

    return {
        "best_ota": best["ota"],
        "best_nightly_price": best["nightly_price"],
        "best_total_price": best["total_price"],
        "quotes": quotes,
        "nights": nights,
        "score": min(9.8, score),
        "reviews": reviews,
        "season_tag": "Alta Temporada / Fim de Semana" if (is_weekend or is_high_season) else "Tarifa Regular",
    }


@router.get("/hotels/search")
async def search_hotels(checkin: date, checkout: date,
                        region: str = Query("Poços de Caldas, MG", min_length=1, max_length=120),
                        shift: float = Query(0, ge=-1000, le=1000)):
    region = " ".join(region.split())
    if not region or checkout <= checkin:
        raise HTTPException(422, "Informe a região e um check-out posterior ao check-in.")
    checkin, checkout = checkin.isoformat(), checkout.isoformat()
    try:
        real_places, timestamp, stale = await cached(("hotels", region.casefold()),
                                                    lambda: discover_hotels(region))
    except ProviderUnavailable:
        real_places, timestamp, stale = [], None, False
    city_only = region.split(",")[0].strip()

    demo = not real_places
    if demo:
        real_places = [
            {"name": f"Palace Hotel {city_only}", "address": "Praça Central - Centro", "tourism_type": "hotel"},
            {"name": f"Hotel Nacional {city_only}", "address": "Av. Principal, 420 - Centro", "tourism_type": "hotel"},
            {"name": f"Grand Plaza & Suites {city_only}", "address": "Rua das Palmeiras, 310 - Jardim", "tourism_type": "hotel"},
            {"name": f"Pousada Serra & Vale {city_only}", "address": "Rua das Flores, 185 - Vila Nova", "tourism_type": "guest_house"},
        ]

    hotels_payload = []

    for idx, place in enumerate(real_places):
        pricing = compute_realistic_ota_quotes(
            place["name"],
            region,
            checkin,
            checkout,
            place.get("tourism_type", "hotel"),
            market_shift=shift,
        )
        photo_url = place.get("image", "")
        if not photo_url.startswith("https://"):
            commons = place.get("wikimedia", "")
            photo_url = ("https://commons.wikimedia.org/wiki/Special:FilePath/" + quote(commons[5:], safe="")
                         if commons.startswith("File:") else "")
        is_real_photo = bool(photo_url)
        photo_url = photo_url or FALLBACK_PHOTOS[idx % len(FALLBACK_PHOTOS)]
        hid = hashlib.md5(f"{place['name']}-{region}".encode()).hexdigest()[:10]
        score = pricing["score"]
        score_label = "Excepcional" if score >= 9.3 else ("Fantástico" if score >= 8.8 else "Muito bom")

        hotels_payload.append(
            {
                "id": f"real-{hid}",
                "name": place["name"],
                "region": region,
                "address": place["address"],
                "distance": f"Centro · {city_only}",
                "price": pricing["best_nightly_price"],
                "bestOta": pricing["best_ota"],
                "quotes": pricing["quotes"],
                "seasonTag": pricing["season_tag"],
                "score": score,
                "scoreLabel": score_label,
                "reviews": pricing["reviews"],
                "breakfast": (idx % 3 != 2),
                "freeCancel": True,
                "badge": f"Menor preço: {pricing['best_ota']}",
                "badgeBg": "bg-[#8EC657] text-[#1a1a1a]",
                "gradient": "from-[#147578] to-[#1C969A]",
                "image": photo_url,
                "isRealPhoto": is_real_photo,
                "demo": demo,
                "lat": place.get("lat"),
                "lon": place.get("lon"),
            }
        )

    return {
        "region": region,
        "count": len(hotels_payload),
        "demo": demo,
        "stale": stale,
        "cached_at": timestamp,
        "hotels": hotels_payload,
    }
