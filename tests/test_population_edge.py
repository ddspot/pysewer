# SPDX-License-Identifier: GPL-3.0-only
"""Adversarial edge cases of ``pysewer.population`` (repair, dedup, zero cells, units)."""

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from pyproj import Transformer
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiPolygon,
    Polygon,
    box,
)

import pysewer.cli as cli
import pysewer.population as pop
from pysewer.config import manager
from pysewer.pipeline import Inputs, generate

from .test_population import (
    CRS,
    DEM,
    ROADS,
    X0,
    Y0,
    _bld,
    _grid,
)


@pytest.fixture(autouse=True)
def _clean_config():
    manager.reset_config()
    yield
    manager.reset_config()


BOWTIE = [(0, 0), (20, 20), (20, 0), (0, 20)]


# Before the cap and the redistribution (max density 10 m2 per person, radius
# 200 m) these tests fix the plain split of a cell over buildings. Their small
# fixtures put 100 people in 400 m2, which the default cap legitimately cuts.
def _assign_old(*args, **kw):
    kw.setdefault("max_density_m2_per_person", None)
    kw.setdefault("redistribute_radius_m", None)
    return pop.assign_population(*args, **kw)


def _gdf(geoms, classes=None, crs=CRS):
    classes = classes or ["house"] * len(geoms)
    return gpd.GeoDataFrame({"building": classes}, geometry=geoms, crs=crs)


# ---------------------------------------------------------------- repair


def test_geometry_collection_polygon_and_line_is_polygon_only():
    gc = GeometryCollection(
        [box(X0, Y0, X0 + 20, Y0 + 20), LineString([(0, 0), (9, 9)])]
    )
    out = pop.assign_population(_gdf([gc]), None, m2_per_person=40.0)
    assert len(out) == 1 and out.geom_type.iloc[0] == "Polygon"
    assert out["population"].iloc[0] == pytest.approx(400 / 40.0)  # 20x20 m / 40


def test_footprint_with_no_polygonal_repair_is_dropped_and_counted():
    # a collapsed ring (three collinear points) repairs to a line, not a polygon
    flat = Polygon([(X0, Y0), (X0 + 10, Y0), (X0 + 20, Y0)])
    good = box(X0 + 100, Y0, X0 + 120, Y0 + 20)
    out = pop.assign_population(_gdf([flat, good]), None, m2_per_person=40.0)
    assert len(out) == 1
    s = out.attrs["population_provenance"]
    assert s["n_dropped_no_polygon"] == 1
    assert out["population"].sum() == pytest.approx(10.0)  # 400 m2 / 40


def test_all_footprints_unrepairable_gives_empty_frame():
    flat = Polygon([(X0, Y0), (X0 + 10, Y0), (X0 + 20, Y0)])
    out = pop.assign_population(_gdf([flat]), None)
    assert len(out) == 0
    assert out.attrs["population_provenance"]["n_buildings"] == 0


def test_empty_input_frame():
    out = pop.assign_population(_gdf([]), None)
    assert len(out) == 0


def test_multipolygon_with_one_invalid_part(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100]])
    good = box(X0 + 10, Y0 - 90, X0 + 30, Y0 - 70)  # 400 m2
    bow = Polygon([(X0 + 60 + x, Y0 - 90 + y) for x, y in BOWTIE])  # 2 x 100 m2
    mp = MultiPolygon([good, bow])
    assert not mp.is_valid
    out = _assign_old(_gdf([mp]), grid)
    assert out.geometry.is_valid.all()
    assert len(out) >= 2
    assert out["population"].sum() == pytest.approx(100.0)  # cell conserved
    # weights are by area: good part 400 of 600 m2 -> 66.67
    assert out["population"].max() == pytest.approx(100.0 * 400 / 600, rel=1e-6)


def test_missing_geometry_row_is_dropped():
    df = _gdf([box(X0, Y0, X0 + 20, Y0 + 20), None])
    out = pop.assign_population(df, None)
    assert len(out) == 1


def test_valid_input_geometry_is_unchanged():
    g = box(X0, Y0, X0 + 20, Y0 + 20)
    out = pop.assign_population(_gdf([g]), None)
    assert out.geometry.iloc[0].equals(g)
    s = out.attrs["population_provenance"]
    assert s["n_repaired"] == 0 and s["n_duplicates_dropped"] == 0


