# SPDX-FileCopyrightText: 2023 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only
"""Compare RSPH with exact Steiner routing: routing optimality and design effect.

Experiments (see ``docs/source/user_guide/routing_backends.rst``):

* **E1** routing optimality, on the routing ``weight`` and on depth-weighted
  graphs (``lambda > 0``, asymmetric). Arms: RSPH; RSPH on a shuffled node
  order (tie check); Wong's dual-ascent bound (pysewer); SteinerPy's
  dual-ascent bound (for comparison); SteinerPy heuristic; SteinerPy exact
  (60 s, then 300 s if not proven; single thread); exact with
  ``mip_rel_gap=0`` (confirmation, smaller cases).
* **E2** design effect: ``route_and_design`` with the RSPH and the exact
  router, once (routing only) and with the station loop, for each depth
  weight ``lambda`` (``weight += lambda * excavation surplus`` of the edge
  laid from its minimum depth), each on the original and on shuffled node
  orders (the noise band of both routers).
* **E3** hydraulic spread among near-optimal trees (within ``epsilon`` of the
  optimum, modelling to generate alternatives), each designed.
* **E4** prize-collecting: buildings connected against the cost of a
  decentralised solution per building, on a cost in metres (geometry length,
  plus ``station_cost`` per pump arc); a threshold rule as the baseline.

Each arm runs in its own spawned process with a timeout and reports its
runtime and its peak memory above the loaded graph. Rows are appended to
``OUT/results.jsonl``; an arm already in the file is skipped, so a run can be
resumed.

Usage::

    python benchmarks/scripts/steiner_study.py CASE.yaml [...] --out DIR \
        [--experiments E1 E2 E3 E4] [--lambdas 0 1 4] [--seeds 2]
    python benchmarks/scripts/steiner_study.py --summarize DIR [DIR ...]
"""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing as mp
import os
import pickle
import platform
import random
import re
import resource
import sys
import time
import traceback
import warnings
from datetime import datetime, timezone
from pathlib import Path

import networkx as nx
import numpy as np
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

METRIC_KEYS = (
    "total_length_m",
    "gravity_length_m",
    "pressurized_length_m",
    "n_pumping_stations",
    "n_lifting_stations",
    "n_private_pumps",
    "max_depth_m",
    "mean_depth_m",
    "excavation_proxy_m3_per_m_width",
    "gravity_length_deeper_3m_m",
    "gravity_length_deeper_5m_m",
    "peak_flow_max_m3s",
    "buildings_connected",
)


# --- instance structure ---------------------------------------------------------


def structure_stats(G: nx.MultiDiGraph, sinks) -> dict:
    """Structural properties of a connection graph that may explain the
    RSPH gap and the design outcome."""
    from pysewer.config.manager import get_config

    U = nx.Graph()
    U.add_nodes_from(G.nodes(data=True))
    U.add_edges_from((u, v) for u, v in G.edges() if u != v)
    n, m, c = (
        U.number_of_nodes(),
        U.number_of_edges(),
        nx.number_connected_components(U),
    )
    buildings = [v for v, t in G.nodes(data="node_type") if t == "building"]
    bset = set(buildings)
    road = U.subgraph([v for v in U if v not in bset])
    deg = dict(road.degree())
    junctions = [v for v, k in deg.items() if k != 2]
    dead = sum(1 for v in junctions if deg[v] == 1)
    cyc_road = (
        road.number_of_edges()
        - road.number_of_nodes()
        + nx.number_connected_components(road)
    )
    core = set(nx.k_core(nx.Graph(road), 2)) if road.number_of_edges() else set()
    on_core = sum(1 for b in buildings if any(nb in core for nb in U[b]))
    pump = sum(1 for *_, d in G.edges(data=True) if d.get("needs_pump"))
    w: dict = {}
    for u, v, d in G.edges(data=True):
        w[(u, v)] = min(w.get((u, v), math.inf), d["weight"])
    pairs = [a for a in w if a[0] < a[1] and (a[1], a[0]) in w]
    asym = sum(
        1 for a in pairs if not math.isclose(w[a], w[(a[1], a[0])], rel_tol=0.01)
    )
    z = np.array(
        [d.get("elevation", np.nan) for _, d in G.nodes(data=True)], dtype=float
    )
    z = z[np.isfinite(z)]
    length = sum(
        d.get("distance", 0.0)
        for u, v, d in G.edges(data=True)
        if u < v and u not in bset and v not in bset
    )
    return {
        "nodes": n,
        "edges": m,
        "components": c,
        "cyclomatic": m - n + c,
        "terminals": len(buildings),
        "terminals_per_node": len(buildings) / n if n else None,
        "cyclomatic_per_100_terminals": 100 * (m - n + c) / max(1, len(buildings)),
        "road_junctions": len(junctions),
        "road_dead_end_share": dead / max(1, len(junctions)),
        "road_meshedness": cyc_road / max(1, 2 * len(junctions) - 5),
        "terminals_on_2core": on_core / max(1, len(buildings)),
        "road_length_km": length / 1000,
        "buildings_per_km": len(buildings) / max(1e-9, length / 1000),
        "pump_arc_share": pump / max(1, G.number_of_edges()),
        "asymmetric_pair_share": asym / max(1, len(pairs)),
        "relief_p5_p95_m": float(np.percentile(z, 95) - np.percentile(z, 5))
        if z.size
        else None,
        "sinks": len(set(sinks)),
        "pump_penalty": get_config().preprocessing.pump_penalty,
    }


# --- helpers used in the child processes ---------------------------------


def _rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / 1e6 if sys.platform == "darwin" else peak / 1e3


def shuffled(G: nx.MultiDiGraph, seed: int) -> nx.MultiDiGraph:
    """The same graph with nodes and edges inserted in a random order (both
    routers break ties by the order)."""
    rng = random.Random(seed)
    nodes = list(G.nodes(data=True))
    edges = list(G.edges(keys=True, data=True))
    rng.shuffle(nodes)
    rng.shuffle(edges)
    H = nx.MultiDiGraph()
    H.graph.update(G.graph)
    H.add_nodes_from(nodes)
    H.add_edges_from(edges)
    return H


