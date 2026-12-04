# SPDX-License-Identifier: GPL-3.0-only
"""Adversarial cases for the AOI scaling, the density cap and the redistribution."""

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
CELL_Y = Y0 - 100  # lower edge of a one-row grid
CY = CELL_Y + 50  # y of the cell centres
BASE = ["run", "--dem", "d", "--roads", "r", "--buildings", "b", "--sink", "1,2"]


@pytest.fixture(autouse=True)
def _clean_config():
    manager.reset_config()
    yield
    manager.reset_config()


def _row(counts, tmp_path, name="g.tif", nodata=-200.0):
    return _grid(tmp_path / name, np.array([counts], dtype="float32"), nodata=nodata)


def _h(col, dx, dy, w, cls="house", **extra):
    """Square of width ``w``; ``dx, dy`` from the lower left corner of cell ``col``."""
    return (X0 + 100 * col + dx, CELL_Y + dy, w, cls, extra)


def _inv(out):
    s = out.attrs["population_provenance"]
    lhs = (
        out["population"].sum()
        - s["floor_area_population"]
        + s["unassigned_population"]
    )
    assert lhs == pytest.approx(s["total_grid_population"], rel=1e-9, abs=1e-9)
    return s


# ------------------------------------------------------------------- AOI


def test_aoi_disjoint_from_all_cells_scales_everything_to_zero(tmp_path):
    grid = _row([100.0, 50.0], tmp_path)
    b = _bld([_h(0, 10, 10, 20), _h(1, 10, 10, 20)])
    far = box(X0 + 5000, CELL_Y, X0 + 5100, CELL_Y + 100)
    out = pop.assign_population(b, grid, aoi=far, method="grid")
    s = out.attrs["population_provenance"]
    assert out["population"].tolist() == [0.0, 0.0]
    assert s["total_grid_population"] == 0.0
    assert s["unassigned_population"] == 0.0
    assert s["grid_population_unscaled"] == pytest.approx(150.0)  # 100 + 50
    assert s["redistributed_population"] == 0.0


def test_aoi_covering_the_whole_grid_changes_nothing(tmp_path):
    grid = _row([100.0, 50.0], tmp_path)
    b = _bld([_h(0, 10, 10, 20), _h(1, 10, 10, 20)])
    big = box(X0 - 10, CELL_Y - 10, X0 + 210, CELL_Y + 110)
    a = pop.assign_population(b, grid, aoi=big, **NO_CAP)
    n = pop.assign_population(b, grid, **NO_CAP)
    assert a["population"].tolist() == pytest.approx([100.0, 50.0])
    assert a["population"].tolist() == pytest.approx(n["population"].tolist())
    s = a.attrs["population_provenance"]
    assert s["total_grid_population"] == pytest.approx(s["grid_population_unscaled"])


def test_aoi_with_a_hole_removes_the_hole_share(tmp_path):
    grid = _row([100.0], tmp_path)
    b = _bld([_h(0, 10, 10, 20)])
    hole = box(X0 + 40, CELL_Y + 25, X0 + 60, CELL_Y + 75)  # 20 x 50 = 1000 m2
    aoi = box(X0 - 50, CELL_Y - 50, X0 + 150, CELL_Y + 150).difference(hole)
    assert len(aoi.interiors) == 1
    out = pop.assign_population(b, grid, aoi=aoi, **NO_CAP)
    # (10 000 - 1000) / 10 000 * 100 people
    assert out["population"].iloc[0] == pytest.approx(90.0)
    assert out.attrs["population_provenance"]["total_grid_population"] == pytest.approx(
        90.0
    )


def test_aoi_with_geographic_grid(tmp_path):
    # one 0.01 degree cell on the central meridian of UTM 33N, buildings in UTM
    lon0, lat0, d = 15.0, 45.0, 0.01
    grid = _grid(
        tmp_path / "geo.tif",
        [[100.0]],
        crs="EPSG:4326",
        x0=lon0,
        y0=lat0 + d,
        size=d,
    )
    to_utm = Transformer.from_crs(4326, CRS, always_xy=True)
    cx, cy = to_utm.transform(lon0 + d / 2, lat0 + d / 2)
    b = _bld([(cx - 10, cy - 10, 20, "house", {})])
    half = (lon0 - 0.1, lat0 - 0.1, lon0 + d / 2, lat0 + 0.1)  # west half
    out = pop.assign_population(b, grid, aoi=half, **NO_CAP)
    # half of the cell by longitude: 50 people (UTM skew is far below 0.5 %)
    assert out["population"].iloc[0] == pytest.approx(50.0, rel=5e-3)
    assert out.attrs["population_provenance"]["grid_population_unscaled"] == (
        pytest.approx(100.0)
    )


