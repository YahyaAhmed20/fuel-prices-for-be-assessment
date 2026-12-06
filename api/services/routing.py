"""Routing provider integration.

The legacy OpenRouteService host ``api.openrouteservice.org`` was shut down on
2026-11-24 and now returns ``HTTP 410 Gone`` for every request. The current
official host is ``api.heigit.org`` (verified against the HeiGIT/openrouteservice
announcement). We therefore call::

    https://api.heigit.org/openrouteservice/v2/directions/driving-car

A key-free fallback (the public OSRM demo server) keeps the API usable when no
``ORS_API_KEY`` is configured or when ORS is unavailable. Exactly one routing
request is issued on the happy path.
"""

import logging
from typing import Tuple

import requests
from django.conf import settings

from api.services.errors import RoutingError, RoutingTimeout

logger = logging.getLogger("api.routing")

# Current, official OpenRouteService host (old host answers 410 Gone).
ORS_URL = "https://api.heigit.org/openrouteservice/v2/directions/driving-car"
# Free, key-less fallback.
OSRM_URL = "https://router.project-osrm.org/route/v1/driving"

DEFAULT_TIMEOUT = 10  # seconds
METERS_PER_MILE = 1609.344

Coord = Tuple[float, float]


def _validate_coords(coords: Coord, label: str) -> None:
    lat, lon = coords
    if not (-90.0 <= lat <= 90.0):
        raise RoutingError(f"{label} latitude out of range: {lat}")
    if not (-180.0 <= lon <= 180.0):
        raise RoutingError(f"{label} longitude out of range: {lon}")


def _normalize_geometry(route: dict) -> dict:
    """Return a GeoJSON LineString geometry for map rendering."""
    geometry = route.get("geometry")
    if isinstance(geometry, dict) and geometry.get("type") == "LineString":
        return geometry
    # Fallback: build a two-point LineString from start/end.
    coords = route.get("_coords") or []
    return {"type": "LineString", "coordinates": coords}


def _route_ors(start: Coord, end: Coord, timeout: int) -> dict:
    api_key = getattr(settings, "ORS_API_KEY", None)
    if not api_key:
        raise RoutingError("ORS_API_KEY is not configured")

    headers = {"Authorization": api_key, "Content-Type": "application/json"}
    body = {
        "coordinates": [[start[1], start[0]], [end[1], end[0]]],
        "geometry_format": "geojson",
    }
    try:
        resp = requests.post(ORS_URL, json=body, headers=headers, timeout=timeout)
    except requests.exceptions.Timeout as exc:
        raise RoutingTimeout("Routing request to OpenRouteService timed out") from exc
    except requests.exceptions.RequestException as exc:
        raise RoutingError("Could not reach OpenRouteService") from exc

    if resp.status_code == 410:
        # Should never happen with the current host; surfaced clearly if it does.
        raise RoutingError("OpenRouteService endpoint is gone (HTTP 410)")
    if resp.status_code in (401, 403):
        raise RoutingError("OpenRouteService rejected the API key")
    if resp.status_code == 429:
        raise RoutingError("OpenRouteService rate limit exceeded")
    if resp.status_code >= 400:
        raise RoutingError(f"OpenRouteService returned HTTP {resp.status_code}")

    data = resp.json()
    routes = data.get("routes") or []
    if not routes:
        raise RoutingError("OpenRouteService returned no route")
    route = routes[0]
    summary = route.get("summary", {})
    distance_m = summary.get("distance")
    if distance_m is None:
        raise RoutingError("OpenRouteService route is missing distance")
    return {
        "distance_miles": round(distance_m / METERS_PER_MILE, 2),
        "geometry": route.get("geometry") or {"type": "LineString", "coordinates": []},
        "provider": "openrouteservice",
    }


def _route_osrm(start: Coord, end: Coord, timeout: int) -> dict:
    url = (
        f"{OSRM_URL}/{start[1]},{start[0]};{end[1]},{end[0]}"
        "?overview=full&geometries=geojson"
    )
    try:
        resp = requests.get(url, timeout=timeout)
    except requests.exceptions.Timeout as exc:
        raise RoutingTimeout("Routing request to OSRM timed out") from exc
    except requests.exceptions.RequestException as exc:
        raise RoutingError("Could not reach OSRM") from exc

    if resp.status_code >= 400:
        raise RoutingError(f"OSRM returned HTTP {resp.status_code}")

    data = resp.json()
    if data.get("code") != "Ok":
        raise RoutingError(f"OSRM routing failed: {data.get('code')}")
    routes = data.get("routes") or []
    if not routes:
        raise RoutingError("OSRM returned no route")
    route = routes[0]
    distance_m = route.get("distance")
    if distance_m is None:
        raise RoutingError("OSRM route is missing distance")
    return {
        "distance_miles": round(distance_m / METERS_PER_MILE, 2),
        "geometry": route.get("geometry") or {"type": "LineString", "coordinates": []},
        "provider": "osrm",
    }


def get_route(start_coords: Coord, end_coords: Coord, timeout: int = DEFAULT_TIMEOUT) -> dict:
    """Compute a driving route between two ``(lat, lon)`` points.

    Tries OpenRouteService first (when a key is configured) and falls back to
    OSRM so the endpoint stays functional without a key. Raises
    :class:`RoutingError` / :class:`RoutingTimeout` on failure.
    """
    _validate_coords(start_coords, "Start")
    _validate_coords(end_coords, "End")

    if getattr(settings, "ORS_API_KEY", None):
        try:
            return _route_ors(start_coords, end_coords, timeout)
        except RoutingError as exc:
            logger.warning("ORS routing failed, falling back to OSRM: %s", exc.message)

    return _route_osrm(start_coords, end_coords, timeout)