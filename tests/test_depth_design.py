# SPDX-FileCopyrightText: 2025 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only
"""Depth-aware placement of lifting stations (pysewer.depth_design)."""

import itertools
from pathlib import Path

import networkx as nx
import numpy as np
import pytest
from shapely.geometry import LineString

import pysewer
from pysewer.config.manager import get_config, reset_config, set_config
from pysewer.config.settings import validate_config_values
from pysewer.depth_design import (
    design_cost,
    excavation_cost,
    gravity_first_station_cost,
    plan_lifting_stations,
    walk_depths,
)
from pysewer.helper import get_sewer_info
from pysewer.optimization import needs_pump

TEST_DATA = Path("tests") / "test_data"
SINK = (691350, 2553250)


@pytest.fixture(autouse=True)
def _clean_config():
    reset_config()
    yield
    reset_config()


def _use(**optimization):
    set_config(custom_settings_dict={"optimization": optimization})


# ---------------------------------------------------------------- walk_depths
def test_walk_depths_equals_needs_pump():
    rng = np.random.default_rng(7)
    for _ in range(300):
        m = int(rng.integers(2, 15))
        x = np.cumsum(np.r_[0, rng.uniform(1, 30, m - 1)])
        y = 100 + np.cumsum(np.r_[0, rng.normal(0, 1.0, m - 1)])
        profile = list(zip(x, y, strict=True))
        start = float(rng.uniform(0.3, 5.5))
        pump, out, _ = needs_pump(
            profile, min_slope=-0.005, tmax=6.0, tmin=0.45, inflow_trench_depth=start
        )
        end, feasible, _ = walk_depths(profile, [start], -0.005, 0.45, 6.0)
        assert bool(feasible[0]) is not pump
        if not pump:
            assert end[0] == pytest.approx(out, abs=1e-9)


def test_walk_depths_vectorised_and_squared_integral():
    flat = [(0.0, 100.0), (100.0, 100.0)]
    end, feasible, sq = walk_depths(flat, [1.0, 2.0], -0.01, 0.45, 6.0)
    assert end == pytest.approx([2.0, 3.0])
    assert feasible.all()
    # depth linear from d0 to d1: integral of d**2 = L (d0² + d0 d1 + d1²) / 3
    assert sq == pytest.approx([100 * 7 / 3, 100 * 19 / 3])
    _, feasible, _ = walk_depths(flat, [5.5], -0.01, 0.45, 6.0)
    assert not feasible[0]


def test_excavation_cost():
    assert excavation_cost(100, 2.0, 2.0, 0.1) == pytest.approx(100 * (1 + 0.4))
    assert excavation_cost(100, 1.0, 2.0, 0.0) == pytest.approx(100)
    assert excavation_cost(100, 1.0, 2.0, 0.3) == pytest.approx(100 * (1 + 0.3 * 7 / 3))


# --------------------------------------------------------- a chain on flat ground
def _chain(n_pipes=5, length=200.0, z=100.0):
    """Flat chain n0 -> n1 -> ... -> sink, one building flow at the head."""
    G = nx.DiGraph()
    nodes = [(i * length, 0.0) for i in range(n_pipes + 1)]
    for i, node in enumerate(nodes):
        G.add_node(node, node_type="wwtp" if i == n_pipes else None, peak_flow=0.002)
    for a, b in itertools.pairwise(nodes):
        profile = [(s, z) for s in np.linspace(0, length, 11)]
        G.add_edge(a, b, profile=profile, geometry=LineString([a, b]))
    return G, nodes[-1]


def _design(G, sink, **kw):
    return pysewer.calculate_hydraulic_parameters(G.copy(), sinks=[sink], **kw)


def test_cheap_stations_are_placed_before_tmax():
    G, sink = _chain()
    _use(design_method="greedy")
    greedy = _design(G, sink)
    # 1000 m from 0.70 m (DN200, min_cover 0.5) at 1:222 ends at about 5.2 m
    assert get_sewer_info(greedy)["Lifting Stations"] == 0
    _use(design_method="depth_aware", station_cost=50.0, excavation_weight=0.1)
    aware = _design(G, sink)
    assert get_sewer_info(aware)["Lifting Stations"] >= 1
    assert design_cost(aware) < design_cost(greedy)


def test_expensive_stations_change_nothing():
    G, sink = _chain()
    _use(design_method="greedy")
    greedy = _design(G, sink)
    _use(design_method="depth_aware", station_cost=1e6)
    aware = _design(G, sink)
    assert get_sewer_info(aware)["Lifting Stations"] == 0
    assert design_cost(aware) == pytest.approx(design_cost(greedy))


def test_no_excavation_weight_places_only_needed_stations():
    G, sink = _chain(n_pipes=10)  # 2000 m: tmax forces a station
    _use(design_method="greedy")
    greedy = get_sewer_info(_design(G, sink))["Lifting Stations"]
    _use(design_method="depth_aware", excavation_weight=0.0)
    aware = get_sewer_info(_design(G, sink))["Lifting Stations"]
    assert greedy >= 1 and aware == greedy


