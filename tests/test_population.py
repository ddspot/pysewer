# SPDX-License-Identifier: GPL-3.0-only
"""``pysewer.population``: building inhabitants from a grid, use and floor area."""

import subprocess
import sys
import urllib.error
import zipfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from pyproj import Transformer
from rasterio.transform import from_origin
from shapely.geometry import MultiPolygon, box

import pysewer.population as pop
from pysewer.config import manager
from pysewer.pipeline import Inputs, generate
from pysewer.sources import FetchError, OfflineCacheMissError

DATA = Path(__file__).parent / "test_data"
CRS = "EPSG:32633"
X0, Y0 = 500_000.0, 5_000_000.0  # top-left corner of the synthetic grids


def _grid(path, values, crs=CRS, x0=X0, y0=Y0, size=100.0, nodata=-200.0):
    values = np.asarray(values, dtype="float32")
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=values.shape[0],
        width=values.shape[1],
        count=1,
        dtype="float32",
        crs=crs,
        transform=from_origin(x0, y0, size, size),
        nodata=nodata,
    ) as ds:
        ds.write(values, 1)
    return path


def _bld(rows, crs=CRS):
    """Buildings as ``(x, y, width, building, extra)`` squares, ``x, y`` = lower left."""
    geoms, cls, extra = [], [], []
    for x, y, w, c, e in rows:
        geoms.append(box(x, y, x + w, y + w))
        cls.append(c)
        extra.append(e)
    df = gpd.GeoDataFrame({"building": cls}, geometry=geoms, crs=crs)
    for k in {k for e in extra for k in e}:
        df[k] = [e.get(k) for e in extra]
    return df


@pytest.fixture(autouse=True)
def _clean_config():
    manager.reset_config()
    yield
    manager.reset_config()


# --------------------------------------------------------------------------
# tile maths
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "lon, lat, row, col",
    [
        (12.305, 51.313, 3, 19),  # Leipzig
        (44.51, 40.18, 5, 22),  # Yerevan
        (-70.65, -33.45, 14, 12),  # Santiago
        (35.93, 31.95, 6, 22),  # Amman
    ],
)
def test_tile_row_col_of_known_places(lon, lat, row, col):
    # row and col checked against the GeoTIFF headers of the real tiles
    x, y = Transformer.from_crs(4326, "ESRI:54009", always_xy=True).transform(lon, lat)
    assert pop.ghsl_tiles_for_bounds((x, y, x, y)) == [(row, col)]


def test_tile_name_and_two_tile_box():
    assert (
        pop.ghsl_tile_name(3, 19) == "GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0_R3_C19"
    )
    # the edge between C19 and C20 lies at x = 959 000 m
    tiles = pop.ghsl_tiles_for_bounds((958_900, 6_010_000, 959_100, 6_010_100))
    assert tiles == [(3, 19), (3, 20)]
    # a box ending exactly on a tile edge stays in one tile
    assert pop.ghsl_tiles_for_bounds((958_000, 6_001_000, 959_000, 6_002_000)) == [
        (3, 19)
    ]
    with pytest.raises(ValueError):
        pop.ghsl_tiles_for_bounds((-19_000_000, 0, -18_900_000, 100))


# --------------------------------------------------------------------------
# building use
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value, residential",
    [
        ("house", True),
        ("apartments", True),
        ("detached", True),
        ("terrace", True),
        ("residential", True),
        ("yes", True),
        ("", True),
        (None, True),
        (float("nan"), True),
        ("warehouse", False),
        ("Garage", False),
        ("garages", False),
        ("industrial", False),
        ("church", False),
        ("school", False),
        ("shed;house", True),
        ("shed;roof", False),
    ],
)
def test_classify_building(value, residential):
    assert pop.classify_building(value) is residential


# --------------------------------------------------------------------------
# assign_population
# --------------------------------------------------------------------------


def test_grid_conserves_cell_counts(tmp_path):
    # 2 x 2 cells of 100 m; cell (0,0) = 100, (0,1) = 50, (1,0) = 0, (1,1) = 30
    grid = _grid(tmp_path / "g.tif", [[100, 50], [0, 30]])
    b = _bld(
        [
            (X0 + 10, Y0 - 40, 20, "house", {}),  # cell (0,0)
            (X0 + 50, Y0 - 40, 20, "house", {}),  # cell (0,0), same size
            (X0 + 110, Y0 - 40, 20, "house", {}),  # cell (0,1)
            (X0 + 110, Y0 - 160, 20, "house", {}),  # cell (1,1)
        ]
    )
    out = pop.assign_population(b, grid)
    assert out["population"].tolist() == pytest.approx([50, 50, 50, 30])
    assert set(out["population_method"]) == {"grid"}
    s = out.attrs["population_provenance"]
    assert s["total_grid_population"] == pytest.approx(180)
    assert s["assigned_population"] == pytest.approx(180)
    assert s["unassigned_population"] == pytest.approx(0)
    assert out.crs == b.crs