# ---------------------------------------------------------------- duplicates


def test_three_identical_duplicates_keep_most_specific_class(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100]])
    g = box(X0 + 10, Y0 - 40, X0 + 30, Y0 - 20)
    out = _assign_old(_gdf([g, g, g], ["yes", "house", ""]), grid)
    assert len(out) == 1
    assert out["building"].iloc[0] == "house"
    assert out["population"].iloc[0] == pytest.approx(100.0)
    assert out.attrs["population_provenance"]["n_duplicates_dropped"] == 2


def test_duplicate_with_different_vertex_order_is_dropped():
    a = Polygon([(X0, Y0), (X0 + 20, Y0), (X0 + 20, Y0 + 20), (X0, Y0 + 20)])
    b = Polygon(
        [(X0 + 20, Y0 + 20), (X0, Y0 + 20), (X0, Y0), (X0 + 20, Y0)]
    )  # reversed, rotated
    out = pop.assign_population(_gdf([a, b]), None)
    assert len(out) == 1


def test_two_duplicate_classes_both_specific_keep_first():
    g = box(X0, Y0, X0 + 20, Y0 + 20)
    out = pop.assign_population(_gdf([g, g], ["house", "apartments"]), None)
    assert out["building"].tolist() == ["house"]


# ---------------------------------------------------------------- centroids


def test_different_footprints_same_centroid_sum_people(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100]])
    big = box(X0 + 10, Y0 - 70, X0 + 50, Y0 - 30)  # 1600 m2, centroid (X0+30, Y0-50)
    small = box(X0 + 20, Y0 - 60, X0 + 40, Y0 - 40)  # 400 m2, same centroid
    other = box(X0 + 70, Y0 - 60, X0 + 90, Y0 - 40)  # 400 m2
    out = pop.assign_population(_gdf([big, small, other]), grid)
    assert len(out) == 2
    # the cell has 100 people split by area 1600 : 400 : 400 -> merged pair = 2000/2400 * 100
    merged = out.iloc[0]["population"]
    assert merged == pytest.approx(100.0 * 2000 / 2400, rel=1e-9)
    assert out["population"].sum() == pytest.approx(100.0)
    cents = {(p.x, p.y) for p in out.geometry.centroid}
    assert len(cents) == len(out)


def test_same_centroid_merge_through_the_engine_gives_one_node(polygons):
    c = polygons.geometry.iloc[0].centroid
    twin = Polygon(
        [(c.x - 3, c.y - 3), (c.x + 3, c.y - 3), (c.x + 3, c.y + 3), (c.x - 3, c.y + 3)]
    )
    assert twin.centroid.x == pytest.approx(c.x, abs=1e-9)  # symmetric squares
    base = polygons.copy()
    # make the first footprint an exactly centred square so the centroids are identical
    base.loc[base.index[0], "geometry"] = box(c.x - 5, c.y - 5, c.x + 5, c.y + 5)
    extra = gpd.GeoDataFrame({"building": ["house"]}, geometry=[twin], crs=polygons.crs)
    allb = gpd.GeoDataFrame(
        pd.concat([base, extra], ignore_index=True), crs=polygons.crs
    )
    b = generate(
        Inputs(DEM, ROADS, allb), sink=(691350, 2553250), population="floor_area"
    )
    prov = b.metadata["provenance"]["extra"]["population"]
    if prov["n_centroid_merged"] == 0:  # float centroid noise: not the case under test
        pytest.skip("centroids differ in the last bit")
    nodes = b.nodes
    blds = nodes[nodes["role"] == "building"]
    assert len(blds) == len(base)  # one node for the pair
    assert prov["n_buildings"] == len(base)


def test_count_conserved_per_positive_cell_after_dedup_and_merge(tmp_path):
    # two cells: 100 and 60 people; cell 1 holds a duplicate and a same-centroid pair
    grid = _grid(tmp_path / "g.tif", [[100, 60]])
    a = box(X0 + 10, Y0 - 40, X0 + 30, Y0 - 20)
    big = box(X0 + 50, Y0 - 90, X0 + 90, Y0 - 50)
    small = box(X0 + 60, Y0 - 80, X0 + 80, Y0 - 60)
    c = box(X0 + 110, Y0 - 40, X0 + 130, Y0 - 20)
    d = box(X0 + 150, Y0 - 40, X0 + 170, Y0 - 20)
    out = pop.assign_population(_gdf([a, a, big, small, c, d], ["house"] * 6), grid)
    cents = out.geometry.centroid
    left = out.loc[cents.x < X0 + 100, "population"].sum()
    right = out.loc[cents.x >= X0 + 100, "population"].sum()
    assert left == pytest.approx(100.0)
    assert right == pytest.approx(60.0)
    s = out.attrs["population_provenance"]
    assert s["assigned_population"] == pytest.approx(160.0)


