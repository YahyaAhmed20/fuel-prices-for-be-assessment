"""Fuel stop optimization via a Mixed-Integer Linear Program (MILP).

The model follows the approved formulation exactly (PuLP + CBC, no fuel
discretization):

Nodes
    0 = route start (position 0, fuel ``F0``), stations ``1..n`` (sorted by
    position), ``E`` = route end (position ``D``).

Decision variables
    ``y_i`` binary  - visit station i.
    ``z_ij`` binary - station j is visited immediately after i (arcs only i<j,
                      which makes the graph acyclic and yields a single connected
                      start->end path).
    ``g_i`` >= 0    - gallons bought at i.
    ``A_i`` >= 0    - fuel on the route on arrival at i (before the detour).
    ``F_i`` >= 0    - fuel on the route after returning from i.

Physical model (per visited station i, one-way detour ``d_i``):
    arrival ``A_i`` must cover the inbound detour ``A_i >= d_i/m``;
    purchase respects the tank ``A_i - d_i/m + g_i <= C``;
    after the outbound detour ``F_i = A_i - 2 d_i/m + g_i`` and
    ``F_i <= C - d_i/m``; along an arc ``i->j``,
    ``A_j = F_i - (p_j - p_i)/m``; the destination needs ``A_E >= 0``.

Objective: ``min sum c_i g_i`` (actual cost). The model is infeasible exactly
when the route cannot be completed within the 500-mile range.
"""

import logging
from typing import List, Optional

import pulp
from django.conf import settings

from api.services.errors import ServiceError

logger = logging.getLogger("api.fuel")

EPS = 1e-9
# Purchases below this many gallons are not reported as a stop.
MIN_STOP_GALLONS = 0.02
# Hard cap on solver time (seconds) so a request never blocks indefinitely.
SOLVER_TIME_LIMIT = 30


def _default_assumptions() -> dict:
    return {
        "mpg": float(getattr(settings, "FUEL_MPG", 10)),
        "tank_gallons": float(getattr(settings, "FUEL_TANK_GALLONS", 50)),
        "start_fraction": float(getattr(settings, "FUEL_START_FRACTION", 1.0)),
    }


def _base_result(distance_miles: float, mpg: float, tank: float,
                 start_fuel: float, start_range: float, max_range: float) -> dict:
    return {
        "feasible": True,
        "distance_miles": round(distance_miles, 2),
        "assumptions": {
            "mpg": mpg,
            "tank_gallons": tank,
            "max_range_miles": max_range,
            "start_fuel_gallons": round(start_fuel, 3),
            "start_range_miles": round(start_range, 3),
        },
        "stops": [],
        "total_gallons": 0.0,
        "total_cost": 0.0,
        "num_stops": 0,
    }


