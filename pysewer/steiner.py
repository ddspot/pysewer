# SPDX-FileCopyrightText: 2023 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only
"""
Steiner-tree routing: exact routing with SteinerPy, and optimality bounds.

pysewer routes the sewer network on the connection graph: every building must
drain into a sink, along arcs that point downstream, at the lowest total
``weight``. This is the directed Steiner tree problem (the Steiner
arborescence problem). :func:`~pysewer.routing.rsph_tree` solves it with a
heuristic. This module

* proves how far any tree can be from the optimum
  (:func:`routing_certificate`). The default bound, Wong's dual ascent, is
  implemented here and needs no extra package;
* solves the problem exactly with `SteinerPy <https://steinerpy.readthedocs.io>`_
  (:func:`steiner_tree`, :func:`make_steiner_router` for
  :func:`~pysewer.optimization.route_and_design`);
* finds alternative trees within a given cost of the optimum
  (:func:`near_optimal_trees`), and decides which buildings are worth a
  sewer connection (:func:`prize_collecting_tree`).

Several sinks are handled with a virtual root that has an arc of weight 0 to
each sink; arcs out of a sink are dropped, so no catchment drains *through* a
sink. Of parallel edges, the one with the lowest ``weight`` is used, as
:func:`~pysewer.routing.tree_from_arcs` does.

Install SteinerPy with ``pip install "pysewer[steiner]"``.
"""

from __future__ import annotations

import contextlib
import functools
import heapq
import logging
import math
import time
import warnings
from dataclasses import dataclass, field

import networkx as nx

from .helper import get_node_keys
from .routing import _report_unrouted, rsph_tree, tree_cost, tree_from_arcs

logger = logging.getLogger(__name__)

MODES = ("exact", "heuristic")


def _steinerpy():
    try:
        import steinerpy
    except ModuleNotFoundError as e:  # pragma: no cover - depends on the env
        raise ImportError(
            "this function needs SteinerPy. Install it with "
            "'pip install \"pysewer[steiner]\"' (or 'pip install steinerpy')."
        ) from e
    return steinerpy


# --- the instance -------------------------------------------------------------


@dataclass
class RoutingInstance:
    """The routing problem as an arborescence problem on integer ids.

    ``graph`` is a ``DiGraph`` with the arcs *reversed* (root -> buildings), as
    an arborescence points away from its root. ``root`` is a virtual node with
    an arc of weight 0 to every sink.
    """

    graph: nx.DiGraph
    root: int
    terminals: list[int]
    node_of: list  # id -> pysewer node
    unrouted: list  # pysewer terminals without a path to a sink
    sinks: list = field(default_factory=list)

    def arcs_downstream(self, reversed_arcs) -> list:
        """pysewer arcs (downstream) from arborescence arcs (root -> buildings)."""
        return [
            (self.node_of[b], self.node_of[a]) for a, b in reversed_arcs if a != self.root
        ]


