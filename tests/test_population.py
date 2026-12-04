# SPDX-License-Identifier: GPL-3.0-only
"""``pysewer.population``: building inhabitants from a grid, use and floor area."""

import subprocess
import sys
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


# Before the cap and the redistribution (max density 10 m2 per person, radius
# 200 m) these tests fix the plain split of a cell over buildings. Their small
# fixtures put 100 people in 400 m2, which the default cap legitimately cuts.
def _assign_old(*args, **kw):
    kw.setdefault("max_density_m2_per_person", None)
    kw.setdefault("redistribute_radius_m", None)
    return pop.assign_population(*args, **kw)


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
    out = _assign_old(b, grid)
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
    out = _assign_old(b, grid)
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
    out = _assign_old(b, grid)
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
    out = _assign_old(b, grid)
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
    out2 = _assign_old(b, grid, residential_filter=False)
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
    auto = _assign_old(b, grid, m2_per_person=40.0)
    assert auto["population"].tolist() == pytest.approx([100, 10])
    assert auto["population_method"].tolist() == ["grid", "floor_area"]
    strict = _assign_old(b, grid, method="grid")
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


def _tile_name_of(url):
    return url.rsplit("/", 1)[1][: -len(".zip")]


def _fake_download(tmp_path, calls, value=7.0, behave=None):
    """
    A ``download(url, dest)`` that writes a local tile zip (no network).

    The tile is a 200 x 200 block of 100 m cells in the middle of tile R3_C19.
    ``behave`` maps a tile key such as ``"R3_C20"`` to a failure: ``notfound``
    (404), ``network``, ``notzip``, ``truncated`` or ``badtif``.
    """
    import urllib.error

    behave = behave or {}
    tif = tmp_path / "tile.tif"
    if not tif.exists():
        _grid(
            tif,
            np.full((200, 200), value),
            crs="ESRI:54009",
            x0=919_000.0 - 10_000.0,
            y0=6_010_000.0 + 10_000.0,
        )

    def download(url, dest):
        calls.append(url)
        name = _tile_name_of(url)
        mode = next((m for k, m in behave.items() if name.endswith(k)), None)
        if mode == "notfound":
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        if mode == "network":
            raise urllib.error.URLError("no route")
        if mode == "notzip":
            dest.write_bytes(b"<html>truncated")
        elif mode == "truncated":
            import io

            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr(f"{name}.tif", b"x" * 4000)
            dest.write_bytes(buf.getvalue()[: len(buf.getvalue()) // 2])
        elif mode == "badtif":
            with zipfile.ZipFile(dest, "w") as zf:
                zf.writestr(f"{name}.tif", b"not a tiff at all")
        else:
            with zipfile.ZipFile(dest, "w") as zf:
                zf.write(tif, f"{name}.tif")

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
    assert prov["sea_tiles"] == [] and prov["missing_tiles"] == []
    name = "GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0_R3_C19"
    kept = cache / "ghsl" / f"{name}.zip"
    assert kept.is_file()  # the tile zip stays in the cache
    assert prov["tile_cache"] == {
        "hits": [],
        "misses": [name],
        "bytes_downloaded": kept.stat().st_size,
    }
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
    assert not list(cache.rglob("*.tmp"))  # no temporary file is left
    # second call: clip cache hit, no download
    calls.clear()
    path2, prov2 = pop.fetch_population_grid(
        LEIPZIG, cache, download=_fake_download(tmp_path, calls)
    )
    assert path2 == path and prov2["cache_hit"] is True and calls == []
    assert prov2["tile_cache"]["bytes_downloaded"] == 0


SHIFTED = [12.32, 51.32, 12.33, 51.325]  # same tile R3_C19, other clip


def test_second_box_in_the_same_tile_needs_no_download(tmp_path):
    calls: list[str] = []
    dl = _fake_download(tmp_path, calls)
    cache = tmp_path / "cache"
    p1, _ = pop.fetch_population_grid(LEIPZIG, cache, download=dl)
    assert len(calls) == 1
    p2, prov = pop.fetch_population_grid(SHIFTED, cache, download=dl)
    assert len(calls) == 1  # no new download
    assert p2 != p1 and prov["cache_hit"] is False  # a new clip
    assert prov["tile_cache"]["bytes_downloaded"] == 0
    assert len(prov["tile_cache"]["hits"]) == 1 and prov["tile_cache"]["misses"] == []


def test_offline_new_box_in_a_cached_tile_works(tmp_path):
    cache = tmp_path / "cache"
    pop.fetch_population_grid(LEIPZIG, cache, download=_fake_download(tmp_path, []))
    path, prov = pop.fetch_population_grid(SHIFTED, cache, offline=True)
    assert path.exists() and prov["cache_hit"] is False
    assert prov["tile_cache"]["bytes_downloaded"] == 0
    # a box in an uncached tile still raises
    with pytest.raises(OfflineCacheMissError):
        pop.fetch_population_grid([44.50, 40.18, 44.51, 40.185], cache, offline=True)


def test_corrupt_cached_tile_is_removed_and_reported(tmp_path):
    cache = tmp_path / "cache"
    pop.fetch_population_grid(LEIPZIG, cache, download=_fake_download(tmp_path, []))
    (zp,) = (cache / "ghsl").glob("*.zip")
    zp.write_bytes(b"damaged")
    with pytest.raises(FetchError, match="R3_C19"):
        pop.fetch_population_grid(SHIFTED, cache, offline=True)
    assert not zp.exists()  # the next online run downloads it again


def test_fetch_offline_cache_miss_and_hit(tmp_path):
    with pytest.raises(OfflineCacheMissError):
        pop.fetch_population_grid(LEIPZIG, tmp_path / "c", offline=True)
    pop.fetch_population_grid(
        LEIPZIG, tmp_path / "c", download=_fake_download(tmp_path, [])
    )
    _, prov = pop.fetch_population_grid(LEIPZIG, tmp_path / "c", offline=True)
    assert prov["cache_hit"] is True


def test_fetch_all_tiles_404_raises_and_caches_nothing(tmp_path):
    download = _fake_download(tmp_path, [], behave={"R3_C19": "notfound"})
    with pytest.raises(FetchError, match="No GHS-POP tile found") as info:
        pop.fetch_population_grid(LEIPZIG, tmp_path / "c", download=download)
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
    download = _fake_download(tmp_path, calls, behave={"R3_C20": "notfound"})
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
    # a second call reads again (no cache hit)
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
    # the fake tile is 0 here; a zero cell now counts as not covered, so put
    # people in the cells around the covered building
    with rasterio.open(path) as ds:
        profile, a = ds.profile, ds.read(1)
        r0, c0 = ds.index(959_000.0 - 500.0, 6_010_500.0)
    a[max(r0 - 2, 0) : r0 + 3, max(c0 - 2, 0) : c0 + 3] = 5.0
    with rasterio.open(path, "w", **profile) as ds:
        ds.write(a, 1)
    out = pop.assign_population(b, path, m2_per_person=40.0, calibrate=False)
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
    flaky = _fake_download(tmp_path, [], behave={"R3_C20": "notfound"})
    ok = _fake_download(tmp_path, [])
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


def test_fetch_network_failure_is_retried_then_raised(tmp_path):
    calls: list[str] = []
    download = _fake_download(tmp_path, calls, behave={"R3_C19": "network"})
    with pytest.raises(pop.PopulationConnectionError) as info:
        pop.fetch_population_grid(
            LEIPZIG, tmp_path / "c", download=download, retries=2, retry_wait=0.0
        )
    assert isinstance(info.value, FetchError)
    assert isinstance(info.value, ConnectionError)
    assert len(calls) == 3  # first try and two retries
    assert not list((tmp_path / "c").glob("population_ghsl_*"))  # nothing cached


def test_fetch_network_failure_recovers_on_retry(tmp_path):
    calls: list[str] = []
    good = _fake_download(tmp_path, calls)

    def flaky(url, dest):
        if len(calls) < 2:
            calls.append(url)
            raise TimeoutError("timed out")
        return good(url, dest)

    path, prov = pop.fetch_population_grid(
        LEIPZIG, tmp_path / "c", download=flaky, retries=2, retry_wait=0.0
    )
    assert len(calls) == 3 and prov["missing_tiles"] == [] and path.exists()


def test_fetch_server_error_status_is_a_connection_error(tmp_path):
    import urllib.error

    def download(url, dest):
        raise urllib.error.HTTPError(url, 503, "Unavailable", {}, None)

    with pytest.raises(pop.PopulationConnectionError):
        pop.fetch_population_grid(
            LEIPZIG, tmp_path / "c", download=download, retries=0, retry_wait=0.0
        )


def _sea_bbox():
    """A WGS84 box across the edge of the land tile R8_C24 and the sea tile R8_C25."""
    lon, lat = Transformer.from_crs("ESRI:54009", 4326, always_xy=True).transform(
        5_959_000.0, 1_500_000.0
    )
    return [lon - 0.002, lat, lon + 0.002, lat + 0.003]


def test_land_index_is_shipped_and_plausible():
    land = pop.ghsl_land_tiles()
    assert len(land) == 375
    assert (3, 19) in land and (1, 1) not in land and (3, 4) not in land
    assert all(1 <= r <= 18 and 1 <= c <= 36 for r, c in land)
    # the file is part of the package data
    from importlib import resources

    assert (resources.files("pysewer") / "data" / "ghsl_pop_tiles.json").is_file()


def test_sea_tile_makes_no_request_and_the_clip_is_complete(tmp_path):
    bbox = _sea_bbox()
    tiles = pop.ghsl_tiles_for_bounds(
        Transformer.from_crs(4326, "ESRI:54009", always_xy=True).transform_bounds(*bbox)
    )
    assert {(8, 24), (8, 25)} <= set(tiles)
    assert (8, 24) in pop.ghsl_land_tiles() and (8, 25) not in pop.ghsl_land_tiles()

    calls: list[str] = []
    cache = tmp_path / "c"
    path, prov = pop.fetch_population_grid(
        bbox, cache, download=_fake_download(tmp_path, calls)
    )
    # no request for the sea tile
    assert [_tile_name_of(c)[-6:] for c in calls] == ["R8_C24"]
    assert prov["sea_tiles"] == ["GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0_R8_C25"]
    assert prov["missing_tiles"] == []
    # complete: a clean clip that is cached
    assert ".partial" not in path.name
    _, again = pop.fetch_population_grid(bbox, cache, offline=True)
    assert again["cache_hit"] is True


def test_only_sea_tiles_give_a_zero_grid_without_any_request(tmp_path):
    # the middle of the Pacific: no land tile
    bbox = [-150.0, 0.0, -149.99, 0.005]
    calls: list[str] = []

    def download(url, dest):
        calls.append(url)
        raise AssertionError("a sea tile must not be requested")

    path, prov = pop.fetch_population_grid(bbox, tmp_path / "c", download=download)
    assert calls == [] and prov["tiles"] == prov["sea_tiles"]
    with rasterio.open(path) as src:
        assert (src.read(1) == 0.0).all()
    assert ".partial" not in path.name


def test_indexed_tile_404_is_nodata_not_sea(tmp_path):
    # R3_C20 is in the index, so a 404 is a server problem: no data, not cached
    bbox, _lon, _lat = _straddling_bbox()
    path, prov = pop.fetch_population_grid(
        bbox,
        tmp_path / "c",
        download=_fake_download(tmp_path, [], behave={"R3_C20": "notfound"}),
    )
    assert prov["sea_tiles"] == []
    assert len(prov["missing_tiles"]) == 1 and path.name.endswith(".partial.tif")


def test_clip_temp_names_are_unique_per_call():
    from pysewer import _io

    names = {_io.unique_tmp(Path("a.tif")) for _ in range(50)}
    assert len(names) == 50
    assert all(n.name.startswith("a.tif.") and n.name.endswith(".tmp") for n in names)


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
# leaks between population.py and the engine (review findings)
# --------------------------------------------------------------------------

BOWTIE = [(0, 0), (20, 20), (20, 0), (0, 20)]  # self-intersecting, area 0


def test_invalid_footprint_gets_people_and_is_returned_valid(tmp_path):
    from shapely.geometry import Polygon

    grid = _grid(tmp_path / "g.tif", [[100]])
    bow = Polygon([(X0 + 10 + x, Y0 - 60 + y) for x, y in BOWTIE])
    assert not bow.is_valid
    b = gpd.GeoDataFrame(
        {"building": ["house", "house"]},
        geometry=[box(X0 + 50, Y0 - 40, X0 + 70, Y0 - 20), bow],
        crs=CRS,
    )
    out = _assign_old(b, grid)
    assert out.geometry.is_valid.all() and not out.geometry.is_empty.any()
    assert len(out) >= 2  # the bow-tie became two triangles
    assert out["population"].sum() == pytest.approx(100)  # nothing is lost
    assert (out["population"] > 0).all()
    s = out.attrs["population_provenance"]
    assert s["n_repaired"] == 1
    assert out.geom_type.eq("Polygon").all()


def test_invalid_footprint_uses_repaired_area_for_filter_and_floor_area():
    from shapely.geometry import Polygon

    bow = Polygon([(X0 + x, Y0 + y) for x, y in BOWTIE])  # unrepaired area 0
    b = gpd.GeoDataFrame({"building": ["house"]}, geometry=[bow], crs=CRS)
    out = pop.assign_population(b, None, m2_per_person=40.0, min_area_m2=1.0)
    assert out["population_method"].eq("floor_area").all()
    assert out["population"].sum() == pytest.approx(200 / 40.0)  # two 100 m2 triangles


def test_geometry_collection_keeps_only_the_polygons():
    from shapely.geometry import GeometryCollection, LineString

    gc = GeometryCollection(
        [box(X0, Y0, X0 + 20, Y0 + 20), LineString([(0, 0), (5, 5)])]
    )
    b = gpd.GeoDataFrame(
        {"building": ["house", "house"]},
        geometry=[gc, LineString([(0, 0), (1, 1)])],
        crs=CRS,
    )
    out = pop.assign_population(b, None)
    assert len(out) == 1 and out.geom_type.iloc[0] == "Polygon"
    assert out.attrs["population_provenance"]["n_dropped_no_polygon"] == 1


def test_duplicate_footprints_are_dropped_and_shares_conserved(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100]])
    b = _bld(
        [
            (X0 + 10, Y0 - 40, 20, "", {}),  # OSM way without a class
            (X0 + 10, Y0 - 40, 20, "house", {}),  # the same footprint, relation
            (X0 + 60, Y0 - 40, 20, "house", {}),
        ]
    )
    out = _assign_old(b, grid)
    assert len(out) == 2
    assert out["population"].tolist() == pytest.approx([50, 50])
    assert out["building"].iloc[0] == "house"  # the specific class wins
    assert out.attrs["population_provenance"]["n_duplicates_dropped"] == 1