def test_building_split_over_two_cells_conserves(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100, 300]])
    # 40 m square over the cell edge x = X0 + 100: 10 m left, 30 m right
    b = _bld([(X0 + 90, Y0 - 50, 40, "house", {})])
    out = pop.assign_population(b, grid)
    assert out["population"].iloc[0] == pytest.approx(400)


def test_unassigned_population_is_reported(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100, 70]])
    # the only building is in cell 0; cell 1 has people but no residential building
    b = _bld(
        [
            (X0 + 10, Y0 - 40, 20, "house", {}),
            (X0 + 110, Y0 - 40, 20, "warehouse", {}),
        ]
    )
    out = pop.assign_population(b, grid)
    assert out["population"].tolist() == pytest.approx([100, 0])
    s = out.attrs["population_provenance"]
    assert s["total_grid_population"] == pytest.approx(170)
    assert s["assigned_population"] == pytest.approx(100)
    assert s["unassigned_population"] == pytest.approx(70)
    assert out["population_method"].tolist() == ["grid", "non_residential"]


def test_residential_filter_and_small_buildings(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[90]])
    b = _bld(
        [
            (X0 + 10, Y0 - 90, 20, "house", {}),
            (X0 + 40, Y0 - 90, 20, "garage", {}),
            (X0 + 70, Y0 - 90, 3, "house", {}),  # 9 m2 < 25 m2
            (X0 + 10, Y0 - 50, 20, "yes", {}),
        ]
    )
    out = pop.assign_population(b, grid)
    assert out["population"].tolist() == pytest.approx([45, 0, 0, 45])
    assert out["population_method"].tolist() == [
        "grid",
        "non_residential",
        "too_small",
        "grid",
    ]
    s = out.attrs["population_provenance"]
    assert (s["n_residential"], s["n_non_residential"], s["n_too_small"]) == (2, 1, 1)
    # without the filter every building counts
    out2 = pop.assign_population(b, grid, residential_filter=False)
    assert out2["population"].sum() == pytest.approx(90)
    assert (out2["population"] > 0).all()


def test_floors_weight_the_split(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100]])
    b = _bld(
        [
            (X0 + 10, Y0 - 40, 20, "apartments", {"levels": "3", "height": None}),
            (X0 + 50, Y0 - 40, 20, "house", {"levels": None, "height": 3.0}),
            (X0 + 10, Y0 - 90, 20, "house", {"levels": None, "height": None}),
        ]
    )
    # floors 3, round(3.0 / 3.0) = 1, default 1 -> shares 3:1:1
    out = pop.assign_population(b, grid)
    assert out["population"].tolist() == pytest.approx([60, 20, 20])


def test_floors_from_height_and_num_floors():
    b = _bld(
        [
            (0, 0, 10, "house", {"height": 12.0, "num_floors": None}),
            (20, 0, 10, "house", {"height": 12.0, "num_floors": 2.0}),
            (40, 0, 10, "house", {"height": 1.0, "num_floors": None}),
        ]
    )
    out = pop.assign_population(b, None, m2_per_person=10.0)
    # floors 4 (from height), 2 (num_floors wins), 1 (minimum)
    assert out["population"].tolist() == pytest.approx([40, 20, 10])


def test_floor_area_fallback_without_grid():
    b = _bld(
        [
            (0, 0, 10, "house", {"levels": "2"}),
            (20, 0, 10, "warehouse", {}),
            (40, 0, 4, "house", {}),
        ]
    )
    out = pop.assign_population(b, m2_per_person=25.0)
    assert out["population"].tolist() == pytest.approx([8, 0, 0])
    assert out["population_method"].tolist() == [
        "floor_area",
        "non_residential",
        "too_small",
    ]
    s = out.attrs["population_provenance"]
    assert s["method"] == "floor_area"
    assert s["total_grid_population"] is None


