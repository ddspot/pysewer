# SPDX-FileCopyrightText: 2025 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only
"""The trade-off between stations and trench depth (pysewer.tradeoff)."""

import itertools
import json
from pathlib import Path

import pytest

import pysewer
from pysewer.config.manager import get_config, reset_config
from pysewer.tradeoff import COLUMNS, design_tradeoff, find_knee

TEST_DATA = Path("tests") / "test_data"
SINK = (691350, 2553250)


@pytest.fixture(autouse=True)
def _clean_config():
    reset_config()
    yield
    reset_config()


# ------------------------------------------------------------------ find_knee
def test_knee_of_a_bent_curve():
    # stations 10..50; excavation falls fast, then slowly: the knee is at 20
    assert find_knee([10, 20, 30, 40, 50], [100, 40, 30, 25, 22]) == 1


def test_knee_order_does_not_matter():
    assert find_knee([30, 10, 50, 20, 40], [30, 100, 22, 40, 25]) == 3


@pytest.mark.parametrize(
    ("stations", "excavation"),
    [([10, 20], [100, 50]), ([10, 20, 30], [100, 50, 0]), ([10, 10, 10], [3, 2, 1])],
)
def test_no_knee(stations, excavation):
    assert find_knee(stations, excavation) is None


# --------------------------------------------------------------- real network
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


@pytest.fixture(scope="module")
def tradeoff(routed):
    tree, sinks = routed
    return design_tradeoff(tree, sinks, station_costs=(1000.0, 20.0, 1.0), keep_designs=True)


def test_points_and_columns(tradeoff):
    t = tradeoff.table
    assert list(t.columns) == COLUMNS
    assert list(t["point"]) == [
        "greedy", "gravity first", "station cost 1000", "station cost 20", "station cost 1",
    ]
    assert set(tradeoff.designs) == set(t["point"])


def test_gravity_first_has_the_fewest_stations(tradeoff):
    t = tradeoff.table.set_index("point")
    assert t["n_stations"].min() == t.loc["gravity first", "n_stations"]
    assert t.loc["gravity first", "n_stations"] <= t.loc["greedy", "n_stations"]


def test_cheaper_stations_never_more_excavation(tradeoff):
    aware = tradeoff.table[tradeoff.table["design_method"] == "depth_aware"]
    exc = aware["excavation_m"].tolist()  # station costs from high to low
    assert all(b <= a * 1.001 for a, b in itertools.pairwise(exc))


def test_greedy_is_never_on_the_curve(tradeoff):
    t = tradeoff.table.set_index("point")
    assert not t.loc["greedy", "pareto"]
    assert t.loc["gravity first", "pareto"]


def test_the_curve_is_not_dominated(tradeoff):
    curve = tradeoff.curve
    assert len(curve) >= 1
    assert curve["n_stations"].is_monotonic_increasing
    assert curve["excavation_m"].is_monotonic_decreasing


def test_input_graph_is_not_changed_and_flags_are_ignored(routed):
    tree, sinks = routed
    designed = pysewer.calculate_hydraulic_parameters(tree.copy(), sinks=sinks)
    node = next(n for n, d in designed.nodes(data=True) if d.get("node_type") != "building")
    designed.nodes[node]["lifting_station"] = True  # a stale flag
    before = dict(designed.nodes[node])
    t = design_tradeoff(designed, sinks, station_costs=(), greedy=True).table
    assert dict(designed.nodes[node]) == before
    fresh = design_tradeoff(tree, sinks, station_costs=(), greedy=True).table
    assert t["n_stations"].tolist() == fresh["n_stations"].tolist()


def test_config_is_restored(routed):
    tree, sinks = routed
    design_tradeoff(tree, sinks, station_costs=(5.0,))
    opt = get_config().optimization
    assert opt.design_method == "gravity_first"
    assert opt.station_cost == 200.0


def test_to_dict_is_json(tradeoff):
    d = tradeoff.to_dict()
    assert d["schema"] == "tradeoff/1"
    assert len(d["points"]) == len(tradeoff.table)
    json.dumps(d, allow_nan=False)
