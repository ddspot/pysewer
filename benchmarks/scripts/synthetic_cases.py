# SPDX-FileCopyrightText: 2023 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only
"""Write synthetic benchmark cases (DEM, roads, buildings, case.yaml).

A case is a street network of one **family**, buildings along the streets,
and a DEM of one **terrain**. The families span the street structure of real
towns (meshedness after Buhl et al. 2006, share of dead ends, irregular
blocks, uneven building density):

======== ======= ======== ============= =========== =====================
family   loops   cul-de-  block size    buildings   typical
         kept    sacs     spread (CV)   per km      meshedness
======== ======= ======== ============= =========== =====================
grid     80 %    5 %      0.15          40          0.3 - 0.4
organic  40 %    20 %     0.5           20          0.1 - 0.2
suburban 15 %    40 %     0.4           10          0.02 - 0.1
======== ======= ======== ============= =========== =====================

Terrains:

* ``flat``: almost flat (noise of a few decimetres); gravity is hard.
* ``slope``: a uniform fall of 0.5 % towards the sink side.
* ``pockets``: the slope with steep hills and depressions of 10 to 25 m
  (radius 40 to 100 m), so that some street directions need a pump. This is
  a stress test: the hills are steeper than in most towns.
* ``hollows``: the slope with gentle hills and closed depressions of 2 to 5 m
  (radius 150 to 400 m), as in lowland towns.

The cases go through the same pipeline as the real cases
(``ModelDomain`` -> connection graph), so routing and design see realistic
edge profiles, pump flags and trench depths. The sink is the lowest road
node (``sink: lowest``). The data is generated, so every case is public and
reproducible from its seed.

Usage::

    python benchmarks/scripts/synthetic_cases.py --out work/benchmarks/synthetic \
        [--families grid organic suburban] [--terrains flat slope pockets] \
        [--sizes 100 300 1000 3000] [--seeds 0 1 2 3 4]
"""

import argparse
import math
import random
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
import yaml
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point

CRS = "EPSG:32633"
X0, Y0 = 500_000.0, 5_700_000.0
SETBACK = 15.0  # building distance from the street axis [m]
RES = 5.0  # DEM resolution [m]

FAMILIES = {
    # loops kept, cul-de-sac share, block median [m], block CV, buildings/km, gamma shape
    "grid": {"p_loop": 0.8, "p_spur": 0.05, "block": 100.0, "cv": 0.15, "density": 40.0, "shape": 4.0},
    "organic": {"p_loop": 0.4, "p_spur": 0.2, "block": 90.0, "cv": 0.5, "density": 20.0, "shape": 1.0},
    "suburban": {"p_loop": 0.15, "p_spur": 0.4, "block": 110.0, "cv": 0.4, "density": 10.0, "shape": 0.7},
}
TERRAINS = ("flat", "slope", "pockets", "hollows")


def _lognormal(rng: random.Random, median: float, cv: float) -> float:
    sigma = math.sqrt(math.log(1 + cv * cv))
    return median * math.exp(rng.gauss(0.0, sigma))


def streets(n: int, fam: dict, rng: random.Random):
    """Junction positions and street segments of an n x n street network."""
    xs = np.cumsum([0.0] + [_lognormal(rng, fam["block"], fam["cv"]) for _ in range(n - 1)])
    ys = np.cumsum([0.0] + [_lognormal(rng, fam["block"], fam["cv"]) for _ in range(n - 1)])
    jitter = 0.15 * fam["block"]
    pos = {
        (i, j): (
            X0 + xs[i] + rng.uniform(-jitter, jitter),
            Y0 + ys[j] + rng.uniform(-jitter, jitter),
        )
        for i in range(n)
        for j in range(n)
    }
    edges = [((i, j), (i + 1, j)) for i in range(n - 1) for j in range(n)]
    edges += [((i, j), (i, j + 1)) for i in range(n) for j in range(n - 1)]
    rng.shuffle(edges)
    parent = {k: k for k in pos}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    tree, rest = [], []
    for a, b in edges:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
            tree.append((a, b))
        else:
            rest.append((a, b))
    kept = tree + [e for e in rest if rng.random() < fam["p_loop"]]
    # cul-de-sacs: dead-end chains of one or two segments
    nodes = list(pos)
    for k, node in enumerate(nodes):
        if rng.random() >= fam["p_spur"]:
            continue
        prev = node
        angle = rng.uniform(0, 2 * math.pi)
        for step in range(rng.choice([1, 1, 2])):
            length = _lognormal(rng, 60.0, 0.6)
            angle += rng.uniform(-0.6, 0.6)
            x, y = pos[prev]
            new = ("spur", k, step)
            pos[new] = (x + length * math.cos(angle), y + length * math.sin(angle))
            kept.append((prev, new))
            prev = new
    return pos, kept


