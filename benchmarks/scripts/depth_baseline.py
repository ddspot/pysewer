# SPDX-FileCopyrightText: 2025 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only
"""Measure the trench depths and the drops of designed networks.

For each case, the script routes and designs the network and records the
depth and drop metrics of :func:`pysewer.metrics.network_metrics`: gravity
length per depth band, drops at manholes, stations and the excavation proxy.
Use it as the baseline before a change to the design step, and run it again
after the change on the same cases.

Usage::

    python benchmarks/scripts/depth_baseline.py CASE.yaml [...] \
        [--method rsph|route_and_design|both] [--out DIR] \
        [--set optimization.min_cover=1.0 ...]

A case file is the same as for ``export_steiner_instances.py``: ``name``,
``dem``, ``roads``, ``buildings``, ``sink`` (``[x, y]`` or ``lowest``) and
optionally ``crs``. The script uses the default pysewer configuration, with
the ``--set`` overrides (as in ``pysewer run --set``). It writes one JSON
file for each case and method, and ``summary.md`` with one table for all of
them.
"""

import argparse
import json
import subprocess
import time
import warnings
from datetime import datetime, timezone
from pathlib import Path

from export_steiner_instances import build_case

import pysewer
from pysewer.bundle import NetworkBundle
from pysewer.cli import parse_overrides
from pysewer.config.manager import get_config, set_config
from pysewer.depth_design import design_cost
from pysewer.metrics import network_metrics

REPO = Path(__file__).resolve().parents[2]
KEYS = (
    "gravity_length_m",
    "pressurized_length_m",
    "n_pumping_stations",
    "n_lifting_stations",
    "gravity_length_by_depth_m",
    "gravity_length_deeper_3m_m",
    "gravity_length_deeper_5m_m",
    "max_depth_along_m",
    "mean_depth_m",
    "excavation_proxy_m3_per_m_width",
    "n_drops_public",
    "n_drops_private",
    "max_drop_public_m",
    "total_drop_public_m",
    "drop_count_public_by_height",
)


def git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO), "describe", "--always", "--dirty"],
            capture_output=True, text=True, check=True,
        )
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def design(method: str, graph, sinks):
    if method == "rsph":
        tree = pysewer.rsph_tree(graph, sinks)
        return pysewer.calculate_hydraulic_parameters(
            pysewer.estimate_peakflow(tree), sinks=sinks
        )
    if method == "route_and_design":
        return pysewer.route_and_design(graph, sinks)
    raise ValueError(f"unknown method {method!r}")


def run_case(case_path: Path, methods: list[str], out_dir: Path) -> list[dict]:
    t0 = time.perf_counter()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        case, graph, sinks = build_case(case_path)
    t_graph = time.perf_counter() - t0
    records = []
    for method in methods:
        t1 = time.perf_counter()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            designed = design(method, graph, sinks)
            bundle = NetworkBundle.from_graph(designed, name=case["name"], sinks=sinks)
        metrics = network_metrics(bundle)
        rec = {
            "case": case["name"],
            "method": method,
            "pysewer_commit": git_commit(),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "settings": {
                k: getattr(get_config().optimization, k)
                for k in (
                    "tmax", "tmin", "min_cover", "min_slope_model", "station_cost",
                    "design_method", "excavation_weight",
                )
            },
            "time_graph_s": round(t_graph, 1),
            "time_design_s": round(time.perf_counter() - t1, 1),
            # the cost model of pysewer.depth_design, in metres of shallow pipe
            "design_cost_m": round(design_cost(designed), 1),
            **{k: metrics[k] for k in KEYS},
        }
        (out_dir / f"{case['name']}_{method}.json").write_text(json.dumps(rec, indent=2))
        records.append(rec)
        print(
            f"{case['name']:>14} {method:>16}: lifting {rec['n_lifting_stations']}, "
            f"pumping {rec['n_pumping_stations']}, >3 m {rec['gravity_length_deeper_3m_m']:.0f} m, "
            f"public drops {rec['n_drops_public']}",
            flush=True,
        )
    return records


def fmt(v, digits=0):
    return "-" if v is None else f"{v:,.{digits}f}"


def summary(records: list[dict]) -> str:
    head = (
        "| Case | Method | Gravity length (m) | Lifting / pumping stations "
        "| Deeper than 3 m | Deeper than 5 m | Max depth (m) "
        "| Public drops (≥ 2 m) | Highest public drop (m) | House-connection drops "
        "| Excavation proxy (m³/m) | Total cost (m of pipe) |\n|" + "---|" * 12
    )
    rows = []
    for r in records:
        g = r["gravity_length_m"] or 0.0

        def share(x, g=g):
            return f"{fmt(x)} m ({100 * x / g:.0f} %)" if g else fmt(x)

        big = r["drop_count_public_by_height"]["2-5"] + r["drop_count_public_by_height"]["5+"]
        rows.append(
            f"| {r['case']} | {r['method']} | {fmt(g)} "
            f"| {r['n_lifting_stations']} / {r['n_pumping_stations']} "
            f"| {share(r['gravity_length_deeper_3m_m'])} | {share(r['gravity_length_deeper_5m_m'])} "
            f"| {fmt(r['max_depth_along_m'], 2)} | {r['n_drops_public']} ({big}) "
            f"| {fmt(r['max_drop_public_m'], 2)} | {r['n_drops_private']} "
            f"| {fmt(r['excavation_proxy_m3_per_m_width'])} | {fmt(r.get('design_cost_m'))} |"
        )
    return head + "\n" + "\n".join(rows) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cases", nargs="+", type=Path)
    ap.add_argument("--method", choices=["rsph", "route_and_design", "both"], default="both")
    ap.add_argument("--out", type=Path, default=REPO / "work" / "benchmarks" / "depth_baseline")
    ap.add_argument(
        "--set", action="append", default=[], metavar="SECTION.KEY=VALUE",
        help="configuration override, for example optimization.min_cover=1.0",
    )
    args = ap.parse_args(argv)
    overrides = parse_overrides(args.set)
    set_config(custom_settings_dict=overrides or None)
    print(f"overrides: {overrides or 'none'}", flush=True)
    methods = ["rsph", "route_and_design"] if args.method == "both" else [args.method]
    args.out.mkdir(parents=True, exist_ok=True)
    records = []
    for case_path in args.cases:
        try:
            records += run_case(case_path, methods, args.out)
        except Exception as exc:  # one failed case must not stop the others
            print(f"{case_path}: FAILED: {exc!r}", flush=True)
    (args.out / "summary.md").write_text(summary(records))
    print(f"wrote {args.out / 'summary.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