def depth_weighted(G: nx.MultiDiGraph, lam: float) -> nx.MultiDiGraph:
    """``weight += lam * excavation surplus`` of each edge, with the pipe laid
    from its minimum depth (edge ``trench_depth``) and the cost model of
    :mod:`pysewer.depth_design` (``1 + excavation_weight * d**2`` per metre).
    This is a static proxy: the real depth also depends on the inflow."""
    from pysewer.config.manager import get_config
    from pysewer.depth_design import excavation_cost

    H = G.copy()
    if not lam:
        return H
    w = get_config().optimization.excavation_weight
    for _, _, d in H.edges(data=True):
        prof, td = d.get("profile"), d.get("trench_depth")
        if not prof or not td or len(prof) != len(td):
            continue
        extra = 0.0
        for (x0, g0), (x1, g1), (_, i0), (_, i1) in zip(
            prof[:-1], prof[1:], td[:-1], td[1:], strict=True
        ):
            dx = float(x1 - x0)
            extra += excavation_cost(dx, float(g0 - i0), float(g1 - i1), w) - dx
        d["weight"] = d["weight"] + lam * max(0.0, extra)
    return H


def jittered(G: nx.MultiDiGraph, seed: int, rel: float) -> nx.MultiDiGraph:
    """A copy with each ``weight`` times ``1 + rel * U(-1, 1)``: input noise of
    the size of measurement errors, to see which design differences survive
    it (node-order shuffles change nothing, because exact ties are rare)."""
    rng = random.Random(f"jitter-{seed}")
    H = G.copy()
    for _u, _v, data in H.edges(data=True):
        if "weight" in data:
            data["weight"] = data["weight"] * (1.0 + rel * rng.uniform(-1.0, 1.0))
    return H


def _prepare(G, lam=0.0, seed=None, jitter_seed=None, jitter_rel=0.005):
    H = shuffled(G, seed) if seed else G
    H = depth_weighted(H, lam) if lam else H
    return jittered(H, jitter_seed, jitter_rel) if jitter_seed else H


def _router(name: str, time_limit: float):
    import pysewer
    from pysewer import steiner

    if name == "rsph":
        return pysewer.rsph_tree
    if name == "exact":
        return steiner.make_steiner_router(
            mode="exact", time_limit=time_limit, threads=1
        )
    raise ValueError(name)


def _tree_lengths(G, tree) -> dict:
    """Pipe length (m) and arcs that need a pump, on the original graph."""
    length = pump = 0
    for u, v in tree.edges:
        if not G.has_edge(u, v):
            continue
        d = min(G[u][v].values(), key=lambda e: e["weight"])
        length += d.get("distance", 0.0)
        pump += bool(d.get("needs_pump"))
    return {"pipe_length_m": length, "pump_arcs": pump}


def _design_metrics(G, designed) -> dict:
    from pysewer.depth_design import design_cost, n_public_stations
    from pysewer.helper import get_sewer_info
    from pysewer.metrics import network_metrics

    m = network_metrics(designed)
    info = get_sewer_info(designed)
    out = {k: m.get(k) for k in METRIC_KEYS}
    out["stations"] = n_public_stations(designed)
    out["design_cost"] = float(design_cost(designed))
    out["unconnected"] = info.get("Unconnected Buildings")
    out["routing_cost"] = float(
        sum(
            min(d["weight"] for d in G[u][v].values())
            for u, v in designed.edges
            if G.has_edge(u, v)
        )
    )
    out.update(_tree_lengths(G, designed))
    return out


def arm_rsph(G, sinks, lam=0.0, seed=None):
    import pysewer

    H = _prepare(G, lam, seed)
    t0 = time.perf_counter()
    tree = pysewer.rsph_tree(H, sinks)
    return {
        "objective": tree.graph["router"]["objective"],
        "runtime_s": time.perf_counter() - t0,
        **_tree_lengths(G, tree),
    }


def arm_bound(G, sinks, kind, lam=0.0):
    from pysewer import steiner

    H = _prepare(G, lam)
    instance = steiner.build_instance(H, sinks)
    t0 = time.perf_counter()
    if kind == "wong":
        lb = steiner.dual_ascent_bound(instance)
    else:  # SteinerPy's own dual ascent
        import steinerpy as sp
        from steinerpy.dual_ascent import dual_ascent

        problem = sp.DirectedSteinerProblem(
            instance.graph, instance.root, instance.terminals
        )
        lb = float(dual_ascent(problem).lower_bound)
    return {"lower_bound": lb, "runtime_s": time.perf_counter() - t0}


def arm_steiner(G, sinks, mode, time_limit, lam=0.0, mip_rel_gap=None):
    from pysewer import steiner

    H = _prepare(G, lam)
    tree = steiner.steiner_tree(
        H,
        sinks,
        mode=mode,
        time_limit=time_limit,
        fallback=None,
        threads=1,
        mip_rel_gap=mip_rel_gap,
    )
    return {**tree.graph["router"], **_tree_lengths(G, tree)}


def arm_design(
    G,
    sinks,
    router,
    lam,
    loop,
    time_limit,
    seed=None,
    jitter_seed=None,
    jitter_rel=0.005,
):
    import pysewer

    H = _prepare(G, lam, seed, jitter_seed, jitter_rel)
    designed = pysewer.route_and_design(
        H, sinks, max_iterations=None if loop else 1, router=_router(router, time_limit)
    )
    sa = designed.graph["station_aware"]
    best = sa["iterations"][sa["best"]]
    out = _design_metrics(G, designed)
    out.update(
        iterations=len(sa["iterations"]),
        best_iteration=sa["best"],
        loop_cost=best["cost"],
        router_status=[(r.get("router") or {}).get("status") for r in sa["iterations"]],
        fell_back=any(
            (r.get("router") or {}).get("fell_back") for r in sa["iterations"]
        ),
    )
    return out