def test_identical_centroids_are_merged_without_losing_people(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100]])
    b = _bld(
        [
            (X0 + 10, Y0 - 60, 40, "house", {}),
            (X0 + 20, Y0 - 50, 20, "house", {}),  # inside the first, same centroid
            (X0 + 70, Y0 - 60, 20, "house", {}),
        ]
    )
    out = pop.assign_population(b, grid)
    assert len(out) == 2
    assert out["population"].sum() == pytest.approx(100)
    s = out.attrs["population_provenance"]
    assert s["n_centroid_merged"] == 1
    assert s["assigned_population"] == pytest.approx(100)
    xy = {(p.x, p.y) for p in out.geometry.centroid}
    assert len(xy) == len(out)
    assert (
        s["n_residential"] + s["n_non_residential"] + s["n_too_small"]
        == s["n_buildings"]
        == sum(s["n_by_method"].values())
        == len(out)
    )


def test_counters_add_up_with_merge_and_filters(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100]])
    b = _bld(
        [
            (X0 + 10, Y0 - 60, 40, "house", {}),
            (X0 + 20, Y0 - 50, 20, "house", {}),  # merged into the first
            (X0 + 60, Y0 - 60, 10, "garage", {}),  # non-residential
            (X0 + 80, Y0 - 60, 3, "house", {}),  # too small
        ]
    )
    s = pop.assign_population(b, grid).attrs["population_provenance"]
    assert s["n_centroid_merged"] == 1
    assert s["n_non_residential"] == 1 and s["n_too_small"] == 1
    assert s["n_residential"] == 1
    assert (
        s["n_residential"] + s["n_non_residential"] + s["n_too_small"]
        == s["n_buildings"]
        == sum(s["n_by_method"].values())
    )


