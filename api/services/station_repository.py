"""Cached access to the geocoded fuel-station set.

The station set is read-only after import, so it is loaded once and cached in
process. This keeps CSV/geocoding out of the request path entirely.
"""

from typing import List

from django.core.cache import cache

from api.models import FuelStation

CACHE_KEY = "stations:geocoded:v1"
CACHE_TTL = 60 * 60  # 1 hour


def get_geocoded_stations() -> List[dict]:
    """Return all successfully geocoded US stations as plain dicts (cached)."""
    cached = cache.get(CACHE_KEY)
    if cached is not None:
        return cached

    rows = FuelStation.objects.filter(geocode_status="ok").values(
        "id", "name", "city", "state", "retail_price",
        "latitude", "longitude",
    )
    stations = [
        {
            "id": r["id"],
            "name": r["name"],
            "city": r["city"],
            "state": r["state"],
            "price": float(r["retail_price"]),
            "latitude": r["latitude"],
            "longitude": r["longitude"],
        }
        for r in rows
    ]
    cache.set(CACHE_KEY, stations, CACHE_TTL)
    return stations


def invalidate_station_cache() -> None:
    cache.delete(CACHE_KEY)