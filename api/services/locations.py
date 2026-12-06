"""Resolve a user-supplied location into ``(lat, lon)``.

Accepts either an explicit ``"lat, lon"`` coordinate pair or a free-text place
name (geocoded on demand and cached). All results are validated to be within
valid latitude/longitude ranges.
"""

from typing import Optional, Tuple

from api.services.errors import ServiceError
from api.services.geocoding import geocode_place

Coord = Tuple[float, float]


def parse_coord(value: str) -> Optional[Coord]:
    """Parse ``"lat, lon"`` into a tuple, or return ``None``."""
    if "," not in value:
        return None
    parts = value.split(",")
    if len(parts) != 2:
        return None
    try:
        lat = float(parts[0].strip())
        lon = float(parts[1].strip())
    except ValueError:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return (lat, lon)


def resolve_location(value: str) -> Coord:
    """Return ``(lat, lon)`` for a coordinate string or place name."""
    coord = parse_coord(value)
    if coord is not None:
        return coord
    coord = geocode_place(value)
    if coord is None:
        raise ServiceError(f"Could not resolve location: {value!r}")
    return coord