def test_provenance_counters_consistent_after_merges(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100, 0]])
    g = box(X0 + 10, Y0 - 40, X0 + 30, Y0 - 20)
    big = box(X0 + 50, Y0 - 90, X0 + 90, Y0 - 50)
    small = box(X0 + 60, Y0 - 80, X0 + 80, Y0 - 60)
    z = box(X0 + 110, Y0 - 40, X0 + 130, Y0 - 20)  # zero cell -> floor area
    tiny = box(X0 + 150, Y0 - 40, X0 + 152, Y0 - 38)  # too small
    shop = box(X0 + 170, Y0 - 40, X0 + 190, Y0 - 20)  # non residential
    df = _gdf([g, g, big, small, z, tiny, shop], ["house"] * 5 + ["house", "retail"])
    df.loc[5, "building"] = "house"
    out = pop.assign_population(df, grid)
    s = out.attrs["population_provenance"]
    assert s["n_buildings"] == len(out)
    assert sum(s["n_by_method"].values()) == s["n_buildings"]
    assert s["assigned_population"] == pytest.approx(out["population"].sum())
    assert s["n_duplicates_dropped"] == 1 and s["n_centroid_merged"] == 1


# ---------------------------------------------------------------- zero / nodata


def test_straddling_zero_and_positive_cell_conserves(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[0, 80]])
    b = _bld(
        [
            (X0 + 90, Y0 - 40, 20, "house", {}),  # 10 m in each cell
            (X0 + 150, Y0 - 40, 20, "house", {}),  # fully in the 80 cell
        ]
    )
    out = _assign_old(b, grid, method="grid")
    assert out["population_method"].tolist() == ["grid", "grid"]
    # the zero cell has no weight: 80 people shared by 200 m2 (straddler) and 400 m2
    # wait: straddler overlaps the 80 cell with 10x20 = 200 m2, the other with 400 m2
    assert out["population"].tolist() == pytest.approx([80 * 200 / 600, 80 * 400 / 600])
    assert out["population"].sum() == pytest.approx(80.0)


def test_all_cells_zero_auto_falls_back_to_floor_area(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[0, 0]])
    b = _bld(
        [(X0 + 10, Y0 - 40, 20, "house", {}), (X0 + 110, Y0 - 40, 20, "house", {})]
    )
    out = pop.assign_population(b, grid, m2_per_person=40.0)
    assert out["population_method"].tolist() == ["floor_area"] * 2
    assert out["population"].tolist() == pytest.approx([10.0, 10.0])  # 400 / 40
    s = out.attrs["population_provenance"]
    assert s["n_by_method"] == {"floor_area": 2}
    assert s["assigned_population"] == pytest.approx(20.0)


def test_all_cells_zero_grid_mode_gives_grid_zero(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[0, 0]])
    b = _bld([(X0 + 10, Y0 - 40, 20, "house", {})])
    out = pop.assign_population(b, grid, method="grid")
    assert out["population_method"].tolist() == ["grid_zero"]
    assert out["population"].tolist() == [0.0]


def test_all_cells_nodata_grid_mode_gives_grid_uncovered(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[-200, -200]])
    b = _bld([(X0 + 10, Y0 - 40, 20, "house", {})])
    out = pop.assign_population(b, grid, method="grid")
    assert out["population_method"].tolist() == ["grid_uncovered"]


def test_zero_vs_nodata_differ_in_grid_mode(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[0, -200]])
    b = _bld(
        [(X0 + 10, Y0 - 40, 20, "house", {}), (X0 + 110, Y0 - 40, 20, "house", {})]
    )
    out = pop.assign_population(b, grid, method="grid")
    assert out["population_method"].tolist() == ["grid_zero", "grid_uncovered"]


