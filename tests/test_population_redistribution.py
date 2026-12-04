# SPDX-License-Identifier: GPL-3.0-only
"""Edge scaling, density cap and redistribution of ``pysewer.population``."""

import time

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from pyproj import Transformer
from shapely.geometry import box

import pysewer.cli as cli
import pysewer.population as pop
from pysewer.config import manager
from pysewer.pipeline import Inputs, generate

from .test_population import CRS, DEM, ROADS, SINK, X0, Y0, _bld, _grid

NO_CAP = {"max_density_m2_per_person": None}
NO_MOVE = {"redistribute_radius_m": None}
# lower left corner of the cell (column c, row 0): x = X0 + 100 c, y = Y0 - 100
CELL_Y = Y0 - 100


@pytest.fixture(autouse=True)
def _clean_config():
    manager.reset_config()
    yield
    manager.reset_config()


def _row(counts, tmp_path):
    return _grid(tmp_path / "g.tif", np.array([counts], dtype="float32"))


def _house(col, dx, dy, w, cls="house", **extra):
    """A square ``w`` m wide, ``dx, dy`` m from the lower left of cell ``col``."""
    return (X0 + 100 * col + dx, CELL_Y + dy, w, cls, extra)


def _check_invariant(out):
    s = out.attrs["population_provenance"]
    lhs = (
        out["population"].sum()
        - s["floor_area_population"]
        + s["unassigned_population"]
    )
    assert lhs == pytest.approx(s["total_grid_population"], rel=1e-6, abs=1e-9)
    return s


# ----------------------------------------------------------------- A: edge


def test_edge_cell_half_inside_is_halved(tmp_path):
    grid = _row([100.0], tmp_path)
    b = _bld([_house(0, 10, 10, 20)])
    aoi = box(X0, CELL_Y, X0 + 50, CELL_Y + 100)  # left half of the cell
    out = pop.assign_population(b, grid, aoi=aoi, **NO_CAP)
    s = out.attrs["population_provenance"]
    assert out["population"].iloc[0] == pytest.approx(50.0)
    assert s["total_grid_population"] == pytest.approx(50.0)
    assert s["grid_population_unscaled"] == pytest.approx(100.0)
    assert s["aoi"] == "polygon"
    _check_invariant(out)


def test_edge_scaling_with_wgs84_bbox(tmp_path):
    grid = _row([100.0], tmp_path)
    b = _bld([_house(0, 10, 10, 20)])
    tr = Transformer.from_crs(CRS, 4326, always_xy=True)
    w, s_ = tr.transform(X0 - 1000, CELL_Y - 1000)
    e, n = tr.transform(X0 + 50, CELL_Y + 1000)
    out = pop.assign_population(b, grid, aoi=(w, s_, e, n), **NO_CAP)
    assert out["population"].iloc[0] == pytest.approx(50.0, rel=2e-3)
    assert out.attrs["population_provenance"]["aoi"] == [w, s_, e, n]


def test_no_aoi_does_not_scale(tmp_path):
    grid = _row([100.0], tmp_path)
    b = _bld([_house(0, 10, 10, 20)])
    out = pop.assign_population(b, grid, **NO_CAP)
    s = out.attrs["population_provenance"]
    assert out["population"].iloc[0] == pytest.approx(100.0)
    assert s["total_grid_population"] == s["grid_population_unscaled"] == 100.0
    assert s["aoi"] is None


def test_bad_aoi_raises(tmp_path):
    grid = _row([100.0], tmp_path)
    with pytest.raises(ValueError, match="aoi"):
        pop.assign_population(_bld([_house(0, 10, 10, 20)]), grid, aoi=(1, 2, 3))
    with pytest.raises(ValueError, match="aoi"):
        pop.assign_population(_bld([_house(0, 10, 10, 20)]), grid, aoi=(10, 0, 5, 1))


# --------------------------------------------- B and C: cap, redistribution