def test_empty_input_gives_empty_frame_with_columns():
    empty = gpd.GeoDataFrame({"building": []}, geometry=[], crs=CRS)
    out = pop.assign_population(empty, None)
    assert len(out) == 0
    assert {"population", "population_method"} <= set(out.columns)
    s = out.attrs["population_provenance"]
    assert s["n_buildings"] == 0 and s["n_residential"] == 0
    assert s["assigned_population"] == 0


def test_engineering_crs_units_raise_clear_error(tmp_path):
    from pyproj import CRS as PCRS

    eng = PCRS.from_wkt(
        'ENGCRS["local",EDATUM["x"],CS[Cartesian,2],AXIS["x",east],'
        'AXIS["y",north],LENGTHUNIT["metre",1]]'
    )
    grid = _grid(tmp_path / "g.tif", [[7.0]], crs=CRS)
    with rasterio.open(grid) as ds:
        data, tr = ds.read(1), ds.transform
    b = _bld([(X0 + 10, Y0 - 40, 20, "house", {})])
    with pytest.raises(ValueError, match="projected or geographic"):
        pop.assign_population(b, (data, tr, eng), units="per_km2")


@pytest.mark.parametrize("kind", ["notzip", "truncated", "badtif"])
def test_fetch_corrupt_tile_raises_fetch_error_and_caches_nothing(tmp_path, kind):
    cache = tmp_path / "cache"
    download = _fake_download(tmp_path, [], behave={"R3_C19": kind})
    with pytest.raises(FetchError, match="R3_C19") as info:
        pop.fetch_population_grid(LEIPZIG, cache, download=download)
    assert not isinstance(info.value, pop.PopulationConnectionError)
    assert not list(cache.glob("population_ghsl_*"))
    # a corrupt download is never kept: no tile zip and no temporary file
    assert not list(cache.rglob("*.zip")) and not list(cache.rglob("*.tmp"))