def test_nan_and_nodata_cells_next_to_a_cut_cell(tmp_path):
    grid = _row([100.0, -200.0, np.nan], tmp_path)
    b = _bld([_h(0, 10, 10, 20), _h(1, 10, 10, 20), _h(2, 10, 10, 20)])
    aoi = box(X0, CELL_Y, X0 + 50, CELL_Y + 100)
    out = pop.assign_population(b, grid, aoi=aoi, method="grid", **NO_CAP)
    assert np.isfinite(out["population"]).all()
    assert out["population"].tolist() == pytest.approx([50.0, 0.0, 0.0])
    s = _inv(out)
    assert s["total_grid_population"] == pytest.approx(50.0)
    assert out["population_method"].tolist()[1:] == ["grid_uncovered"] * 2


# ------------------------------------------------------------------- cap


def test_cap_exactly_equal_to_share_has_no_excess(tmp_path):
    grid = _row([40.0], tmp_path)
    b = _bld([_h(0, 10, 10, 20)])  # 400 m2 / 10 = 40 people of room
    out = pop.assign_population(b, grid)
    s = out.attrs["population_provenance"]
    assert out["population"].iloc[0] == pytest.approx(40.0)
    assert s["n_capped"] == 0
    assert s["capped_population"] == 0.0
    assert s["redistributed_population"] == 0.0
    assert s["unassigned_population"] == pytest.approx(0.0)


def test_a_building_at_its_cap_receives_nothing(tmp_path):
    grid = _row([100.0, 40.0, 0.0], tmp_path)
    b = _bld([_h(0, 10, 10, 20), _h(1, 10, 10, 20), _h(2, 10, 10, 20)])
    out = pop.assign_population(b, grid, method="grid")
    # A: 100 -> 40 kept, 60 excess. B holds 40 = cap, so it takes nothing.
    # C (cell 2, 0 people, room 400/10 = 40) takes 40, so 20 stay unassigned.
    assert out["population"].tolist() == pytest.approx([40.0, 40.0, 40.0])
    assert out["population_redistributed"].tolist() == pytest.approx([0, 0, 40.0])
    s = _inv(out)
    assert s["unassigned_population"] == pytest.approx(20.0)
    assert s["capped_population"] == pytest.approx(60.0)
    assert s["n_capped"] == 1 and s["n_received"] == 1


def test_very_large_pool_against_tiny_room_leaves_exact_remainder(tmp_path):
    grid = _row([10_000.0, 0.0], tmp_path)
    b = _bld([_h(0, 40, 40, 20, "garage"), _h(1, 10, 10, 10)])  # room 100/10 = 10
    out = pop.assign_population(b, grid, method="grid")
    s = out.attrs["population_provenance"]
    assert out["population"].tolist() == pytest.approx([0.0, 10.0])
    assert s["redistributed_population"] == pytest.approx(10.0)
    assert s["unassigned_population"] == pytest.approx(9_990.0)  # 10 000 - 10


def test_no_cap_with_radius_gives_a_receiver_all_the_pool(tmp_path):
    grid = _row([100.0, 0.0], tmp_path)
    b = _bld([_h(0, 40, 40, 20, "garage"), _h(1, 10, 10, 10)])
    out = pop.assign_population(b, grid, method="grid", **NO_CAP)
    assert out["population"].tolist() == pytest.approx([0.0, 100.0])
    s = _inv(out)
    assert s["unassigned_population"] == pytest.approx(0.0)
    assert s["n_capped"] == 0


# ------------------------------------------------------- radius boundary


def _boundary_scene(tmp_path, gap):
    """Pool of cell 0 (centre x = X0 + 50); a house whose footprint is ``gap`` away."""
    grid = _row([100.0, 0.0, 0.0], tmp_path)
    b = _bld(
        [
            _h(0, 40, 40, 20, "garage"),
            (X0 + 50 + gap, CY - 10, 20, "house", {}),
        ]
    )
    return b, grid


def test_receiver_exactly_at_the_radius_is_included(tmp_path):
    # the code uses dwithin: distance <= radius counts
    b, grid = _boundary_scene(tmp_path, 200.0)
    out = pop.assign_population(
        b, grid, method="grid", redistribute_radius_m=200.0, **NO_CAP
    )
    assert out["population"].tolist() == pytest.approx([0.0, 100.0])