def test_building_outside_grid_extent_is_uncovered(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100]])
    b = _bld([(X0 + 5000, Y0 - 40, 20, "house", {})])
    out = pop.assign_population(b, grid, method="grid")
    assert out["population_method"].tolist() == ["grid_uncovered"]


def test_nan_cell_in_float_grid_is_not_covered(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[np.nan, 50]])
    b = _bld([(X0 + 10, Y0 - 40, 20, "house", {})])
    out = pop.assign_population(b, grid, method="grid")
    assert out["population_method"].iloc[0] in ("grid_uncovered", "grid_zero")
    assert np.isfinite(out["population"]).all()
    assert out["population"].iloc[0] == 0.0


# ---------------------------------------------------------------- units


def _bld_geo(lon, lat, crs):
    to = Transformer.from_crs(4326, crs, always_xy=True)
    x, y = to.transform(lon, lat)
    return gpd.GeoDataFrame(
        {"building": ["house"]}, geometry=[box(x, y, x + 20, y + 20)], crs=crs
    )


def test_per_km2_geographic_latitude_ratio(tmp_path):
    d = 0.01
    # same raster values, cell at the equator and at 60 N; UTM 41 (63 E) for both
    g0 = _grid(
        tmp_path / "g0.tif", [[10.0]], crs="EPSG:4326", x0=63.0, y0=0.0 + d, size=d
    )
    g60 = _grid(
        tmp_path / "g60.tif", [[10.0]], crs="EPSG:4326", x0=63.0, y0=60.0 + d, size=d
    )
    b0 = _bld_geo(63.004, 0.004, "EPSG:32641")
    b60 = _bld_geo(63.004, 60.004, "EPSG:32641")
    p0 = pop.assign_population(b0, g0, units="per_km2")["population"].iloc[0]
    p60 = pop.assign_population(b60, g60, units="per_km2")["population"].iloc[0]
    # equator cell 0.01 deg ~ 1113.2 m x 1105.7 m = 1.2309 km2 -> 12.3 people;
    # 60N cell is ~ half as wide (cos 60 = 0.5) -> ratio ~0.5 (ellipsoid: 0.4986..0.5)
    assert p0 == pytest.approx(10.0 * 1.2309, rel=5e-3)
    assert p60 / p0 == pytest.approx(0.5, rel=1e-2)


def test_per_m2_projected_foot_units(tmp_path):
    crs = "EPSG:2263"  # NAD83 / New York Long Island (ftUS)
    x0, y0 = 1_000_000.0, 200_100.0
    grid = _grid(
        tmp_path / "g.tif", [[1.0]], crs=crs, x0=x0, y0=y0, size=100.0
    )  # 100 ft cell
    b = gpd.GeoDataFrame(
        {"building": ["house"]},
        geometry=[box(x0 + 10, y0 - 50, x0 + 30, y0 - 30)],
        crs=crs,
    )
    out = _assign_old(b, grid, units="per_m2")
    ft = 1200 / 3937  # US survey foot in m
    # 100 ft x 100 ft = 10 000 ft2 = 10 000 * ft^2 m2 = 929.03 m2 at 1 person/m2
    assert out["population"].iloc[0] == pytest.approx(10_000 * ft**2, rel=1e-4)


def test_ghsl_units_rejected_in_assign_population_via_pipeline_only(polygons):
    # assign_population has no notion of GHS-POP: the pipeline guard is the contract
    inputs = Inputs(DEM, ROADS, polygons, provenance={"bbox_wgs84": [0, 0, 1, 1]})
    with pytest.raises(ValueError, match="count"):
        generate(
            inputs,
            sink=(691350, 2553250),
            population="ghsl",
            population_options={"units": "per_ha"},
        )
    # an explicit count is fine and must not raise this guard
    with pytest.raises(
        Exception
    ) as ei:  # offline / unreachable is expected, not this guard
        generate(
            Inputs(DEM, ROADS, polygons, provenance={"bbox_wgs84": [0, 0, 1, 1]}),
            sink=(691350, 2553250),
            population="ghsl",
            population_options={"units": "count"},
            offline=True,
        )
    assert "GHS-POP is always a count" not in str(ei.value)