def test_connection_reset_is_a_connection_error(tmp_path):
    download = _fake_download(tmp_path, [], behave={"R3_C19": "network"})
    with pytest.raises(pop.PopulationConnectionError):
        pop.fetch_population_grid(LEIPZIG, tmp_path, download=download, retry_wait=0.0)


def test_pipeline_implicit_mode_falls_back_on_corrupt_tile(polygons, tmp_path):
    inputs = Inputs(
        DEM,
        ROADS,
        polygons,
        provenance={"bbox_wgs84": LEIPZIG, "cache_dir": str(tmp_path)},
    )

    def fetch(bbox, cache_dir=None, source="ghsl", offline=False, **kw):
        return real_fetch(
            bbox,
            cache_dir,
            source,
            offline,
            download=_fake_download(tmp_path, [], behave={"R3_C19": "notzip"}),
        )

    real_fetch = pop.fetch_population_grid
    pop.fetch_population_grid = fetch
    try:
        b = generate(inputs, sink=SINK)
        prov = b.metadata["provenance"]["extra"]
        assert prov["population"]["method"] == "floor_area"
        assert any("floor area" in n for n in prov["crs_notes"])
        with pytest.raises(FetchError):
            generate(inputs, sink=SINK, population="ghsl")
    finally:
        pop.fetch_population_grid = real_fetch


