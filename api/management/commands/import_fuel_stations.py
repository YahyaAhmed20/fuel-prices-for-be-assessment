import logging

from django.core.management.base import BaseCommand

from api.services.data_import import default_csv_path, import_from_csv
from api.services.station_repository import invalidate_station_cache

logger = logging.getLogger("api.data_import")


class Command(BaseCommand):
    help = "Import, de-duplicate and geocode fuel stations from the CSV (one-off)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--no-geocode",
            action="store_true",
            help="Import rows without geocoding (fast dry run).",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Process at most N rows (useful for testing).",
        )
        parser.add_argument(
            "--progress",
            type=int,
            default=500,
            help="Log progress every N rows.",
        )

    def handle(self, *args, **options):
        csv_path = default_csv_path()
        if not csv_path.exists():
            self.stderr.write(f"CSV not found: {csv_path}")
            return

        self.stdout.write(f"Importing from {csv_path} ...")
        stats = import_from_csv(
            csv_path=csv_path,
            do_geocode=not options["no_geocode"],
            limit=options["limit"],
            progress=options["progress"],
        )
        invalidate_station_cache()

        self.stdout.write(self.style.SUCCESS("Import complete:"))
        for key, value in stats.items():
            self.stdout.write(f"  {key}: {value}")