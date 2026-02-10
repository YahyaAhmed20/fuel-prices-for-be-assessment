from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from api.serializers import RouteRequestSerializer
from api.services.routing import get_route
from api.services.fuel_optimizer import optimize_fuel

# مؤقت: mapping بسيط للـ demo
CITY_COORDS = {
    "Austin, TX": [-97.7431, 30.2672],
    "Phoenix, AZ": [-112.0740, 33.4484],
    "Los Angeles, CA": [-118.2437, 34.0522],
    "New York, NY": [-74.0060, 40.7128],
}

class RouteAPIView(APIView):
    def post(self, request):
        serializer = RouteRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        start = serializer.validated_data["start"]
        end = serializer.validated_data["end"]

        if start not in CITY_COORDS or end not in CITY_COORDS:
            return Response(
                {"error": "Unsupported city. Use predefined demo cities."},
                status=status.HTTP_400_BAD_REQUEST
            )

        route = get_route(
            CITY_COORDS[start],
            CITY_COORDS[end]
        )

        fuel_result = optimize_fuel(route["distance_miles"])

        return Response({
            "distance_miles": route["distance_miles"],
            "route_geometry": route["geometry"],
            "fuel_stops": fuel_result["fuel_stops"],
            "total_fuel_cost": fuel_result["total_cost"]
        })
