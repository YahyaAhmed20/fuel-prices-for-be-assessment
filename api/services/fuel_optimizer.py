import csv
from pathlib import Path

DATA_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "fuel-prices-for-be-assessment.csv"
_STATIONS_CACHE = None

def load_fuel_prices():
    global _STATIONS_CACHE
    if _STATIONS_CACHE is not None:
        return _STATIONS_CACHE

    stations = []
    with open(DATA_PATH, newline='', encoding='utf-8') as csvfile:
        reader = csv.DictReader(csvfile)
        for row in reader:
            stations.append({
                "name": row["Truckstop Name"],
                "city": row["City"],
                "state": row["State"],
                "price": float(row["Retail Price"])
            })

    _STATIONS_CACHE = stations
    return stations



import math

MAX_RANGE_MILES = 500
MPG = 10

def calculate_segments(distance_miles):
    return math.ceil(distance_miles / MAX_RANGE_MILES)

def get_cheapest_stations(stations, segments):
    return sorted(stations, key=lambda x: x["price"])[:segments]

def calculate_total_cost(distance_miles, stations):
    gallons = distance_miles / MPG
    average_price = sum(s["price"] for s in stations) / len(stations)
    return round(gallons * average_price, 2)

def optimize_fuel(distance_miles):
    stations = load_fuel_prices()
    segments = calculate_segments(distance_miles)
    fuel_stops = get_cheapest_stations(stations, segments)
    total_cost = calculate_total_cost(distance_miles, fuel_stops)

    return {
        "fuel_stops": fuel_stops,
        "total_cost": total_cost
    }
