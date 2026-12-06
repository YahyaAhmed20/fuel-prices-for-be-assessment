"""Test suite for the Fuel Prices API.

All external services (routing, geocoding) are mocked so the suite runs
offline and without real API keys.
"""

import csv
import io
import math
import os
import tempfile
import unittest
from decimal import Decimal
from unittest import mock

from django.test import TestCase, override_settings

from api.models import FuelStation, RouteCache
from api.serializers import RouteRequestSerializer
from api.services import geocoding, routing
from api.services.data_import import import_from_csv
from api.services.errors import RoutingError, RoutingTimeout
from api.services.fuel_optimizer import optimize_fuel
from api.services.station_matcher import match_stations


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def station(name, city, state, price, lat, lon, pos=None, detour=0.0):
    return {
        "name": name, "city": city, "state": state,
        "price": price, "latitude": lat, "longitude": lon,
        "pos_miles": pos, "detour_miles": detour,
    }


def brute_force_min_cost(distance, stations, mpg, tank, start_fraction):
    """Independent step-based reference implementation (0.05-mile steps)."""
    max_range = tank * mpg
    start_range = max(0.0, min(1.0, start_fraction)) * tank * mpg
    step = 0.05
    total = 0.0
    x = 0.0
    while x < distance - 1e-9:
        mid = min(x + step / 2, distance)
        if mid <= start_range:
            x += step
            continue
        best = None
        for s in stations:
            p = s["pos_miles"]
            if p - 1e-9 <= mid <= p + max_range + 1e-9:
                if best is None or s["price"] < best:
                    best = s["price"]
        if best is None:
            return None
        total += best * (step / mpg)
        x += step
    return total


# ---------------------------------------------------------------------------
# Serializer validation
# ---------------------------------------------------------------------------
class SerializerTests(TestCase):
    def test_valid_place_names(self):
        s = RouteRequestSerializer(data={"start": "Austin, TX", "end": "Phoenix, AZ"})
        self.assertTrue(s.is_valid(), s.errors)

    def test_valid_coordinates(self):
        s = RouteRequestSerializer(data={"start": "30.2672, -97.7431",
                                         "end": "33.4484, -112.0740"})
        self.assertTrue(s.is_valid(), s.errors)

    def test_missing_field(self):
        s = RouteRequestSerializer(data={"start": "Austin, TX"})
        self.assertFalse(s.is_valid())
        self.assertIn("end", s.errors)

    def test_empty_field(self):
        s = RouteRequestSerializer(data={"start": "", "end": "Phoenix, AZ"})
        self.assertFalse(s.is_valid())

    def test_out_of_range_coordinates(self):
        s = RouteRequestSerializer(data={"start": "120.0, -97.0", "end": "33.0, -112.0"})
        self.assertFalse(s.is_valid())
        self.assertIn("start", s.errors)

    def test_too_long(self):
        s = RouteRequestSerializer(data={"start": "x" * 300, "end": "Phoenix, AZ"})
        self.assertFalse(s.is_valid())


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------
class RoutingTests(TestCase):
    @override_settings(ORS_API_KEY="fake-key")
    @mock.patch("api.services.routing.requests.post")
    def test_ors_success(self, mock_post):
        mock_post.return_value = mock.Mock(
            status_code=200,
            json=lambda: {"routes": [{
                "summary": {"distance": 160934.4},
                "geometry": {"type": "LineString", "coordinates": [[-97, 30], [-112, 33]]},
            }]},
        )
        route = routing.get_route((30.0, -97.0), (33.0, -112.0))
        self.assertEqual(route["distance_miles"], 100.0)
        self.assertEqual(route["provider"], "openrouteservice")
        mock_post.assert_called_once()

    @override_settings(ORS_API_KEY="fake-key")
    @mock.patch("api.services.routing.requests.post")
    def test_ors_410_raises(self, mock_post):
        mock_post.return_value = mock.Mock(status_code=410)
        with self.assertRaises(RoutingError):
            routing._route_ors((30.0, -97.0), (33.0, -112.0), 10)

    @override_settings(ORS_API_KEY="fake-key")
    @mock.patch("api.services.routing.requests.post")
    def test_ors_timeout_raises(self, mock_post):
        mock_post.side_effect = routing.requests.exceptions.Timeout()
        with self.assertRaises(RoutingTimeout):
            routing._route_ors((30.0, -97.0), (33.0, -112.0), 10)

    @override_settings(ORS_API_KEY="fake-key")
    @mock.patch("api.services.routing.requests.get")
    @mock.patch("api.services.routing.requests.post")
    def test_fallback_to_osrm_on_410(self, mock_post, mock_get):
        mock_post.return_value = mock.Mock(status_code=410)
        mock_get.return_value = mock.Mock(
            status_code=200,
            json=lambda: {"code": "Ok", "routes": [{
                "distance": 80467.2,
                "geometry": {"type": "LineString", "coordinates": [[-97, 30], [-112, 33]]},
            }]},
        )
        route = routing.get_route((30.0, -97.0), (33.0, -112.0))
        self.assertEqual(route["provider"], "osrm")
        self.assertEqual(route["distance_miles"], 50.0)

    @override_settings(ORS_API_KEY=None)
    @mock.patch("api.services.routing.requests.get")
    def test_osrm_used_without_key(self, mock_get):
        mock_get.return_value = mock.Mock(
            status_code=200,
            json=lambda: {"code": "Ok", "routes": [{
                "distance": 160934.4,
                "geometry": {"type": "LineString", "coordinates": [[-97, 30], [-112, 33]]},
            }]},
        )
        route = routing.get_route((30.0, -97.0), (33.0, -112.0))
        self.assertEqual(route["provider"], "osrm")
        self.assertEqual(route["distance_miles"], 100.0)

    def test_invalid_coordinates_rejected(self):
        with self.assertRaises(RoutingError):
            routing.get_route((200.0, -97.0), (33.0, -112.0))