def test_receiver_just_beyond_the_radius_is_excluded(tmp_path):
    b, grid = _boundary_scene(tmp_path, 200.5)
    out = pop.assign_population(
        b, grid, method="grid", redistribute_radius_m=200.0, **NO_CAP
    )
    assert out["population"].tolist() == pytest.approx([0.0, 0.0])
    assert out.attrs["population_provenance"]["unassigned_population"] == pytest.approx(
        100.0
    )


# ---------------------------------------------------------- water filling


def _fill_scene(tmp_path):
    # cell 0 holds the pool: only a garage (centre x = X0 + 50, y = CY).
    # R1 10 m wide at 50 m (ring 2), R2 20 m at 65 m (ring 2), R3 20 m at 130 m
    # (ring 5). Rooms at cap 10: R1 10, R2 40, R3 40; weights 100, 400, 400.
    return _bld(
        [
            _h(0, 40, 40, 20, "garage"),
            _h(1, 0, 45, 10),
            _h(1, 15, 40, 20),
            _h(1, 80, 40, 20),
        ]
    )


@pytest.mark.parametrize(
    ("pool", "expected", "left"),
    [
        # ring 2 share 100: R1 20 >= room 10 -> 10; rest 90 to R2 (room 40) -> 40;
        # 50 left to ring 5: R3 40; 10 left
        (100.0, [0, 10, 40, 40], 10.0),
        # 30: R1 share 30*100/500 = 6 < 10 and R2 24 < 40: plain weight split
        (30.0, [0, 6, 24, 0], 0.0),
        # 45: R1 share 9 < 10, R2 36 < 40: still plain split
        (45.0, [0, 9, 36, 0], 0.0),
        # 55: R1 share 11 >= 10 -> 10; 45 to R2, room 40 -> 40; 5 to ring 5: R3 5
        (55.0, [0, 10, 40, 5], 0.0),
    ],
)
def test_waterfill_spills_within_the_ring_then_to_the_next_ring(
    tmp_path, pool, expected, left
):
    grid = _row([pool, 0.0], tmp_path)
    out = pop.assign_population(_fill_scene(tmp_path), grid, method="grid")
    assert out["population"].tolist() == pytest.approx(expected)
    s = _inv(out)
    assert s["unassigned_population"] == pytest.approx(left)
    assert out["population_redistributed"].tolist() == pytest.approx(expected)


# ----------------------------------------------------- competing pools


def _compete_scene(tmp_path):
    grid = _row([30.0, 30.0, 0.0], tmp_path)
    b = _bld(
        [
            _h(0, 40, 40, 20, "garage"),
            _h(1, 40, 40, 20, "garage"),
            _h(2, 40, 40, 20),  # room 40
        ]
    )
    return b, grid


def test_two_pools_competing_for_one_receiver_fill_it_exactly(tmp_path):
    b, grid = _compete_scene(tmp_path)
    out = pop.assign_population(b, grid, method="grid")
    s = _inv(out)
    # 30 + 30 = 60 people, room 40: 40 placed, 20 left
    assert out["population"].iloc[2] == pytest.approx(40.0)
    assert s["redistributed_population"] == pytest.approx(40.0)
    assert s["unassigned_population"] == pytest.approx(20.0)


def test_competing_pools_do_not_depend_on_row_order(tmp_path):
    b, grid = _compete_scene(tmp_path)
    ref = pop.assign_population(b, grid, method="grid")
    for seed in range(5):
        sh = b.sample(frac=1.0, random_state=seed).reset_index(drop=True)
        got = pop.assign_population(sh, grid, method="grid")
        key = lambda o: sorted(  # noqa: E731
            zip(o.geometry.centroid.x.round(6), o["population"].round(9), strict=True)
        )
        assert key(got) == key(ref)


def test_competing_pools_two_receivers_follow_raster_order(tmp_path):
    # Cell 0 and cell 1 pool 30 each. R_a (room 40) is 60 m from cell 0 and
    # 40 m from cell 1: both pools reach it in different rings, and cell 0 is
    # handled first (raster order) and takes ring-first access to R_a.
    grid = _row([30.0, 30.0, 0.0], tmp_path)
    b = _bld(
        [
            _h(0, 40, 40, 20, "garage"),
            _h(1, 40, 40, 20, "garage"),
            _h(2, 0, 40, 20),  # x 200..220: 150 m from cell 0, 50 m from cell 1
        ]
    )
    out = pop.assign_population(b, grid, method="grid")
    # one receiver of room 40 takes 40 of the 60 people whichever cell is first
    assert out["population"].iloc[2] == pytest.approx(40.0)
    assert out.attrs["population_provenance"]["unassigned_population"] == pytest.approx(
        20.0
    )


