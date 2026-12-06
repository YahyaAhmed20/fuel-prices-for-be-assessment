"""Geocoding for fuel stations and free-text place names.

The assessment CSV has **no coordinates**, so every station must be geocoded
once during a one-off import (see ``api/management/commands/import_fuel_stations.py``).
Geocoding is never performed per API request for the station set.

Providers (both free):
  * OpenRouteService / Pelias  -> ``api.heigit.org/pelias/v1`` (uses ORS_API_KEY)
  * Nominatim (OpenStreetMap)  -> ``nominatim.openstreetmap.org`` (key-less)

A simple monotonic rate limiter respects provider usage policies (Nominatim
allows at most ~1 request/second). Results are persisted on ``FuelStation``
rows, so re-running the import resumes instead of re-geocoding.
"""

import hashlib
import logging
import time
from typing import Optional, Tuple

import requests
from django.conf import settings
from django.core.cache import cache

from api.services.errors import GeocodingError

logger = logging.getLogger("api.geocoding")

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
PELIAS_URL = "https://api.heigit.org/pelias/v1/search"
USER_AGENT = "fuel-prices-assessment/1.0 (backend assessment; contact: local)"

Coord = Tuple[float, float]


class _RateLimiter:
    """Ensure a minimum interval between successive external calls."""

    def __init__(self, min_interval: float):
        self.min_interval = min_interval
        self._last = 0.0

    def wait(self) -> None:
        if self.min_interval <= 0:
            return
        now = time.monotonic()
        elapsed = now - self._last
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last = time.monotonic()


# One limiter per provider. Tests set geocoding delay to 0 via settings.
_nominatim_limiter = _RateLimiter(
    float(getattr(settings, "GEOCODE_MIN_INTERVAL", 1.1))
)
_pelias_limiter = _RateLimiter(
    float(getattr(settings, "GEOCODE_MIN_INTERVAL", 1.1))
)


def _query_pelias(text: str, timeout: int) -> Optional[Coord]:
    api_key = getattr(settings, "ORS_API_KEY", None)
    if not api_key:
        return None
    _pelias_limiter.wait()
    try:
        resp = requests.get(
            PELIAS_URL,
            params={"text": text, "size": 1},
            headers={"Authorization": api_key},
            timeout=timeout,
        )
    except requests.exceptions.RequestException as exc:
        raise GeocodingError("Pelias geocoding request failed") from exc
    if resp.status_code >= 400:
        raise GeocodingError(f"Pelias returned HTTP {resp.status_code}")
    features = resp.json().get("features") or []
    if not features:
        return None
    lon, lat = features[0]["geometry"]["coordinates"]
    return (float(lat), float(lon))


def _query_nominatim(text: str, timeout: int) -> Optional[Coord]:
    _nominatim_limiter.wait()
    try:
        resp = requests.get(
            NOMINATIM_URL,
            params={"q": text, "format": "json", "limit": 1},
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
        )
    except requests.exceptions.RequestException as exc:
        raise GeocodingError("Nominatim geocoding request failed") from exc
    if resp.status_code >= 400:
        raise GeocodingError(f"Nominatim returned HTTP {resp.status_code}")
    results = resp.json()
    if not results:
        return None
    return (float(results[0]["lat"]), float(results[0]["lon"]))


def geocode_address(address: str, city: str, state: str, timeout: int = 10) -> Optional[Coord]:
    """Geocode a station address to ``(lat, lon)`` or ``None`` if not found.

    A result that falls outside the requested state's bounding box is treated
    as a mis-geocode and rejected (``None``), so bad coordinates never enter
    the station set.
    """
    text = ", ".join(p for p in (address, city, state) if p)
    coord = _geocode(text, timeout)
    if coord is None:
        return None

    from api.services.geo_bounds import in_state_bbox

    lat, lon = coord
    if not in_state_bbox(lat, lon, state):
        logger.warning(
            "Rejected mis-geocode for %s, %s (%s): %.4f, %.4f",
            address, city, state, lat, lon,
        )
        return None
    return coord


def geocode_place(query: str, timeout: int = 10) -> Optional[Coord]:
    """Geocode a free-text place name (e.g. ``"Austin, TX"``), with caching."""
    digest = hashlib.md5(query.strip().lower().encode("utf-8")).hexdigest()
    cache_key = f"geocode:place:{digest}"
    cached = cache.get(cache_key)
    if cached is not None:
        return tuple(cached)
    coord = _geocode(query, timeout)
    if coord is not None:
        cache.set(cache_key, coord, timeout=60 * 60 * 24)
    return coord


def _geocode(text: str, timeout: int) -> Optional[Coord]:
    if not text:
        return None
    if getattr(settings, "ORS_API_KEY", None):
        coord = _query_pelias(text, timeout)
        if coord is not None:
            return coord
    return _query_nominatim(text, timeout)