# ---------------------------------------------------------------------------
# Geocoding + station matching
# ---------------------------------------------------------------------------
class GeocodingTests(TestCase):
    def setUp(self):
        geocoding._nominatim_limiter.min_interval = 0
        geocoding._pelias_limiter.min_interval = 0

    @override_settings(ORS_API_KEY="fake-key")
    @mock.patch("api.services.geocoding.requests.get")
    def test_pelias_success(self, mock_get):
        mock_get.return_value = mock.Mock(
            status_code=200,
            json=lambda: {"features": [{"geometry": {"coordinates": [-97.74, 30.26]}}]},
        )
        coord = geocoding.geocode_address("123 Main St", "Austin", "TX")
        self.assertEqual(coord, (30.26, -97.74))

    @override_settings(ORS_API_KEY=None)
    @mock.patch("api.services.geocoding.requests.get")
    def test_nominatim_success(self, mock_get):
        mock_get.return_value = mock.Mock(
            status_code=200, json=lambda: [{"lat": "30.26", "lon": "-97.74"}]
        )
        coord = geocoding.geocode_place("Austin, TX")
        self.assertEqual(coord, (30.26, -97.74))

    @override_settings(ORS_API_KEY=None)
    @mock.patch("api.services.geocoding.requests.get")
    def test_nominatim_not_found(self, mock_get):
        mock_get.return_value = mock.Mock(status_code=200, json=lambda: [])
        self.assertIsNone(geocoding.geocode_place("Nowhere, ZZ"))

    def test_match_stations_filters_and_positions(self):
        geometry = {"type": "LineString",
                    "coordinates": [[-97.0, 30.0], [-96.0, 30.0]]}  # 1 deg lon ~ 59.7 mi
        stations = [
            station("On", "A", "TX", 2.0, 30.0, -96.5),     # on route
            station("Far", "B", "TX", 2.0, 31.0, -96.5),    # ~69 mi away -> excluded
        ]
        matched = match_stations(geometry, stations, detour_threshold=5)
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["name"], "On")
        self.assertGreater(matched[0]["pos_miles"], 0.0)