def test_zero_cell_is_not_covered(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[100, 0]])
    b = _bld(
        [
            (X0 + 10, Y0 - 40, 20, "house", {}),  # cell with 100 people
            (X0 + 110, Y0 - 40, 20, "house", {}),  # cell with 0 people
        ]
    )
    auto = _assign_old(b, grid, m2_per_person=40.0)
    assert auto["population_method"].tolist() == ["grid", "floor_area"]
    assert auto["population"].tolist() == pytest.approx([100, 10])
    strict = _assign_old(b, grid, method="grid")
    assert strict["population_method"].tolist() == ["grid", "grid_zero"]
    assert strict["population"].tolist() == pytest.approx([100, 0])
    nodata = _grid(tmp_path / "n.tif", [[100, -200]])
    assert (
        _assign_old(b, nodata, method="grid")["population_method"].iloc[1]
        == "grid_uncovered"
    )


def test_building_over_zero_and_positive_cell_is_grid(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[0, 80]])
    b = _bld([(X0 + 90, Y0 - 40, 20, "house", {})])  # 10 m in each cell
    out = _assign_old(b, grid, method="grid")
    assert out["population_method"].iloc[0] == "grid"
    assert out["population"].iloc[0] == pytest.approx(80)


@pytest.mark.parametrize(
    "units, factor", [("per_km2", 1e-6), ("per_ha", 1e-4), ("per_m2", 1.0)]
)
def test_density_units_projected(tmp_path, units, factor):
    grid = _grid(tmp_path / "g.tif", [[7.0]], size=100.0)  # cell of 10 000 m2
    b = _bld([(X0 + 10, Y0 - 40, 20, "house", {})])
    out = _assign_old(b, grid, units=units)
    assert out["population"].iloc[0] == pytest.approx(7.0 * 10_000 * factor)
    assert out.attrs["population_provenance"]["units"] == units


