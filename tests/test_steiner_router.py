# SPDX-FileCopyrightText: 2023 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only
"""Router protocol (route_and_design(router=...), tree_from_arcs) and the
optional SteinerPy router and certificate (pysewer.steiner)."""

from pathlib import Path

import networkx as nx
import pytest

import pysewer
from pysewer.routing import check_tree, tree_cost, tree_from_arcs

TEST_DATA = Path("tests") / "test_data"


def _gadget():
    """Three buildings: 10 each straight to S, or 3 each to J and 8 from J to S.
    RSPH pays 30; the optimum, with the shared collector, is 17."""
    G = nx.MultiDiGraph()
    G.add_node("S", node_type="wwtp")
    G.add_node("J", node_type="")
    for b in "ABC":
        G.add_node(b, node_type="building")
        G.add_edge(b, "S", weight=10.0)
        G.add_edge(b, "J", weight=3.0)
    G.add_edge("J", "S", weight=8.0)
    return G


def _two_sinks():
    G = nx.MultiDiGraph()
    for n in ("a", "b"):
        G.add_node(n, node_type="building")
    for n in ("s1", "s2"):
        G.add_node(n, node_type="wwtp")
    G.add_node("j", node_type="")
    G.add_edge("a", "j", weight=1.0)
    G.add_edge("j", "s1", weight=1.0)
    G.add_edge("b", "s2", weight=1.0)
    G.add_edge("a", "s2", weight=5.0)
    return G


@pytest.fixture(scope="module")
def small_case():
    md = pysewer.ModelDomain(
        TEST_DATA / "dem.tif",
        TEST_DATA / "roads_clipped.shp",
        TEST_DATA / "buildings_clipped.shp",
    )
    md.add_sink((691350, 2553250))
    return md.generate_connection_graph(), md.get_sinks()


# --- router protocol, no SteinerPy needed --------------------------------


def test_tree_from_arcs_labels_nested_sinks_by_their_outlet():
    G = nx.MultiDiGraph()
    G.add_node("b", node_type="building")
    G.add_node("A", node_type="wwtp")
    G.add_node("B", node_type="wwtp")
    G.add_edge("b", "A", weight=1.0)
    G.add_edge("A", "B", weight=1.0)
    for sinks in (["A", "B"], ["B", "A"]):
        tree = tree_from_arcs(G, sinks, [("b", "A"), ("A", "B")])
        assert {tree.nodes[n]["sink_coords"] for n in ("b", "A", "B")} == {"B"}


def test_check_tree_rejects_a_branch_that_serves_nothing():
    G = _gadget()
    G.add_node("X", node_type="")
    G.add_edge("X", "J", weight=1.0)
    arcs = [("A", "J"), ("B", "J"), ("C", "J"), ("J", "S"), ("X", "J")]
    with pytest.raises(ValueError, match="serve no"):
        tree_from_arcs(G, ["S"], arcs)


def test_rsph_does_not_change_the_connection_graph():
    G = _gadget()
    pysewer.rsph_tree(G, ["S"])
    assert all("sink_coords" not in d for *_, d in G.edges(data=True))


def test_rsph_records_its_objective():
    tree = pysewer.rsph_tree(_gadget(), ["S"])
    assert tree.graph["router"] == {"name": "rsph", "objective": 30.0}


def test_tree_from_arcs_sets_the_sink_of_each_branch():
    G = _two_sinks()
    tree = tree_from_arcs(G, ["s1", "s2"], [("a", "j"), ("j", "s1"), ("b", "s2")])
    assert tree.edges["a", "j"]["sink_coords"] == "s1"
    assert tree.edges["b", "s2"]["sink_coords"] == "s2"
    assert tree.nodes["a"]["sink_coords"] == "s1"
    assert tree.graph["unrouted_terminals"] == []
    assert tree_cost(tree) == 3.0


def test_tree_from_arcs_takes_the_cheapest_parallel_edge():
    G = _gadget()
    G.add_edge("J", "S", weight=5.0, tag="cheap")
    tree = tree_from_arcs(G, ["S"], [("A", "J"), ("B", "J"), ("C", "J"), ("J", "S")])
    assert tree.edges["J", "S"]["tag"] == "cheap"
    assert tree_cost(tree) == 14.0


@pytest.mark.parametrize(
    "arcs, message",
    [
        ([("A", "J"), ("B", "J"), ("J", "S")], "do not reach"),
        ([("A", "J"), ("A", "S"), ("B", "J"), ("C", "J"), ("J", "S")], "more than one"),
        ([("A", "J"), ("B", "J"), ("C", "J")], "not a sink"),
        ([("A", "X")], "not in the connection graph"),
    ],
)
def test_tree_from_arcs_rejects_invalid_trees(arcs, message):
    with pytest.raises(ValueError, match=message):
        tree_from_arcs(_gadget(), ["S"], arcs)