def arm_alternatives(G, sinks, epsilon, n, time_limit):
    import pysewer
    from pysewer import steiner

    trees = steiner.near_optimal_trees(
        G, sinks, epsilon=epsilon, n=n, time_limit=time_limit
    )
    rows = []
    for tree in trees:
        designed = pysewer.calculate_hydraulic_parameters(
            pysewer.estimate_peakflow(tree), sinks=sinks
        )
        rows.append(
            {"excess": tree.graph["router"]["excess"], **_design_metrics(G, designed)}
        )
    return {"n_trees": len(trees), "trees": rows}


def arm_prize(G, sinks, prize, time_limit):
    """Prize-collecting on a cost in metres of sewer: the edge length, plus
    ``station_cost`` where the edge needs a pump (an upper bound on the
    station cost of a chain of pump edges). The routing ``weight`` multiplies
    pump edges by ``pump_penalty`` and is no cost."""
    from pysewer import steiner
    from pysewer.config.manager import get_config

    station_cost = get_config().optimization.station_cost
    H = G.copy()
    for _, _, d in H.edges(data=True):
        geom = d.get("geometry")
        length = geom.length if geom is not None else d.get("distance", 0.0)
        d["cost_m"] = length + (station_cost if d.get("needs_pump") else 0.0)
    tree = steiner.prize_collecting_tree(
        H, sinks, prize, time_limit=time_limit, weight="cost_m"
    )
    # baseline: connect a building if its own shortest path costs less than the prize
    R = nx.DiGraph()
    for u, v, d in H.edges(data=True):
        if not R.has_edge(v, u) or d["cost_m"] < R[v][u]["w"]:
            R.add_edge(v, u, w=d["cost_m"])
    dist: dict = {}
    for s in set(sinks):
        for node, dd in nx.single_source_dijkstra_path_length(R, s, weight="w").items():
            dist[node] = min(dist.get(node, math.inf), dd)
    buildings = [v for v, t in H.nodes(data="node_type") if t == "building"]
    threshold = sum(1 for b in buildings if dist.get(b, math.inf) <= prize)
    return {
        **tree.graph["router"],
        "threshold_connected": threshold,
        "buildings": len(buildings),
        **pruned_rsph(H, sinks, prize, buildings),
    }


def pruned_rsph(H, sinks, prize, buildings):
    """Baseline a planner could use: route all buildings with RSPH on
    ``cost_m``, then cut every branch whose pipes cost more than the prizes
    of the buildings it serves (exact on the fixed tree, by dynamic
    programming from the leaves)."""
    import pysewer

    W = H.copy()
    for _, _, d in W.edges(data=True):
        d["weight"] = d["cost_m"]
    tree = pysewer.rsph_tree(W, sinks)
    bset = set(buildings)
    value: dict = {}
    for v in nx.topological_sort(tree):
        # tree arcs point downstream: v comes after all its upstream nodes
        value[v] = (prize if v in bset else 0.0) + sum(
            max(0.0, value[u] - tree[u][v]["cost_m"]) for u in tree.predecessors(v)
        )
    keep_edges = 0.0
    connected = 0
    stack = [s for s in sinks if s in tree]
    while stack:
        v = stack.pop()
        connected += v in bset
        for u in tree.predecessors(v):
            if value[u] - tree[u][v]["cost_m"] > 0:
                keep_edges += tree[u][v]["cost_m"]
                stack.append(u)
    unconnected = len(buildings) - connected
    return {
        "pruned_connected": connected,
        "pruned_edge_cost": keep_edges,
        "pruned_objective": keep_edges + prize * unconnected,
    }


ARMS = {
    "rsph": arm_rsph,
    "bound": arm_bound,
    "steiner": arm_steiner,
    "design": arm_design,
    "alternatives": arm_alternatives,
    "prize": arm_prize,
}


CONFIG_ENV = "STEINER_STUDY_CONFIG"


def apply_config_overrides():
    """Apply the settings overrides of ``--config`` (a YAML file, deep-merged
    over the defaults). The path travels in an environment variable, so that
    the spawned arm processes use the same settings as the parent."""
    path = os.environ.get(CONFIG_ENV)
    if path:
        from pysewer.config.manager import set_config

        set_config(custom_settings_dict=yaml.safe_load(Path(path).read_text()))


def _child(queue, pickle_path, fn_name, kwargs):
    warnings.simplefilter("ignore")
    apply_config_overrides()
    import logging

    logging.disable(logging.WARNING)
    try:
        with open(pickle_path, "rb") as fh:
            G, sinks = pickle.load(fh)
        base = _rss_mb()
        t0 = time.perf_counter()
        result = ARMS[fn_name](G, sinks, **kwargs)
        queue.put(
            {
                "status": "ok",
                "wall_s": time.perf_counter() - t0,
                "peak_mb": _rss_mb() - base,
                "result": result,
            }
        )
    except Exception as e:  # reported as a row; the study goes on
        queue.put(
            {
                "status": "error",
                "error": f"{type(e).__name__}: {e}",
                "trace": traceback.format_exc()[-2000:],
            }
        )


def run_arm(pickle_path, fn_name, kwargs, timeout):
    ctx = mp.get_context("spawn")
    queue = ctx.Queue()
    proc = ctx.Process(target=_child, args=(queue, str(pickle_path), fn_name, kwargs))
    t0 = time.perf_counter()
    proc.start()
    try:
        row = queue.get(timeout=timeout)
    except Exception:
        row = {"status": "timeout", "wall_s": time.perf_counter() - t0}
    proc.join(5)
    if proc.is_alive():
        proc.kill()
        proc.join()
    return row


# --- the plan of arms per case --------------------------------------------


