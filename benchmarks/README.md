<!-- SPDX-FileCopyrightText: 2023 Helmholtz Centre for Environmental Research (UFZ)
SPDX-License-Identifier: GPL-3.0-only -->

# pysewer benchmarks

Reproducible network-generation runs used to (a) catch behavioral
regressions between pysewer versions and (b) compare parameter settings
(e.g. `tmax`, diameter lists, pump penalty) on real datasets. Started in
response to the Elan project's Pysewer-1 vs Pysewer-2 comparisons
(bug report 2026-08-06).

## Layout

```
benchmarks/
├── scenarios/        # declarative YAML: dataset + config overrides per run
├── scripts/          # CLI runners (for developers, CI and coding agents)
│   └── run_scenarios.py
└── notebooks/        # guided walkthroughs (for Python/pysewer beginners)
```

- **Scripts** are the canonical way to produce numbers: deterministic,
  parameterized, machine-readable output (JSON + a markdown summary table).
- **Notebooks** teach the same workflow step by step with plots and
  explanations; they are *not* the source of record for benchmark numbers.

## Running

```shell
# all scenarios whose input data is available:
python benchmarks/scripts/run_scenarios.py

# specific scenarios:
python benchmarks/scripts/run_scenarios.py small_tmax8 small_tmax3
```

Results land in `work/benchmarks/results/` (git-ignored scratch, see the
`work/` convention) — one JSON per scenario plus `summary.md` comparing all
scenarios of the invocation.

## Worked example — diameter sensitivity

Why does pysewer put almost every pipe at the smallest available diameter?
The `diamsweep_*` scenarios answer this. They run the **same** repo test
network and change **only** the available diameter list:

```shell
python benchmarks/scripts/run_scenarios.py \
    diamsweep_coarse diamsweep_default diamsweep_probe
```

| scenario (floor) | max fill (d/D) | gravity diameters | note |
|---|---|---|---|
| diamsweep_default (0.2 m / DN200) | 0.09 | 0.2: 84, 0.3: 11 | realistic minimum |
| diamsweep_coarse (0.3 m / DN300) | 0.06 | 0.3: 95 | coarser realistic set |
| diamsweep_probe (0.05 m) | 0.65 | 0.05: 84, 0.1: 11 | **diagnostic only — non-physical sizes** |

`max fill` = the largest proportional flow depth d/D across gravity pipes
(the Butler/BS EN 752 design limit is d/D ≤ 0.75).

**Engineering conclusion (the headline).** Public gravity sewers have a
*minimum diameter* — typically DN150–DN200 — set by maintenance, blockage
and self-cleansing rules, **not** by peak flow. On a small domestic
catchment like this one the peak flows are far too small to require anything
above that minimum (the deepest-running DN200 pipe flows at d/D ≈ 0.09), so
the correct design is the
minimum diameter almost everywhere, stepping up only on the trunk. That is
exactly what pysewer produces — and it is what a design engineer would
specify. "All at minimum" is the right answer here, not a symptom of broken
sizing.

**Why the probe row exists.** With realistic diameters the capacity
constraint never binds, so a natural question is whether the sizing engine
*can* escalate at all, or is stuck at the floor. `diamsweep_probe` answers
that by offering deliberately **non-physical** sub-sewer sizes (0.05/0.08 m
are house-lateral diameters, not public sewers). Only once the smallest pipe
is that small does the trunk approach the design limit (`max fill` d/D 0.65
vs. the 0.75 `max_depth_ratio`) and the engine correctly steps the diameter
up, producing a spread (0.05 → 0.1 m). So the engine is verified to size
by capacity when capacity matters; it simply never matters at realistic
sewer diameters on catchments this small. **Do not read the probe diameters
as recommended pipe sizes.**

Takeaway: the sizing is **floor-limited, not capacity-limited** here —
diameters are small because the flows are small, and the smallest *realistic*
diameter is the correct engineering answer. A finer spread would require
either genuinely larger design flows or sub-minimum pipes that no one would
lay.

## Data

- `small_*` scenarios use the repository's own `tests/test_data` — they run
  on any clone with no extra data and are the ones suitable for CI.
- `elan_*` scenarios use the French dataset provided by the Elan project
  (REVERSAAL/INRAE + Oslandia). This data is **not ours to publish** and is
  therefore never committed; stage it locally under
  `work/benchmarks/elan/` (`DEM_5m.tif`, `sewer_inputs.gpkg`,
  `sewer-outputs.gpkg`). Scenarios whose data is missing are skipped with a
  note. Contact the Elan team (or D. Despot) for access.

## Routing study — RSPH against exact Steiner trees

Three scripts compare the default router (RSPH) with exact routing and
bounds (`pysewer.steiner`, extra `pysewer[steiner]`). The user-facing
summary is the docs page "Routing: RSPH, exact trees and bounds".

- `scripts/synthetic_cases.py` writes synthetic cases (DEM, roads,
  buildings, `case.yaml`): street families `grid`, `organic`, `suburban`
  (meshedness, cul-de-sacs, block sizes and building density as in real
  towns), terrains `flat`, `slope`, `pockets`, any size and seed. They are
  generated, so they can be published.
- `scripts/steiner_study.py` runs the experiments on case files and
  appends one JSON row per arm to `OUT/results.jsonl` (resumable; each arm
  in its own process with a timeout):
  - E1 routing optimality: RSPH, Wong's lower bound, SteinerPy exact (60 s,
    300 s, and `mip_rel_gap=0`), on the routing weight and on
    depth-weighted graphs;
  - E2 design effect: `route_and_design` with the RSPH and the exact router,
    with and without the station loop, with node-order shuffles as the
    noise band;
  - E3 near-optimal trees and the spread of their designs;
  - E4 prize-collecting trees against a threshold rule.
  `--summarize OUT` writes `OUT/summary.md`.
- `scripts/export_steiner_instances.py` and `scripts/design_from_arcs.py`
  exchange instances and solutions with external solvers (JSON).

```shell
python benchmarks/scripts/synthetic_cases.py --out work/benchmarks/synthetic \
    --sizes 100 300 --seeds 0 1
python benchmarks/scripts/steiner_study.py work/benchmarks/synthetic/*/case.yaml \
    --out work/benchmarks/steiner_study/run1 --experiments E1
```

## Adding a scenario

Drop a YAML file into `scenarios/`:

```yaml
name: small_tmax3
description: repo test data, shallow trenching limit
data:
  dem: tests/test_data/dem.tif
  roads: tests/test_data/roads_clipped.shp
  buildings: tests/test_data/buildings_clipped.shp
  sink: [691350, 2553250]
config:            # deep-merged over settings.yaml defaults
  optimization:
    tmax: 3.0
```

For GeoPackage inputs use `gpkg: <path>` with `roads_layer`,
`buildings_layer` and either `sink: [x, y]` or `wwtp_layer: <layer>`.

## Sharing

The repository is public on
[codebase.helmholtz.cloud/wasp/pysewer](https://codebase.helmholtz.cloud/wasp/pysewer)
with a mirror on [GitHub](https://github.com/ddspot/pysewer): pushing to
`main` shares scenarios and scripts with all collaborators. Exchange
result JSONs (small, rounded) via merge requests or attach them to issues —
never commit input datasets.