def test_cap_excess_goes_to_neighbour_in_radius_not_beyond(tmp_path):
    # cells: 0 dense (100), 1 and 4 small (1 person each)
    grid = _row([100.0, 1.0, 0.0, 0.0, 1.0], tmp_path)
    b = _bld(
        [
            _house(0, 45, 45, 10),  # small house A: cap 10
            _house(1, 20, 20, 40),  # B: 70 m from the centre of cell 0, cap 160
            _house(4, 20, 20, 40),  # C: 350 m away
        ]
    )
    out = pop.assign_population(b, grid)
    a, bb, c = out["population"].tolist()
    assert a == pytest.approx(10.0)
    assert bb == pytest.approx(1.0 + 90.0)
    assert c == pytest.approx(1.0)
    assert out["population_redistributed"].tolist() == pytest.approx([0, 90.0, 0])
    s = _check_invariant(out)
    assert s["n_capped"] == 1
    assert s["capped_population"] == pytest.approx(90.0)
    assert s["n_received"] == 1
    assert s["redistributed_population"] == pytest.approx(90.0)
    assert s["unassigned_population"] == pytest.approx(0.0, abs=1e-9)
    assert (out["population_method"] == "grid").all()


def test_all_neighbours_at_cap_stay_unassigned(tmp_path):
    grid = _row([100.0, 10.0], tmp_path)
    b = _bld([_house(0, 45, 45, 10), _house(1, 45, 45, 10)])  # both cap 10
    out = pop.assign_population(b, grid)
    assert out["population"].tolist() == pytest.approx([10.0, 10.0])
    s = _check_invariant(out)
    assert s["unassigned_population"] == pytest.approx(90.0)
    assert s["redistributed_population"] == 0.0
    assert s["n_received"] == 0


def test_cell_with_only_garages_goes_to_nearest_houses(tmp_path):
    grid = _row([100.0, 0.0], tmp_path)
    b = _bld(
        [
            _house(0, 10, 10, 20, "garage"),
            _house(1, 20, 15, 30),  # two equal houses, mirrored around the
            _house(1, 20, 55, 30),  # y of the cell centre
        ]
    )
    out = pop.assign_population(b, grid, method="grid")
    assert out["population"].tolist() == pytest.approx([0.0, 50.0, 50.0])
    assert out["population_method"].tolist() == ["non_residential", "grid", "grid"]
    s = _check_invariant(out)
    assert s["unassigned_population"] == pytest.approx(0.0, abs=1e-9)


def test_nearer_ring_is_filled_before_the_farther_one(tmp_path):
    grid = _row([100.0, 0.0, 0.0], tmp_path)
    b = _bld(
        [
            _house(0, 10, 10, 20, "garage"),
            _house(1, 0, 40, 20),  # about 50 m from the centre, cap 40
            _house(2, 40, 40, 20),  # about 140 m from the centre, cap 40
        ]
    )
    out = pop.assign_population(b, grid, method="grid")
    assert out["population"].tolist() == pytest.approx([0.0, 40.0, 40.0])
    assert _check_invariant(out)["unassigned_population"] == pytest.approx(20.0)


def test_radius_zero_or_none_keeps_the_old_behaviour(tmp_path):
    grid = _row([100.0, 0.0], tmp_path)
    b = _bld([_house(0, 10, 10, 20, "garage"), _house(1, 20, 20, 30)])
    for radius in (0, 0.0, None):
        out = pop.assign_population(
            b, grid, method="grid", redistribute_radius_m=radius, **NO_CAP
        )
        s = out.attrs["population_provenance"]
        assert out["population"].tolist() == [0.0, 0.0]
        assert s["unassigned_population"] == pytest.approx(100.0)
        assert s["n_received"] == 0


def test_radius_off_cap_excess_becomes_unassigned(tmp_path):
    grid = _row([100.0, 1.0], tmp_path)
    b = _bld([_house(0, 45, 45, 10), _house(1, 20, 20, 40)])
    out = pop.assign_population(b, grid, redistribute_radius_m=0)
    assert out["population"].iloc[0] == pytest.approx(10.0)
    assert _check_invariant(out)["unassigned_population"] == pytest.approx(90.0)


def test_floor_area_buildings_stay_below_the_cap():
    # 35 m2 per person against a cap of 10 m2 per person
    b = _bld([_house(0, 0, 0, 30, levels="4")])
    out = pop.assign_population(b, None)
    area_floors = 900.0 * 4
    assert out["population"].iloc[0] <= area_floors / 10.0
    assert out["population"].iloc[0] == pytest.approx(area_floors / 35.0)


def test_floor_area_below_cap_logs_a_warning(caplog):
    b = _bld([_house(0, 0, 0, 30)])
    with caplog.at_level("WARNING"):
        pop.assign_population(b, None, m2_per_person=5.0)
    assert "exceed the density cap" in caplog.text