def plan(args, n_terminals):
    """``(experiment, arm, fn, kwargs, condition)``; ``condition(rows)``
    decides whether the arm runs, given the rows of the case so far."""
    arms = []

    def unproven(tag):
        def cond(rows):
            r = rows.get(tag)
            return not (
                r and r["status"] == "ok" and r["result"].get("status") == "optimal"
            )

        return cond

    if "E1" in args.experiments:
        for lam in args.e1_lambdas:
            sfx = "" if lam == 0 else f"_lam{lam:g}"
            arms.append(("E1", f"rsph{sfx}", "rsph", {"lam": lam}, None))
            arms.append(
                ("E1", f"wong{sfx}", "bound", {"kind": "wong", "lam": lam}, None)
            )
            arms.append(
                (
                    "E1",
                    f"exact_60s{sfx}",
                    "steiner",
                    {"mode": "exact", "time_limit": 60, "lam": lam},
                    None,
                )
            )
            arms.append(
                (
                    "E1",
                    f"exact_300s{sfx}",
                    "steiner",
                    {"mode": "exact", "time_limit": 300, "lam": lam},
                    unproven(f"exact_60s{sfx}"),
                )
            )
            if lam == 0:
                arms.append(("E1", "rsph_shuffle1", "rsph", {"seed": 1}, None))
                arms.append(
                    ("E1", "steinerpy_da", "bound", {"kind": "steinerpy"}, None)
                )
                arms.append(
                    (
                        "E1",
                        "heuristic",
                        "steiner",
                        {"mode": "heuristic", "time_limit": 60},
                        None,
                    )
                )
                if n_terminals <= args.confirm_max_terminals:
                    arms.append(
                        (
                            "E1",
                            "exact_gap0",
                            "steiner",
                            {"mode": "exact", "time_limit": 600, "mip_rel_gap": 0.0},
                            None,
                        )
                    )
    if "E2" in args.experiments:
        for lam in args.lambdas:
            for router in args.e2_routers:
                for loop in (False, True):
                    for seed in range(args.seeds + 1):
                        if seed and not loop:
                            continue
                        tag = f"{router}_lam{lam:g}_{'loop' if loop else 'once'}"
                        tag += f"_shuffle{seed}" if seed else ""
                        kwargs = {
                            "router": router,
                            "lam": lam,
                            "loop": loop,
                            "time_limit": args.e2_time_limit,
                            "seed": seed or None,
                        }
                        arms.append(("E2", tag, "design", kwargs, None))
                for k in range(1, args.jitter_seeds + 1):
                    kwargs = {
                        "router": router,
                        "lam": lam,
                        "loop": True,
                        "time_limit": args.e2_time_limit,
                        "jitter_seed": k,
                        "jitter_rel": args.jitter_rel,
                    }
                    arms.append(
                        (
                            "E2",
                            f"{router}_lam{lam:g}_loop_jitter{k}",
                            "design",
                            kwargs,
                            None,
                        )
                    )
    if "E3" in args.experiments and n_terminals <= args.alt_max_terminals:
        for eps in args.epsilons:
            kwargs = {"epsilon": eps, "n": args.alt_n, "time_limit": 120}
            arms.append(("E3", f"alternatives_{eps:g}", "alternatives", kwargs, None))
    if "E4" in args.experiments and n_terminals <= args.alt_max_terminals:
        for p in args.prizes:
            arms.append(
                ("E4", f"prize_{p:g}", "prize", {"prize": p, "time_limit": 300}, None)
            )
    return arms


def _timeout(args, fn, kwargs):
    t = kwargs.get("time_limit") or 0
    if fn == "design":
        t = t * 9 + 900
    if fn == "alternatives":
        t = t * 3 * kwargs.get("n", 10)
    return max(args.min_timeout, 2 * t + 300)


def run_case(case_path: Path, args, done: dict, out: Path):
    from export_steiner_instances import build_case, pysewer_commit

    import pysewer

    case = yaml.safe_load(case_path.read_text())
    name = case["name"]
    cache = out / "cache" / f"{name}.pkl"
    meta_path = out / "cache" / f"{name}.meta.json"
    if not meta_path.exists():
        t0 = time.perf_counter()
        warnings.simplefilter("ignore")
        _, G, sinks = build_case(case_path)
        build_s = time.perf_counter() - t0
        cache.parent.mkdir(parents=True, exist_ok=True)
        with open(cache, "wb") as fh:
            pickle.dump((G, sinks), fh, protocol=pickle.HIGHEST_PROTOCOL)
        from pysewer.config.manager import get_config

        opt = get_config().optimization
        keys = (
            "design_method",
            "station_cost",
            "excavation_weight",
            "tmax",
            "tmin",
            "min_cover",
            "station_max_iterations",
            "min_slope_model",
            "min_slope",
        )
        meta = {
            "case": name,
            "case_file": str(case_path),
            "public": bool(case.get("public", False)),
            "control": bool(case.get("control", False)),
            "synthetic": case.get("synthetic"),
            "perturbation": case.get("perturbation"),
            "build_s": build_s,
            **structure_stats(G, sinks),
            "pysewer_version": getattr(pysewer, "__version__", None),
            "pysewer_commit": pysewer_commit(),
            "settings": {k: getattr(opt, k, None) for k in keys},
            "config_overrides": os.environ.get(CONFIG_ENV),
            "machine": {
                "platform": platform.platform(),
                "cpus": os.cpu_count(),
                "python": platform.python_version(),
            },
        }
        meta_path.write_text(json.dumps(meta, indent=2, default=str))
    meta = json.loads(meta_path.read_text())
    print(
        f"== {name}: {meta['nodes']} nodes, {meta['terminals']} terminals, "
        f"cyclomatic {meta['cyclomatic']}, pump arcs {meta['pump_arc_share']:.2%}",
        flush=True,
    )
    rows = done.setdefault(name, {})
    for exp, arm, fn, kwargs, cond in plan(args, meta["terminals"]):
        if arm in rows:
            continue
        if cond is not None and not cond(rows):
            continue
        row = run_arm(cache, fn, kwargs, _timeout(args, fn, kwargs))
        row.update(
            case=name,
            experiment=exp,
            arm=arm,
            fn=fn,
            params=kwargs,
            finished=datetime.now(timezone.utc).isoformat(),
        )
        rows[arm] = row
        with open(out / "results.jsonl", "a") as fh:
            fh.write(json.dumps(row, default=float) + "\n")
        res = row.get("result") if isinstance(row.get("result"), dict) else {}
        keep = (
            "status",
            "objective",
            "lower_bound",
            "gap",
            "stations",
            "design_cost",
            "n_trees",
            "connected",
        )
        brief = {
            k: (round(v, 4) if isinstance(v, float) else v)
            for k, v in res.items()
            if k in keep
        }
        print(
            f"   {exp} {arm}: {row['status']} {row.get('wall_s', 0):.1f}s {brief} "
            f"{row.get('error', '')[:120]}",
            flush=True,
        )


