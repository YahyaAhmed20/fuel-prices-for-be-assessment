from django.db import models


class FuelStation(models.Model):
    """A fuel station imported from the assessment CSV, geocoded once.

    Rows are deduplicated on import. Stations that cannot be geocoded keep
    ``latitude``/``longitude`` as ``None`` and ``geocode_status`` set so they
    are excluded from routing but still auditable.
    """

    opis_id = models.CharField(max_length=32, db_index=True)
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=128)
    state = models.CharField(max_length=2, db_index=True)
    retail_price = models.DecimalField(max_digits=8, decimal_places=5)

    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    geocode_status = models.CharField(
        max_length=16,
        default="pending",
        choices=[
            ("pending", "Pending"),
            ("ok", "Geocoded"),
            ("failed", "Geocoding failed"),
            ("skipped", "Skipped (non-US / invalid)"),
        ],
        db_index=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["state", "city", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["opis_id", "name", "address", "city", "state"],
                name="uniq_station_identity",
            )
        ]

    def __str__(self) -> str:  # pragma: no cover - debug helper
        return f"{self.name} ({self.city}, {self.state})"


class RouteCache(models.Model):
    """Cache of computed routes keyed by the requested coordinates.

    Avoids issuing a second Routing API call for an identical start/end pair.
    """

    start_lat = models.FloatField()
    start_lon = models.FloatField()
    end_lat = models.FloatField()
    end_lon = models.FloatField()

    distance_miles = models.FloatField()
    geometry = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["start_lat", "start_lon", "end_lat", "end_lon"],
                name="uniq_route_pair",
            )
        ]

    def __str__(self) -> str:  # pragma: no cover - debug helper
        return f"Route {self.distance_miles:.1f} mi"