def test_invalid_cap_and_radius():
    b = _bld([_house(0, 0, 0, 30)])
    with pytest.raises(ValueError, match="max_density"):
        pop.assign_population(b, None, max_density_m2_per_person=0)
    with pytest.raises(ValueError, match="radius"):
        pop.assign_population(b, None, redistribute_radius_m=-1)


def test_a_building_never_exceeds_its_cap(tmp_path):
    rng = np.random.default_rng(1)
    grid = _row(rng.uniform(0, 400, 6).tolist(), tmp_path)
    rows = [
        _house(c, rng.uniform(0, 60), rng.uniform(0, 60), rng.uniform(8, 35))
        for c in range(6)
        for _ in range(4)
    ]
    out = pop.assign_population(_bld(rows), grid)
    cap = out.geometry.area / 10.0
    assert (out["population"] <= cap + 1e-9).all()


# ------------------------------------------------- determinism, conservation


def _mixed_scene(tmp_path):
    grid = _row([300.0, 20.0, 0.0, 80.0, 5.0], tmp_path)
    rows = [
        _house(0, 10, 10, 12),
        _house(0, 40, 40, 14),
        _house(0, 70, 10, 20, "garage"),
        _house(1, 10, 10, 25),
        _house(1, 50, 60, 30, "apartments", levels="3"),
        _house(2, 20, 20, 25),
        _house(3, 10, 10, 10),
        _house(3, 60, 60, 40),
        _house(4, 10, 10, 15, "warehouse"),
        _house(4, 60, 20, 22),
    ]
    return _bld(rows), grid


def _by_centroid(out):
    c = out.geometry.centroid
    return {
        (round(x, 6), round(y, 6)): round(p, 9)
        for x, y, p in zip(c.x, c.y, out["population"], strict=True)
    }


def test_output_is_deterministic_and_independent_of_row_order(tmp_path):
    b, grid = _mixed_scene(tmp_path)
    first = pop.assign_population(b, grid)
    again = pop.assign_population(b, grid)
    assert first["population"].tolist() == again["population"].tolist()
    shuffled = b.sample(frac=1.0, random_state=7).reset_index(drop=True)
    other = pop.assign_population(shuffled, grid)
    ref, got = _by_centroid(first), _by_centroid(other)
    assert ref.keys() == got.keys()
    for k in ref:
        assert got[k] == pytest.approx(ref[k], abs=1e-6)


@pytest.mark.parametrize("cap", [10.0, None])
@pytest.mark.parametrize("radius", [200.0, 60.0, None])
@pytest.mark.parametrize("use_aoi", [False, True])
@pytest.mark.parametrize("method", ["grid", "auto"])
def test_conservation_invariant(tmp_path, cap, radius, use_aoi, method):
    b, grid = _mixed_scene(tmp_path)
    aoi = box(X0 + 30, CELL_Y - 10, X0 + 430, CELL_Y + 110) if use_aoi else None
    out = pop.assign_population(
        b,
        grid,
        method=method,
        aoi=aoi,
        max_density_m2_per_person=cap,
        redistribute_radius_m=radius,
    )
    s = _check_invariant(out)
    assert (out["population"] >= 0).all()
    if use_aoi:
        assert s["total_grid_population"] < s["grid_population_unscaled"]
    if method == "grid":
        assert s["floor_area_population"] == 0.0
    if cap is not None:
        floors = pd.to_numeric(out["levels"]).fillna(1.0)
        assert (out["population"] <= out.geometry.area * floors / cap + 1e-9).all()
    assert s["assigned_population"] == pytest.approx(out["population"].sum())


# ---------------------------------------------------------------- pipeline