# --- summary ----------------------------------------------------------------


def load(*outs: Path):
    """Rows and case metadata of one or more output folders (shards)."""
    rows, metas = [], {}
    for out in outs:
        if not (out / "results.jsonl").exists():
            continue
        rows += [
            json.loads(line)
            for line in (out / "results.jsonl").read_text().splitlines()
            if line.strip()
        ]
        metas.update(
            {
                p.name.removesuffix(".meta.json"): json.loads(p.read_text())
                for p in (out / "cache").glob("*.meta.json")
            }
        )
    by: dict = {}
    for r in rows:
        arms = by.setdefault(r["case"], {})
        old = arms.get(r["arm"])
        # shards may repeat an arm: a successful row wins over a failed one
        if old is None or r["status"] == "ok" or old["status"] != "ok":
            arms[r["arm"]] = r
    return by, metas


def e1_record(arms: dict, sfx: str = "") -> dict | None:
    """The E1 numbers of one case (and one lambda)."""
    rs = arms.get(f"rsph{sfx}")
    if not rs or rs["status"] != "ok":
        return None
    rc = rs["result"]["objective"]
    wong_row = (arms.get(f"wong{sfx}") or {}).get("result") or {}
    wong = wong_row.get("lower_bound")
    best = status = t_opt = best_row = None
    lb = wong
    tags = [f"exact_60s{sfx}", f"exact_300s{sfx}"] + (["exact_gap0"] if not sfx else [])
    for tag in tags:
        a = arms.get(tag)
        if not a or a["status"] != "ok":
            continue
        r = a["result"]
        if best is None or r["objective"] < best:
            best, best_row = r["objective"], r
        if r.get("status") == "optimal":
            status = "optimal"
            t_opt = r["runtime_s"] if t_opt is None else min(t_opt, r["runtime_s"])
            lb = max(lb or 0.0, r.get("lower_bound") or 0.0)
        elif status is None:
            status = r.get("status")
    if status is None and any(
        arms.get(t, {}).get("status") in ("timeout", "error") for t in tags
    ):
        status = "no tree"
    if best is not None and lb is not None:
        lb = min(lb, best)
    rec = {
        "rsph": rc,
        "rsph_s": rs["result"].get("runtime_s"),
        "wong": wong,
        # the certificate as the user sees it: saving bound over the RSPH cost
        "wong_gap": (rc - wong) / rc if wong is not None and rc else None,
        # the same over the bound: an upper bound of rsph_excess (same reference)
        "wong_excess_bound": (rc - wong) / wong if wong else None,
        "wong_s": wong_row.get("runtime_s"),
        "best": best,
        "status": status,
        "lb": lb,
        "t_opt": t_opt,
        "rsph_excess": (rc - best) / best if best and status == "optimal" else None,
        "bracket": (
            (rc - best) / best if best else None,
            (rc - lb) / lb if lb else None,
        ),
        "pump_arcs_rsph": rs["result"].get("pump_arcs"),
        "length_rsph": rs["result"].get("pipe_length_m"),
        "pump_arcs_best": (best_row or {}).get("pump_arcs"),
        "length_best": (best_row or {}).get("pipe_length_m"),
    }
    if not sfx:
        sh = arms.get("rsph_shuffle1")
        rec["tie"] = (
            abs(sh["result"]["objective"] - rc) / rc
            if sh and sh["status"] == "ok"
            else None
        )
        spda = ((arms.get("steinerpy_da") or {}).get("result") or {}).get("lower_bound")
        rec["steinerpy_da_gap"] = (
            (best - spda) / best if spda is not None and best else None
        )
        rec["wong_vs_opt"] = (
            (best - wong) / best
            if wong is not None and best and status == "optimal"
            else None
        )
        h = (arms.get("heuristic") or {}).get("result") or {}
        rec["heuristic_excess"] = (
            (h["objective"] - best) / best if h.get("objective") and best else None
        )
    return rec


MIP_TOL = 1e-4  # HiGHS mip_rel_gap: "optimal" means within this of the bound


def _excess(x):
    """An excess over a proven optimum; below the solver tolerance it is not
    resolved."""
    if x is not None and abs(x) < MIP_TOL:
        return "<= tol"
    return _fmt(x, True, 2)


def _diff(a, b):
    return a - b if a is not None and b is not None else None


def _fmt(x, pct=False, nd=1):
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return "-"
    return f"{100 * x:.{nd + 1}f} %" if pct else f"{x:,.{nd}f}"