# ---------------------------------------------------------------------------
# Fuel optimization
# ---------------------------------------------------------------------------
class FuelOptimizerTests(TestCase):
    def test_no_stop_needed_when_start_full(self):
        # 400 miles <= 500-mile range from a full tank.
        stations = [station("Cheap", "A", "TX", 1.0, 30.0, -97.0, pos=100)]
        plan = optimize_fuel(400, stations)
        self.assertTrue(plan["feasible"])
        self.assertEqual(plan["num_stops"], 0)
        self.assertEqual(plan["total_cost"], 0.0)

    def test_cheapest_reachable_is_chosen(self):
        # Free range covers 0-500. For 500-800 both A(300,$2) and B(350,$1)
        # are reachable; B is cheaper and must be the one used.
        stations = [
            station("A", "A", "TX", 2.0, 30.0, -97.0, pos=300),
            station("B", "B", "TX", 1.0, 30.0, -97.0, pos=350),
        ]
        plan = optimize_fuel(800, stations)
        self.assertTrue(plan["feasible"])
        self.assertEqual(plan["num_stops"], 1)
        self.assertEqual(plan["stops"][0]["name"], "B")
        self.assertAlmostEqual(plan["total_cost"], 30.0, places=2)  # 300 mi / 10 mpg * $1

    def test_cheap_station_out_of_range_not_used(self):
        # Cheap station at mile 50 can only reach mile 550; a dearer one at
        # 550 and another at 950 complete the trip. The cheap one must not be
        # used for legs it cannot reach.
        stations = [
            station("Cheap", "A", "TX", 1.0, 30.0, -97.0, pos=50),
            station("Mid", "B", "TX", 2.0, 30.0, -97.0, pos=550),
            station("Last", "C", "TX", 2.5, 30.0, -97.0, pos=950),
        ]
        plan = optimize_fuel(1000, stations)
        self.assertTrue(plan["feasible"])
        names = [s["name"] for s in plan["stops"]]
        self.assertNotIn("Last", names)      # never the cheapest reachable
        self.assertIn("Mid", names)
        # 50 free + 500 free... start full: 0-500 free; 500-550 cheap; 550-1000 mid
        self.assertAlmostEqual(plan["total_gallons"], 50.0, places=1)

    def test_gap_longer_than_range_is_infeasible(self):
        stations = [station("Only", "A", "TX", 2.0, 30.0, -97.0, pos=600)]
        plan = optimize_fuel(1000, stations)  # 500 free, then 500-600 gap
        self.assertFalse(plan["feasible"])

    def test_multiple_stops(self):
        stations = [
            station("S1", "A", "TX", 2.0, 30.0, -97.0, pos=400),
            station("S2", "B", "TX", 2.2, 30.0, -97.0, pos=800),
            station("S3", "C", "TX", 2.1, 30.0, -97.0, pos=1200),
            station("S4", "D", "TX", 2.0, 30.0, -97.0, pos=1600),
        ]
        plan = optimize_fuel(2000, stations)
        self.assertTrue(plan["feasible"])
        self.assertGreaterEqual(plan["num_stops"], 2)

    def test_gallons_and_cost_are_consistent(self):
        stations = [station("B", "B", "TX", 3.0, 30.0, -97.0, pos=350)]
        plan = optimize_fuel(800, stations)
        stop = plan["stops"][0]
        self.assertAlmostEqual(stop["gallons"] * stop["price_per_gallon"],
                               stop["cost"], places=1)
        self.assertAlmostEqual(plan["total_cost"],
                               sum(s["cost"] for s in plan["stops"]), places=2)

    def test_detour_adds_fuel(self):
        stations = [station("B", "B", "TX", 2.0, 30.0, -97.0, pos=350, detour=5)]
        plan = optimize_fuel(800, stations)
        # base 30 gal + 2*5mi/10mpg = 1 gal detour
        self.assertAlmostEqual(plan["stops"][0]["gallons"], 31.0, places=1)

    def test_detour_only_station_is_not_a_stop(self):
        # A cheaper station covers the mainline; a dearer station with a detour
        # never supplies mainline fuel and must NOT appear as a stop nor add
        # detour cost to the total.
        stations = [
            station("A", "A", "TX", 2.0, 30.0, -97.0, pos=350, detour=5),
            station("B", "B", "TX", 3.0, 30.0, -97.0, pos=360, detour=5),
        ]
        plan = optimize_fuel(800, stations)
        names = [s["name"] for s in plan["stops"]]
        self.assertIn("A", names)
        self.assertNotIn("B", names)               # detour-only -> excluded
        # Total cost is A only: (30 mainline + 1 detour) gal * $2.
        self.assertAlmostEqual(plan["total_cost"], 62.0, places=2)
        self.assertEqual(plan["num_stops"], 1)

    def test_mainline_with_detour_is_counted(self):
        # A station that does supply mainline fuel keeps its detour gallons.
        stations = [station("A", "A", "TX", 2.0, 30.0, -97.0, pos=350, detour=5)]
        plan = optimize_fuel(800, stations)
        self.assertEqual(plan["num_stops"], 1)
        stop = plan["stops"][0]
        self.assertAlmostEqual(stop["gallons"], 31.0, places=1)   # 30 + 2*5/10
        self.assertAlmostEqual(stop["cost"], 62.0, places=2)
        self.assertAlmostEqual(plan["total_cost"], 62.0, places=2)

    def test_detour_reduces_reach_causing_infeasible(self):
        # Start full (range 500). A at 500 with a 100-mile detour can only push
        # 300 miles (to mile 800); B at 850 leaves a 50-mile gap -> infeasible.
        # Without the detour A would reach mile 1000 and the trip would work.
        stations = [
            station("A", "A", "TX", 2.0, 30.0, -97.0, pos=500, detour=100),
            station("B", "B", "TX", 2.0, 30.0, -97.0, pos=850),
        ]
        plan = optimize_fuel(1200, stations)
        self.assertFalse(plan["feasible"])

    def test_detour_within_reach_is_feasible(self):
        # A at 450 (arrive with 5 gal >= 1 gal inbound), B at 950.
        stations = [
            station("A", "A", "TX", 2.0, 30.0, -97.0, pos=450, detour=10),
            station("B", "B", "TX", 2.0, 30.0, -97.0, pos=900),
        ]
        plan = optimize_fuel(1200, stations)
        self.assertTrue(plan["feasible"])

    def test_duplicate_location_stations_single_stop(self):
        # Two records for the same physical station (identical coords/pos,
        # different names) must collapse to one stop at the cheaper price.
        stations = [
            station("LOVES #1", "Van Horn", "TX", 2.0, 31.04, -104.83, pos=350),
            station("LOVES #2", "Van Horn", "TX", 1.5, 31.04, -104.83, pos=350),
        ]
        plan = optimize_fuel(800, stations)
        self.assertEqual(plan["num_stops"], 1)
        self.assertEqual(plan["stops"][0]["name"], "LOVES #2")
        self.assertAlmostEqual(plan["stops"][0]["price_per_gallon"], 1.5, places=3)

    def test_no_tiny_artificial_purchase(self):
        # Near-identical positions must not create a second, tiny stop.
        stations = [
            station("A", "A", "TX", 2.0, 30.0, -97.0, pos=350.0),
            station("B", "B", "TX", 2.0, 30.0, -97.0, pos=350.01),
        ]
        plan = optimize_fuel(800, stations)
        self.assertEqual(plan["num_stops"], 1)
        self.assertGreater(plan["stops"][0]["gallons"], 1.0)

    def test_matches_brute_force_random(self):
        import random
        random.seed(7)
        for _ in range(30):
            distance = random.uniform(600, 2000)
            stations = []
            for i in range(random.randint(2, 6)):
                stations.append(station(
                    f"S{i}", "A", "TX", round(random.uniform(1.5, 4.0), 2),
                    30.0, -97.0, pos=round(random.uniform(50, distance - 50), 1),
                ))
            plan = optimize_fuel(distance, stations)
            reference = brute_force_min_cost(distance, stations, 10, 50, 1.0)
            if reference is None:
                self.assertFalse(plan["feasible"])
            else:
                self.assertTrue(plan["feasible"])
                self.assertAlmostEqual(plan["total_cost"], reference, delta=0.5)


