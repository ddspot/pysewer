# SPDX-FileCopyrightText: 2025 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only
"""
Depth-aware placement of lifting stations.

The greedy design step places a lifting station only where a gravity pipe
would be deeper than ``tmax``. Up to ``tmax``, depth has no cost, so pipes
get deeper and deeper. This module weighs the excavation against the cost of
a station over the whole routed network and returns the lifting stations
that give the lowest total cost.

The cost model
--------------
All costs are in metres of shallow gravity pipe, the unit of
``optimization.station_cost``:

* one metre of gravity pipe at depth ``d`` costs
  ``1 + excavation_weight * d**2``;
* a pumping or lifting station costs ``station_cost``;
* one metre of pressure main costs as one metre of gravity pipe at its depth.

The method
----------
After routing, the network is a tree. The pipes are laid as in
:func:`pysewer.optimization.calculate_hydraulic_parameters`: a pipe starts at
the depth of its deepest inflow (or at its minimum depth after a station),
and falls at its minimum slope, never shallower than its minimum depth. Thus
the only free decision is where to put a lifting station. A dynamic program
from the head nodes to the sink makes this decision exactly, for depths on a
grid of ``step`` metres:

* ``C[v][j]``: the lowest cost of everything upstream of node ``v`` when
  every pipe into ``v`` arrives at most ``grid[j]`` deep.
* For a pipe ``u -> v``: lay it by gravity from each state of ``u``, or put a
  lifting station at ``u`` (start at the minimum depth, at the cost of a
  station plus the cheapest state of ``u``). Record the cost for each
  arrival depth at ``v``.
* At the sink, take the cheapest state and trace the decisions back.

The design step then lays the network with these stations
(``calculate_hydraulic_parameters(..., lifting_stations=...)``). It uses the
final diameters, which can differ from the estimates of the plan, so it can
still add a station where a pipe would be deeper than ``tmax``.
"""

from __future__ import annotations

import logging
import math

import numpy as np

from .config.manager import get_config
from .helper import get_node_keys
from .optimization import _edge_estimate, min_invert_depth, reverse_bfs

logger = logging.getLogger(__name__)

GRID_STEP = 0.05
_LIFT = -2
_PUMP = -3


def excavation_cost(length: float, d0: float, d1: float, weight: float) -> float:
    """
    Cost of a pipe whose depth goes linearly from ``d0`` to ``d1``.

    The integral of ``1 + weight * d**2`` over the length, in metres of
    shallow pipe.
    """
    return length * (1.0 + weight * (d0 * d0 + d0 * d1 + d1 * d1) / 3.0)


def walk_depths(profile, starts, min_slope: float, tmin: float, tmax: float):
    """
    Lay one pipe from several start depths at once.

    The same rule as :func:`pysewer.optimization.needs_pump`: the invert falls
    at ``min_slope``; where the ground falls faster, it follows the ground at
    ``tmin``; the pipe is not feasible where it would be deeper than ``tmax``.

    Parameters
    ----------
    profile : list of (x, z)
        The ground profile.
    starts : array of float
        Start depths [m].
    min_slope : float
        Negative (drop per length).
    tmin, tmax : float
        Minimum and maximum depth [m].

    Returns
    -------
    tuple of arrays
        ``(end_depth, feasible, depth_squared_integral)``, one value per start.
        ``depth_squared_integral`` is the integral of ``d**2`` over the length.
    """
    x = np.asarray([p[0] for p in profile], dtype=float)
    y = np.asarray([p[1] for p in profile], dtype=float)
    starts = np.asarray(starts, dtype=float)
    invert = y[0] - starts
    depth = starts.copy()
    feasible = np.ones(starts.shape, dtype=bool)
    sq = np.zeros(starts.shape, dtype=float)
    for i in range(len(x) - 1):
        dx = x[i + 1] - x[i]
        nxt = invert + dx * min_slope
        feasible &= ~(nxt < y[i + 1] - tmax)
        invert = np.minimum(nxt, y[i + 1] - tmin)
        d_new = y[i + 1] - invert
        sq += dx * (depth * depth + depth * d_new + d_new * d_new) / 3.0
        depth = d_new
    return depth, feasible, sq