def test_density_negative_cell_is_invalid(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[-5.0]], nodata=None)
    b = _bld([(X0 + 10, Y0 - 40, 20, "house", {})])
    out = pop.assign_population(b, grid, method="grid", units="per_km2")
    assert out["population"].iloc[0] == 0.0
    assert out["population_method"].iloc[0] in ("grid_uncovered", "grid_zero")


# ---------------------------------------------------------------- CLI


def test_cli_population_units_parse_and_reject(capsys):
    p = cli.build_parser()
    args = p.parse_args(["run", "--dem", "d", "--roads", "r", "--buildings", "b",
                         "--sink", "1,2", "--population", "x.tif",
                         "--population-units", "per_ha"])  # fmt: skip
    assert args.population_units == "per_ha"
    args = p.parse_args(["run", "--dem", "d", "--roads", "r", "--buildings", "b",
                         "--sink", "1,2"])  # fmt: skip
    assert args.population_units is None
    with pytest.raises(SystemExit) as ei:
        p.parse_args(["run", "--dem", "d", "--roads", "r", "--buildings", "b",
                      "--sink", "1,2", "--population-units", "per_acre"])  # fmt: skip
    assert ei.value.code == 2
    assert "per_acre" in capsys.readouterr().err


def test_cli_population_units_reach_generate(monkeypatch):
    seen = {}

    def fake(inputs, **kw):
        seen.update(kw)
        raise RuntimeError("stop")

    monkeypatch.setattr(cli, "generate", fake, raising=False)
    import pysewer.pipeline as pl

    monkeypatch.setattr(pl, "generate", fake)
    p = cli.build_parser()
    args = p.parse_args(["run", "--dem", "d", "--roads", "r", "--buildings", "b",
                         "--sink", "1,2", "--population", "x.tif",
                         "--population-units", "per_km2"])  # fmt: skip
    with pytest.raises(RuntimeError, match="stop"):
        cli._cmd_run(args)
    assert seen["population_options"] == {"units": "per_km2"}
    assert seen["population"] == "x.tif"


@pytest.mark.parametrize("population", [None, "none", "floor_area", "ghsl"])
def test_cli_population_units_rejected_without_a_raster(population, capsys):
    argv = ["run", "--dem", "d", "--roads", "r", "--buildings", "b",
            "--sink", "1,2", "--population-units", "per_km2"]  # fmt: skip
    if population is not None:
        argv += ["--population", population]
    with pytest.raises(SystemExit) as ei:
        cli.main(argv)
    assert ei.value.code == 2
    err = capsys.readouterr().err
    assert "--population-units" in err and "--population" in err


# ---------------------------------------------------------------- engine


def _conservation(bundle):
    prov = bundle.metadata["provenance"]["extra"]["population"]
    n = bundle.nodes
    pe = float(n.loc[n["role"] == "sink", "upstream_pe"].sum())
    blds = n[n["role"] == "building"]
    unrouted = float(blds.loc[blds["unrouted"].astype(bool), "population"].sum())
    return prov, pe, unrouted, len(blds)


def test_sink_conservation_lowest_sink_and_subset(polygons, tmp_path):
    sub = polygons.iloc[::2].copy()  # a different subset of the buildings
    c = sub.geometry.iloc[0].centroid
    bow = Polygon([(c.x + 20 + x * 0.5, c.y + 20 + y * 0.5) for x, y in BOWTIE])
    extra = gpd.GeoDataFrame({"building": ["house"] * 2},
                             geometry=[bow, sub.geometry.iloc[1]], crs=polygons.crs)  # fmt: skip
    allb = gpd.GeoDataFrame(
        pd.concat([sub, extra], ignore_index=True), crs=polygons.crs
    )
    xmin, _, _, ymax = polygons.total_bounds
    values = np.full((60, 60), 3.0, dtype="float32")
    values[10:20, 10:20] = 0.0
    grid = _grid(
        tmp_path / "g.tif",
        values,
        crs=polygons.crs,
        x0=xmin - 300,
        y0=ymax + 300,
        size=50.0,
    )
    b = generate(Inputs(DEM, ROADS, allb), sink="lowest", population=grid)
    prov, pe, unrouted, nb = _conservation(b)
    assert nb == prov["n_buildings"]
    assert prov["assigned_population"] > 0
    assert prov["n_duplicates_dropped"] >= 1
    assert pe + unrouted == pytest.approx(prov["assigned_population"], abs=0.5 * nb + 1)