def build_instance(
    connection_graph: nx.Graph,
    sinks: list,
    *,
    weight: str = "weight",
    from_type: str = "building",
    skip_nodes=None,
) -> RoutingInstance:
    """
    Build the arborescence instance of a routing problem.

    Only nodes that can reach a sink are kept. Terminals that cannot reach a
    sink are listed in ``unrouted``, as :func:`~pysewer.routing.rsph_tree`
    reports them. Node ids follow the node order of the connection graph.

    Raises
    ------
    ValueError
        If a sink is not in the graph or a ``weight`` is negative or not
        finite.
    """
    sinks = list(dict.fromkeys(sinks))
    sink_set = set(sinks)
    for sink in sinks:
        if sink not in connection_graph:
            raise ValueError(f"Sink {sink} not found in the connection graph.")
    # Cheapest parallel arc; no self-loops; no arc out of a sink (the sewer
    # ends there)
    cheapest: dict = {}
    for u, v, d in connection_graph.edges(data=True):
        if u == v or u in sink_set:
            continue
        w = float(d.get(weight, 1))
        if not (w >= 0 and math.isfinite(w)):
            raise ValueError(
                f"arc {u} -> {v} has weight {w}; Steiner routing needs finite weights >= 0"
            )
        if w < cheapest.get((u, v), math.inf):
            cheapest[(u, v)] = w
    downstream = nx.DiGraph()
    downstream.add_nodes_from(connection_graph)
    downstream.add_weighted_edges_from(((u, v, w) for (u, v), w in cheapest.items()), weight=weight)
    reach = set(sinks)
    for sink in sinks:
        reach |= nx.ancestors(downstream, sink)
    skip = set(skip_nodes or ())
    terminals = [
        t
        for t in get_node_keys(connection_graph, field="node_type", value=from_type)
        if t not in sink_set and t not in skip
    ]
    unrouted = [t for t in terminals if t not in reach]
    routed = [t for t in terminals if t in reach]

    node_of = [n for n in connection_graph if n in reach]
    ids = {n: i for i, n in enumerate(node_of)}
    root = len(node_of)
    R = nx.DiGraph()
    R.add_nodes_from(range(root + 1))
    for (u, v), w in cheapest.items():
        if u in ids and v in ids:
            R.add_edge(ids[v], ids[u], weight=w)
    for sink in sinks:
        R.add_edge(root, ids[sink], weight=0.0)
    return RoutingInstance(
        graph=R,
        root=root,
        terminals=[ids[t] for t in routed],
        node_of=node_of,
        unrouted=unrouted,
        sinks=sinks,
    )


def _clean_arborescence(graph: nx.DiGraph, arcs, root, terminals) -> list:
    """The cheapest arborescence from ``root`` to ``terminals`` inside the
    given arcs (shortest-path tree on their weights), without branches that
    serve no terminal. Solvers may return more arcs than a tree needs.

    Raises
    ------
    RuntimeError
        If the arcs do not reach every terminal.
    """
    chosen = nx.DiGraph()
    chosen.add_weighted_edges_from(
        ((u, v, graph[u][v]["weight"]) for u, v in arcs if graph.has_edge(u, v)), weight="weight"
    )
    if root not in chosen:
        if terminals:
            raise RuntimeError("the solver arcs do not start at the root")
        return []
    pred, _ = nx.dijkstra_predecessor_and_distance(chosen, root, weight="weight")
    missing = [t for t in terminals if t not in pred]
    if missing:
        raise RuntimeError(f"the solver arcs do not reach {len(missing)} terminal(s)")
    keep = {}
    for t in terminals:
        node = t
        while node != root and node not in keep:
            parent = pred[node][0]
            keep[node] = parent
            node = parent
    return [(p, v) for v, p in keep.items()]


# --- Wong's dual ascent (lower bound) ------------------------------------------