def test_units_count_is_default_and_bad_units_raise(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[7.0]])
    b = _bld([(X0 + 10, Y0 - 40, 20, "house", {})])
    out = pop.assign_population(b, grid)
    assert out["population"].iloc[0] == pytest.approx(7.0)
    assert out.attrs["population_provenance"]["units"] == "count"
    with pytest.raises(ValueError, match="units"):
        pop.assign_population(b, grid, units="per_acre")


def test_density_units_nodata_stays_nodata(tmp_path):
    grid = _grid(tmp_path / "g.tif", [[-200.0, 5.0]])
    b = _bld([(X0 + 10, Y0 - 40, 20, "house", {})])
    out = pop.assign_population(b, grid, method="grid", units="per_km2")
    assert out["population_method"].iloc[0] == "grid_uncovered"


@pytest.mark.parametrize("units, per", [("per_km2", 1e6), ("per_ha", 1e4)])
def test_density_units_geographic(tmp_path, units, per):
    from pyproj import Geod

    # 0.01 degree cells at 51 N; buildings in UTM 33N reprojected back
    lon0, lat0, d = 12.0, 51.0, 0.01
    grid = _grid(tmp_path / "g.tif", [[3.0, 3.0], [3.0, 3.0]], crs="EPSG:4326",
                 x0=lon0, y0=lat0 + 2 * d, size=d)  # fmt: skip
    to_utm = Transformer.from_crs(4326, "EPSG:32633", always_xy=True)
    x, y = to_utm.transform(lon0 + 0.005, lat0 + 0.015)
    b = gpd.GeoDataFrame(
        {"building": ["house"]}, geometry=[box(x, y, x + 20, y + 20)], crs="EPSG:32633"
    )
    geod = Geod(ellps="WGS84")
    # top row: lat0 + d .. lat0 + 2d
    cell_m2 = abs(
        geod.polygon_area_perimeter(
            [lon0, lon0 + d, lon0 + d, lon0],
            [lat0 + d, lat0 + d, lat0 + 2 * d, lat0 + 2 * d],
        )[0]
    )
    out = _assign_old(b, grid, units=units)
    assert out["population"].iloc[0] == pytest.approx(3.0 * cell_m2 / per, rel=1e-6)


def test_ghsl_with_units_is_rejected_in_pipeline(polygons):
    inputs = Inputs(DEM, ROADS, polygons, provenance={"bbox_wgs84": [0, 0, 1, 1]})
    with pytest.raises(ValueError, match="count"):
        generate(
            inputs,
            sink=SINK,
            population="ghsl",
            population_options={"units": "per_km2"},
        )


def test_pipeline_file_grid_with_density_units(polygons, tmp_path):
    xmin, _, _, ymax = polygons.total_bounds
    grid = _grid(  # 50 m cells = 2500 m2; 1000 per km2 = 2.5 people per cell
        tmp_path / "g.tif",
        np.full((40, 40), 1000.0),
        crs=polygons.crs,
        x0=xmin - 500,
        y0=ymax + 500,
        size=50.0,
    )
    b = generate(
        Inputs(DEM, ROADS, polygons),
        sink=SINK,
        population=grid,
        population_options={"units": "per_km2"},
    )
    prov = b.metadata["provenance"]["extra"]["population"]
    assert prov["units"] == "per_km2"
    assert prov["assigned_population"] > 0
    assert _sink_pe(b) == pytest.approx(prov["assigned_population"], abs=1.0)


