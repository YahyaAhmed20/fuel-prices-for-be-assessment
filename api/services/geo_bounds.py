"""Approximate US state bounding boxes used to sanity-check geocodes.

A geocode that lands outside the requested state's box (with a small tolerance)
is almost certainly wrong (e.g. a city name that also exists in another state),
so the import rejects it and marks the station as failed instead of trusting a
bad coordinate.
"""

# state -> (min_lat, min_lon, max_lat, max_lon)
STATE_BBOX = {
    "AL": (30.1, -88.6, 35.1, -84.9),
    "AK": (51.0, -179.2, 71.5, -129.9),
    "AZ": (31.3, -114.9, 37.1, -108.9),
    "AR": (33.0, -94.7, 36.6, -89.6),
    "CA": (32.5, -124.6, 42.1, -114.1),
    "CO": (37.0, -109.1, 41.1, -102.0),
    "CT": (40.9, -73.8, 42.1, -71.7),
    "DE": (38.4, -75.8, 39.9, -74.9),
    "DC": (38.8, -77.1, 39.0, -76.9),
    "FL": (24.3, -87.7, 31.0, -79.8),
    "GA": (30.3, -85.7, 35.0, -80.8),
    "HI": (18.7, -161.0, 22.3, -154.7),
    "ID": (41.9, -117.1, 49.1, -110.9),
    "IL": (36.9, -91.6, 42.6, -87.5),
    "IN": (37.7, -88.1, 41.8, -84.8),
    "IA": (40.3, -96.7, 43.6, -90.1),
    "KS": (37.0, -102.1, 40.1, -94.6),
    "KY": (36.4, -89.6, 39.3, -81.9),
    "LA": (28.8, -94.1, 33.1, -88.8),
    "ME": (42.9, -71.2, 47.5, -66.9),
    "MD": (37.8, -79.6, 39.8, -75.0),
    "MA": (41.2, -73.6, 42.9, -69.8),
    "MI": (41.6, -90.5, 48.3, -82.3),
    "MN": (43.4, -97.3, 49.4, -89.4),
    "MS": (30.1, -91.7, 35.0, -88.1),
    "MO": (35.9, -95.8, 40.7, -89.0),
    "MT": (44.3, -116.1, 49.1, -104.0),
    "NE": (39.9, -104.1, 43.1, -95.3),
    "NV": (35.0, -120.1, 42.1, -114.0),
    "NH": (42.6, -72.6, 45.4, -70.6),
    "NJ": (38.8, -75.6, 41.4, -73.9),
    "NM": (31.2, -109.1, 37.1, -102.9),
    "NY": (40.4, -79.8, 45.1, -71.8),
    "NC": (33.7, -84.0, 36.7, -75.4),
    "ND": (45.8, -104.1, 49.1, -96.5),
    "OH": (38.3, -84.9, 42.0, -80.5),
    "OK": (33.6, -103.1, 37.1, -94.4),
    "OR": (41.9, -124.7, 46.3, -116.4),
    "PA": (39.7, -80.6, 42.3, -74.6),
    "RI": (41.1, -71.9, 42.1, -71.1),
    "SC": (32.0, -83.4, 35.3, -78.5),
    "SD": (43.4, -104.1, 46.0, -96.4),
    "TN": (34.9, -90.5, 36.7, -81.6),
    "TX": (25.8, -106.7, 36.6, -93.5),
    "UT": (36.9, -114.1, 42.1, -109.0),
    "VT": (42.7, -73.5, 45.1, -71.5),
    "VA": (36.5, -83.7, 39.5, -75.2),
    "WA": (45.5, -124.9, 49.1, -116.9),
    "WV": (37.2, -82.7, 40.7, -77.7),
    "WI": (42.4, -92.9, 47.1, -86.7),
    "WY": (40.9, -111.1, 45.1, -104.0),
}

# Tolerance in degrees (~35 miles) for border / coastal stations.
TOLERANCE = 0.5


def in_state_bbox(lat: float, lon: float, state: str, tolerance: float = TOLERANCE) -> bool:
    box = STATE_BBOX.get((state or "").upper())
    if box is None:
        return True  # Unknown state -> do not block.
    min_lat, min_lon, max_lat, max_lon = box
    return (
        min_lat - tolerance <= lat <= max_lat + tolerance
        and min_lon - tolerance <= lon <= max_lon + tolerance
    )