def test_pipeline_scales_to_the_fetched_box_and_conserves_at_sink(
    polygons, tmp_path, monkeypatch
):
    xmin, ymin, xmax, ymax = polygons.total_bounds
    grid = _grid(
        tmp_path / "g.tif",
        np.full((60, 60), 6.0, dtype="float32"),
        crs=polygons.crs,
        x0=xmin - 300,
        y0=ymax + 300,
        size=50.0,
    )
    tr = Transformer.from_crs(polygons.crs, 4326, always_xy=True)
    w, s_ = tr.transform(xmin - 20, ymin - 20)
    e, n = tr.transform(xmax + 20, ymax + 20)
    bbox = [w, s_, e, n]
    monkeypatch.setattr(
        pop, "fetch_population_grid", lambda *a, **k: (grid, {"source": "test"})
    )
    b = generate(
        Inputs(DEM, ROADS, polygons, provenance={"bbox_wgs84": bbox}), sink=SINK
    )
    prov = b.metadata["provenance"]["extra"]["population"]
    assert prov["aoi"] == pytest.approx(bbox)
    assert prov["total_grid_population"] < prov["grid_population_unscaled"]
    nodes = b.nodes
    pe = float(nodes.loc[nodes["role"] == "sink", "upstream_pe"].sum())
    blds = nodes[nodes["role"] == "building"]
    unrouted = float(blds.loc[blds["unrouted"].astype(bool), "population"].sum())
    n_sinks = int((nodes["role"] == "sink").sum())
    assert pe + unrouted == pytest.approx(
        prov["assigned_population"], abs=0.5 * n_sinks
    )
    assert float(blds["population"].sum()) == pytest.approx(prov["assigned_population"])


def test_pipeline_local_data_is_not_scaled(polygons, tmp_path):
    xmin, _, _, ymax = polygons.total_bounds
    grid = _grid(
        tmp_path / "g.tif",
        np.full((60, 60), 6.0, dtype="float32"),
        crs=polygons.crs,
        x0=xmin - 300,
        y0=ymax + 300,
        size=50.0,
    )
    b = generate(Inputs(DEM, ROADS, polygons), sink=SINK, population=grid)
    prov = b.metadata["provenance"]["extra"]["population"]
    assert prov["aoi"] is None
    assert prov["total_grid_population"] == prov["grid_population_unscaled"]


def test_pipeline_passes_cap_and_radius_options(polygons, tmp_path):
    xmin, _, _, ymax = polygons.total_bounds
    grid = _grid(
        tmp_path / "g.tif",
        np.full((60, 60), 6.0, dtype="float32"),
        crs=polygons.crs,
        x0=xmin - 300,
        y0=ymax + 300,
        size=50.0,
    )
    b = generate(
        Inputs(DEM, ROADS, polygons),
        sink=SINK,
        population=grid,
        population_options={
            "max_density_m2_per_person": 50.0,
            "redistribute_radius_m": 0,
        },
    )
    prov = b.metadata["provenance"]["extra"]["population"]
    assert prov["max_density_m2_per_person"] == 50.0
    assert prov["redistribute_radius_m"] is None


# --------------------------------------------------------------------- CLI

BASE = ["run", "--dem", "d", "--roads", "r", "--buildings", "b", "--sink", "1,2"]


def test_cli_cap_and_radius_reach_generate(monkeypatch):
    seen = {}

    def fake(inputs, **kw):
        seen.update(kw)
        raise RuntimeError("stop")

    import pysewer.pipeline as pl

    monkeypatch.setattr(pl, "generate", fake)
    args = cli.build_parser().parse_args(
        [
            *BASE,
            "--population",
            "x.tif",
            "--population-max-density",
            "15",
            "--population-radius",
            "0",
        ]
    )
    with pytest.raises(RuntimeError, match="stop"):
        cli._cmd_run(args)
    assert seen["population_options"] == {
        "max_density_m2_per_person": 15.0,
        "redistribute_radius_m": 0.0,
    }


def test_cli_no_options_gives_no_population_options():
    args = cli.build_parser().parse_args(BASE)
    assert cli._population_options(args) is None


@pytest.mark.parametrize("flag", ["--population-max-density", "--population-radius"])
@pytest.mark.parametrize("population", ["none", "floor_area", None])
def test_cli_cap_and_radius_rejected_without_a_grid(flag, population, capsys):
    argv = [*BASE, flag, "10"]
    if population is not None:
        argv += ["--population", population]
    with pytest.raises(SystemExit) as ei:
        cli.main(argv)
    assert ei.value.code == 2
    assert flag in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--population-max-density", "--population-radius"])
@pytest.mark.parametrize("population", ["ghsl", "x.tif"])
def test_cli_cap_and_radius_accepted_with_ghsl_or_raster(flag, population):
    p = cli.build_parser()
    args = p.parse_args([*BASE, "--population", population, flag, "10"])
    cli._check_run_args(p, args)


# ------------------------------------------------------------- performance