def _scatter_min(n: int, idx, cost, tag):
    """Lowest cost per index, with its tag (later = cheaper wins)."""
    best = np.full(n, np.inf)
    arg = np.full(n, -1, dtype=int)
    order = np.argsort(-cost, kind="stable")
    best[idx[order]] = cost[order]
    arg[idx[order]] = tag[order]
    return best, arg


def _cummin(best, arg):
    """Cumulative minimum over the arrival bound, keeping the tags."""
    run = np.minimum.accumulate(best)
    take = best <= run
    src = np.maximum.accumulate(np.where(take, np.arange(len(best)), 0))
    return run, arg[src]


def plan_lifting_stations(
    G,
    sinks,
    *,
    station_cost: float | None = None,
    excavation_weight: float | None = None,
    step: float = GRID_STEP,
    diameters=None,
    roughness: float | None = None,
    pressurized_diameter: float | None = None,
    include_private_sewer: bool | None = None,
    combined_sewer_factor: float = 1.0,
) -> dict:
    """
    Plan the lifting stations of a routed network for the lowest total cost.

    Parameters
    ----------
    G : networkx.DiGraph
        The routed network after :func:`pysewer.estimate_peakflow` (edges
        with ``profile``, nodes with ``peak_flow``). It is not changed.
    sinks : list
        The sink nodes.
    station_cost : float, optional
        Cost of one station [m of pipe]. Default ``optimization.station_cost``.
    excavation_weight : float, optional
        Default ``optimization.excavation_weight``.
    step : float, optional
        The depth grid [m]. Default 0.05 m.
    diameters, roughness, pressurized_diameter, include_private_sewer,
    combined_sewer_factor
        As in :func:`pysewer.calculate_hydraulic_parameters`.

    Returns
    -------
    dict
        ``lifting_stations`` (list of nodes), ``cost`` (the planned total cost
        [m of pipe], as :func:`design_cost` counts it), ``n_pumping_stations``
        (the public pumps the plan needs; pumps at buildings are private),
        ``station_cost``, ``excavation_weight`` and ``step``.
    """
    config = get_config()
    opt = config.optimization
    station_cost = opt.station_cost if station_cost is None else station_cost
    weight = opt.excavation_weight if excavation_weight is None else excavation_weight
    diameters = opt.diameters if diameters is None else diameters
    roughness = opt.roughness if roughness is None else roughness
    pressurized_diameter = (
        opt.pressurized_diameter if pressurized_diameter is None else pressurized_diameter
    )
    if include_private_sewer is None:
        include_private_sewer = config.preprocessing.add_private_sewer
    tmax, start_depth = opt.tmax, opt.min_trench_depth
    t_pressure = min_invert_depth(pressurized_diameter)

    grid = np.arange(0.0, tmax + step + 1e-9, step)
    n = len(grid)
    zero = np.zeros(n)
    buildings = set(get_node_keys(G, field="node_type", value="building"))
    lifts: list = []
    total = 0.0
    n_pumps = 0
    for sink in sinks:
        if sink not in G:
            continue
        cost_in: dict = {}  # node -> cost array over the arrival bound
        diam_in: dict = {}  # node -> largest estimated inflow diameter
        choice: dict = {}  # edge -> (tags per bound, best state of upstream)
        for u, v in reverse_bfs(G, sink, include_private_sewer=include_private_sewer):
            cu = cost_in.get(u, zero)
            profile = G.edges[u, v]["profile"]
            peak_flow = G.nodes[u]["peak_flow"] * combined_sewer_factor
            diam, slope = _edge_estimate(
                profile, peak_flow, diam_in.get(u, 0.0), diameters, roughness
            )
            diam_in[v] = max(diam_in.get(v, 0.0), diam)
            t_g = min_invert_depth(diam)
            head = max(start_depth, t_g)
            length = profile[-1][0] - profile[0][0]
            k_best = int(np.argmin(cu))
            base = float(cu[k_best])

            end_h, feas_h, sq_h = walk_depths(profile, [head], slope, t_g, tmax)
            if not feas_h[0]:
                # gravity is impossible even from the minimum depth: a pump.
                # A pump at a building is a private pump: not a station cost.
                pump_cost = 0.0 if u in buildings else station_cost
                cost_p = base + pump_cost + length * (1 + weight * t_pressure**2)
                best = np.full(n, cost_p)
                arg = np.full(n, _PUMP, dtype=int)
            else:
                starts = np.maximum(grid, t_g)
                end, feas, sq = walk_depths(profile, starts, slope, t_g, tmax)
                cost_g = cu + length + weight * sq
                ok = feas & np.isfinite(cost_g)
                idx = np.minimum(np.ceil(end / step - 1e-9).astype(int), n - 1)
                tags = np.arange(n)
                best, arg = _scatter_min(n, idx[ok], cost_g[ok], tags[ok])
                if u not in buildings and math.isfinite(base):
                    j = min(math.ceil(end_h[0] / step - 1e-9), n - 1)
                    cost_l = base + station_cost + length + weight * sq_h[0]
                    if cost_l < best[j]:
                        best[j], arg[j] = cost_l, _LIFT
                best, arg = _cummin(best, arg)
            choice[(u, v)] = (arg, k_best)
            cost_in[v] = cost_in.get(v, zero) + best

        cs = cost_in.get(sink)
        if cs is None:
            continue
        j = int(np.argmin(cs))
        if not math.isfinite(cs[j]):
            logger.warning("Depth-aware plan: no feasible design for sink %s", sink)
            continue
        total += float(cs[j])
        stack = [(sink, j)]
        while stack:
            node, j = stack.pop()
            for u in G.predecessors(node):
                if (u, node) not in choice:
                    continue
                arg, k_best = choice[(u, node)]
                tag = int(arg[j])
                if tag == _LIFT:
                    lifts.append(u)
                    stack.append((u, k_best))
                elif tag == _PUMP:
                    n_pumps += u not in buildings
                    stack.append((u, k_best))
                else:
                    stack.append((u, tag))
    return {
        "lifting_stations": lifts,
        "cost": total,
        "n_pumping_stations": n_pumps,
        "station_cost": float(station_cost),
        "excavation_weight": float(weight),
        "step": float(step),
    }


