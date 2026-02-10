import requests
from django.conf import settings

ORS_URL = "https://api.openrouteservice.org/v2/directions/driving-car"
def get_route(start_coords, end_coords):
    headers = {
        "Authorization": settings.ORS_API_KEY,
        "Content-Type": "application/json"
    }

    body = {
        "coordinates": [
            start_coords,
            end_coords
        ]
    }

    response = requests.post(ORS_URL, json=body, headers=headers)
    response.raise_for_status()

    data = response.json()

    if not data.get("routes"):
        return {"error": "No route returned by ORS"}

    route = data["routes"][0]
    summary = route["summary"]
    distance_meters = summary["distance"]
    distance_miles = distance_meters * 0.000621371

    geometry = route["geometry"]

    return {
        "distance_miles": round(distance_miles, 2),
        "geometry": geometry
    }