# ---------------------------------------------------------------------------
# Fuel optimization (MILP) — approved model
# ---------------------------------------------------------------------------
class FuelOptimizerMilpTests(TestCase):
    def test_result_signature_unchanged(self):
        plan = optimize_fuel(800, [station("A", "A", "TX", 2.0, 30.0, -97.0, pos=350)])
        for key in ("feasible", "distance_miles", "assumptions", "stops",
                    "total_gallons", "total_cost", "num_stops"):
            self.assertIn(key, plan)
        self.assertIn("mpg", plan["assumptions"])
        self.assertIn("max_range_miles", plan["assumptions"])

    def test_s1_s3_s0_optimal(self):
        # Approved reference: optimum is S1 -> S3 -> End = $133.71 (S0 skipped).
        stations = [
            station("S1", "A", "TX", 3.06, 30.0, -97.0, pos=57.3, detour=0),
            station("S3", "B", "TX", 1.98, 30.0, -97.0, pos=428.3, detour=10),
            station("S0", "C", "TX", 1.83, 30.0, -97.0, pos=541.5, detour=10),
        ]
        plan = optimize_fuel(609.4, stations, {"start_fraction": 0.25})
        self.assertTrue(plan["feasible"])
        names = [s["name"] for s in plan["stops"]]
        self.assertIn("S1", names)
        self.assertIn("S3", names)
        self.assertNotIn("S0", names)
        self.assertEqual(plan["num_stops"], 2)
        self.assertAlmostEqual(plan["total_cost"], 133.71, delta=0.1)

    def test_detour_single_station(self):
        stations = [station("A", "A", "TX", 2.0, 30.0, -97.0, pos=350, detour=5)]
        plan = optimize_fuel(800, stations)
        self.assertEqual(plan["num_stops"], 1)
        self.assertAlmostEqual(plan["stops"][0]["gallons"], 31.0, places=1)
        self.assertAlmostEqual(plan["total_cost"], 62.0, places=2)

    def test_infeasible_gap(self):
        stations = [station("A", "A", "TX", 2.0, 30.0, -97.0, pos=600)]
        plan = optimize_fuel(1000, stations)
        self.assertFalse(plan["feasible"])
        self.assertIn("reason", plan)

    def test_no_zero_purchase_stop(self):
        # A visited-but-zero-purchase station must not appear as a stop.
        stations = [
            station("S1", "A", "TX", 3.06, 30.0, -97.0, pos=57.3, detour=0),
            station("S3", "B", "TX", 1.98, 30.0, -97.0, pos=428.3, detour=10),
            station("S0", "C", "TX", 1.83, 30.0, -97.0, pos=541.5, detour=10),
        ]
        plan = optimize_fuel(609.4, stations, {"start_fraction": 0.25})
        for s in plan["stops"]:
            self.assertGreater(s["gallons"], 0.02)

    def test_random_matches_independent_reference(self):
        # Independent fine-fuel-grid DP reference (not the MILP equations).
        def reference(dist, st, sf, delta=0.02):
            C, m = 50.0, 10.0
            st = sorted(st, key=lambda s: s["pos_miles"])
            pos = [0.0] + [s["pos_miles"] for s in st] + [dist]
            det = [0.0] + [s["detour_miles"] for s in st] + [0.0]
            price = [0.0] + [s["price"] for s in st] + [0.0]
            n = len(st)
            K = int(round(C / delta)) + 1
            start_k = int(round(max(0.0, min(1.0, sf)) * C / delta))
            dp = [dict() for _ in range(n + 2)]
            dp[0][start_k] = 0.0
            for i in range(0, n + 1):
                for k, cost in list(dp[i].items()):
                    f = k * delta
                    for j in range(i + 1, n + 2):
                        arrival = f - (pos[j] - pos[i]) / m
                        need = det[j] / m if j <= n else 0.0
                        if arrival < need - 1e-9:
                            continue
                        if j <= n:
                            lo = max(0.0, arrival - 2 * det[j] / m)
                            hi = C - det[j] / m
                            k2 = int(math.ceil(lo / delta - 1e-9))
                            kmax = int(math.floor(hi / delta + 1e-9))
                            for kk in range(k2, kmax + 1):
                                after = kk * delta
                                g = after - (arrival - 2 * det[j] / m)
                                if g < -1e-9:
                                    continue
                                nc = cost + g * price[j]
                                if nc < dp[j].get(kk, 1e18):
                                    dp[j][kk] = nc
                        else:
                            kk = int(round(arrival / delta))
                            if cost < dp[j].get(kk, 1e18):
                                dp[j][kk] = cost
            return min(dp[n + 1].values()) if dp[n + 1] else None

        import random
        random.seed(11)
        for _ in range(15):
            dist = random.uniform(300, 1200)
            st = [station(f"S{i}", "A", "TX", round(random.uniform(1.5, 4), 2),
                          30.0, -97.0, pos=round(random.uniform(20, dist - 20), 1),
                          detour=round(random.choice([0, 5, 10]), 1))
                  for i in range(random.randint(1, 5))]
            sf = random.choice([1.0, 0.5])
            plan = optimize_fuel(dist, st, {"start_fraction": sf})
            ref = reference(dist, st, sf)
            if ref is None:
                self.assertFalse(plan["feasible"])
            else:
                self.assertTrue(plan["feasible"])
                self.assertAlmostEqual(plan["total_cost"], ref, delta=0.3)


