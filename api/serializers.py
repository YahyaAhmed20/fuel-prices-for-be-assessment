from rest_framework import serializers


class RouteRequestSerializer(serializers.Serializer):
    """Validate the incoming route request.

    ``start`` and ``end`` are required non-empty strings. Each may be either an
    explicit ``"lat, lon"`` coordinate pair or a free-text US place name; the
    coordinate form is validated for range here so obviously invalid input is
    rejected before any external call is made.
    """

    start = serializers.CharField(max_length=200, trim_whitespace=True)
    end = serializers.CharField(max_length=200, trim_whitespace=True)

    def validate_start(self, value: str) -> str:
        return self._validate_location(value, "start")

    def validate_end(self, value: str) -> str:
        return self._validate_location(value, "end")

    @staticmethod
    def _validate_location(value: str, field: str) -> str:
        if value == "":
            raise serializers.ValidationError(f"{field} must not be empty.")
        if "," in value:
            parts = value.split(",")
            if len(parts) == 2:
                try:
                    lat = float(parts[0].strip())
                    lon = float(parts[1].strip())
                except ValueError:
                    return value  # Not a coordinate pair; treat as place name.
                if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                    raise serializers.ValidationError(
                        f"{field} coordinates are out of range."
                    )
        return value