def test_sink_conserves_every_assigned_person(polygons, tmp_path):
    """No person is lost between population.py and the engine.

    The inputs hold an invalid (bow-tie) footprint, a duplicate footprint
    (generic class "yes") and a block of zero cells. The zero cells fall back
    to floor area. The sum of ``upstream_pe`` over the sinks must equal the
    assigned population, apart from the rounding of ``upstream_pe`` to whole
    numbers. A building that the engine cannot connect (``unrouted``) is
    counted by its own population, so the assertion also holds then.
    """
    import pandas as pd
    from shapely.geometry import Polygon

    c = polygons.geometry.iloc[0].centroid
    bow = Polygon(
        [(c.x + 30 + x * 0.5, c.y + 30 + y * 0.5) for x, y in BOWTIE]  # 10 m bow-tie
    )
    assert not bow.is_valid
    dup = polygons.iloc[[1]].copy()
    dup["building"] = "yes"
    bad = gpd.GeoDataFrame({"building": ["house"]}, geometry=[bow], crs=polygons.crs)
    allb = gpd.GeoDataFrame(
        pd.concat([polygons, bad, dup], ignore_index=True), crs=polygons.crs
    )
    xmin, _, _, ymax = polygons.total_bounds
    values = np.full((60, 60), 4.0, dtype="float32")
    values[8:14, 6:10] = 0.0  # a block of zero cells over some buildings
    grid = _grid(
        tmp_path / "g.tif",
        values,
        crs=polygons.crs,
        x0=xmin - 300,
        y0=ymax + 300,
        size=50.0,
    )
    b = generate(Inputs(DEM, ROADS, allb), sink=SINK, population=grid)
    prov = b.metadata["provenance"]["extra"]["population"]
    assert prov["n_repaired"] == 1
    assert prov["n_duplicates_dropped"] == 1
    assert prov["n_by_method"].get("floor_area", 0) >= 1  # the zero block
    nodes = b.nodes
    sinks = nodes[nodes["role"] == "sink"]
    pe = float(sinks["upstream_pe"].sum())
    blds = nodes[nodes["role"] == "building"]
    unrouted_pe = float(blds.loc[blds["unrouted"].astype(bool), "population"].sum())
    # every building of the input reached the engine as its own node
    assert len(blds) == prov["n_buildings"]
    assert prov["assigned_population"] > 0
    # upstream_pe is rounded to whole numbers once per sink
    assert pe + unrouted_pe == pytest.approx(
        prov["assigned_population"], abs=0.5 * len(sinks)
    )
    # the bow-tie reached the engine: every repaired part is a building node
    # that carries its people
    expected = pop.assign_population(allb, grid)
    bow_parts = expected[expected.geometry.intersects(bow)]
    assert len(bow_parts) >= 2 and (bow_parts["population"] > 0).all()
    for geom, people in zip(bow_parts.geometry, bow_parts["population"], strict=True):
        cen = geom.centroid
        hit = blds[blds.geometry.distance(cen) < 1e-6]
        assert len(hit) == 1, "the repaired bow-tie part is missing in the engine"
        assert float(hit["population"].iloc[0]) == pytest.approx(people)
        assert float(hit["population"].iloc[0]) > 0
    # the counters add up
    assert (
        prov["n_residential"] + prov["n_non_residential"] + prov["n_too_small"]
        == prov["n_buildings"]
        == sum(prov["n_by_method"].values())
    )


def test_pipeline_without_eligible_building_does_not_crash(polygons):
    garages = polygons.assign(building="garage")
    b = generate(Inputs(DEM, ROADS, garages), sink=SINK, population="floor_area")
    prov = b.metadata["provenance"]["extra"]["population"]
    assert prov["assigned_population"] == 0
    assert prov["n_residential"] == 0
    assert prov["n_non_residential"] == prov["n_buildings"] == len(polygons)


def test_pipeline_with_only_unusable_footprints(polygons):
    from shapely.geometry import Polygon

    flat = gpd.GeoDataFrame(
        {"building": ["house"]},
        geometry=[Polygon([(0, 0), (10, 0), (20, 0)])],
        crs=polygons.crs,
    )
    with pytest.raises(ValueError, match="footprints"):
        generate(Inputs(DEM, ROADS, flat), sink=SINK, population="floor_area")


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