# ---------------------------------------------------------------------------
# Data import (CSV edge cases)
# ---------------------------------------------------------------------------
class DataImportTests(TestCase):
    def _write_csv(self, rows):
        fh = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False,
                                         newline="", encoding="utf-8")
        writer = csv.writer(fh)
        writer.writerow(["OPIS Truckstop ID", "Truckstop Name", "Address",
                         "City", "State", "Rack ID", "Retail Price"])
        for r in rows:
            writer.writerow(r)
        fh.close()
        return fh.name

    @mock.patch("api.services.data_import.census_geocode_batch")
    def test_import_dedupes_and_geocodes(self, mock_batch):
        mock_batch.return_value = {"0": {"status": "ok", "lat": 30.0, "lon": -97.0}}
        path = self._write_csv([
            [1, "A", "1 Main", "Austin", "TX", 1, 2.5],
            [1, "A", "1 Main", "Austin", "TX", 1, 2.5],   # duplicate
            [2, "B", "2 Main", "Toronto", "ON", 1, 2.9],  # non-US -> skipped
        ])
        try:
            stats = import_from_csv(path, do_geocode=True)
        finally:
            os.unlink(path)
        self.assertEqual(stats["geocoded"], 1)
        self.assertEqual(stats["non_us_skipped"], 1)
        self.assertEqual(FuelStation.objects.filter(geocode_status="ok").count(), 1)
        self.assertEqual(FuelStation.objects.filter(geocode_status="skipped").count(), 1)
        mock_batch.assert_called_once()

    @mock.patch("api.services.data_import.census_geocode_batch")
    def test_import_marks_failed_on_no_match(self, mock_batch):
        mock_batch.return_value = {"0": {"status": "no_match"}}
        path = self._write_csv([[3, "C", "3 Main", "Austin", "TX", 1, 3.0]])
        try:
            stats = import_from_csv(path, do_geocode=True)
        finally:
            os.unlink(path)
        self.assertEqual(stats["geocode_failed"], 1)
        self.assertEqual(stats["no_match"], 1)
        self.assertEqual(FuelStation.objects.filter(geocode_status="failed").count(), 1)

    @mock.patch("api.services.data_import.census_geocode_batch")
    def test_import_rejects_tie_and_bad_state(self, mock_batch):
        mock_batch.return_value = {
            "0": {"status": "ambiguous"},          # Tie
            "1": {"status": "bad_state", "lat": 40.0, "lon": -83.0},  # NM -> Ohio
        }
        path = self._write_csv([
            [10, "X", "1 Main", "Austin", "TX", 1, 2.0],
            [11, "Y", "2 Main", "Las Cruces", "NM", 1, 2.0],
        ])
        try:
            stats = import_from_csv(path, do_geocode=True)
        finally:
            os.unlink(path)
        self.assertEqual(stats["ambiguous"], 1)
        self.assertEqual(stats["bad_state"], 1)
        self.assertEqual(FuelStation.objects.filter(geocode_status="ok").count(), 0)
        self.assertEqual(FuelStation.objects.filter(geocode_status="failed").count(), 2)

    def test_import_empty_csv(self):
        path = self._write_csv([])
        try:
            stats = import_from_csv(path, do_geocode=False)
        finally:
            os.unlink(path)
        self.assertEqual(stats["total_rows"], 0)
        self.assertEqual(stats["inserted"], 0)

    def test_import_skips_invalid_price(self):
        path = self._write_csv([
            [4, "D", "4 Main", "Austin", "TX", 1, "not-a-number"],
            [5, "E", "5 Main", "Austin", "TX", 1, 2.0],
        ])
        try:
            stats = import_from_csv(path, do_geocode=False)
        finally:
            os.unlink(path)
        # invalid price row is dropped before insert
        self.assertEqual(stats["inserted"], 1)