def test_uncovered_building_uses_floor_area_in_auto_mode(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100]])
    b = _bld(
        [
            (X0 + 10, Y0 - 40, 20, "house", {}),
            (X0 + 5_000, Y0 - 40, 20, "house", {}),  # far outside the grid
        ]
    )
    auto = pop.assign_population(b, grid, m2_per_person=40.0)
    assert auto["population"].tolist() == pytest.approx([100, 10])
    assert auto["population_method"].tolist() == ["grid", "floor_area"]
    strict = pop.assign_population(b, grid, method="grid")
    assert strict["population"].tolist() == pytest.approx([100, 0])
    assert strict["population_method"].iloc[1] == "grid_uncovered"


def test_nodata_cells_are_ignored(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[-200, 40]])
    b = _bld([(X0 + 10, Y0 - 40, 20, "house", {})])  # in the nodata cell
    out = pop.assign_population(b, grid, m2_per_person=40.0)
    assert out["population_method"].iloc[0] == "floor_area"


def test_grid_in_another_crs_conserves(tmp_path):
    # a grid in EPSG:4326 around the buildings (Leipzig, UTM 33N)
    tr = Transformer.from_crs(4326, 32633, always_xy=True)
    x, y = tr.transform(12.35, 51.33)
    b = _bld([(x - 30, y - 30, 20, "house", {}), (x + 10, y + 10, 20, "house", {})])
    grid = _grid(
        tmp_path / "g.tif",
        [[10, 20, 30], [40, 50, 60], [70, 80, 90]],
        crs="EPSG:4326",
        x0=12.349,
        y0=51.331,
        size=0.001,
    )
    out = pop.assign_population(b, grid)
    s = out.attrs["population_provenance"]
    assigned = out["population"].sum()
    # every person of a cell that holds a building is assigned
    assert assigned == pytest.approx(s["assigned_population"])
    assert 0 < assigned <= s["total_grid_population"] + 1e-6
    assert set(out["population_method"]) == {"grid"}


def test_array_grid_and_multipolygon_split(tmp_path):
    mp = MultiPolygon(
        [
            box(X0 + 10, Y0 - 40, X0 + 30, Y0 - 20),
            box(X0 + 50, Y0 - 40, X0 + 70, Y0 - 20),
        ]
    )
    b = gpd.GeoDataFrame({"building": ["house"]}, geometry=[mp], crs=CRS)
    data = np.array([[80.0]])
    out = pop.assign_population(b, (data, from_origin(X0, Y0, 100, 100), CRS))
    # one row per part: the engine makes one node per part
    assert len(out) == 2
    assert out["population"].sum() == pytest.approx(80)


def test_inputs_are_checked():
    b = _bld([(0, 0, 10, "house", {})])
    with pytest.raises(ValueError, match="projected"):
        pop.assign_population(b.to_crs(4326))
    with pytest.raises(ValueError, match="method"):
        pop.assign_population(b, method="x")
    with pytest.raises(ValueError, match="needs a grid"):
        pop.assign_population(b, method="grid")
    with pytest.raises(ValueError, match="positive"):
        pop.assign_population(b, m2_per_person=0)


def test_input_frame_is_not_changed(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100]])
    b = _bld([(X0 + 10, Y0 - 40, 20, "house", {})])
    pop.assign_population(b, grid)
    assert "population" not in b.columns


# --------------------------------------------------------------------------
# fetch
# --------------------------------------------------------------------------

LEIPZIG = [12.30, 51.31, 12.31, 51.315]


def _fake_download(tmp_path, calls, value=7.0):
    """A download that writes a small tile zip around Leipzig (tile R3_C19)."""

    def download(url, dest):
        calls.append(url)
        tif = tmp_path / "tile.tif"
        # a 200 x 200 block of 100 m cells in the middle of tile R3_C19
        _grid(
            tif,
            np.full((200, 200), value),
            crs="ESRI:54009",
            x0=919_000.0 - 10_000.0,
            y0=6_010_000.0 + 10_000.0,
        )
        with zipfile.ZipFile(dest, "w") as zf:
            zf.write(tif, "GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0_R3_C19.tif")

    return download


