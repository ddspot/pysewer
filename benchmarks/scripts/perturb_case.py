# SPDX-FileCopyrightText: 2023 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only
"""Write copies of a case with a perturbed DEM (input uncertainty).

The perturbation is a Gaussian random field with standard deviation
``sigma`` [m] and correlation length ``corr`` [m] (white noise smoothed with
a Gaussian kernel, rescaled to ``sigma``). It stands for DEM error: about
0.1 to 0.5 m for LiDAR, 2 to 4 m for global DEMs such as Copernicus GLO-30.
Roads and buildings are the original files; the sink is fixed at the sink
of the original case, so that the noise does not move it.

Usage::

    python benchmarks/scripts/perturb_case.py CASE.yaml [CASE.yaml ...] \
        --out work/benchmarks/perturbed --sigmas 0.5 2 --corr 100 --seeds 1 2 3
"""

import argparse
import sys
from pathlib import Path

import numpy as np
import rasterio
import yaml
from scipy.ndimage import gaussian_filter

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def random_field(shape, res: float, sigma: float, corr: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    field = gaussian_filter(
        rng.standard_normal(shape), sigma=corr / res, mode="reflect"
    )
    std = field.std()
    return field * (sigma / std) if std > 0 else field


def perturb(
    case_path: Path, out: Path, sigma: float, corr: float, seed: int, sink
) -> Path:
    from export_steiner_instances import resolve

    case = yaml.safe_load(case_path.read_text())
    name = f"{case['name']}_dem{sigma:g}_s{seed}"
    folder = out / name
    folder.mkdir(parents=True, exist_ok=True)
    dem_in = Path(resolve(case_path, case["dem"])).resolve()
    with rasterio.open(dem_in) as src:
        profile = src.profile
        z = src.read(1).astype("float64")
        res = abs(src.transform.a)
        nodata = src.nodata
    valid = np.isfinite(z) if nodata is None else (z != nodata) & np.isfinite(z)
    noise = random_field(z.shape, res, sigma, corr, seed)
    z = np.where(valid, z + noise, z)
    profile.update(dtype="float32")
    with rasterio.open(folder / "dem.tif", "w", **profile) as dst:
        dst.write(z.astype("float32"), 1)
    new = dict(case)
    new.update(
        name=name,
        description=f"{case['name']} with DEM noise: sigma {sigma:g} m, correlation {corr:g} m, seed {seed}",
        dem="dem.tif",
        roads=str(Path(resolve(case_path, case["roads"])).resolve()),
        buildings=str(Path(resolve(case_path, case["buildings"])).resolve()),
        sink=[float(sink[0]), float(sink[1])],
        perturbation={
            "base": case["name"],
            "sigma_m": sigma,
            "corr_m": corr,
            "seed": seed,
        },
    )
    (folder / "case.yaml").write_text(yaml.safe_dump(new, sort_keys=False))
    return folder / "case.yaml"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("cases", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sigmas", type=float, nargs="+", default=[0.5, 2.0])
    parser.add_argument("--corr", type=float, default=100.0)
    parser.add_argument("--seeds", type=int, nargs="+", default=list(range(1, 11)))
    args = parser.parse_args()
    from export_steiner_instances import build_case

    for case_path in args.cases:
        case = yaml.safe_load(case_path.read_text())
        if isinstance(case["sink"], list):
            sink = case["sink"]
        else:  # fix the sink of the original case
            _, _, sinks = build_case(case_path)
            sink = sinks[0]
        for sigma in args.sigmas:
            for seed in args.seeds:
                print(perturb(case_path, args.out, sigma, args.corr, seed, sink))


if __name__ == "__main__":
    main()