def summarize(out: Path, *more: Path) -> str:
    """Write ``summary.md`` into ``out``; with ``more`` folders, merge their
    rows (shards of one study) and add the cross-case tables."""
    by, metas = load(out, *more)
    order = sorted(
        by,
        key=lambda c: (
            not metas.get(c, {}).get("synthetic"),
            metas.get(c, {}).get("terminals", 0),
            c,
        ),
    )
    lines = [f"# Steiner study summary ({out})", ""]
    lines += [
        "## E1 Routing optimality (lambda = 0)",
        "",
        "Gaps are on the routing weight (length x pump_penalty on pump arcs). "
        "'RSPH above Wong' bounds 'RSPH above opt' from above (both over the "
        "lower reference). '<= tol': below the HiGHS tolerance 1e-4. Node-order "
        "shuffles never changed the RSPH tree, so they are not shown.",
        "",
        "| case | T | cyc/100T | dead ends | pump arcs | RSPH | status | RSPH above opt "
        "| bracket if not proven | RSPH above Wong | Wong below opt | SteinerPy DA below opt "
        "| pump arcs RSPH/opt | length RSPH-opt [m] | t opt [s] | t Wong [s] | heuristic above opt |",
        "|---|--:|--:|--:|--:|--:|---|--:|---|--:|--:|--:|--:|--:|--:|--:|--:|",
    ]
    for case in order:
        rec = e1_record(by[case])
        if not rec:
            continue
        m = metas.get(case, {})
        br = ""
        if rec["rsph_excess"] is None:
            br = f"[{_fmt(rec['bracket'][0], True)}, {_fmt(rec['bracket'][1], True)}]"
        lines.append(
            f"| {case} | {m.get('terminals')} | {_fmt(m.get('cyclomatic_per_100_terminals'))} "
            f"| {_fmt(m.get('road_dead_end_share'), True, 0)} | {_fmt(m.get('pump_arc_share'), True)} "
            f"| {_fmt(rec['rsph'], nd=0)} | {rec['status']} | {_excess(rec['rsph_excess'])} | {br} "
            f"| {_fmt(rec['wong_excess_bound'], True, 2)} | {_fmt(rec['wong_vs_opt'], True, 2)} "
            f"| {_fmt(rec['steinerpy_da_gap'], True, 0)} "
            f"| {rec['pump_arcs_rsph']}/{rec['pump_arcs_best'] if rec['pump_arcs_best'] is not None else '-'} "
            f"| {_fmt(_diff(rec['length_rsph'], rec['length_best']), nd=0)} "
            f"| {_fmt(rec['t_opt'])} | {_fmt(rec['wong_s'], nd=2)} | {_fmt(rec['heuristic_excess'], True, 1)} |"
        )
    lams = sorted(
        {
            float(m.group(1))
            for arms in by.values()
            for a in arms
            if (m := re.fullmatch(r"rsph_lam([0-9.]+)", a))
        }
    )
    for lam in lams:
        sfx = f"_lam{lam:g}"
        lines += [
            "",
            f"## E1 on depth-weighted graphs (lambda = {lam:g})",
            "",
            "| case | RSPH | status | RSPH above opt | bracket if not proven | RSPH above Wong "
            "| pump arcs RSPH/opt |",
            "|---|--:|---|--:|---|--:|--:|",
        ]
        for case in order:
            rec = e1_record(by[case], sfx)
            if rec:
                br = ""
                if rec["rsph_excess"] is None:
                    br = f"[{_fmt(rec['bracket'][0], True)}, {_fmt(rec['bracket'][1], True)}]"
                lines.append(
                    f"| {case} | {_fmt(rec['rsph'], nd=0)} | {rec['status']} "
                    f"| {_excess(rec['rsph_excess'])} | {br} | {_fmt(rec['wong_excess_bound'], True, 2)} "
                    f"| {rec['pump_arcs_rsph']}/{rec['pump_arcs_best'] if rec['pump_arcs_best'] is not None else '-'} |"
                )

    lines += ["", "## E2 Design effect", ""]
    for case in order:
        e2 = {n: a for n, a in by[case].items() if a["experiment"] == "E2"}
        if not e2:
            continue
        lines += [
            f"### {case}",
            "",
            "| arm | stations | lifting | pumping | design cost | loop cost | pipe length "
            "| pump arcs | gravity >3 m | max depth | iterations |",
            "|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|",
        ]
        for n in sorted(e2):
            a = e2[n]
            if a["status"] != "ok":
                lines.append(
                    f"| {n} | {a['status']} {a.get('error', '')[:60]} | | | | | | | | | |"
                )
                continue
            r = a["result"]
            lines.append(
                f"| {n} | {r['stations']} | {r['n_lifting_stations']} | {r['n_pumping_stations']} "
                f"| {_fmt(r['design_cost'], nd=0)} | {_fmt(r['loop_cost'], nd=0)} "
                f"| {_fmt(r['pipe_length_m'], nd=0)} | {r['pump_arcs']} "
                f"| {_fmt(r['gravity_length_deeper_3m_m'], nd=0)} | {_fmt(r['max_depth_m'], nd=2)} "
                f"| {r['iterations']} |"
            )
        lines.append("")

    lines += [
        "## E3 Near-optimal trees",
        "",
        "| case | epsilon | trees | max excess | stations min-max | design cost min-max "
        "| max depth min-max |",
        "|---|--:|--:|--:|--:|--:|--:|",
    ]
    for case in order:
        for _n, a in sorted(by[case].items()):
            if a["experiment"] != "E3":
                continue
            if a["status"] != "ok":
                lines.append(
                    f"| {case} | {a['params']['epsilon']} | {a['status']} | | | | |"
                )
                continue
            t = a["result"]["trees"]

            def rng(k, nd=0, t=t):
                vals = [x[k] for x in t if x.get(k) is not None]
                return (
                    f"{_fmt(min(vals), nd=nd)}-{_fmt(max(vals), nd=nd)}"
                    if vals
                    else "-"
                )

            excess = max((x["excess"] for x in t), default=None)
            lines.append(
                f"| {case} | {a['params']['epsilon']:g} | {a['result']['n_trees']} "
                f"| {_fmt(excess, True, 2)} | {rng('stations')} | {rng('design_cost')} "
                f"| {rng('max_depth_m', 2)} |"
            )

    lines += [
        "",
        "## E4 Prize-collecting (prize = decentralised cost per building, m of sewer)",
        "",
        "Total cost = sewer cost + prize x buildings left unconnected. 'pruned RSPH': "
        "the RSPH tree with every branch cut that costs more than its prizes (a "
        "baseline a planner could compute). Rows that are not proven optimal "
        "('feasible') are no reference.",
        "",
        "| case | prize | buildings | connected (optimal) | connected (pruned RSPH) "
        "| connected (threshold rule) | edge cost | total cost: pruned RSPH / optimal | status |",
        "|---|--:|--:|--:|--:|--:|--:|--:|---|",
    ]
    for case in order:
        e4 = sorted(
            (a for a in by[case].values() if a["experiment"] == "E4"),
            key=lambda a: a["params"]["prize"],
        )
        for a in e4:
            r = a.get("result") or {}
            lines.append(
                f"| {case} | {a['params']['prize']:g} | {r.get('buildings', '')} "
                f"| {r.get('connected', a['status'])} | {r.get('pruned_connected', '-')} "
                f"| {r.get('threshold_connected', '')} "
                f"| {_fmt(r.get('edge_cost'), nd=0)} "
                f"| {_fmt(r['pruned_objective'] / r['objective'], nd=3) if r.get('pruned_objective') and r.get('objective') else '-'} "
                f"| {r.get('status', '')} |"
            )
    if more:
        lines += aggregate(by, metas)
    text = "\n".join(lines) + "\n"
    (out / "summary.md").write_text(text)
    return text