# ---------------------------------------------------------------------------
# Census batch geocoder (parsing / classification)
# ---------------------------------------------------------------------------
class CensusBatchTests(TestCase):
    def test_build_batch_csv_has_no_header(self):
        from api.services.census_geocoder import build_batch_csv

        text = build_batch_csv([
            {"unique_id": "1", "address": "1 Main St", "city": "Austin",
             "state": "TX", "zip": ""},
        ])
        lines = text.strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0], '1,1 Main St,Austin,TX,')

    def test_parse_response_classifies_rows(self):
        from api.services.census_geocoder import _parse_response

        csv_text = (
            '"1","1 Main, Austin, TX, ","Match","Exact","1 MAIN ST, AUSTIN, TX, 78701","-97.7431,30.2672","", "L"\n'
            '"2","I-44 EXIT 1, Big Cabin, OK, ","No_Match"\n'
            '"3","US-1 & US-2, X, ME, ","Tie"\n'
        )
        parsed = _parse_response(csv_text, {"1": "TX", "2": "OK", "3": "ME"})
        self.assertEqual(parsed["1"]["status"], "ok")
        self.assertAlmostEqual(parsed["1"]["lat"], 30.2672, places=3)
        self.assertAlmostEqual(parsed["1"]["lon"], -97.7431, places=3)
        self.assertEqual(parsed["2"]["status"], "no_match")
        self.assertEqual(parsed["3"]["status"], "ambiguous")

    @mock.patch("api.services.census_geocoder.requests.post")
    def test_geocode_batch_posts_addressfile(self, mock_post):
        from api.services.census_geocoder import geocode_batch

        mock_post.return_value = mock.Mock(
            status_code=200,
            text='"1","1 Main, Austin, TX, ","Match","Exact","out","-97.7,30.2","", "L"\n',
        )
        results = geocode_batch([
            {"unique_id": "1", "address": "1 Main", "city": "Austin",
             "state": "TX", "zip": ""},
        ])
        self.assertEqual(results["1"]["status"], "ok")
        # The multipart file field must be "addressFile".
        _, kwargs = mock_post.call_args
        self.assertIn("addressFile", kwargs["files"])

    def test_build_batch_csv_first_line_columns_and_order(self):
        from api.services.census_geocoder import build_batch_csv

        text = build_batch_csv([
            {"unique_id": "42", "address": "5 Elm St", "city": "Austin",
             "state": "TX", "zip": "78701"},
            {"unique_id": "43", "address": "9 Oak Ave", "city": "Reno",
             "state": "NV", "zip": ""},
        ])
        lines = text.strip().splitlines()
        # No header: first line is the first data record.
        self.assertEqual(len(lines), 2)
        first = next(csv.reader([lines[0]]))
        self.assertEqual(len(first), 5)                       # 5 columns
        self.assertEqual(first[0], "42")                      # Unique ID
        self.assertEqual(first[1], "5 Elm St")                # Street address
        self.assertEqual(first[2], "Austin")                  # City
        self.assertEqual(first[3], "TX")                      # State
        self.assertEqual(first[4], "78701")                   # ZIP
        # Header names must never appear as a row.
        self.assertNotIn("Unique ID", lines[0])
        self.assertNotIn("Street address", lines[0])

    def test_parse_response_no_match_and_tie_are_three_columns(self):
        from api.services.census_geocoder import _parse_response

        csv_text = (
            '"7","I-10 EXIT 1, X, AZ, ","No_Match"\n'
            '"8","US-1 & US-2, Y, ME, ","Tie"\n'
        )
        # Rows genuinely have only 3 columns.
        for row in csv.reader(io.StringIO(csv_text)):
            self.assertEqual(len(row), 3)
        parsed = _parse_response(csv_text, {"7": "AZ", "8": "ME"})
        self.assertEqual(parsed["7"]["status"], "no_match")
        self.assertEqual(parsed["8"]["status"], "ambiguous")

    def test_parse_response_match_coordinates_are_column_six_lon_lat(self):
        from api.services.census_geocoder import _parse_response

        # Coordinates live at index 5, in "longitude,latitude" order.
        csv_text = (
            '"9","1 Main, Austin, TX, ","Match","Non_Exact","1 MAIN ST, AUSTIN, TX, 78701",'
            '"-97.7431,30.2672","123", "L"\n'
        )
        row = next(csv.reader(io.StringIO(csv_text)))
        self.assertEqual(row[5], "-97.7431,30.2672")
        parsed = _parse_response(csv_text, {"9": "TX"})
        self.assertEqual(parsed["9"]["status"], "ok")
        self.assertAlmostEqual(parsed["9"]["lon"], -97.7431, places=4)  # first value
        self.assertAlmostEqual(parsed["9"]["lat"], 30.2672, places=4)   # second value

    def test_classify_rejects_out_of_state_coordinates(self):
        from api.services.census_geocoder import _classify

        # A "Match" whose coordinate is in Ohio while the station is in NM.
        res = _classify("Match", "-83.0,40.0", "NM")
        self.assertEqual(res["status"], "bad_state")

    def test_classify_accepts_in_state_coordinates(self):
        from api.services.census_geocoder import _classify

        res = _classify("Match", "-106.6,35.0", "NM")  # Albuquerque, NM
        self.assertEqual(res["status"], "ok")
        self.assertAlmostEqual(res["lat"], 35.0, places=3)
        self.assertAlmostEqual(res["lon"], -106.6, places=3)