# ------------------------------------------------------ centroid merge


def test_centroid_merge_sums_redistributed_and_keeps_total(tmp_path):
    # A (20 m, room 40) and B (10 m, room 10) share a centroid; they sit in cell 1
    # (0 people) and take the pool 100 of cell 0 in the same ring:
    # A share 80 -> room 40, B share 20 -> room 10; 50 left unassigned.
    grid = _row([100.0, 0.0], tmp_path)
    b = _bld(
        [
            _h(0, 40, 40, 20, "garage"),
            _h(1, 30, 40, 20),  # x 130..150, y CELL_Y+40..60
            _h(1, 35, 45, 10),  # concentric
        ]
    )
    out = pop.assign_population(b, grid, method="grid")
    s = out.attrs["population_provenance"]
    assert s["n_centroid_merged"] == 1
    assert len(out) == 2
    merged = out.iloc[1]
    assert merged["population"] == pytest.approx(50.0)  # 40 + 10
    assert merged["population_redistributed"] == pytest.approx(50.0)  # 40 + 10
    assert out["population_redistributed"].sum() == pytest.approx(
        s["redistributed_population"]
    )
    _inv(out)
    # the merged node holds the people of both members: at most both caps (50)
    assert merged["population"] <= 40.0 + 10.0 + 1e-9


# --------------------------------------------------------- provenance


def test_provenance_counters_add_up(tmp_path):
    grid = _row([300.0, 20.0, 0.0, 80.0], tmp_path)
    b = _bld(
        [
            _h(0, 10, 10, 12),
            _h(0, 40, 40, 14),
            _h(0, 70, 10, 20, "garage"),
            _h(1, 10, 10, 25),
            _h(2, 20, 20, 25),
            _h(3, 10, 10, 10),
            _h(3, 60, 60, 40, "warehouse"),
            _h(3, 20, 20, 3),  # too small
        ]
    )
    out = pop.assign_population(b, grid)
    s = out.attrs["population_provenance"]
    assert s["n_buildings"] == len(out) == sum(s["n_by_method"].values())
    assert s["n_residential"] + s["n_non_residential"] + s["n_too_small"] == len(out)
    assert 0 <= s["n_received"] <= s["n_residential"]
    assert s["n_received"] == int((out["population_redistributed"] > 0).sum())
    assert out["population_redistributed"].sum() == pytest.approx(
        s["redistributed_population"]
    )
    _inv(out)


# ------------------------------------------------------- property loop


@pytest.mark.parametrize("seed", range(50))
def test_conservation_invariant_random_scenes(tmp_path, seed):
    rng = np.random.default_rng(seed)
    ncol, nrow = int(rng.integers(1, 5)), int(rng.integers(1, 4))
    vals = rng.integers(0, 400, size=(nrow, ncol)).astype("float32")
    vals[rng.random((nrow, ncol)) < 0.2] = -200.0  # nodata
    grid = _grid(tmp_path / "g.tif", vals)
    classes = ["house", "apartments", "garage", "warehouse", "yes"]
    rows = []
    for _ in range(int(rng.integers(1, 12))):
        w = float(rng.uniform(4, 40))
        x = X0 + float(rng.uniform(-30, ncol * 100 - 5))
        y = Y0 - nrow * 100 + float(rng.uniform(-30, nrow * 100 - 5))
        extra = {"levels": str(int(rng.integers(1, 5)))} if rng.random() < 0.4 else {}
        rows.append((x, y, w, classes[int(rng.integers(0, 5))], extra))
    b = _bld(rows)
    use_aoi = rng.random() < 0.5
    aoi = (
        box(
            X0 + float(rng.uniform(0, 100)),
            Y0 - nrow * 100 + float(rng.uniform(0, 100)),
            X0 + ncol * 100 - float(rng.uniform(0, 100)) + 100,
            Y0 + 20,
        )
        if use_aoi
        else None
    )
    cap = [None, 10.0, 25.0][int(rng.integers(0, 3))]
    radius = [None, 0.0, 40.0, 200.0][int(rng.integers(0, 4))]
    method = ["grid", "auto"][int(rng.integers(0, 2))]
    out = pop.assign_population(
        b,
        grid,
        method=method,
        aoi=aoi,
        max_density_m2_per_person=cap,
        redistribute_radius_m=radius,
        m2_per_person=30.0,
    )
    if out.empty:
        return
    s = out.attrs["population_provenance"]
    if not (out["population_method"] == "grid").any() and s["n_residential"] == 0:
        # no eligible building: the grid is read, everyone is unassigned
        assert (out["population"] == 0).all()
        assert s["unassigned_population"] == pytest.approx(s["total_grid_population"])
    s = _inv(out)
    assert np.isfinite(out["population"]).all() and (out["population"] >= 0).all()
    assert s["unassigned_population"] >= 0
    assert s["n_buildings"] == sum(s["n_by_method"].values())
    assert s["n_received"] <= s["n_residential"]
    if cap is not None:
        lv = (
            pd.to_numeric(out["levels"], errors="coerce").fillna(1.0)
            if "levels" in out
            else 1.0
        )
        grid_b = out["population_method"] == "grid"
        room = out.geometry.area * lv / cap
        assert (out.loc[grid_b, "population"] <= room[grid_b] + 1e-7).all()


