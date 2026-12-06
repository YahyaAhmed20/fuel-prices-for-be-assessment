"""Match fuel stations to a route geometry.

Each station is projected onto the route polyline to obtain:
  * ``pos_miles``    - distance of the projection point from the route start.
  * ``detour_miles`` - perpendicular distance from the station to the route.

Stations farther than ``detour_threshold`` miles from the route are dropped.
A bounding-box pre-filter keeps this fast even with thousands of stations.
"""

import math
from typing import List

METERS_PER_MILE = 1609.344
DEG_TO_MILES = 69.0  # approx miles per degree latitude


def _to_planar(lon: float, lat: float, lat0: float):
    x = lon * math.cos(math.radians(lat0))
    y = lat
    return x, y


def _segment_lengths(coords: List[list], lat0: float):
    lengths = []
    for (lon1, lat1), (lon2, lat2) in zip(coords, coords[1:]):
        x1, y1 = _to_planar(lon1, lat1, lat0)
        x2, y2 = _to_planar(lon2, lat2, lat0)
        lengths.append(math.hypot(x2 - x1, y2 - y1) * DEG_TO_MILES)
    return lengths


def match_stations(
    geometry: dict,
    stations: List[dict],
    detour_threshold: float,
) -> List[dict]:
    """Return stations within ``detour_threshold`` miles of the route.

    ``stations`` items must expose ``latitude`` and ``longitude``. Adds
    ``pos_miles`` and ``detour_miles`` to each returned station.
    """
    coords = (geometry or {}).get("coordinates") or []
    if len(coords) < 2 or not stations:
        return []

    lons = [c[0] for c in coords]
    lats = [c[1] for c in coords]
    lat0 = sum(lats) / len(lats)

    # Bounding box pre-filter (degrees). ~69 miles per degree latitude.
    lat_pad = detour_threshold / DEG_TO_MILES
    lon_pad = detour_threshold / (DEG_TO_MILES * max(math.cos(math.radians(lat0)), 0.01))
    min_lon, max_lon = min(lons) - lon_pad, max(lons) + lon_pad
    min_lat, max_lat = min(lats) - lat_pad, max(lats) + lat_pad

    seg_lengths = _segment_lengths(coords, lat0)
    cumulative = [0.0]
    for length in seg_lengths:
        cumulative.append(cumulative[-1] + length)

    matched: List[dict] = []
    for station in stations:
        lat = station.get("latitude")
        lon = station.get("longitude")
        if lat is None or lon is None:
            continue
        if not (min_lon <= lon <= max_lon and min_lat <= lat <= max_lat):
            continue

        px, py = _to_planar(lon, lat, lat0)
        best_dist = float("inf")
        best_pos = 0.0
        for i, (lon1, lat1) in enumerate(coords[:-1]):
            lon2, lat2 = coords[i + 1]
            x1, y1 = _to_planar(lon1, lat1, lat0)
            x2, y2 = _to_planar(lon2, lat2, lat0)
            dx, dy = x2 - x1, y2 - y1
            seg_len_sq = dx * dx + dy * dy
            if seg_len_sq == 0:
                t = 0.0
            else:
                t = ((px - x1) * dx + (py - y1) * dy) / seg_len_sq
                t = max(0.0, min(1.0, t))
            cx, cy = x1 + t * dx, y1 + t * dy
            dist = math.hypot(px - cx, py - cy) * DEG_TO_MILES
            if dist < best_dist:
                best_dist = dist
                best_pos = cumulative[i] + t * seg_lengths[i]

        if best_dist <= detour_threshold:
            enriched = dict(station)
            enriched["pos_miles"] = round(best_pos, 3)
            enriched["detour_miles"] = round(best_dist, 3)
            matched.append(enriched)

    matched.sort(key=lambda s: s["pos_miles"])
    return matched