def test_check_tree_accepts_known_unrouted_terminals():
    G = _gadget()
    tree = nx.DiGraph(nx.create_empty_copy(G))
    tree.add_edges_from([("A", "J"), ("B", "J"), ("J", "S")])
    check_tree(G, ["S"], tree, unrouted=["C"])


def test_route_and_design_calls_the_router(small_case, monkeypatch):
    connection_graph, sinks = small_case
    calls = []

    def router(graph, sinks_, *, strict):
        calls.append(strict)
        tree = pysewer.rsph_tree(graph, sinks_, strict=strict)
        tree.graph["router"] = {"name": "fake", "objective": tree_cost(tree)}
        return tree

    designed = pysewer.route_and_design(connection_graph, sinks, max_iterations=2, router=router)
    default = pysewer.route_and_design(connection_graph, sinks, max_iterations=2)
    assert calls and calls == [False] * len(calls)
    assert set(designed.edges) == set(default.edges)
    records = designed.graph["station_aware"]["iterations"]
    assert all(r["router"]["name"] == "fake" for r in records)
    assert all(r["router"]["name"] == "rsph" for r in default.graph["station_aware"]["iterations"])


# --- SteinerPy ------------------------------------------------------------

steinerpy = pytest.importorskip("steinerpy")
from pysewer import steiner  # noqa: E402


@pytest.mark.parametrize("mode", ["exact", "heuristic"])
def test_steiner_tree_is_a_valid_tree(mode):
    G = _gadget()
    tree = steiner.steiner_tree(G, ["S"], mode=mode)
    check_tree(G, ["S"], tree)
    router = tree.graph["router"]
    assert router["name"] == f"steiner-{mode}"
    assert router["fell_back"] is False
    assert router["lower_bound"] <= router["objective"] + 1e-9


def test_dual_ascent_bound_is_valid_and_tight_on_the_gadget():
    G = _gadget()
    instance = steiner.build_instance(G, ["S"])
    bound = steiner.dual_ascent_bound(instance)
    assert bound <= 17.0 + 1e-9
    assert bound >= 0.9 * 17.0


@pytest.mark.parametrize("seed", range(4))
def test_dual_ascent_bound_on_grids(seed):
    import random

    rng = random.Random(seed)
    G = nx.MultiDiGraph()
    for u, v in nx.grid_2d_graph(8, 8).edges():
        w = rng.uniform(1.0, 5.0)
        G.add_edge(u, v, weight=w)
        G.add_edge(v, u, weight=w * rng.choice([1.0, 1.0, 3.0]))
    nx.set_node_attributes(G, "", "node_type")
    sink = (0, 0)
    for t in rng.sample([n for n in G if n != sink], 15):
        G.nodes[t]["node_type"] = "building"
    exact = steiner.steiner_tree(G, [sink], time_limit=60, fallback=None)
    assert exact.graph["router"]["status"] == "optimal"
    optimum = exact.graph["router"]["objective"]
    bound = steiner.dual_ascent_bound(steiner.build_instance(G, [sink]))
    assert bound <= optimum * (1 + 1e-4) + 1e-9  # HiGHS stops at 1e-4
    assert bound >= 0.8 * optimum


def test_partial_solver_arcs_raise():
    G = _gadget()
    instance = steiner.build_instance(G, ["S"])
    root = instance.root
    arcs = [(root, instance.node_of.index("S"))]
    with pytest.raises(RuntimeError, match="do not reach"):
        steiner._clean_arborescence(instance.graph, arcs, root, instance.terminals)


def test_clean_arborescence_takes_the_cheapest_parent():
    D = nx.DiGraph()
    D.add_weighted_edges_from([(0, 1, 0.0), (1, 2, 0.0), (2, 3, 1.0), (0, 3, 100.0), (3, 4, 1.0)])
    arcs = steiner._clean_arborescence(D, list(D.edges), 0, [4])
    assert sorted(arcs) == [(0, 1), (1, 2), (2, 3), (3, 4)]


def test_exact_finds_the_shared_collector():
    tree = steiner.steiner_tree(_gadget(), ["S"], mode="exact")
    assert set(tree.edges) == {("A", "J"), ("B", "J"), ("C", "J"), ("J", "S")}
    assert tree.graph["router"]["objective"] == pytest.approx(17.0)
    assert tree.graph["router"]["gap"] == pytest.approx(0.0, abs=1e-9)
    assert tree.graph["router"]["status"] == "optimal"


def test_certificate_bounds_the_rsph_gap():
    G = _gadget()
    rsph = pysewer.rsph_tree(G, ["S"])
    cert = steiner.routing_certificate(G, ["S"], rsph)
    assert cert["lower_bound"] <= 17.0 + 1e-9
    assert cert["tree_cost"] == 30.0
    assert cert["gap_abs"] == pytest.approx(30.0 - cert["lower_bound"])
    assert cert["gap"] >= (30.0 - 17.0) / 30.0 - 1e-9