def dual_ascent_bound(instance: RoutingInstance, *, eps: float = 1e-9) -> float:
    """
    Lower bound on the cost of every tree, by Wong's dual ascent (1984).

    Each step takes the set ``W`` of nodes that reach an unconnected terminal
    through saturated arcs (reduced cost 0): every tree needs an arc into
    ``W``, so the smallest reduced cost of those arcs can be added to the
    bound and subtracted from them. Among the unconnected terminals, the one
    with the fewest arcs into ``W`` goes first (a lazy heap), as in Wong's
    method and its variants (Polzin & Vahdati Daneshmand, 2001). The ascent
    stops when the root reaches every terminal through saturated arcs.
    """
    G = instance.graph
    root = instance.root
    c = {(u, v): float(d["weight"]) for u, v, d in G.edges(data=True)}
    tol = eps * max([1.0, *c.values()])
    in_arcs: dict = {v: list(G.in_edges(v)) for v in G}
    sat_pred: dict = {v: set() for v in G}
    sat_succ: dict = {v: set() for v in G}
    for (u, v), w in c.items():
        if w <= tol:
            sat_pred[v].add(u)
            sat_succ[u].add(v)

    connected = {root}

    def spread(stack):
        while stack:
            u = stack.pop()
            for v in sat_succ[u]:
                if v not in connected:
                    connected.add(v)
                    stack.append(v)

    spread([root])

    def cut(t):
        W, todo = {t}, [t]
        while todo:
            v = todo.pop()
            for u in sat_pred[v]:
                if u not in W:
                    W.add(u)
                    todo.append(u)
        return [a for v in W for a in in_arcs[v] if a[0] not in W]

    lb = 0.0
    heap = [(len(in_arcs[t]), t) for t in instance.terminals if t not in connected]
    heapq.heapify(heap)
    while heap:
        size, t = heapq.heappop(heap)
        if t in connected:
            continue
        entering = cut(t)
        if not entering:  # t cannot be reached: the instance is infeasible
            return math.inf
        if len(entering) > size and heap and len(entering) > heap[0][0]:
            heapq.heappush(heap, (len(entering), t))  # not the smallest cut any more
            continue
        delta = min(c[a] for a in entering)
        lb += delta
        new = []
        for a in entering:
            c[a] -= delta
            if c[a] <= tol:
                u, v = a
                sat_pred[v].add(u)
                sat_succ[u].add(v)
                if u in connected and v not in connected:
                    connected.add(v)
                    new.append(v)
        spread(new)
        if t not in connected:
            heapq.heappush(heap, (len(entering), t))
    return lb


# --- SteinerPy solves --------------------------------------------------------------


@contextlib.contextmanager
def _highs_options(**options):
    """Set extra HiGHS options on the models SteinerPy builds (SteinerPy has
    no parameter for them)."""
    if not options:
        yield
        return
    from steinerpy import mathematical_model as mm

    original = mm.make_model

    def make_model(*args, **kwargs):
        model = original(*args, **kwargs)
        for key, value in options.items():
            model.setOptionValue(key, value)
        return model

    mm.make_model = make_model
    try:
        yield
    finally:
        mm.make_model = original


@dataclass
class SteinerResult:
    """The result of one SteinerPy solve."""

    arcs: list  # pysewer arcs, downstream
    objective: float  # cost of the arcs (sum of weight)
    lower_bound: float | None  # proven lower bound on the optimum, if known
    gap: float | None  # (objective - lower_bound) / objective
    runtime_s: float
    mode: str
    status: str  # "optimal", "feasible" (no proof) or "heuristic"