def test_fetch_ghsl_clips_and_caches(tmp_path):
    calls: list[str] = []
    cache = tmp_path / "cache"
    path, prov = pop.fetch_population_grid(
        LEIPZIG, cache, download=_fake_download(tmp_path, calls)
    )
    assert calls == [
        "https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/GHS_POP_GLOBE_R2023A/"
        "GHS_POP_E2025_GLOBE_R2023A_54009_100/V1-0/tiles/"
        "GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0_R3_C19.zip"
    ]
    assert prov["cache_hit"] is False
    assert prov["tiles"] == ["GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0_R3_C19"]
    assert prov["crs"] == "ESRI:54009"
    assert prov["license"] == "CC BY 4.0"
    with rasterio.open(path) as src:
        a = src.read(1)
        assert src.crs.to_string() == "ESRI:54009"
        assert src.res == (100.0, 100.0)
        # small clip: box plus 300 m margin, aligned to the 100 m grid
        assert max(a.shape) < 30
        assert (src.bounds.left + 41_000) % 100 == 0
        assert (a == 7.0).all()
    assert not list(cache.glob("ghsl_*"))  # the temporary zip is gone
    # second call: cache hit, no download
    calls.clear()
    path2, prov2 = pop.fetch_population_grid(
        LEIPZIG, cache, download=_fake_download(tmp_path, calls)
    )
    assert path2 == path and prov2["cache_hit"] is True and calls == []


def test_fetch_offline_cache_miss_and_hit(tmp_path):
    with pytest.raises(OfflineCacheMissError):
        pop.fetch_population_grid(LEIPZIG, tmp_path / "c", offline=True)
    pop.fetch_population_grid(
        LEIPZIG, tmp_path / "c", download=_fake_download(tmp_path, [])
    )
    _, prov = pop.fetch_population_grid(LEIPZIG, tmp_path / "c", offline=True)
    assert prov["cache_hit"] is True


def _not_found(url, dest):
    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)


def test_fetch_all_tiles_404_raises_and_caches_nothing(tmp_path):
    with pytest.raises(FetchError, match="No GHS-POP tile found") as info:
        pop.fetch_population_grid(LEIPZIG, tmp_path / "c", download=_not_found)
    assert "R3_C19" in str(info.value)
    assert not list((tmp_path / "c").glob("population_ghsl_*"))


def _straddling_bbox():
    """A WGS84 box that crosses the edge between tiles C19 and C20 (x = 959 000 m)."""
    lon, lat = Transformer.from_crs("ESRI:54009", 4326, always_xy=True).transform(
        959_000.0, 6_010_000.0
    )
    return [lon - 0.002, lat, lon + 0.002, lat + 0.003], lon, lat


def test_fetch_partial_404_marks_nodata_and_is_not_cached(tmp_path):
    bbox, _lon, _lat = _straddling_bbox()
    calls: list[str] = []
    ok = _fake_download(tmp_path, calls)

    def download(url, dest):
        if url.endswith("_R3_C20.zip"):
            _not_found(url, dest)
        ok(url, dest)

    cache = tmp_path / "cache"
    path, prov = pop.fetch_population_grid(bbox, cache, download=download)
    assert prov["missing_tiles"] == ["GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0_R3_C20"]
    assert prov["cache_hit"] is False
    # never a clean cache hit
    assert not list(cache.glob("population_ghsl_*.tif")) or all(
        p.name.endswith(".partial.tif") for p in cache.glob("population_ghsl_*.tif")
    )
    assert path.name.endswith(".partial.tif")
    with rasterio.open(path) as src:
        assert src.nodata == -200.0
        a = src.read(1)
        # west: tile C19 (valid, here 0); east: tile C20 is missing (no data)
        assert (a == 0.0).any() and (a == -200.0).any()
    # a second call downloads again (no cache hit)
    calls.clear()
    _, prov2 = pop.fetch_population_grid(bbox, cache, download=download)
    assert prov2["cache_hit"] is False and calls

    # buildings: one in the covered tile, one in the missing tile
    tr = Transformer.from_crs("ESRI:54009", "EPSG:32633", always_xy=True)
    x_ok, y = tr.transform(959_000.0 - 500.0, 6_010_500.0)
    x_gap, _ = tr.transform(959_000.0 + 500.0, 6_010_500.0)
    b = gpd.GeoDataFrame(
        {"building": ["house", "house"]},
        geometry=[
            box(x_ok, y, x_ok + 20, y + 20),
            box(x_gap, y, x_gap + 20, y + 20),
        ],
        crs="EPSG:32633",
    )
    out = pop.assign_population(b, path, m2_per_person=40.0)
    assert out["population_method"].tolist() == ["grid", "floor_area"]
    assert out["population"].iloc[1] == pytest.approx(400 / 40.0)