def test_two_sinks_through_the_virtual_root():
    G = _two_sinks()
    tree = steiner.steiner_tree(G, ["s1", "s2"])
    assert set(tree.edges) == {("a", "j"), ("j", "s1"), ("b", "s2")}
    assert tree.edges["b", "s2"]["sink_coords"] == "s2"
    assert tree.edges["j", "s1"]["sink_coords"] == "s1"


def test_unreachable_terminal_is_reported():
    G = _gadget()
    G.add_node("D", node_type="building")
    G.add_edge("S", "D", weight=1.0)  # D cannot drain into S
    with pytest.warns(UserWarning, match="no path to a sink"):
        tree = steiner.steiner_tree(G, ["S"])
    assert tree.graph["unrouted_terminals"] == ["D"]
    with pytest.raises(pysewer.UnroutedTerminalsError):
        steiner.steiner_tree(G, ["S"], strict=True)


def test_fallback_when_the_solver_fails(monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("no incumbent")

    monkeypatch.setattr(steiner, "solve", fail)
    with pytest.warns(UserWarning, match="no tree"):
        tree = steiner.steiner_tree(_gadget(), ["S"])
    assert tree.graph["router"]["fell_back"] is True
    assert tree.graph["router"]["fallback"] == "rsph"
    assert tree.graph["router"]["objective"] == 30.0
    with pytest.raises(RuntimeError):
        steiner.steiner_tree(_gadget(), ["S"], fallback=None)


def test_negative_weights_are_rejected():
    G = _gadget()
    G.add_edge("A", "J", weight=-1.0)
    with pytest.raises(ValueError, match="weights >= 0"):
        steiner.steiner_tree(G, ["S"])


def test_small_case_optimum_and_certificate(small_case):
    connection_graph, sinks = small_case
    rsph = pysewer.rsph_tree(connection_graph, sinks)
    exact = steiner.steiner_tree(connection_graph, sinks, time_limit=60)
    check_tree(connection_graph, sinks, exact)
    cert = steiner.routing_certificate(connection_graph, sinks, rsph)
    optimum = exact.graph["router"]["objective"]
    assert optimum <= tree_cost(rsph) + 1e-6
    assert cert["lower_bound"] <= optimum + 1e-6
    assert 0.0 <= cert["gap"] < 0.05


def test_steiner_router_in_route_and_design(small_case):
    connection_graph, sinks = small_case
    router = steiner.make_steiner_router(time_limit=60)
    designed = pysewer.route_and_design(connection_graph, sinks, max_iterations=2, router=router)
    records = designed.graph["station_aware"]["iterations"]
    assert all(r["router"]["name"] == "steiner-exact" for r in records)
    assert pysewer.get_sewer_info(designed)["Unconnected Buildings"] == 0


def test_exact_certificate_is_at_least_the_dual_ascent_bound(small_case):
    connection_graph, sinks = small_case
    rsph = pysewer.rsph_tree(connection_graph, sinks)
    da = steiner.routing_certificate(connection_graph, sinks, rsph)
    ex = steiner.routing_certificate(connection_graph, sinks, rsph, method="exact")
    assert ex["lower_bound"] >= da["lower_bound"] - 1e-6
    assert ex["optimum"] is not None
    assert ex["lower_bound"] <= ex["optimum"] + 1e-6 <= ex["tree_cost"] + 2e-6


def test_near_optimal_trees_find_the_second_collector():
    G = _gadget()
    # a second collector of the same cost gives a second optimal tree
    G.add_node("K", node_type="")
    for b in "ABC":
        G.add_edge(b, "K", weight=3.0)
    G.add_edge("K", "S", weight=8.0)
    trees = steiner.near_optimal_trees(G, ["S"], epsilon=0.01, n=5, time_limit=30)
    assert len(trees) >= 2
    assert trees[0].graph["router"]["excess"] == 0.0
    assert all(t.graph["router"]["excess"] <= 0.01 for t in trees)
    assert len({frozenset(t.edges) for t in trees}) == len(trees)
    for t in trees:
        check_tree(G, ["S"], t)


def test_prize_collecting_leaves_out_a_remote_building():
    G = _gadget()
    G.add_node("D", node_type="building")
    G.add_edge("D", "S", weight=40.0)
    tree = steiner.prize_collecting_tree(G, ["S"], prize=20.0, time_limit=30)
    assert tree.graph["decentralised"] == ["D"]
    assert tree.graph["unrouted_terminals"] == []
    assert tree.graph["router"]["edge_cost"] == pytest.approx(17.0)
    assert tree.graph["router"]["objective"] == pytest.approx(37.0)
    everything = steiner.prize_collecting_tree(G, ["S"], prize=1000.0, time_limit=30)
    assert everything.graph["decentralised"] == []