def design_cost(G, station_cost: float | None = None, excavation_weight: float | None = None) -> float:
    """
    Total cost of a designed network with the cost model of this module.

    Gravity pipes and pressure mains cost their excavation (the depth along
    ``trench_depth_profile``); each public pumping and lifting station costs
    ``station_cost``. Private pumps (pumps at buildings) are not counted. Use
    it to compare a greedy and a depth-aware design of the same network.
    """
    opt = get_config().optimization
    station_cost = opt.station_cost if station_cost is None else station_cost
    weight = opt.excavation_weight if excavation_weight is None else excavation_weight
    cost = 0.0
    for _, _, d in G.edges(data=True):
        if d.get("pressurized") is None:
            continue
        prof, td = d.get("profile"), d.get("trench_depth_profile")
        if not prof or not td:
            continue
        # a pressure main has two depth points, at its ends
        ground = [prof[0], prof[-1]] if d.get("pressurized") else prof
        for (x0, g0), (x1, g1), (_, i0), (_, i1) in zip(
            ground[:-1], ground[1:], td[:-1], td[1:], strict=True
        ):
            cost += excavation_cost(x1 - x0, g0 - i0, g1 - i1, weight)
    for _, d in G.nodes(data=True):
        public_pump = d.get("pumping_station") and d.get("node_type") != "building"
        if d.get("lifting_station") or public_pump:
            cost += station_cost
    return cost