def test_fetch_prunes_old_partial_clips(tmp_path):
    import os

    cache = tmp_path / "c"
    cache.mkdir()
    old = cache / "population_ghsl_0000000000000000.partial.tif"
    recent = cache / "population_ghsl_1111111111111111.partial.tif"
    old.write_bytes(b"x")
    recent.write_bytes(b"x")
    two_days_ago = old.stat().st_mtime - 2 * 24 * 3600
    os.utime(old, (two_days_ago, two_days_ago))

    path, prov = pop.fetch_population_grid(
        LEIPZIG, cache, download=_fake_download(tmp_path, [])
    )
    assert prov["missing_tiles"] == [] and "tiles_missing" not in prov
    assert not old.exists()  # older than one day: deleted
    assert recent.exists()  # may still be read by another run: kept
    assert path.exists()


def test_complete_clip_replaces_partial_clip_of_same_box(tmp_path):
    bbox, _lon, _lat = _straddling_bbox()
    calls: list[str] = []
    ok = _fake_download(tmp_path, calls)

    def flaky(url, dest):
        if url.endswith("_R3_C20.zip"):
            _not_found(url, dest)
        ok(url, dest)

    cache = tmp_path / "cache"
    partial, _ = pop.fetch_population_grid(bbox, cache, download=flaky)
    assert partial.exists() and partial.name.endswith(".partial.tif")
    full, prov = pop.fetch_population_grid(bbox, cache, download=ok)
    assert prov["missing_tiles"] == []
    assert full.exists() and ".partial" not in full.name
    assert not partial.exists()


def test_fetch_clean_clip_still_hits_cache(tmp_path):
    cache = tmp_path / "c"
    p1, _ = pop.fetch_population_grid(
        LEIPZIG, cache, download=_fake_download(tmp_path, [])
    )
    assert p1.name.endswith(".tif") and ".partial" not in p1.name
    p2, prov = pop.fetch_population_grid(LEIPZIG, cache, offline=True)
    assert p2 == p1 and prov["cache_hit"] is True


def test_fetch_network_failure(tmp_path):
    def download(url, dest):
        raise urllib.error.URLError("no route")

    with pytest.raises(pop.PopulationConnectionError) as info:
        pop.fetch_population_grid(LEIPZIG, tmp_path, download=download)
    assert isinstance(info.value, FetchError)
    assert isinstance(info.value, ConnectionError)


def test_fetch_local_raster_and_bad_source(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[1]])
    path, prov = pop.fetch_population_grid(LEIPZIG, None, grid)
    assert path == grid and prov["source"] == "file"
    with pytest.raises(ValueError, match="ghsl"):
        pop.fetch_population_grid(LEIPZIG, None, str(tmp_path / "missing.tif"))
    with pytest.raises(ValueError, match="bbox"):
        pop.fetch_population_grid([1, 2, 3], None)


# --------------------------------------------------------------------------
# pipeline hook
# --------------------------------------------------------------------------

DEM = DATA / "dem.tif"
ROADS = DATA / "roads_clipped.shp"
SINK = (691350, 2553250)


@pytest.fixture(scope="module")
def polygons():
    pts = gpd.read_file(DATA / "buildings_clipped.shp")
    gdf = gpd.GeoDataFrame(
        {"building": ["house"] * len(pts)},
        geometry=[g.geoms[0].buffer(5, cap_style=3) for g in pts.geometry],
        crs=pts.crs,
    )
    return gdf


def _building_nodes(bundle):
    n = bundle.nodes
    return n[n["role"] == "building"]


def _sink_pe(bundle):
    n = bundle.nodes
    return float(n.loc[n["role"] == "sink", "upstream_pe"].iloc[0])


def test_pipeline_default_keeps_engine_behaviour_for_local_data(polygons):
    b = generate(Inputs(DEM, ROADS, polygons), sink=SINK)
    assert "population" not in b.metadata["provenance"]["extra"]
    assert _sink_pe(b) == pytest.approx(2 * len(polygons))
    assert manager.get_config().optimization.inhabitants_dwelling_attribute_name == ""