def test_performance_thousands_of_buildings_and_cells(tmp_path):
    rng = np.random.default_rng(0)
    n_side = 50  # 2500 cells of 100 m
    counts = rng.uniform(0, 120, (n_side, n_side))
    counts[rng.random((n_side, n_side)) < 0.2] = 0.0
    grid = _grid(tmp_path / "g.tif", counts)
    side = 71  # about 5000 buildings, 70 m apart
    xs, ys = np.meshgrid(np.arange(side), np.arange(side))
    geoms = [
        box(
            X0 + 5 + 70 * i,
            Y0 - 5000 + 5 + 70 * j,
            X0 + 5 + 70 * i + 18,
            Y0 - 5000 + 5 + 70 * j + 18,
        )
        for i, j in zip(xs.ravel(), ys.ravel(), strict=True)
    ]
    cls = np.where(rng.random(len(geoms)) < 0.2, "garage", "house")
    b = gpd.GeoDataFrame({"building": cls}, geometry=geoms, crs=CRS)
    t0 = time.perf_counter()
    out = pop.assign_population(b, grid, method="grid")
    elapsed = time.perf_counter() - t0
    print(f"{len(b)} buildings x {n_side**2} cells: {elapsed:.2f} s")
    s = _check_invariant(out)
    assert s["n_capped"] > 0 and s["n_received"] > 0
    assert elapsed < 30


# ------------------------------------------------ fix round: AOI, no building


def test_aoi_is_validated_without_a_grid():
    b = _bld([_house(0, 0, 0, 30)])
    for bad in [(1, 2), (10, 0, 5, 1), (0, 0, float("nan"), 1), (0, 0, 200, 1), "abcd"]:
        with pytest.raises(ValueError, match="aoi"):
            pop.assign_population(b, None, aoi=bad)
    with pytest.raises(ValueError, match="aoi"):
        pop.assign_population(b, None, aoi=box(0, 0, 1, 1).boundary)
    with pytest.raises(ValueError, match="aoi"):
        from shapely.geometry import Polygon

        pop.assign_population(b, None, aoi=Polygon())


def test_self_intersecting_aoi_polygon_is_repaired(tmp_path):
    from shapely.geometry import Polygon

    grid = _row([100.0], tmp_path)
    b = _bld([_house(0, 10, 10, 20)])
    x, y = X0, CELL_Y
    # a bow-tie: the left triangle is the only part with area on the left
    bow = Polygon([(x, y), (x + 100, y + 100), (x + 100, y), (x, y + 100)])
    assert not bow.is_valid
    out = pop.assign_population(b, grid, aoi=bow, **NO_CAP)
    s = out.attrs["population_provenance"]
    assert 0 < s["total_grid_population"] < 100.0
    _check_invariant(out)


def test_no_eligible_building_reads_the_grid(tmp_path):
    grid = _row([100.0], tmp_path)
    b = _bld([_house(0, 10, 10, 20, "garage")])
    aoi = box(X0, CELL_Y, X0 + 50, CELL_Y + 100)
    out = pop.assign_population(b, grid, aoi=aoi)
    s = out.attrs["population_provenance"]
    assert s["total_grid_population"] == pytest.approx(50.0)
    assert s["unassigned_population"] == pytest.approx(50.0)
    assert out["population"].tolist() == [0.0]
    _check_invariant(out)


# ------------------------------------------- the default options, not only old


def test_default_options_garage_only_cell_goes_to_nearest_houses(tmp_path):
    grid = _row([100.0, 1.0], tmp_path)
    b = _bld(
        [
            _house(0, 10, 10, 20, "garage"),
            _house(1, 20, 15, 30),
            _house(1, 20, 55, 30),
        ]
    )
    out = pop.assign_population(b, grid)  # cap 10, radius 200
    assert out["population"].iloc[0] == 0.0
    assert out["population"].iloc[1:].sum() == pytest.approx(101.0)
    assert out["population"].iloc[1] == pytest.approx(out["population"].iloc[2])
    s = _check_invariant(out)
    assert s["unassigned_population"] == pytest.approx(0.0, abs=1e-9)
    assert s["redistributed_population"] == pytest.approx(100.0)


def test_default_options_zero_cell_fallback_uses_floor_area(tmp_path):
    grid = _row([0.0], tmp_path)
    b = _bld([_house(0, 10, 10, 20)])
    out = pop.assign_population(b, grid, m2_per_person=40.0)
    assert out["population_method"].tolist() == ["floor_area"]
    assert out["population"].iloc[0] == pytest.approx(400.0 / 40.0)
    s = _check_invariant(out)
    assert s["floor_area_population"] == pytest.approx(10.0)
    assert s["total_grid_population"] == 0.0