def test_planned_lifting_stations_are_placed():
    G, sink = _chain()
    node = sorted(G.nodes)[2]
    designed = _design(G, sink, lifting_stations=[node])
    assert designed.nodes[node].get("lifting_station") is True
    assert get_sewer_info(designed)["Lifting Stations"] == 1


def test_plan_does_not_change_the_graph():
    G, sink = _chain()
    before = {e: dict(d) for e, d in G.edges.items()}
    plan_lifting_stations(G, [sink], station_cost=50.0)
    assert {e: dict(d) for e, d in G.edges.items()} == before


def test_plan_record_on_the_graph():
    G, sink = _chain()
    _use(design_method="depth_aware", station_cost=50.0)
    designed = _design(G, sink)
    plan = designed.graph["depth_aware"]
    assert set(plan) >= {"lifting_stations", "cost", "station_cost", "excavation_weight"}
    assert plan["station_cost"] == 50.0
    # the plan predicts the cost of the design (grid of 0.05 m)
    assert plan["cost"] == pytest.approx(design_cost(designed), rel=0.02)


def test_gravity_first_ignores_cheap_stations():
    G, sink = _chain()
    _use(design_method="gravity_first", station_cost=1.0)
    designed = _design(G, sink)
    assert get_sewer_info(designed)["Lifting Stations"] == 0
    plan = designed.graph["depth_aware"]
    assert plan["method"] == "gravity_first"
    assert plan["station_cost"] == 1.0  # the configured value, for the record
    assert plan["cost"] == pytest.approx(plan["excavation"])


def test_gravity_first_places_only_needed_stations():
    G, sink = _chain(n_pipes=10)  # 2000 m: tmax forces a station
    _use(design_method="greedy")
    greedy = _design(G, sink)
    _use(design_method="gravity_first")
    first = _design(G, sink)
    n = get_sewer_info(first)["Lifting Stations"]
    assert n >= 1 and n == get_sewer_info(greedy)["Lifting Stations"]
    # same count, so the least excavation: never more than greedy
    assert design_cost(first) <= design_cost(greedy) + 1e-6


def test_gravity_first_station_cost_exceeds_any_excavation():
    G, _ = _chain()
    m = gravity_first_station_cost(G, 0.1, 6.0)
    assert m > 1000 * (1 + 0.1 * 36)


# ---------------------------------------------------------------- real network
@pytest.fixture(scope="module")
def routed():
    reset_config()
    md = pysewer.ModelDomain(
        TEST_DATA / "dem.tif",
        TEST_DATA / "roads_clipped.shp",
        TEST_DATA / "buildings_clipped.shp",
    )
    md.add_sink(SINK)
    sinks = md.get_sinks()
    tree = pysewer.estimate_peakflow(pysewer.rsph_tree(md.generate_connection_graph(), sinks))
    return tree, sinks


@pytest.mark.parametrize("station_cost", [50.0, 200.0, 1000.0])
def test_depth_aware_never_costs_more_than_greedy(routed, station_cost):
    tree, sinks = routed
    _use(design_method="greedy", station_cost=station_cost)
    greedy = pysewer.calculate_hydraulic_parameters(tree.copy(), sinks=sinks)
    _use(design_method="depth_aware", station_cost=station_cost)
    aware = pysewer.calculate_hydraulic_parameters(tree.copy(), sinks=sinks)
    assert design_cost(aware) <= design_cost(greedy) * 1.001
    # the cover rule and tmax still hold
    opt = get_config().optimization
    for _, _, d in aware.edges(data=True):
        if d.get("pressurized") is False and d.get("trench_depth_profile"):
            depths = [g - i for (_, g), (_, i) in zip(d["profile"], d["trench_depth_profile"], strict=True)]
            assert max(depths) <= opt.tmax + 1e-6
            assert min(depths) >= d["diameter"] + opt.min_cover - 1e-6


def test_gravity_first_uses_no_more_stations_than_greedy(routed):
    tree, sinks = routed

    def stations(g):
        info = get_sewer_info(g)
        return info["Lifting Stations"] + info["Pumping Stations"]

    _use(design_method="greedy")
    greedy = pysewer.calculate_hydraulic_parameters(tree.copy(), sinks=sinks)
    _use(design_method="gravity_first")
    first = pysewer.calculate_hydraulic_parameters(tree.copy(), sinks=sinks)
    assert stations(first) <= stations(greedy)
    if stations(first) == stations(greedy):
        assert design_cost(first) <= design_cost(greedy) * 1.001


# ------------------------------------------------------------- configuration
@pytest.mark.parametrize(
    ("key", "value", "match"),
    [("design_method", "smart", "design_method"), ("excavation_weight", -1.0, "excavation_weight")],
)
def test_config_validation(key, value, match):
    with pytest.raises(ValueError, match=match):
        _use(**{key: value})
        validate_config_values(get_config())


def test_gravity_first_is_a_valid_method():
    _use(design_method="gravity_first")
    validate_config_values(get_config())


def test_default_is_gravity_first():
    assert get_config().optimization.design_method == "gravity_first"
    assert get_config().optimization.excavation_weight == 0.1
