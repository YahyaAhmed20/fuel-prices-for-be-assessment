"""One-off CSV import: parse, deduplicate, geocode and persist fuel stations.

This module is the only place that reads the CSV. It is invoked through the
``import_fuel_stations`` management command, never during an API request.
"""

import csv
import logging
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterator, Optional

from api.models import FuelStation
from api.services.census_geocoder import geocode_batch as census_geocode_batch

logger = logging.getLogger("api.data_import")

# 50 US states + DC. Canadian provinces present in the CSV are excluded.
US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID",
    "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS",
    "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
    "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV",
    "WI", "WY", "DC",
}

CSV_FIELDS = {
    "opis_id": "OPIS Truckstop ID",
    "name": "Truckstop Name",
    "address": "Address",
    "city": "City",
    "state": "State",
    "price": "Retail Price",
}


def default_csv_path() -> Path:
    from django.conf import settings

    return settings.BASE_DIR / "data" / "fuel-prices-for-be-assessment.csv"


def _clean(value: str) -> str:
    return (value or "").strip()


def iter_rows(csv_path: Path) -> Iterator[dict]:
    """Yield normalized, de-duplicated station dicts from the CSV."""
    seen = set()
    with open(csv_path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        for raw in reader:
            try:
                record = {
                    "opis_id": _clean(raw.get(CSV_FIELDS["opis_id"], "")),
                    "name": _clean(raw.get(CSV_FIELDS["name"], "")),
                    "address": _clean(raw.get(CSV_FIELDS["address"], "")),
                    "city": _clean(raw.get(CSV_FIELDS["city"], "")),
                    "state": _clean(raw.get(CSV_FIELDS["state"], "")).upper(),
                    "price_raw": _clean(raw.get(CSV_FIELDS["price"], "")),
                }
            except AttributeError:
                # Malformed row (missing columns); skip defensively.
                logger.warning("Skipping malformed CSV row")
                continue

            if not record["opis_id"] and not record["name"]:
                continue

            try:
                record["price"] = Decimal(record["price_raw"])
            except (InvalidOperation, ValueError):
                logger.warning("Skipping row with invalid price: %s", record["opis_id"])
                continue

            identity = (
                record["opis_id"],
                record["name"].lower(),
                record["address"].lower(),
                record["city"].lower(),
                record["state"],
            )
            if identity in seen:
                continue
            seen.add(identity)
            yield record


def _upsert_station(record: dict, defaults: dict) -> None:
    FuelStation.objects.update_or_create(
        opis_id=record["opis_id"],
        name=record["name"],
        address=record["address"],
        city=record["city"],
        state=record["state"],
        defaults=defaults,
    )


def import_from_csv(
    csv_path: Optional[Path] = None,
    do_geocode: bool = True,
    limit: Optional[int] = None,
    progress=None,
    batch_size: int = 10_000,
) -> dict:
    """Import stations into the database using the Census batch geocoder.

    Bulk geocoding is done in batches of at most ``batch_size`` (Census limit)
    via a single HTTP request per batch. Nominatim is never used in bulk. Only
    ``ok`` results (single, valid, in-state, valid coordinates) are persisted
    with coordinates; everything else is stored as ``failed`` for auditing.
    Returns a stats dictionary.
    """
    csv_path = csv_path or default_csv_path()
    stats = {
        "total_rows": 0,
        "inserted": 0,
        "duplicates": 0,
        "geocoded": 0,
        "no_match": 0,
        "ambiguous": 0,
        "bad_state": 0,
        "bad_coord": 0,
        "geocode_failed": 0,
        "non_us_skipped": 0,
    }

    pending: list = []          # US records needing geocoding
    uid_to_record: dict = {}    # unique_id -> record

    for record in iter_rows(csv_path):
        stats["total_rows"] += 1
        state = record["state"]

        if state not in US_STATES:
            _upsert_station(record, {"retail_price": record["price"],
                                     "geocode_status": "skipped"})
            stats["non_us_skipped"] += 1
            stats["inserted"] += 1
            continue

        existing = FuelStation.objects.filter(
            opis_id=record["opis_id"], name=record["name"],
            address=record["address"], city=record["city"], state=state,
        ).first()
        if existing and existing.geocode_status in ("ok", "failed", "skipped"):
            stats["duplicates"] += 1
            continue

        if do_geocode:
            uid = str(len(uid_to_record))
            uid_to_record[uid] = record
            pending.append({
                "unique_id": uid,
                "address": record["address"],
                "city": record["city"],
                "state": state,
                "zip": "",
            })
        else:
            _upsert_station(record, {"retail_price": record["price"],
                                     "geocode_status": "pending"})
            stats["inserted"] += 1

        if progress and stats["total_rows"] % progress == 0:
            logger.info("Processed %s rows...", stats["total_rows"])
        if limit and stats["total_rows"] >= limit:
            break

    if do_geocode and pending:
        for start in range(0, len(pending), batch_size):
            chunk = pending[start:start + batch_size]
            results = census_geocode_batch(chunk)
            for uid, result in results.items():
                record = uid_to_record.get(uid)
                if record is None:
                    continue
                status = result["status"]
                defaults = {"retail_price": record["price"]}
                if status == "ok":
                    defaults["latitude"] = result["lat"]
                    defaults["longitude"] = result["lon"]
                    defaults["geocode_status"] = "ok"
                    stats["geocoded"] += 1
                else:
                    defaults["geocode_status"] = "failed"
                    stats["geocode_failed"] += 1
                    if status in stats:
                        stats[status] += 1
                _upsert_station(record, defaults)
                stats["inserted"] += 1

    return stats