# ------------------------------------------------------------------ CLI


def _opts(extra):
    return cli._population_options(
        cli.build_parser().parse_args([*BASE, "--population", "x.tif", *extra])
    )


def test_cli_max_density_zero_switches_the_cap_off():
    assert _opts(["--population-max-density", "0"]) == {
        "max_density_m2_per_person": None
    }


def test_cli_radius_zero_is_passed_as_zero():
    assert _opts(["--population-radius", "0"]) == {"redistribute_radius_m": 0.0}


def test_cli_zero_values_pass_the_argument_check():
    p = cli.build_parser()
    args = p.parse_args(
        [
            *BASE,
            "--population",
            "ghsl",
            "--population-max-density",
            "0",
            "--population-radius",
            "0",
        ]
    )
    cli._check_run_args(p, args)


@pytest.mark.parametrize("flag", ["--population-max-density", "--population-radius"])
def test_cli_non_numeric_value_is_rejected(flag, capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main([*BASE, "--population", "x.tif", flag, "abc"])
    assert ei.value.code == 2
    assert flag in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--population-max-density", "--population-radius"])
def test_cli_negative_value_is_rejected(flag, capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main([*BASE, "--population", "x.tif", flag, "-1"])
    assert ei.value.code == 2


def test_cli_bbox_alone_allows_the_options():
    p = cli.build_parser()
    args = p.parse_args(
        ["run", "--bbox", "1,2,3,4", "--sink", "1,2", "--population-radius", "50"]
    )
    cli._check_run_args(p, args)


# ------------------------------------------------------------- pipeline


def test_pipeline_bbox_provenance_people_at_sink_equal_population(
    polygons, tmp_path, monkeypatch
):
    xmin, ymin, xmax, ymax = polygons.total_bounds
    # 40 people per 50 m cell on 100 m2 buildings: the cap (10 m2/person) and the
    # redistribution both matter
    grid = _grid(
        tmp_path / "g.tif",
        np.full((60, 60), 40.0, dtype="float32"),
        crs=polygons.crs,
        x0=xmin - 300,
        y0=ymax + 300,
        size=50.0,
    )
    tr = Transformer.from_crs(polygons.crs, 4326, always_xy=True)
    w, s_ = tr.transform(xmin - 20, ymin - 20)
    e, n = tr.transform(xmax + 20, ymax + 20)
    monkeypatch.setattr(
        pop, "fetch_population_grid", lambda *a, **k: (grid, {"source": "test"})
    )
    b = generate(
        Inputs(DEM, ROADS, polygons, provenance={"bbox_wgs84": [w, s_, e, n]}),
        sink=SINK,
    )
    nodes = b.nodes
    blds = nodes[nodes["role"] == "building"]
    total = float(blds["population"].sum())
    pe = float(nodes.loc[nodes["role"] == "sink", "upstream_pe"].sum())
    unrouted = float(blds.loc[blds["unrouted"].astype(bool), "population"].sum())
    prov = b.metadata["provenance"]["extra"]["population"]
    assert prov["n_capped"] > 0
    assert prov["aoi"] == pytest.approx([w, s_, e, n])
    assert total == pytest.approx(prov["assigned_population"])
    assert blds["population"].max() <= 10.0 + 1e-6  # 100 m2 / 10
    assert pe + unrouted == pytest.approx(total, abs=0.5)
    if unrouted == 0:
        assert pe == pytest.approx(total, abs=0.5)
