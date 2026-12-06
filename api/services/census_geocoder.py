"""US Census Geocoder batch geocoding.

Uses the official, free US Census batch endpoint::

    https://geocoding.geo.census.gov/geocoder/locations/addressbatch

The CSV has no ZIP column, so the ZIP field is sent blank (the Census batch
format requires the column but the value may be empty).

Batch input format (no header row, per the Census user guide)::

    Unique ID, Street address, City, State, ZIP

The endpoint accepts at most 10,000 records per request, so larger sets are
split into batches. The response is parsed and each row is classified as:

  * ``ok``        - a single, valid, in-state match with valid coordinates.
  * ``no_match``  - Census returned ``No_Match``.
  * ``ambiguous`` - Census reported an ambiguous / tied result.
  * ``bad_state`` - the match is outside the expected US state.
  * ``bad_coord`` - coordinates are missing or out of range.

Only ``ok`` results are persisted. Nominatim is **not** used for bulk geocoding.
"""

import csv
import io
import logging
from typing import Dict, List, Optional

import requests

logger = logging.getLogger("api.census")

CENSUS_BATCH_URL = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
BATCH_LIMIT = 10_000
DEFAULT_TIMEOUT = 120  # seconds; batch geocoding of 10k rows can be slow

# Census benchmark / vintage identifiers (current public data).
BENCHMARK = "Public_AR_Current"
VINTAGE = "Current_Current"


def build_batch_csv(records: List[dict]) -> str:
    """Render records into the Census batch CSV format.

    Each record must expose ``unique_id``, ``address``, ``city``, ``state`` and
    optionally ``zip``. Per the Census user guide the batch file must **not**
    contain a header row, so only data rows are emitted. Column order is
    ``Unique ID, Street address, City, State, ZIP``.
    """
    buf = io.StringIO()
    writer = csv.writer(buf)
    for r in records:
        writer.writerow([
            r["unique_id"],
            r.get("address", ""),
            r.get("city", ""),
            r.get("state", ""),
            r.get("zip", ""),
        ])
    return buf.getvalue()


def _classify(match: str, coord_text: str, expected_state: str) -> dict:
    """Classify a single Census result row.

    ``coord_text`` is in ``"longitude,latitude"`` order (Census batch format).
    """
    match = (match or "").strip().lower()
    if match == "no_match":
        return {"status": "no_match"}
    if match in ("tie", "ambiguous"):
        return {"status": "ambiguous", "raw_match": match}
    if match != "match":
        # Any other non-match value is treated as ambiguous.
        return {"status": "ambiguous", "raw_match": match}

    coord_text = (coord_text or "").strip()
    if not coord_text:
        return {"status": "bad_coord"}
    parts = coord_text.split(",")
    if len(parts) != 2:
        return {"status": "bad_coord"}
    try:
        lon = float(parts[0].strip())
        lat = float(parts[1].strip())
    except ValueError:
        return {"status": "bad_coord"}
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return {"status": "bad_coord"}

    from api.services.geo_bounds import in_state_bbox

    if not in_state_bbox(lat, lon, expected_state):
        return {"status": "bad_state", "lat": lat, "lon": lon}
    return {"status": "ok", "lat": lat, "lon": lon}


def _parse_response(text: str, expected_states: Dict[str, str]) -> Dict[str, dict]:
    """Parse the Census batch response CSV into ``{unique_id: result}``.

    Column layout (no header):
      * ``No_Match`` / ``Tie`` -> ``id, input address, match`` (3 columns)
      * ``Match`` -> ``id, input address, "Match", match_type,
        output address, "lon,lat", tigerline id, side`` (8 columns)
    """
    results: Dict[str, dict] = {}
    reader = csv.reader(io.StringIO(text))
    for row in reader:
        if not row or len(row) < 3:
            continue
        unique_id = row[0].strip()
        match = row[2] if len(row) > 2 else ""
        coord_text = row[5] if len(row) > 5 else ""
        expected = expected_states.get(unique_id, "")
        results[unique_id] = _classify(match, coord_text, expected)
    return results


def geocode_batch(
    records: List[dict],
    batch_size: int = BATCH_LIMIT,
    timeout: int = DEFAULT_TIMEOUT,
) -> Dict[str, dict]:
    """Geocode ``records`` via the Census batch endpoint.

    ``records`` items need ``unique_id``, ``address``, ``city``, ``state`` and
    optional ``zip``. Returns ``{unique_id: {status, ...}}``. Raises
    ``requests.RequestException`` on transport failure.
    """
    expected_states = {r["unique_id"]: (r.get("state") or "").upper() for r in records}
    results: Dict[str, dict] = {}

    for start in range(0, len(records), batch_size):
        chunk = records[start:start + batch_size]
        csv_text = build_batch_csv(chunk)
        files = {"addressFile": ("batch.csv", csv_text, "text/csv")}
        data = {"benchmark": BENCHMARK}
        resp = requests.post(
            CENSUS_BATCH_URL, files=files, data=data, timeout=timeout
        )
        resp.raise_for_status()
        results.update(_parse_response(resp.text, expected_states))

    return results