def test_pipeline_floor_area_sets_attribute_for_the_run_only(polygons):
    b = generate(Inputs(DEM, ROADS, polygons), sink=SINK, population="floor_area")
    area = polygons.geometry.area.iloc[0]  # 100 m2 each
    expected = len(polygons) * area / 35.0
    assert _sink_pe(b) == pytest.approx(expected, abs=0.5)  # upstream_pe is rounded
    assert _sink_pe(b) != pytest.approx(2 * len(polygons))
    assert b.metadata["population_attribute"] == "population"
    cfg = b.metadata["config"]["optimization"]
    assert cfg["inhabitants_dwelling_attribute_name"] == "population"
    prov = b.metadata["provenance"]["extra"]["population"]
    assert prov["mode"] == "floor_area"
    assert prov["assigned_population"] == pytest.approx(expected)
    # the previous config is back
    assert manager.get_config().optimization.inhabitants_dwelling_attribute_name == ""


def test_pipeline_grid_file(polygons, tmp_path):
    xmin, _, _, ymax = polygons.total_bounds
    grid = _grid(
        tmp_path / "g.tif",
        np.full((40, 40), 5.0),
        crs=polygons.crs,
        x0=xmin - 500,
        y0=ymax + 500,
        size=50.0,
    )
    b = generate(Inputs(DEM, ROADS, polygons), sink=SINK, population=grid)
    prov = b.metadata["provenance"]["extra"]["population"]
    assert prov["mode"] == "file"
    assert prov["method"] == "grid"
    # all buildings share cells: the sink sees every person that was assigned
    assert _sink_pe(b) == pytest.approx(prov["assigned_population"], abs=1.0)
    assert prov["assigned_population"] > 0


def test_pipeline_fetched_inputs_default_to_ghsl_with_fallback(polygons, monkeypatch):
    def broken(*args, **kwargs):
        raise pop.PopulationConnectionError("offline in the test")

    monkeypatch.setattr(pop, "fetch_population_grid", broken)
    inputs = Inputs(
        DEM, ROADS, polygons, provenance={"bbox_wgs84": [54.0, 23.0, 54.1, 23.1]}
    )
    b = generate(inputs, sink=SINK)  # implicit "ghsl": falls back to floor area
    prov = b.metadata["provenance"]["extra"]
    assert prov["population"]["mode"] == "ghsl"
    assert prov["population"]["method"] == "floor_area"
    assert any("floor area" in n for n in prov["crs_notes"])
    # an explicit request must not hide the failure
    with pytest.raises(pop.PopulationConnectionError):
        generate(inputs, sink=SINK, population="ghsl")


def test_pipeline_respects_user_attribute_and_people_per_building(polygons):
    inputs = Inputs(DEM, ROADS, polygons.assign(pe=3.0))
    b = generate(
        inputs,
        sink=SINK,
        population="floor_area",
        overrides={"optimization": {"inhabitants_dwelling_attribute_name": "pe"}},
    )
    assert _sink_pe(b) == pytest.approx(3 * len(polygons))
    assert b.metadata["provenance"]["extra"]["population"]["skipped"]
    # an explicit people-per-building value beats the implicit default
    fetched = Inputs(DEM, ROADS, polygons, provenance={"bbox_wgs84": [0, 0, 1, 1]})
    b2 = generate(
        fetched, sink=SINK, overrides={"optimization": {"inhabitants_dwelling": 4}}
    )
    assert _sink_pe(b2) == pytest.approx(4 * len(polygons))


def test_pipeline_rejects_bad_population_and_points():
    pts = gpd.read_file(DATA / "buildings_clipped.shp")
    with pytest.raises(ValueError, match="population must be"):
        generate(Inputs(DEM, ROADS, pts), sink=SINK, population=3)
    with pytest.raises(ValueError, match="polygons"):
        generate(Inputs(DEM, ROADS, pts), sink=SINK, population="floor_area")


# --------------------------------------------------------------------------
# import
# --------------------------------------------------------------------------


def test_import_pysewer_does_not_load_population():
    code = (
        "import sys, pysewer;"
        "assert 'pysewer.population' not in sys.modules;"
        "assert 'population' in pysewer._LAZY_SUBMODULES;"
        "pysewer.population;"
        "assert 'pysewer.population' in sys.modules"
    )
    r = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=300
    )
    assert r.returncode == 0, r.stderr


def test_pipeline_programming_error_in_population_propagates(polygons, monkeypatch):
    def buggy(*args, **kwargs):
        raise TypeError("a bug, not a fetch failure")

    monkeypatch.setattr(pop, "fetch_population_grid", buggy)
    inputs = Inputs(
        DEM, ROADS, polygons, provenance={"bbox_wgs84": [54.0, 23.0, 54.1, 23.1]}
    )
    with pytest.raises(TypeError):
        generate(inputs, sink=SINK)  # implicit mode must not swallow it
