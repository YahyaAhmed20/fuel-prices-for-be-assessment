import logging

from django.conf import settings
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from api.models import RouteCache
from api.serializers import RouteRequestSerializer
from api.services.errors import ServiceError
from api.services.fuel_optimizer import optimize_fuel
from api.services.locations import resolve_location
from api.services.routing import get_route
from api.services.station_matcher import match_stations
from api.services.station_repository import get_geocoded_stations

logger = logging.getLogger("api.views")


class RouteAPIView(APIView):
    """Compute an optimal fuel plan for a US road trip.

    POST /api/route/  { "start": "lat, lon" | "place name",
                        "end":   "lat, lon" | "place name" }
    """

    def post(self, request):
        serializer = RouteRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        start_raw = serializer.validated_data["start"]
        end_raw = serializer.validated_data["end"]

        try:
            start = resolve_location(start_raw)
            end = resolve_location(end_raw)
        except ServiceError as exc:
            return Response({"error": exc.message}, status=exc.status_code)

        try:
            route = self._get_route(start, end)
        except ServiceError as exc:
            return Response({"error": exc.message}, status=exc.status_code)

        stations = get_geocoded_stations()
        if not stations:
            return Response(
                {"error": "No geocoded fuel stations are available. "
                          "Run 'python manage.py import_fuel_stations' first."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        detour = float(getattr(settings, "FUEL_STATION_DETOUR_MILES", 5))
        matched = match_stations(route["geometry"], stations, detour)
        plan = optimize_fuel(route["distance_miles"], matched)

        return Response(self._build_response(route, plan), status=status.HTTP_200_OK)

    @staticmethod
    def _get_route(start, end):
        """Return a route, reusing a cached one when available (1 API call max)."""
        cached = RouteCache.objects.filter(
            start_lat=start[0], start_lon=start[1],
            end_lat=end[0], end_lon=end[1],
        ).first()
        if cached:
            return {
                "distance_miles": cached.distance_miles,
                "geometry": cached.geometry,
                "provider": "cache",
            }

        route = get_route(start, end)
        RouteCache.objects.update_or_create(
            start_lat=start[0], start_lon=start[1],
            end_lat=end[0], end_lon=end[1],
            defaults={
                "distance_miles": route["distance_miles"],
                "geometry": route["geometry"],
            },
        )
        return route

    @staticmethod
    def _build_response(route, plan):
        return {
            "route": {
                "distance_miles": route["distance_miles"],
                "geometry": route["geometry"],
                "provider": route.get("provider"),
            },
            "fuel_plan": {
                "feasible": plan["feasible"],
                "assumptions": plan["assumptions"],
                "num_stops": plan["num_stops"],
                "stops": plan["stops"],
                "total_gallons": plan["total_gallons"],
                "total_cost": plan["total_cost"],
                **({"reason": plan["reason"]} if not plan["feasible"] else {}),
            },
            "summary": {
                "total_distance_miles": route["distance_miles"],
                "total_fuel_cost": plan["total_cost"],
                "num_fuel_stops": plan["num_stops"],
                "feasible": plan["feasible"],
            },
        }