def _median(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = len(xs) // 2
    return xs[k] if len(xs) % 2 else (xs[k - 1] + xs[k]) / 2


def _e2_pair(arms: dict, lam: float):
    """RSPH and exact arms of E2 at one lambda: stations and design cost of
    the plain run, and of the loop with its shuffles and weight jitters (the
    noise band)."""
    out = {}
    for router in ("rsph", "exact"):
        base = f"{router}_lam{lam:g}"
        loops = [
            a["result"]
            for n, a in arms.items()
            if a["status"] == "ok"
            and (
                n == f"{base}_loop"
                or n.startswith((f"{base}_loop_shuffle", f"{base}_loop_jitter"))
            )
        ]
        once = arms.get(f"{base}_once")
        out[router] = {
            "once": once["result"] if once and once["status"] == "ok" else None,
            "loops": loops,
            "fell_back": any(
                r.get("fell_back")
                for r in loops
                + ([once["result"]] if once and once["status"] == "ok" else [])
            ),
            "missing": [
                n for n, a in arms.items() if n.startswith(base) and a["status"] != "ok"
            ],
        }
    return out


def aggregate(by: dict, metas: dict) -> list:
    """Cross-case tables: E1 by family, terrain and size; scaling of the exact
    solve; the E2 decision rule."""
    lines = ["", "# Cross-case tables", "", "## E1 by class (lambda = 0)", ""]
    lines += [
        "| family | terrain | size | cases | optimum proven | RSPH above opt: median / max "
        "| RSPH above Wong: median / max | extra pump arcs of RSPH: median / max "
        "| exact no tree | median t Wong [s] | median t opt [s] |",
        "|---|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|",
    ]
    groups: dict = {}
    for case, arms in by.items():
        syn = metas.get(case, {}).get("synthetic")
        rec = e1_record(arms)
        if not rec:
            continue
        key = (
            (syn["family"], syn["terrain"], syn["buildings"])
            if syn
            else ("real", case, metas.get(case, {}).get("terminals", 0))
        )
        groups.setdefault(key, []).append(rec)
    for key in sorted(groups, key=lambda k: (k[0] == "real", k[0], k[1], k[2])):
        recs = groups[key]
        ex = [r["rsph_excess"] for r in recs if r["rsph_excess"] is not None]
        ex = [0.0 if abs(x) < MIP_TOL else x for x in ex]
        wg = [r["wong_excess_bound"] for r in recs]
        xp = [
            r["pump_arcs_rsph"] - r["pump_arcs_best"]
            for r in recs
            if r["status"] == "optimal" and r["pump_arcs_best"] is not None
        ]
        lines.append(
            f"| {key[0]} | {key[1]} | {key[2]} | {len(recs)} | {len(ex)} "
            f"| {_fmt(_median(ex), True, 2)} / {_fmt(max(ex, default=None), True, 2)} "
            f"| {_fmt(_median(wg), True, 2)} / {_fmt(max((w for w in wg if w is not None), default=None), True, 2)} "
            f"| {_fmt(_median(xp), nd=0)} / {_fmt(max(xp, default=None), nd=0)} "
            f"| {sum(r['status'] == 'no tree' for r in recs)} "
            f"| {_fmt(_median([r['wong_s'] for r in recs]), nd=2)} | {_fmt(_median([r['t_opt'] for r in recs]), nd=1)} |"
        )

    lines += [
        "",
        "## E2 decision rule (loop = route_and_design station loop, lambda = 0)",
        "",
        "Material: exact - RSPH stations at most -max(2, 10 % of RSPH) **and** design "
        "cost ratio at most 0.97, with the loop bands (plain, shuffles, weight jitter) "
        "not overlapping; a material loss is the mirror image. Cases where the exact "
        "router fell back to RSPH, or where both routers need fewer than 2 stations, "
        "are excluded. 'E3 spread': the station range over trees within 0.5 % of the "
        "optimal routing weight (single design pass), a scale for design noise. "
        "'iters (best)': loop iterations of the exact loop and the best one; 8 is "
        "the cap.",
        "",
        "| case | RSPH once | exact once | RSPH loop band | exact loop band | stations exact - RSPH "
        "| design cost exact/RSPH | E3 spread | iters (best) | verdict |",
        "|---|--:|--:|--:|--:|--:|--:|--:|--:|---|",
    ]
    tally: dict = {}
    for case in sorted(by):
        if not any(a["experiment"] == "E2" for a in by[case].values()):
            continue
        pr = _e2_pair(by[case], 0.0)
        r, e = pr["rsph"], pr["exact"]
        if not r["loops"] or not e["loops"]:
            lines.append(f"| {case} | incomplete | | | | | | | | |")
            continue
        rs = [x["stations"] for x in r["loops"]]
        es = [x["stations"] for x in e["loops"]]
        rmed, emed = _median(rs), _median(es)
        ratio = _median([x["design_cost"] for x in e["loops"]]) / _median(
            [x["design_cost"] for x in r["loops"]]
        )
        e3 = (by[case].get("alternatives_0.005") or {}).get("result") or {}
        st3 = [t["stations"] for t in e3.get("trees", [])]
        spread = f"{min(st3)}-{max(st3)}" if st3 else "-"
        loop0 = next((x for x in e["loops"]), {})
        iters = f"{loop0.get('iterations')} ({loop0.get('best_iteration')})"
        need = max(2.0, 0.1 * rmed)
        if e["fell_back"]:
            verdict = "excluded: fallback"
        elif max(rmed, emed) < 2:
            verdict = "excluded: < 2 stations"
        elif max(es) < min(rs) and emed - rmed <= -need and ratio <= 0.97:
            verdict = "material win"
        elif min(es) > max(rs) and emed - rmed >= need and ratio >= 1 / 0.97:
            verdict = "material loss"
        else:
            verdict = "no material difference"
        syn = metas.get(case, {}).get("synthetic")
        group = syn["terrain"] if syn else "real"
        tally.setdefault(group, []).append(verdict)
        lines.append(
            f"| {case} | {(r['once'] or {}).get('stations', '-')} | {(e['once'] or {}).get('stations', '-')} "
            f"| {min(rs)}-{max(rs)} | {min(es)}-{max(es)} | {emed - rmed:+g} | {ratio:.3f} "
            f"| {spread} | {iters} | {verdict} |"
        )
    lines += paired_perturbation(by, metas)
    lines += [
        "",
        "| group | cases | material win | no material difference | material loss | excluded |",
        "|---|--:|--:|--:|--:|--:|",
    ]
    for group in sorted(tally):
        v = tally[group]
        lines.append(
            f"| {group} | {len(v)} | {v.count('material win')} | {v.count('no material difference')} "
            f"| {v.count('material loss')} | {sum(x.startswith('excluded') for x in v)} |"
        )
    return lines


def _verdict(rs, es, rc, ec):
    """The materiality rule of the E2 table for one pair of station loops."""
    need, ratio = max(2.0, 0.1 * rs), ec / rc
    if max(rs, es) < 2:
        return "excluded"
    if es - rs <= -need and ratio <= 0.97:
        return "material win"
    if es - rs >= need and ratio >= 1 / 0.97:
        return "material loss"
    return "no material difference"


def paired_perturbation(by: dict, metas: dict) -> list:
    """Cases made by ``perturb_case.py``: both routers on the same perturbed
    DEM, so their difference is paired. One row per base case and sigma, and
    a sign count over all pairs."""
    groups: dict = {}
    for case, arms in by.items():
        pert = metas.get(case, {}).get("perturbation")
        r, e = arms.get("rsph_lam0_loop"), arms.get("exact_lam0_loop")
        if not pert or not r or not e or r["status"] != "ok" or e["status"] != "ok":
            continue
        if e["result"].get("fell_back"):
            continue
        r, e = r["result"], e["result"]
        groups.setdefault((pert["base"], pert["sigma_m"]), []).append(
            (
                r["stations"],
                e["stations"],
                e["design_cost"] / r["design_cost"],
                _verdict(
                    r["stations"], e["stations"], r["design_cost"], e["design_cost"]
                ),
            )
        )
    if not groups:
        return []
    lines = [
        "",
        "## E2 under DEM noise (paired: both routers on each perturbed DEM)",
        "",
        "| case | sigma [m] | n | RSPH loop | exact loop | exact - RSPH: median [min, max] "
        "| design cost exact/RSPH: median [min, max] | material wins |",
        "|---|--:|--:|--:|--:|--:|--:|--:|",
    ]
    fewer = equal = more = cheaper = total = 0
    for base, sigma in sorted(groups):
        v = groups[(base, sigma)]
        rs, es = [x[0] for x in v], [x[1] for x in v]
        d, q = [x[1] - x[0] for x in v], [x[2] for x in v]
        fewer += sum(x < 0 for x in d)
        equal += sum(x == 0 for x in d)
        more += sum(x > 0 for x in d)
        cheaper += sum(x < 1 for x in q)
        total += len(v)
        lines.append(
            f"| {base} | {sigma:g} | {len(v)} | {min(rs)}-{max(rs)} | {min(es)}-{max(es)} "
            f"| {_median(d):+g} [{min(d)}, {max(d)}] | {_median(q):.3f} [{min(q):.3f}, {max(q):.3f}] "
            f"| {sum(x[3] == 'material win' for x in v)} / {len(v)} |"
        )
    n = fewer + more
    p = (
        min(1.0, 2 * sum(math.comb(n, i) for i in range(min(fewer, more) + 1)) / 2**n)
        if n
        else 1.0
    )
    lines += [
        "",
        f"Over {total} pairs: exact fewer stations {fewer}, equal {equal}, more {more} "
        f"(two-sided sign test p = {p:.1e}); lower design cost {cheaper}.",
    ]
    return lines


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("cases", type=Path, nargs="*")
    p.add_argument("--out", type=Path)
    p.add_argument(
        "--summarize", type=Path, nargs="+", help="output folder(s); several are merged"
    )
    p.add_argument("--experiments", nargs="+", default=["E1", "E2", "E3", "E4"])
    p.add_argument("--e1-lambdas", type=float, nargs="+", default=[0.0, 1.0, 4.0])
    p.add_argument("--lambdas", type=float, nargs="+", default=[0.0, 1.0, 4.0])
    p.add_argument("--e2-time-limit", type=int, default=120)
    p.add_argument("--seeds", type=int, default=2)
    p.add_argument(
        "--e2-routers", nargs="+", default=["rsph", "exact"], choices=["rsph", "exact"]
    )
    p.add_argument(
        "--jitter-seeds",
        type=int,
        default=0,
        help="E2 loops on weights with +-jitter-rel noise",
    )
    p.add_argument("--jitter-rel", type=float, default=0.005)
    p.add_argument("--confirm-max-terminals", type=int, default=1100)
    p.add_argument("--alt-max-terminals", type=int, default=1100)
    p.add_argument("--alt-n", type=int, default=8)
    p.add_argument("--epsilons", type=float, nargs="+", default=[0.005, 0.02])
    p.add_argument(
        "--prizes", type=float, nargs="+", default=[25, 50, 100, 200, 400, 800]
    )
    p.add_argument("--min-timeout", type=float, default=300)
    p.add_argument(
        "--config",
        type=Path,
        help="YAML of settings overrides (deep-merged over the defaults); use a "
        "separate --out per settings variant",
    )
    args = p.parse_args()
    if args.config:
        os.environ[CONFIG_ENV] = str(args.config.resolve())
        apply_config_overrides()
    if args.summarize:
        print(summarize(*args.summarize))
        return
    if not args.cases or not args.out:
        p.error("give CASE.yaml files and --out")
    args.out.mkdir(parents=True, exist_ok=True)
    done: dict = {}
    if (args.out / "results.jsonl").exists():
        for line in (args.out / "results.jsonl").read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                done.setdefault(r["case"], {})[r["arm"]] = r
    for case_path in args.cases:
        run_case(case_path.resolve(), args, done, args.out)
    print(summarize(args.out))


if __name__ == "__main__":
    main()