def solve(
    instance: RoutingInstance,
    *,
    mode: str = "exact",
    time_limit: float = 60.0,
    solver: str = "highs",
    dual_ascent: bool | None = None,
    threads: int | None = None,
    mip_rel_gap: float | None = None,
) -> SteinerResult:
    """
    Solve a routing instance with SteinerPy.

    ``status`` is "optimal" when the MIP solver proved optimality (within its
    relative gap tolerance ``mip_rel_gap``; HiGHS default 1e-4), "feasible"
    when the time limit stopped the solve with a tree but no proof (SteinerPy
    then reports no bound, and the tree can be its dual-ascent tree), and
    "heuristic" for ``mode="heuristic"``.

    Raises
    ------
    RuntimeError
        If SteinerPy finds no feasible tree (for example within the time
        limit).
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    sp = _steinerpy()
    start = time.perf_counter()
    if not instance.terminals:
        return SteinerResult([], 0.0, 0.0, 0.0, 0.0, mode, "optimal")
    problem = sp.DirectedSteinerProblem(
        instance.graph, instance.root, instance.terminals, weight="weight"
    )
    kwargs = {"time_limit": time_limit, "solver": solver, "exact": mode == "exact"}
    if dual_ascent is not None:
        kwargs["dual_ascent"] = dual_ascent
    if threads is not None:
        kwargs["threads"] = threads
    options = {} if mip_rel_gap is None or solver != "highs" else {"mip_rel_gap": mip_rel_gap}
    with _highs_options(**options):
        solution = problem.get_solution(**kwargs)
    runtime = time.perf_counter() - start
    arcs = _clean_arborescence(instance.graph, solution.edges, instance.root, instance.terminals)
    objective = float(sum(instance.graph[u][v]["weight"] for u, v in arcs))
    lower_bound = None
    gap = solution.gap
    if gap is not None and math.isfinite(gap):
        # SteinerPy: gap = (UB - LB) / max(1, |UB|) for its objective; directed
        # problems are not preprocessed, so there is no fixed cost to add.
        ub = float(solution.objective)
        lower_bound = min(ub - gap * max(1.0, abs(ub)), objective)
        gap = (objective - lower_bound) / objective if objective > 0 else 0.0
        status = "optimal" if mode == "exact" else "heuristic"
    else:
        gap = None
        status = "feasible" if mode == "exact" else "heuristic"
    return SteinerResult(
        arcs=instance.arcs_downstream(arcs),
        objective=objective,
        lower_bound=lower_bound,
        gap=gap,
        runtime_s=runtime,
        mode=mode,
        status=status,
    )


def steiner_tree(
    connection_graph: nx.Graph,
    sinks: list,
    from_type: str = "building",
    skip_nodes=None,
    *,
    strict: bool = False,
    mode: str = "exact",
    time_limit: float = 60.0,
    solver: str = "highs",
    dual_ascent: bool | None = None,
    threads: int | None = None,
    mip_rel_gap: float | None = None,
    fallback=rsph_tree,
    weight: str = "weight",
) -> nx.DiGraph:
    """
    Route the sewer network as a Steiner arborescence with SteinerPy.

    The arguments up to ``strict`` and the result are those of
    :func:`~pysewer.routing.rsph_tree`; the tree goes into the design step
    unchanged.

    Parameters
    ----------
    connection_graph : nx.Graph
        The connection graph (``MultiDiGraph``). It is not changed.
    sinks : list
        The sink nodes.
    from_type : str, optional
        The ``node_type`` of the terminals, by default "building".
    skip_nodes : list, optional
        Terminals not to route.
    strict : bool, optional
        Raise :class:`~pysewer.routing.UnroutedTerminalsError` if a terminal
        cannot reach a sink.
    mode : {"exact", "heuristic"}, optional
        "exact" solves the integer program within ``time_limit`` and returns
        the best tree found (``graph["router"]["status"]`` is "optimal" if
        proven). "heuristic" returns SteinerPy's dual-ascent tree; it is
        usually worse than RSPH and is meant for comparison only.
    time_limit : float, optional
        Seconds for the solver, by default 60.
    solver : {"highs", "gurobi"}, optional
        The MIP solver, by default "highs".
    dual_ascent : bool, optional
        Use dual ascent before the integer program (SteinerPy default if None).
    threads : int, optional
        Solver threads (SteinerPy default if None: all cores).
    mip_rel_gap : float, optional
        Relative MIP gap at which HiGHS stops (HiGHS default 1e-4). Use 0 for
        a proof to the last digit.
    fallback : callable or None, optional
        Router used when SteinerPy finds no tree, by default
        :func:`~pysewer.routing.rsph_tree`. With None, the error is raised.
    weight : str, optional
        The edge attribute to minimise, by default "weight".

    Returns
    -------
    nx.DiGraph
        The routed tree. ``graph["router"]`` records ``name``, ``status``,
        ``objective`` (sum of ``weight``), ``lower_bound`` and ``gap``
        (proven, or None), ``runtime_s`` and ``fell_back``.
    """
    instance = build_instance(
        connection_graph, sinks, weight=weight, from_type=from_type, skip_nodes=skip_nodes
    )
    name = f"steiner-{mode}"
    try:
        result = solve(
            instance,
            mode=mode,
            time_limit=time_limit,
            solver=solver,
            dual_ascent=dual_ascent,
            threads=threads,
            mip_rel_gap=mip_rel_gap,
        )
    except (RuntimeError, NotImplementedError) as e:
        if fallback is None:
            raise
        message = f"SteinerPy found no tree ({e}); using {getattr(fallback, '__name__', fallback)}"
        # warnings show once per call site; the log records every fallback
        logger.warning(message)
        warnings.warn(message, stacklevel=2)
        tree = fallback(connection_graph, sinks, strict=strict)
        record = dict(tree.graph.get("router") or {})
        tree.graph["router"] = {
            "name": name,
            "status": "fallback",
            "objective": tree_cost(tree, weight),
            "lower_bound": None,
            "gap": None,
            "runtime_s": None,
            "fell_back": True,
            "fallback": record.get("name", getattr(fallback, "__name__", str(fallback))),
            "reason": str(e),
        }
        return tree

    tree = tree_from_arcs(
        connection_graph,
        instance.sinks,
        result.arcs,
        weight=weight,
        from_type=from_type,
        unrouted=[*instance.unrouted, *(skip_nodes or ())],
    )
    _report_unrouted(tree, instance.unrouted, from_type, strict)
    tree.graph["router"] = {
        "name": name,
        "status": result.status,
        "objective": tree_cost(tree, weight),
        "lower_bound": result.lower_bound,
        "gap": result.gap,
        "runtime_s": result.runtime_s,
        "fell_back": False,
        "time_limit": time_limit,
        "solver": solver,
    }
    logger.info(
        "Steiner routing (%s, %s): cost %.1f, gap %s, %.1f s",
        mode,
        result.status,
        result.objective,
        "n/a" if result.gap is None else f"{result.gap:.2%}",
        result.runtime_s,
    )
    return tree


def make_steiner_router(**options):
    """
    A Steiner router for :func:`~pysewer.optimization.route_and_design`.

    ``options`` are passed to :func:`steiner_tree`::

        router = make_steiner_router(mode="exact", time_limit=120)
        designed = pysewer.route_and_design(cg, sinks, router=router)
    """
    router = functools.partial(steiner_tree, **options)
    router.__name__ = f"steiner_tree({', '.join(f'{k}={v!r}' for k, v in options.items())})"
    return router


# --- certificate ---------------------------------------------------------------------


def routing_certificate(
    connection_graph: nx.Graph,
    sinks: list,
    tree: nx.DiGraph | None = None,
    *,
    weight: str = "weight",
    from_type: str = "building",
    method: str = "dual_ascent",
    time_limit: float = 60.0,
    solver: str = "highs",
    mip_rel_gap: float | None = None,
) -> dict:
    """
    Prove how far a routed tree can be from the optimum.

    A lower bound holds for every tree that connects the routed terminals to
    a sink: no tree can be cheaper. The gap of a tree to this bound is the
    largest possible relative saving.

    * ``method="dual_ascent"``: Wong's dual ascent (:func:`dual_ascent_bound`).
      Fast and needs no extra package.
    * ``method="exact"``: the integer program (SteinerPy) within
      ``time_limit``. If the solver proves optimality, the bound is the
      optimum (to the solver tolerance) and ``optimum`` is set; otherwise the
      dual-ascent bound is reported.

    Parameters
    ----------
    connection_graph : nx.Graph
        The connection graph.
    sinks : list
        The sink nodes.
    tree : nx.DiGraph, optional
        A routed tree, for example from :func:`~pysewer.routing.rsph_tree`.
        Its cost is the sum of the edge ``weight``.
    weight : str, optional
        The edge attribute, by default "weight".
    from_type : str, optional
        The ``node_type`` of the terminals.
    method : {"dual_ascent", "exact"}, optional
        How to compute the bound, by default "dual_ascent".
    time_limit : float, optional
        Seconds for ``method="exact"``.
    solver : str, optional
        MIP solver for ``method="exact"``.
    mip_rel_gap : float, optional
        HiGHS relative gap for ``method="exact"``.

    Returns
    -------
    dict
        ``method``, ``lower_bound``, ``status`` (exact), ``best_cost`` and
        ``optimum`` (exact; ``optimum`` is None if not proven), ``runtime_s``,
        ``terminals``, ``unrouted``; with ``tree``: ``tree_cost``,
        ``gap = (tree_cost - lower_bound) / tree_cost`` (the largest possible
        saving relative to the tree) and ``gap_abs`` (in ``weight`` units).
    """
    if method not in ("dual_ascent", "exact"):
        raise ValueError(f"method must be 'dual_ascent' or 'exact', got {method!r}")
    instance = build_instance(connection_graph, sinks, weight=weight, from_type=from_type)
    start = time.perf_counter()
    out: dict = {"method": method}
    if not instance.terminals:
        lower_bound = 0.0
    elif method == "dual_ascent":
        lower_bound = dual_ascent_bound(instance)
    else:
        result = solve(
            instance, mode="exact", time_limit=time_limit, solver=solver, mip_rel_gap=mip_rel_gap
        )
        out["status"] = result.status
        out["best_cost"] = result.objective
        out["optimum"] = result.objective if result.status == "optimal" else None
        lower_bound = result.lower_bound
        if lower_bound is None:
            lower_bound = dual_ascent_bound(instance)
            out["method"] = "exact (time limit; dual-ascent bound)"
    out.update(
        lower_bound=lower_bound,
        runtime_s=time.perf_counter() - start,
        terminals=len(instance.terminals),
        unrouted=len(instance.unrouted),
    )
    if tree is not None:
        cost = tree_cost(tree, weight)
        out["tree_cost"] = cost
        out["gap_abs"] = max(0.0, cost - lower_bound)
        out["gap"] = out["gap_abs"] / cost if cost > 0 else 0.0
    return out


# --- alternatives and prize-collecting -------------------------------------------------


def near_optimal_trees(
    connection_graph: nx.Graph,
    sinks: list,
    *,
    epsilon: float = 0.01,
    n: int = 10,
    penalty: float = 0.05,
    max_rounds: int | None = None,
    time_limit: float = 120.0,
    solver: str = "highs",
    weight: str = "weight",
    from_type: str = "building",
) -> list[nx.DiGraph]:
    """
    Different trees that all cost at most ``(1 + epsilon)`` times the optimum.

    Trees of almost the same routing cost can need different stations,
    depths and diameters. This function generates alternatives in the manner
    of modelling to generate alternatives (Brill, 1979): after each solve, the
    weights of the arcs of that tree are raised by the factor
    ``1 + penalty`` (cumulative), and the problem is solved again. A tree is
    kept if it is new and its cost on the *original* weights is within
    ``epsilon`` of the optimum. The search stops after ``n`` trees, after
    ``max_rounds`` solves (default ``3 n``), or when a tree exceeds
    ``epsilon``. The list is not exhaustive.

    Returns
    -------
    list of nx.DiGraph
        The optimal tree first. ``graph["router"]`` holds ``objective``
        (original weights), ``excess`` (relative to the optimum), ``round``
        and ``status`` (of that solve).
    """
    instance = build_instance(connection_graph, sinks, weight=weight, from_type=from_type)
    if not instance.terminals:
        return []
    original = {(u, v): d["weight"] for u, v, d in instance.graph.edges(data=True)}
    work = instance.graph.copy()
    work_instance = RoutingInstance(
        work, instance.root, instance.terminals, instance.node_of, instance.unrouted, instance.sinks
    )
    ids = {node: i for i, node in enumerate(instance.node_of)}
    trees, seen, optimum = [], set(), None
    for k in range(max_rounds or 3 * n):
        result = solve(work_instance, mode="exact", time_limit=time_limit, solver=solver)
        arcs = [(ids[v], ids[u]) for u, v in result.arcs]  # reversed ids
        cost = float(sum(original[a] for a in arcs))
        if optimum is None:
            optimum = cost
        if cost > (1 + epsilon) * optimum + 1e-9:
            break  # the penalties pushed the trees beyond epsilon
        key = frozenset(arcs)
        if key not in seen:
            seen.add(key)
            tree = tree_from_arcs(
                connection_graph,
                instance.sinks,
                result.arcs,
                weight=weight,
                from_type=from_type,
                unrouted=instance.unrouted,
            )
            tree.graph["router"] = {
                "name": "steiner-near-optimal",
                "objective": tree_cost(tree, weight),
                "excess": (cost - optimum) / optimum if optimum > 0 else 0.0,
                "round": k,
                "status": result.status,
            }
            trees.append(tree)
            if len(trees) >= n:
                break
        for u, v in arcs:
            work[u][v]["weight"] *= 1 + penalty
    return trees


def prize_collecting_tree(
    connection_graph: nx.Graph,
    sinks: list,
    prize,
    *,
    time_limit: float = 300.0,
    solver: str = "highs",
    weight: str = "weight",
    from_type: str = "building",
) -> nx.DiGraph:
    """
    Connect a building only where the sewer is cheaper than its alternative.

    Solves the directed prize-collecting Steiner tree problem: minimise the
    routing cost of the tree plus ``prize`` of every building that is not
    connected. Read ``prize`` as the cost of a decentralised solution for the
    building (for example a small treatment plant), in the unit of ``weight``.
    The default routing ``weight`` multiplies pump edges by ``pump_penalty``
    and is no cost; pass a cost attribute in metres of sewer, and convert
    prices with :func:`pysewer.tradeoff.weights_from_prices`.

    Parameters
    ----------
    prize : float, dict or callable
        The cost of not connecting a building: one value for all, a dict
        ``{building: value}``, or a function ``f(node, data) -> value``.

    Returns
    -------
    nx.DiGraph
        The tree of the connected buildings. ``graph["decentralised"]`` lists
        the buildings left out (they stay as isolated nodes);
        ``graph["router"]`` records ``status``, ``objective`` (tree cost +
        prizes), ``edge_cost``, ``penalties`` and ``gap`` (if proven).
    """
    sp = _steinerpy()
    instance = build_instance(connection_graph, sinks, weight=weight, from_type=from_type)
    node_prizes = dict.fromkeys(instance.graph.nodes, 0.0)
    for i in instance.terminals:
        node = instance.node_of[i]
        if callable(prize):
            value = prize(node, connection_graph.nodes[node])
        elif isinstance(prize, dict):
            value = prize[node]
        else:
            value = prize
        node_prizes[i] = float(value)
    start = time.perf_counter()
    gap = 0.0
    if instance.terminals:
        problem = sp.DirectedPrizeCollectingProblem(
            instance.graph, node_prizes, root=instance.root, weight="weight"
        )
        solution = problem.get_solution(time_limit=time_limit, solver=solver)
        selected = set(solution.selected_nodes)
        candidates = [i for i in instance.terminals if i in selected]
        arcs = _clean_arborescence(instance.graph, solution.edges, instance.root, candidates)
        gap = solution.gap
    else:
        arcs = []
    runtime = time.perf_counter() - start
    connected = {v for _, v in arcs}
    dropped = [instance.node_of[i] for i in instance.terminals if i not in connected]
    tree = tree_from_arcs(
        connection_graph,
        instance.sinks,
        instance.arcs_downstream(arcs),
        weight=weight,
        from_type=from_type,
        unrouted=[*instance.unrouted, *dropped],
    )
    tree.graph["unrouted_terminals"] = sorted(instance.unrouted, key=str)
    tree.graph["decentralised"] = sorted(dropped, key=str)
    edge_cost = tree_cost(tree, weight)
    penalties = float(sum(node_prizes[i] for i in instance.terminals if i not in connected))
    proven = gap is not None and math.isfinite(gap)
    tree.graph["router"] = {
        "name": "steiner-prize-collecting",
        "status": "optimal" if proven else "feasible",
        "objective": edge_cost + penalties,
        "edge_cost": edge_cost,
        "penalties": penalties,
        "connected": len(instance.terminals) - len(dropped),
        "decentralised": len(dropped),
        "gap": gap if proven else None,
        "runtime_s": runtime,
    }
    return tree