def optimize_fuel(
    distance_miles: float,
    stations: List[dict],
    assumptions: Optional[dict] = None,
) -> dict:
    """Compute the minimum-cost, physically feasible fuel plan (MILP).

    ``stations`` must already be matched to the route and expose ``pos_miles``,
    ``price`` (per gallon) and ``detour_miles`` (one-way). Returns the same
    structured dict as before so the API response is unchanged.
    """
    a = _default_assumptions()
    if assumptions:
        a.update({k: v for k, v in assumptions.items() if v is not None})

    mpg = a["mpg"]
    tank = a["tank_gallons"]
    start_fraction = a["start_fraction"]
    max_range = tank * mpg
    start_fuel = max(0.0, min(1.0, start_fraction)) * tank
    start_range = start_fuel * mpg

    D = float(distance_miles)
    result = _base_result(D, mpg, tank, start_fuel, start_range, max_range)

    # No refuelling required: a full/near-full tank already covers the trip.
    if D <= start_range + EPS:
        return result

    usable = [
        s for s in stations
        if s.get("pos_miles") is not None
        and 0.0 <= s["pos_miles"] < D
        and s.get("price") is not None
    ]
    usable.sort(key=lambda s: s["pos_miles"])
    n = len(usable)
    E = n + 1  # end node index

    p = [0.0] + [float(s["pos_miles"]) for s in usable] + [D]
    d = [0.0] + [float(s.get("detour_miles", 0.0) or 0.0) for s in usable] + [0.0]
    c = [0.0] + [float(s["price"]) for s in usable] + [0.0]

    d_max = max(d) if d else 0.0
    M3 = 2.0 * d_max / mpg            # C3 big-M
    M4 = tank + D / mpg               # C4 big-M
    M6b = max(0.0, d_max / mpg - tank)  # C6b big-M (M6a = 0)

    prob = pulp.LpProblem("fuel_optimizer", pulp.LpMinimize)

    y = {i: pulp.LpVariable(f"y_{i}", cat="Binary") for i in range(1, n + 1)}
    z = {
        (i, j): pulp.LpVariable(f"z_{i}_{j}", cat="Binary")
        for i in range(0, E + 1)
        for j in range(i + 1, E + 1)
    }
    g = {i: pulp.LpVariable(f"g_{i}", lowBound=0.0) for i in range(1, n + 1)}
    A = {i: pulp.LpVariable(f"A_{i}", lowBound=0.0) for i in range(1, E + 1)}
    F = {i: pulp.LpVariable(f"F_{i}", lowBound=0.0) for i in range(1, n + 1)}

    # (1) Flow: start outdeg 1 / indeg 0; end indeg 1 / outdeg 0; stations in=out=y.
    prob += pulp.lpSum(z[(0, j)] for j in range(1, E + 1)) == 1
    prob += pulp.lpSum(z[(i, E)] for i in range(0, E)) == 1
    for i in range(1, n + 1):
        prob += pulp.lpSum(z[(i, j)] for j in range(i + 1, E + 1)) == y[i]
        prob += pulp.lpSum(z[(h, i)] for h in range(0, i)) == y[i]

    # (2) Purchase only when visited.
    for i in range(1, n + 1):
        prob += g[i] <= tank * y[i]

    # (3) Arrival/after relation at a visited station.
    for i in range(1, n + 1):
        prob += F[i] <= A[i] - 2.0 * d[i] / mpg + g[i] + M3 * (1 - y[i])
        prob += F[i] >= A[i] - 2.0 * d[i] / mpg + g[i] - M3 * (1 - y[i])
        prob += F[i] <= tank * y[i]

    # (4) Fuel balance along each arc i->j.
    for (i, j) in z:
        f_expr = start_fuel if i == 0 else F[i]
        prob += A[j] <= f_expr - (p[j] - p[i]) / mpg + M4 * (1 - z[(i, j)])
        prob += A[j] >= f_expr - (p[j] - p[i]) / mpg - M4 * (1 - z[(i, j)])

    # Arrival fuel bounds.
    for i in range(1, n + 1):
        prob += A[i] <= tank * y[i]
    prob += A[E] <= tank

    # (5) Inbound feasibility.
    for i in range(1, n + 1):
        prob += A[i] >= (d[i] / mpg) * y[i]

    # (6a) Tank capacity during purchase (M6a = 0).
    for i in range(1, n + 1):
        prob += A[i] - d[i] / mpg + g[i] <= tank

    # (6b) Tank capacity after outbound.
    for i in range(1, n + 1):
        prob += F[i] <= (tank - d[i] / mpg) + M6b * (1 - y[i])

    # (7) Destination feasibility.
    prob += A[E] >= 0.0

    # Objective: minimum actual cost.
    prob += pulp.lpSum(c[i] * g[i] for i in range(1, n + 1))

    try:
        status = prob.solve(pulp.PULP_CBC_CMD(msg=0, timeLimit=SOLVER_TIME_LIMIT))
    except Exception as exc:  # noqa: BLE001 - never leak details to clients
        logger.warning("MILP solver unavailable: %s", exc)
        raise ServiceError("Fuel optimization solver is unavailable")

    solved = pulp.LpStatus[status]
    if solved == "Infeasible":
        result["feasible"] = False
        result["reason"] = (
            "No feasible refuelling plan; the route has a gap longer than the "
            "vehicle range."
        )
        return result
    if solved != "Optimal":
        logger.warning("MILP did not reach optimality (status=%s)", solved)
        raise ServiceError("Fuel optimization did not reach an optimal solution")

    stops = []
    total_gallons = 0.0
    total_cost = 0.0
    for i in range(1, n + 1):
        gi = pulp.value(g[i]) or 0.0
        yi = pulp.value(y[i]) or 0.0
        # Skip unvisited stations and zero-purchase (detour-only) visits.
        if yi < 0.5 or gi <= MIN_STOP_GALLONS:
            continue
        s = usable[i - 1]
        price = float(s["price"])
        cost = gi * price
        total_gallons += gi
        total_cost += cost
        stops.append({
            "name": s.get("name"),
            "city": s.get("city"),
            "state": s.get("state"),
            "position_miles": round(float(s["pos_miles"]), 2),
            "detour_miles": round(float(s.get("detour_miles", 0.0) or 0.0), 2),
            "price_per_gallon": round(price, 4),
            "gallons": round(gi, 3),
            "cost": round(cost, 2),
            "latitude": s.get("latitude"),
            "longitude": s.get("longitude"),
        })

    result["stops"] = stops
    result["num_stops"] = len(stops)
    result["total_gallons"] = round(total_gallons, 3)
    result["total_cost"] = round(total_cost, 2)
    return result