def terrain(kind: str, x: np.ndarray, y: np.ndarray, size: float, rng: np.random.Generator):
    """Ground elevation [m] at ``x``, ``y`` (relative to the grid origin)."""
    base = 100.0
    noise = np.zeros_like(x)
    for _ in range(6):
        k = rng.uniform(0.5, 3.0) * 2 * math.pi / size
        a = rng.uniform(0, 2 * math.pi)
        noise += np.cos(k * (x * math.cos(a) + y * math.sin(a)) + rng.uniform(0, 2 * math.pi))
    noise /= 6
    if kind == "flat":
        return base + 0.3 * noise
    if kind == "slope":
        return base - 0.005 * (x + y) + 0.5 * noise
    if kind == "pockets":
        z = base - 0.005 * (x + y) + 0.5 * noise
        for _ in range(max(4, int((size / 200) ** 2))):
            cx, cy = rng.uniform(0, size, 2)
            r = rng.uniform(40, 100)
            h = rng.choice([-1.0, 1.0]) * rng.uniform(10.0, 25.0)
            z += h * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * r * r))
        return z
    if kind == "hollows":
        z = base - 0.005 * (x + y) + 0.5 * noise
        for _ in range(max(3, int((size / 500) ** 2))):
            cx, cy = rng.uniform(0, size, 2)
            r = rng.uniform(150, 400)
            h = rng.choice([-1.0, 1.0]) * rng.uniform(2.0, 5.0)
            z += h * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * r * r))
        return z
    raise ValueError(f"unknown terrain {kind!r}; one of {TERRAINS}")


def write_case(out: Path, family: str, kind: str, n_buildings: int, seed: int) -> Path:
    fam = FAMILIES[family]
    name = f"syn_{family}_{kind}_{n_buildings}_s{seed}"
    folder = out / name
    folder.mkdir(parents=True, exist_ok=True)
    rng = random.Random(f"{family}-{kind}-{n_buildings}-{seed}")
    nrng = np.random.default_rng(rng.randrange(2**32))

    # road length needed for the density, then the grid size for that length
    road_km = n_buildings / fam["density"]
    per_cell = fam["block"] * (1 + fam["p_loop"]) / 1000  # km of street per junction
    n = max(3, round(math.sqrt(road_km / per_cell)) + 1)
    pos, kept = streets(n, fam, rng)

    lengths = np.array([math.dist(pos[a], pos[b]) for a, b in kept])
    intensity = nrng.gamma(fam["shape"], 1.0 / fam["shape"], len(kept)) * lengths
    counts = nrng.multinomial(n_buildings, intensity / intensity.sum())
    points = []
    for (a, b), count in zip(kept, counts, strict=True):
        (xa, ya), (xb, yb) = pos[a], pos[b]
        length = math.hypot(xb - xa, yb - ya)
        nx_, ny_ = -(yb - ya) / length, (xb - xa) / length
        for _ in range(count):
            t = rng.uniform(0.1, 0.9)
            side = rng.choice([-1.0, 1.0])
            points.append(
                Point(xa + t * (xb - xa) + side * SETBACK * nx_, ya + t * (yb - ya) + side * SETBACK * ny_)
            )
    roads = gpd.GeoDataFrame(
        {"street": list(range(len(kept)))},
        geometry=[LineString([pos[a], pos[b]]) for a, b in kept],
        crs=CRS,
    )
    buildings = gpd.GeoDataFrame({"Einw_GEB": [3] * len(points)}, geometry=points, crs=CRS)

    xy = np.array(list(pos.values()))
    margin = 200.0
    xmin, ymin = xy.min(axis=0) - margin
    xmax, ymax = xy.max(axis=0) + margin
    width = math.ceil((xmax - xmin) / RES)
    height = math.ceil((ymax - ymin) / RES)
    gx, gy = np.meshgrid(
        xmin - X0 + (np.arange(width) + 0.5) * RES,
        ymax - Y0 - (np.arange(height) + 0.5) * RES,
    )
    size = float(max(xmax - xmin, ymax - ymin) - 2 * margin)
    dem = terrain(kind, gx, gy, size, nrng).astype("float32")
    with rasterio.open(
        folder / "dem.tif",
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="float32",
        crs=CRS,
        transform=from_origin(xmin, ymax, RES, RES),
        nodata=-9999.0,
    ) as dst:
        dst.write(dem, 1)
    roads.to_file(folder / "roads.gpkg", driver="GPKG")
    buildings.to_file(folder / "buildings.gpkg", driver="GPKG")
    case = {
        "name": name,
        "description": f"synthetic {family} streets, {kind} terrain, {n_buildings} buildings, seed {seed}",
        "dem": "dem.tif",
        "roads": "roads.gpkg",
        "buildings": "buildings.gpkg",
        "sink": "lowest",
        "public": True,
        "synthetic": {
            "family": family,
            "terrain": kind,
            "buildings": n_buildings,
            "seed": seed,
            "grid": n,
            **fam,
        },
    }
    (folder / "case.yaml").write_text(yaml.safe_dump(case, sort_keys=False))
    return folder / "case.yaml"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--families", nargs="+", default=list(FAMILIES), choices=list(FAMILIES))
    parser.add_argument("--terrains", nargs="+", default=list(TERRAINS), choices=TERRAINS)
    parser.add_argument("--sizes", type=int, nargs="+", default=[100, 300, 1000, 3000])
    parser.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2, 3, 4])
    args = parser.parse_args()
    for family in args.families:
        for kind in args.terrains:
            for size in args.sizes:
                for seed in args.seeds:
                    print(write_case(args.out, family, kind, size, seed))


if __name__ == "__main__":
    main()