# ---------------------------------------------------------------------------
# API response structure
# ---------------------------------------------------------------------------
class ApiViewTests(TestCase):
    def setUp(self):
        RouteCache.objects.all().delete()

    @mock.patch("api.views.match_stations")
    @mock.patch("api.views.get_geocoded_stations")
    @mock.patch("api.views.get_route")
    def test_response_structure(self, mock_get_route, mock_stations, mock_match):
        mock_get_route.return_value = {
            "distance_miles": 800.0,
            "geometry": {"type": "LineString", "coordinates": [[-97, 30], [-96, 31]]},
            "provider": "openrouteservice",
        }
        mock_stations.return_value = [
            station("B", "B", "TX", 1.0, 30.0, -96.5, pos=350),
        ]
        mock_match.return_value = [
            station("B", "B", "TX", 1.0, 30.0, -96.5, pos=350),
        ]
        resp = self.client.post("/api/route/",
                                data={"start": "30.0, -97.0", "end": "31.0, -96.0"},
                                content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("route", body)
        self.assertIn("fuel_plan", body)
        self.assertIn("summary", body)
        self.assertEqual(body["summary"]["total_distance_miles"], 800.0)
        self.assertEqual(body["fuel_plan"]["num_stops"], 1)
        self.assertIn("assumptions", body["fuel_plan"])

    @mock.patch("api.views.get_geocoded_stations", return_value=[])
    @mock.patch("api.views.get_route")
    def test_no_stations_returns_503(self, mock_get_route, _stations):
        mock_get_route.return_value = {
            "distance_miles": 100.0,
            "geometry": {"type": "LineString", "coordinates": [[-97, 30], [-96, 31]]},
            "provider": "osrm",
        }
        resp = self.client.post("/api/route/",
                                data={"start": "30.0, -97.0", "end": "31.0, -96.0"},
                                content_type="application/json")
        self.assertEqual(resp.status_code, 503)
        self.assertIn("error", resp.json())

    def test_invalid_request_returns_400(self):
        resp = self.client.post("/api/route/", data={"start": "x" * 300},
                                content_type="application/json")
        self.assertEqual(resp.status_code, 400)

    @mock.patch("api.views.get_geocoded_stations")
    @mock.patch("api.views.get_route")
    def test_route_is_cached(self, mock_get_route, mock_stations):
        mock_get_route.return_value = {
            "distance_miles": 100.0,
            "geometry": {"type": "LineString", "coordinates": [[-97, 30], [-96, 31]]},
            "provider": "osrm",
        }
        mock_stations.return_value = []
        # First call: no stations -> 503, but route is cached before that.
        self.client.post("/api/route/",
                         data={"start": "30.0, -97.0", "end": "31.0, -96.0"},
                         content_type="application/json")
        self.assertEqual(RouteCache.objects.count(), 1)
        # Second identical call must not re-invoke routing.
        self.client.post("/api/route/",
                         data={"start": "30.0, -97.0", "end": "31.0, -96.0"},
                         content_type="application/json")
        mock_get_route.assert_called_once()