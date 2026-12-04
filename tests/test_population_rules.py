# SPDX-License-Identifier: GPL-3.0-only
"""Population rules: building use, floors, calibration, shared helpers, CLI."""

from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import box

import pysewer.population as pop
from pysewer import _io, cli, sources
from pysewer.config import manager
from pysewer.pipeline import Inputs, generate

from .test_sources import FakeOSM, FakeOverture, tiles  # noqa: F401

CRS = "EPSG:32633"
X0, Y0 = 500_000.0, 5_000_000.0
LEIPZIG = [12.30, 51.31, 12.31, 51.315]


@pytest.fixture(autouse=True)
def _clean_config():
    manager.reset_config()
    yield
    manager.reset_config()


# --------------------------------------------------------------------------
# item 8: building use
# --------------------------------------------------------------------------

NEEDED_NON_RESIDENTIAL = [
    "glasshouse",
    "greenhouse",
    "library",
    "post_office",
    "boathouse",
    "bridge",
    "guardhouse",
    "slurry_tank",
    "digester",
    "water_tower",
    "wayside_shrine",
    "tower",
    "toilets",
    "kiosk",
    "pavilion",
    "grandstand",
    "stable",
    "sty",
    "cowshed",
    "barn",
    "silo",
    "storage_tank",
    "transformer_tower",
    "service",
    "parking",
    "carport",
    "garages",
    "garage",
    "shed",
    "roof",
    "ruins",
    "construction",
    "bunker",
    "hangar",
    "train_station",
    "transportation",
    "fire_station",
    "government",
    "public",
    "civic",
    "college",
    "university",
    "kindergarten",
    "school",
    "hospital",
    "church",
    "chapel",
    "mosque",
    "temple",
    "synagogue",
    "cathedral",
    "monastery",
    "religious",
    "sports_hall",
    "sports_centre",
    "stadium",
    "supermarket",
    "retail",
    "commercial",
    "office",
    "industrial",
    "warehouse",
    "factory",
    "manufacture",
    "hotel",
]
RESIDENTIAL = [
    "house",
    "apartments",
    "residential",
    "detached",
    "semidetached_house",
    "terrace",
    "bungalow",
    "dormitory",
    "hut",
    "cabin",
    "farm",
    "ger",
    "static_caravan",
    "houseboat",
]


@pytest.mark.parametrize("name", NEEDED_NON_RESIDENTIAL)
def test_class_table_has_the_non_residential_classes(name):
    assert name in pop.NON_RESIDENTIAL_CLASSES
    assert pop.classify_building_use(name) == (False, "class")


@pytest.mark.parametrize("name", RESIDENTIAL)
def test_class_table_has_the_residential_classes(name):
    assert name in pop.RESIDENTIAL_CLASSES
    assert name not in pop.NON_RESIDENTIAL_CLASSES
    assert pop.classify_building_use(name) == (True, "class")


def test_tables_do_not_overlap_and_are_lower_case():
    assert not pop.RESIDENTIAL_CLASSES & pop.NON_RESIDENTIAL_CLASSES
    for table in (
        pop.RESIDENTIAL_CLASSES,
        pop.NON_RESIDENTIAL_CLASSES,
        pop.OVERTURE_NON_RESIDENTIAL_SUBTYPES,
    ):
        assert all(v == v.lower() for v in table)


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        # case-insensitive class
        ({"building": "GARAGE"}, (False, "class")),
        ({"building": " Warehouse "}, (False, "class")),
        ({"building": "House"}, (True, "class")),
        # generic and unknown classes
        ({"building": "yes"}, (True, "default")),
        ({"building": ""}, (True, "default")),
        ({"building": None}, (True, "default")),
        ({"building": float("nan")}, (True, "default")),
        ({"building": "somethingnew"}, (True, "default")),
        ({}, (True, "default")),
        # subtype first
        # the class comes first; the subtype decides a generic or unknown class
        ({"subtype": "commercial", "building": "house"}, (True, "class")),
        ({"subtype": "Commercial", "building": "house"}, (True, "class")),
        ({"subtype": "residential", "building": "garage"}, (False, "class")),
        ({"subtype": "residential", "building": "yes"}, (True, "subtype")),
        ({"subtype": "commercial", "building": "newvalue"}, (False, "subtype")),
        ({"subtype": "commercial", "building": "yes", "shop": ""}, (False, "subtype")),
        # an unknown class is generic: the tags decide
        ({"building": "newvalue", "shop": "bakery"}, (False, "tag")),
        ({"building": "newvalue"}, (True, "default")),
        ({"subtype": "outbuilding"}, (False, "subtype")),
        ({"subtype": "agricultural", "building": None}, (False, "subtype")),
        ({"subtype": "unknown_value", "building": "garage"}, (False, "class")),
        ({"subtype": "", "building": "house"}, (True, "class")),
        # tags decide only a generic class
        ({"building": "yes", "shop": "bakery"}, (False, "tag")),
        ({"building": "", "office": "company"}, (False, "tag")),
        ({"building": "yes", "amenity": "restaurant"}, (False, "tag")),
        ({"building": "yes", "amenity": "Restaurant"}, (False, "tag")),
        ({"building": None, "amenity": "school"}, (False, "tag")),
        ({"building": "yes", "tourism": "hotel"}, (False, "tag")),
        ({"building": "yes", "tourism": "Guest_House"}, (False, "tag")),
        ({"building": "yes", "tourism": "hostel"}, (False, "tag")),
        ({"building": "yes", "tourism": "attraction"}, (True, "default")),
        ({"building": "yes", "amenity": "social_facility"}, (True, "default")),
        ({"building": "yes", "shop": ""}, (True, "default")),
        # explicit residential classes stay residential with tags
        ({"building": "house", "shop": "bakery"}, (True, "class")),
        ({"building": "apartments", "office": "lawyer"}, (True, "class")),
        ({"building": "residential", "amenity": "restaurant"}, (True, "class")),
        ({"building": "hut", "tourism": "hotel"}, (True, "class")),
        # a non-residential class stays so, tags do not matter
        ({"building": "garage", "tourism": "hotel"}, (False, "class")),
        # joined values: residential if any part is
        ({"building": "shed;house"}, (True, "class")),
        ({"building": "shed;roof"}, (False, "class")),
        ({"building": "yes;school"}, (True, "default")),
        ({"building": "shed,house"}, (True, "class")),
    ],
)
def test_classify_building_use_precedence(kwargs, expected):
    assert pop.classify_building_use(**kwargs) == expected


def test_classify_building_is_the_class_table_only():
    assert pop.classify_building("hut") is True
    assert pop.classify_building("GARAGE") is False
    assert pop.classify_building("yes") is True


def _bld(rows, crs=CRS, **cols):
    geoms = [box(x, y, x + w, y + w) for x, y, w in rows]
    return gpd.GeoDataFrame({**cols}, geometry=geoms, crs=crs)


def test_assign_population_uses_tags_and_subtype_and_records_reasons():
    b = _bld(
        [(X0 + 30 * i, Y0 - 100, 10) for i in range(6)],
        building=["yes", "yes", "house", "yes", "yes", "garage"],
        shop=["bakery", "", "bakery", "", "", ""],
        subtype=[None, None, None, "commercial", "residential", None],
        tourism=[None, "hotel", None, None, None, None],
    )
    out = pop.assign_population(b, method="floor_area")
    # shop, hotel -> tag; house -> class; commercial -> subtype;
    # residential subtype; garage -> class
    assert out["population_method"].tolist() == [
        "non_residential",
        "non_residential",
        "floor_area",
        "non_residential",
        "floor_area",
        "non_residential",
    ]
    reasons = out.attrs["population_provenance"]["n_by_use_reason"]
    assert reasons == {"subtype": 2, "class": 2, "tag": 2, "default": 0}
    assert sum(reasons.values()) == len(b)


def test_reasons_count_default_and_filter_off():
    b = _bld([(X0, Y0 - 100, 10), (X0 + 30, Y0 - 100, 10)], building=["yes", "x"])
    prov = pop.assign_population(b, method="floor_area").attrs["population_provenance"]
    assert prov["n_by_use_reason"]["default"] == 2
    off = pop.assign_population(
        b.assign(building=["garage", "garage"]),
        method="floor_area",
        residential_filter=False,
    ).attrs["population_provenance"]
    assert off["n_by_use_reason"]["default"] == 2 and off["n_non_residential"] == 0


def test_hut_is_residential_and_min_area_is_a_parameter():
    b = _bld(
        [(X0, Y0 - 100, 6), (X0 + 30, Y0 - 100, 3)],  # 36 m2 and 9 m2
        building=["hut", "hut"],
    )
    out = pop.assign_population(b, method="floor_area")
    assert out["population_method"].tolist() == ["floor_area", "too_small"]
    low = pop.assign_population(b, method="floor_area", min_area_m2=5)
    assert low["population_method"].tolist() == ["floor_area", "floor_area"]
    assert low.attrs["population_provenance"]["min_area_m2"] == 5


# --------------------------------------------------------------------------
# item 12: floors and calibration
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("height", "floors"),
    [(2.9, 1), (3.0, 1), (4.6, 1), (5.9, 1), (6.0, 2), (6.2, 2), (9.0, 3), (10.5, 3)],
)
def test_floors_from_height_round_down(height, floors):
    b = _bld([(X0, Y0 - 100, 10)], height=[height])
    assert pop._floors(b, 1.0, 3.0)[0] == floors


def test_levels_come_before_height_and_floors_are_at_least_one():
    b = _bld([(X0, Y0 - 100, 10)] * 2, levels=[4.0, np.nan], height=[6.2, 1.0])
    assert pop._floors(b, 1.0, 3.0).tolist() == [4.0, 1.0]
    assert pop._floors(_bld([(X0, Y0 - 100, 10)]), 2.0, 3.0).tolist() == [2.0]


def _grid_array(value, n=1):
    data = np.full((n, n), float(value), dtype="float64")
    return data, from_origin(X0, Y0, 100.0, 100.0), CRS


def _scene(n_covered, cell_people, n_fallback=2, size=18.0):
    """``n_covered`` houses in one 100 m cell and ``n_fallback`` outside any cell."""
    rows = []
    for k in range(n_covered):
        i, j = divmod(k, 5)
        rows.append((X0 + 1 + 20 * i, Y0 - 99 + 20 * j, size))
    for k in range(n_fallback):
        rows.append((X0 + 300 + 30 * k, Y0 - 50, size))
    b = _bld(rows, building=["house"] * len(rows))
    return b, _grid_array(cell_people)


def test_calibration_is_used_and_recorded():
    b, grid = _scene(25, 100.0)
    out = pop.assign_population(b, grid)
    prov = out.attrs["population_provenance"]
    cal = prov["calibration"]
    area = 18.0 * 18.0
    assert cal["used"] is True and cal["n_covered_buildings"] == 25
    assert cal["m2_per_person"] == pytest.approx(25 * area / 100.0)  # 81 m2
    assert prov["m2_per_person_used"] == pytest.approx(81.0)
    assert prov["m2_per_person"] == 35.0  # the parameter itself is kept
    fallback = out[out["population_method"] == "floor_area"]
    assert len(fallback) == 2
    assert fallback["population"].tolist() == pytest.approx([area / 81.0] * 2)
    # the fallback stays under the density cap of 10 m2 per person
    assert (fallback["population"] * 10.0 <= fallback.geometry.area + 1e-9).all()


def test_calibration_not_used_with_too_few_buildings():
    b, grid = _scene(10, 100.0)
    out = pop.assign_population(b, grid)
    prov = out.attrs["population_provenance"]
    assert prov["calibration"]["used"] is False
    assert prov["calibration"]["n_covered_buildings"] == 10
    assert "fewer than 20" in prov["calibration"]["reason"]
    assert prov["m2_per_person_used"] == 35.0
    fb = out[out["population_method"] == "floor_area"]
    assert fb["population"].tolist() == pytest.approx([18.0 * 18.0 / 35.0] * 2)
    # the minimum is a parameter
    low = pop.assign_population(b, grid, calibration_min_buildings=10)
    assert low.attrs["population_provenance"]["calibration"]["used"] is True


def test_calibration_not_used_above_200_m2_per_person():
    b, grid = _scene(25, 20.0)  # 8100 m2 / 20 people = 405 m2 per person
    prov = pop.assign_population(b, grid).attrs["population_provenance"]
    cal = prov["calibration"]
    assert cal["used"] is False
    assert cal["m2_per_person"] == pytest.approx(405.0)  # recorded, not used
    assert prov["m2_per_person_used"] == 35.0


def test_calibration_not_used_below_10_m2_per_person():
    b, grid = _scene(25, 2000.0)  # 4 m2 per person, only possible without the cap
    prov = pop.assign_population(b, grid, max_density_m2_per_person=None)
    prov = prov.attrs["population_provenance"]
    assert prov["calibration"]["used"] is False
    assert prov["calibration"]["m2_per_person"] == pytest.approx(8100 / 2000)
    assert prov["m2_per_person_used"] == 35.0


def test_calibration_can_be_switched_off():
    b, grid = _scene(25, 100.0)
    prov = pop.assign_population(b, grid, calibrate=False).attrs[
        "population_provenance"
    ]
    assert prov["calibration"]["used"] is False
    assert prov["calibration"]["requested"] is False
    assert prov["m2_per_person_used"] == 35.0


def test_calibration_does_not_apply_without_a_grid_or_with_method_grid():
    b, grid = _scene(25, 100.0)
    p = pop.assign_population(b, method="floor_area").attrs["population_provenance"]
    assert p["calibration"]["used"] is False and p["calibration"]["reason"] == "no grid"
    g = pop.assign_population(b, grid, method="grid").attrs["population_provenance"]
    assert g["calibration"]["used"] is False


def test_calibration_keeps_the_group_2_invariant():
    b, grid = _scene(25, 100.0, n_fallback=4)
    out = pop.assign_population(b, grid)
    s = out.attrs["population_provenance"]
    assert s["calibration"]["used"] is True
    lhs = (
        out["population"].sum()
        - s["floor_area_population"]
        + s["unassigned_population"]
    )
    assert lhs == pytest.approx(s["total_grid_population"])
    assert s["floor_area_population"] == pytest.approx(
        out.loc[out["population_method"] == "floor_area", "population"].sum()
    )


def test_calibration_checks_its_input():
    b, grid = _scene(25, 100.0)
    with pytest.raises(ValueError, match="calibration_min_buildings"):
        pop.assign_population(b, grid, calibration_min_buildings=0)


def test_calibrated_value_is_never_below_the_density_cap():
    # the cap cuts a building above area x floors / cap, so the value of the
    # covered buildings cannot be smaller than the cap
    b, grid = _scene(25, 100.0)
    out = pop.assign_population(b, grid, max_density_m2_per_person=100.0)
    cal = out.attrs["population_provenance"]["calibration"]
    assert cal["used"] is True and cal["m2_per_person"] >= 100.0 - 1e-9
    fb = out[out["population_method"] == "floor_area"]
    assert (fb["population"] * 100.0 <= fb.geometry.area + 1e-9).all()


# --------------------------------------------------------------------------
# item 15: helpers are shared
# --------------------------------------------------------------------------


def test_sources_cache_names_are_unchanged():
    c = Path("c")
    assert sources._round_bbox(LEIPZIG) == [12.3, 51.31, 12.31, 51.315]
    assert _io.round_bbox(LEIPZIG) == sources._round_bbox(LEIPZIG)
    # recorded before the helpers moved to pysewer._io
    assert (
        sources._roads_cache_path(c, LEIPZIG, ["residential", "service"]).name
        == "roads_f0e0bf34b2836d3d.gpkg"
    )
    assert (
        sources._overture_roads_path(c, LEIPZIG, "2026-11-18.0", ["residential"]).name
        == "overture_roads_2026-11-18.0_e86c3bb95817e70f.gpkg"
    )
    assert (
        pop._clip_cache_path(c, tuple(LEIPZIG)).name
        == "population_ghsl_001b9ab8f6efd90f.tif"
    )


def test_building_cache_names_changed_to_v3_on_purpose():
    c = Path("c")
    # v2 names, recorded before the use tags were added
    assert (
        sources._buildings_cache_path(c, LEIPZIG).name
        != "buildings_1731fa05eb1dea99.gpkg"
    )
    assert (
        sources._overture_buildings_path(c, LEIPZIG, "2026-11-18.0").name
        != "overture_buildings_2026-11-18.0_c5e324e0fe591bbd.gpkg"
    )
    from pysewer._cache import cache_key

    assert sources._buildings_cache_path(c, LEIPZIG).name == (
        f"buildings_{cache_key(_io.round_bbox(LEIPZIG), 'osm-buildings-v3')}.gpkg"
    )
    assert sources._overture_buildings_path(c, LEIPZIG, "R").name == (
        f"overture_buildings_R_{cache_key(_io.round_bbox(LEIPZIG), 'overture-buildings-v3')}.gpkg"
    )


def test_sources_keep_their_names_as_aliases_of_the_shared_helpers():
    assert sources._http_headers() == _io.http_headers()
    ua = _io.http_headers()["User-Agent"]
    assert ua.startswith("pysewer/") and _io.REPO_URL in ua
    assert sources._NETWORK_MARKERS is _io.NETWORK_MARKERS
    with pytest.raises(sources.AreaTooLargeError):
        sources._validate_bbox((12.0, 51.0, 13.0, 52.0), 1.0)
    assert sources._with_retry(lambda: 5, 0, 0.0) == 5


def test_population_uses_the_shared_helpers_not_private_sources_names():
    import inspect

    text = inspect.getsource(pop)
    assert "from .sources import FetchError, OfflineCacheMissError" in text
    assert "sources._" not in text and "from . import _io" in text
    assert pop._io is _io


@pytest.mark.parametrize(
    "bbox",
    [
        [float("nan"), 51.0, 12.0, 52.0],
        [11.0, 51.0, float("inf"), 52.0],
        [1, 2, 3],
        [12.0, 51.0, 11.0, 52.0],
        [11.0, 52.0, 12.0, 51.0],
        [11.0, 51.0, 181.0, 52.0],
    ],
)
def test_population_fetch_validates_the_box_like_sources(bbox):
    with pytest.raises(ValueError) as a:
        pop.fetch_population_grid(bbox, None)
    with pytest.raises(ValueError) as b:
        sources._validate_bbox(bbox, 1e9)
    assert str(a.value) == str(b.value)


def test_population_fetch_has_no_area_limit():
    assert _io.validate_bbox((-10.0, 40.0, 10.0, 50.0)) == (-10.0, 40.0, 10.0, 50.0)


def test_with_retry_helper_waits_and_gives_up(monkeypatch):
    import time

    calls, slept = [], []
    monkeypatch.setattr(time, "sleep", slept.append)

    def call():
        calls.append(1)
        raise OSError("boom")

    with pytest.raises(OSError):
        _io.with_retry(call, 3, 1.0, lambda e: True, "x")
    # the waits double but never add up to more than retries x retry_wait
    assert len(calls) == 4 and slept == [1.0, 2.0, 0.0]
    calls.clear()
    with pytest.raises(OSError):
        _io.with_retry(call, 3, 1.0, lambda e: False, "x")
    assert len(calls) == 1


def test_write_tif_roundtrip(tmp_path):
    import rasterio

    data = np.arange(6, dtype="float32").reshape(2, 3)
    p = tmp_path / "a.tif"
    _io.write_tif(p, data, "EPSG:32633", from_origin(0, 10, 1, 1), -9999.0)
    with rasterio.open(p) as src:
        assert (src.read(1) == data).all() and src.nodata == -9999.0


# --------------------------------------------------------------------------
# fetch keeps the use tags
# --------------------------------------------------------------------------


@pytest.fixture
def osm(monkeypatch):
    return FakeOSM(monkeypatch)


@pytest.fixture
def ovt(monkeypatch):
    return FakeOverture(monkeypatch)


def test_osm_buildings_keep_the_use_tags(osm, tiles, tmp_path):  # noqa: F811
    osm.feats = osm.feats.assign(
        shop=["supermarket", None, None],
        tourism=[None, "hotel", None],
        amenity=[None, None, "school"],
        office=[["a", "b"], None, None],
    )
    b = sources.fetch_inputs(LEIPZIG, cache_dir=tmp_path / "c").buildings
    assert b["shop"].tolist() == ["supermarket", ""]
    assert b["tourism"].tolist() == ["", "hotel"]
    assert b["amenity"].tolist() == ["", ""]
    assert b["office"].tolist() == ["a;b", ""]


def test_overture_buildings_keep_the_subtype(ovt, tiles, tmp_path):  # noqa: F811
    ovt.buildings["subtype"] = ["residential", "commercial", None, None, None, None]
    b = sources.fetch_inputs(LEIPZIG, cache_dir=tmp_path / "c", source="overture")
    assert dict(zip(b.buildings["id"], b.buildings["subtype"], strict=True)) == {
        "b0": "residential",
        "b1": "commercial",
    }


# --------------------------------------------------------------------------
# CLI and pipeline
# --------------------------------------------------------------------------

BASE = ["run", "--dem", "d", "--roads", "r", "--buildings", "b", "--sink", "1,2"]
NEW = [
    ("--population-m2-per-person", "40", {"m2_per_person": 40.0}),
    ("--population-min-area", "12.5", {"min_area_m2": 12.5}),
    ("--population-no-calibration", None, {"calibrate": False}),
]


def _opts(argv):
    return cli._population_options(cli.build_parser().parse_args([*BASE, *argv]))


@pytest.mark.parametrize(("flag", "val", "expected"), NEW)
def test_cli_new_options_become_population_options(flag, val, expected):
    assert _opts([flag, *([val] if val else [])]) == expected


def test_cli_new_options_reach_assign_population():
    opts = _opts(
        ["--population-m2-per-person", "50", "--population-min-area", "9",
         "--population-no-calibration"]
    )  # fmt: skip
    assert opts == {"m2_per_person": 50.0, "min_area_m2": 9.0, "calibrate": False}
    b = _bld([(X0, Y0 - 100, 4)], building=["house"])  # 16 m2
    out = pop.assign_population(b, method="floor_area", **opts)
    assert out["population"].iloc[0] == pytest.approx(16 / 50.0)


@pytest.mark.parametrize(("flag", "val", "expected"), NEW)
@pytest.mark.parametrize("population", ["none", None])
def test_cli_new_options_rejected_with_population_none(
    flag, val, expected, population, capsys
):
    argv = [*BASE, flag, *([val] if val else [])]
    if population is not None:
        argv += ["--population", population]
    with pytest.raises(SystemExit) as ei:
        cli.main(argv)
    assert ei.value.code == 2
    assert flag in capsys.readouterr().err


@pytest.mark.parametrize(("flag", "val", "expected"), NEW[:2])
@pytest.mark.parametrize("population", ["floor_area", "ghsl", "x.tif"])
def test_cli_m2_and_min_area_allowed_with_floor_area_too(
    flag, val, expected, population
):
    p = cli.build_parser()
    args = p.parse_args([*BASE, "--population", population, flag, val])
    cli._check_run_args(p, args)


def test_cli_no_calibration_needs_a_grid(capsys):
    flag = "--population-no-calibration"
    with pytest.raises(SystemExit):
        cli.main([*BASE, "--population", "floor_area", flag])
    assert flag in capsys.readouterr().err
    p = cli.build_parser()
    for population in ("ghsl", "x.tif"):
        cli._check_run_args(p, p.parse_args([*BASE, "--population", population, flag]))
    args = p.parse_args(["run", "--bbox", "1,2,3,4", "--sink", "1,2", flag])
    cli._check_run_args(p, args)


@pytest.mark.parametrize(
    "flag", ["--population-m2-per-person", "--population-min-area"]
)
@pytest.mark.parametrize("value", ["0", "-5"])
def test_cli_m2_and_min_area_must_be_positive(flag, value, capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main([*BASE, "--population", "floor_area", flag, value])
    assert ei.value.code == 2
    assert flag in capsys.readouterr().err


def test_pipeline_rejects_method_in_population_options():
    from pysewer.pipeline import _apply_population

    with pytest.raises(ValueError, match="cannot set 'method'"):
        _apply_population(
            _bld([(X0, Y0 - 100, 10)], building=["house"]),
            "floor_area", None, False, Inputs("d", "r", "b"), None, False,
            {"method": "grid"}, None, [],
        )  # fmt: skip


def test_pipeline_rejects_method_before_any_fetch(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("no fetch expected")

    monkeypatch.setattr(pop, "fetch_population_grid", boom)
    b = _bld([(X0, Y0 - 100, 10)], building=["house"])
    inputs = Inputs(
        Path(__file__).parent / "test_data" / "dem.tif",
        Path(__file__).parent / "test_data" / "roads_clipped.shp",
        b,
        provenance={"bbox_wgs84": LEIPZIG},
    )
    with pytest.raises(ValueError, match="method"):
        generate(inputs, sink=(691350, 2553250), population_options={"method": "grid"})


# --------------------------------------------------------------------------
# tile download
# --------------------------------------------------------------------------


def test_default_download_sends_the_pysewer_user_agent(monkeypatch, tmp_path):
    import io
    import urllib.request

    seen = {}

    def fake_urlopen(req, timeout):
        seen["headers"] = dict(req.header_items())
        seen["url"] = req.full_url
        return io.BytesIO(b"zipbytes")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    dest = tmp_path / "t.zip"
    pop._download("https://example.org/t.zip", dest)
    assert dest.read_bytes() == b"zipbytes"
    assert seen["headers"]["User-agent"].startswith("pysewer/")
    assert _io.REPO_URL in seen["headers"]["User-agent"]


def test_tile_zip_path_is_in_the_ghsl_folder():
    p = pop._tile_zip_path(Path("c"), 3, 19)
    assert p == Path("c/ghsl/GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0_R3_C19.zip")


# --------------------------------------------------------------------------
# fix round: missing values, floors, finite numbers, "auto"
# --------------------------------------------------------------------------


def test_text_treats_pandas_missing_values_as_empty():
    import pandas as pd

    for value in (pd.NA, pd.NaT, np.nan, None, float("nan")):
        assert pop._text(value) == ""
    assert pop.classify_building_use(pd.NA, shop=pd.NA, subtype=pd.NA) == (
        True,
        "default",
    )
    assert pop._text(["a", "B"]) == "['a', 'b']"  # a non-scalar is not missing


@pytest.mark.parametrize("bad", [0.0, -3.0, -0.5])
def test_height_and_levels_of_zero_or_below_count_as_missing(bad):
    b = _bld([(X0, Y0 - 100, 10)], height=[bad])
    assert pop._floors(b, 2.0, 3.0).tolist() == [2.0]  # default_floors
    b = _bld([(X0, Y0 - 100, 10)], levels=[bad], height=[7.0])
    assert pop._floors(b, 1.0, 3.0).tolist() == [2.0]  # the height rule follows
    b = _bld([(X0, Y0 - 100, 10)], levels=[bad], num_floors=[4.0])
    assert pop._floors(b, 1.0, 3.0).tolist() == [4.0]


@pytest.mark.parametrize(
    "kw",
    [
        {"m2_per_person": float("nan")},
        {"m2_per_person": float("inf")},
        {"min_area_m2": float("nan")},
        {"min_area_m2": float("inf")},
        {"floor_height": float("inf")},
        {"default_floors": float("nan")},
        {"max_density_m2_per_person": float("inf")},
        {"max_density_m2_per_person": float("nan")},
        {"redistribute_radius_m": float("inf")},
        {"redistribute_radius_m": float("nan")},
    ],
)
def test_assign_population_rejects_non_finite_numbers(kw):
    b = _bld([(X0, Y0 - 100, 10)], building=["house"])
    with pytest.raises(ValueError, match="finite"):
        pop.assign_population(b, method="floor_area", **kw)


@pytest.mark.parametrize(
    "flag",
    [
        "--population-m2-per-person",
        "--population-min-area",
        "--population-max-density",
        "--population-radius",
    ],
)
@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_cli_rejects_non_finite_values(flag, value, capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main([*BASE, "--population", "ghsl", flag, value])
    assert ei.value.code == 2
    assert flag in capsys.readouterr().err


def test_cli_auto_is_the_same_as_the_absent_flag():
    p = cli.build_parser()
    for extra in ([], ["--population-radius", "50"], ["--population-min-area", "9"]):
        bbox = ["run", "--bbox", "1,2,3,4", "--sink", "1,2", *extra]
        cli._check_run_args(p, p.parse_args([*bbox, "--population", "auto"]))
        cli._check_run_args(p, p.parse_args(bbox))
    # the same rejections as without the flag
    for flag, val in (("--population-radius", "50"), ("--population-min-area", "9")):
        for pop_args in ([], ["--population", "auto"]):
            with pytest.raises(SystemExit):
                cli.main([*BASE, *pop_args, flag, val])
    for pop_args in ([], ["--population", "auto"]):
        with pytest.raises(SystemExit):
            cli.main([*BASE, *pop_args, "--population-units", "per_km2"])


def test_cli_auto_reaches_generate_as_none(monkeypatch):
    import pysewer.pipeline as pl

    seen = []

    def fake(inputs, **kw):
        seen.append(kw["population"])
        raise RuntimeError("stop")

    monkeypatch.setattr(pl, "generate", fake)
    for extra in (["--population", "auto"], ["--population", "AUTO"], []):
        args = cli.build_parser().parse_args([*BASE, *extra])
        with pytest.raises(RuntimeError):
            cli._cmd_run(args)
    assert seen == [None, None, None]
    args = cli.build_parser().parse_args([*BASE, "--population", "ghsl"])
    with pytest.raises(RuntimeError):
        cli._cmd_run(args)
    assert seen[-1] == "ghsl"


def test_generate_auto_equals_none(monkeypatch):
    from pysewer.pipeline import _population_plan

    cfg = manager.get_config()
    for prov in ({"bbox_wgs84": LEIPZIG}, {}):
        inp = Inputs("d", "r", "b", provenance=prov)
        assert _population_plan("auto", inp, cfg, None) == _population_plan(
            None, inp, cfg, None
        )
        assert _population_plan("AUTO", inp, cfg, None)[2] is True  # implicit
    assert _population_plan("auto", Inputs("d", "r", "b"), cfg, None)[0] == "none"
    inp = Inputs("d", "r", "b", provenance={"bbox_wgs84": LEIPZIG})
    assert _population_plan("auto", inp, cfg, None)[0] == "ghsl"


def test_generate_auto_falls_back_like_none(monkeypatch, polygons):
    from .test_population import DEM, ROADS, SINK

    def broken(*a, **k):
        raise pop.PopulationConnectionError("offline in the test")

    monkeypatch.setattr(pop, "fetch_population_grid", broken)
    inputs = Inputs(
        DEM, ROADS, polygons, provenance={"bbox_wgs84": [54.0, 23.0, 54.1, 23.1]}
    )
    out = {}
    for key, value in (("none", None), ("auto", "auto")):
        manager.reset_config()
        b = generate(inputs, sink=SINK, population=value)
        prov = b.metadata["provenance"]["extra"]
        out[key] = (prov["population"]["method"], prov["population"]["mode"])
        assert any("floor area" in n for n in prov["crs_notes"])
    assert out["none"] == out["auto"] == ("floor_area", "ghsl")
    # local files and no bbox: none, with either value
    local = Inputs(DEM, ROADS, polygons)
    for value in (None, "auto"):
        manager.reset_config()
        b = generate(local, sink=SINK, population=value)
        assert "population" not in b.metadata["provenance"]["extra"]


# --------------------------------------------------------------------------
# the land-index script
# --------------------------------------------------------------------------


def _load_script():
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "scripts" / "update_ghsl_land_index.py"
    spec = importlib.util.spec_from_file_location("update_ghsl_land_index", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_land_index_script_writes_and_checks(monkeypatch, tmp_path, capsys):
    import json

    mod = _load_script()
    shipped = json.loads(
        (Path(pop.__file__).parent / "data" / "ghsl_pop_tiles.json").read_text()
    )
    server = shipped["columns_by_row"]
    monkeypatch.setattr(mod, "fetch_columns_by_row", lambda *a, **k: server)
    target = tmp_path / "t.json"
    assert mod.main(["--target", str(target)]) == 0
    doc = json.loads(target.read_text())
    assert set(doc) == set(shipped)  # the same format
    assert doc["columns_by_row"] == server and doc["n_tiles"] == 375
    assert mod.main(["--check", "--target", str(target)]) == 0
    # a tile that disappears from the server is reported
    changed = {**server, "3": [c for c in server["3"] if c != 19]}
    monkeypatch.setattr(mod, "fetch_columns_by_row", lambda *a, **k: changed)
    assert mod.main(["--check", "--target", str(target)]) == 1
    assert "shipped, not on the server: R3_C19" in capsys.readouterr().out


# --------------------------------------------------------------------------
# --aoi: the area of interest of local files
# --------------------------------------------------------------------------


def test_population_modes_marker():
    assert pop.POPULATION_MODES == ("auto", "ghsl", "floor_area", "none")
    assert "POPULATION_MODES" in pop.__all__
    from pysewer.pipeline import _population_plan

    with pytest.raises(ValueError, match=r"POPULATION_MODES|auto"):
        _population_plan(123, Inputs("d", "r", "b"), manager.get_config(), None)


def test_population_modes_marker_is_lazy():
    import subprocess
    import sys

    code = (
        "import sys, pysewer\n"
        "assert 'pysewer.population' not in sys.modules\n"
        "assert pysewer.population.POPULATION_MODES[0] == 'auto'\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


AOI_BOX = "55.0,25.0,55.005,25.005"


def _run_args(*extra, base=BASE):
    return cli.build_parser().parse_args([*base, *extra])


def test_aoi_parses_and_is_checked_like_bbox(capsys):
    p = cli.build_parser()
    args = p.parse_args([*BASE, "--aoi", AOI_BOX])
    assert args.aoi == (55.0, 25.0, 55.005, 25.005)
    cli._check_run_args(p, args)
    for bad in ("1,2,3", "a,b,c,d", "nan,0,1,1", "10,0,5,1", "0,10,1,5", "0,0,181,1"):
        with pytest.raises(SystemExit) as ei:
            cli.main([*BASE, "--aoi", bad])
        assert ei.value.code == 2
    assert "--aoi" in capsys.readouterr().err


def test_aoi_has_no_area_limit():
    p = cli.build_parser()
    args = p.parse_args([*BASE, "--aoi", "10,40,12,42"])  # far above 4 km2
    cli._check_run_args(p, args)


def test_aoi_with_bbox_is_rejected(capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(["run", "--bbox", AOI_BOX, "--aoi", AOI_BOX, "--sink", "1,2"])
    assert ei.value.code == 2
    assert "--aoi" in capsys.readouterr().err


def test_aoi_needs_local_files(capsys):
    with pytest.raises(SystemExit):
        cli.main(["run", "--aoi", AOI_BOX, "--sink", "1,2"])


def test_aoi_allows_cache_dir_and_offline_but_not_fetch_options(capsys):
    p = cli.build_parser()
    cli._check_run_args(
        p, p.parse_args([*BASE, "--aoi", AOI_BOX, "--cache-dir", "c", "--offline"])
    )
    for flag in (["--crs", "32640"], ["--max-area", "5"], ["--source", "overture"]):
        with pytest.raises(SystemExit):
            cli.main([*BASE, "--aoi", AOI_BOX, *flag])
    # without --aoi these two still need --bbox
    with pytest.raises(SystemExit):
        cli.main([*BASE, "--cache-dir", "c"])


@pytest.mark.parametrize(
    ("flag", "val"),
    [
        ("--population-radius", "50"),
        ("--population-max-density", "15"),
        ("--population-m2-per-person", "40"),
        ("--population-min-area", "9"),
        ("--population-no-calibration", None),
    ],
)
def test_population_flags_with_aoi_behave_as_with_bbox(flag, val):
    p = cli.build_parser()
    extra = [flag, *([val] if val else [])]
    for area in (["--aoi", AOI_BOX], None):
        base = BASE if area else ["run", "--bbox", AOI_BOX, "--sink", "1,2"]
        for pop_args in ([], ["--population", "auto"], ["--population", "ghsl"]):
            argv = [*base, *(area or []), *pop_args, *extra]
            cli._check_run_args(p, p.parse_args(argv))  # accepted
        for pop_args in (["--population", "none"],):
            with pytest.raises(SystemExit):
                cli.main([*base, *(area or []), *pop_args, *extra])
    # without an area and without --population the flags are still rejected
    with pytest.raises(SystemExit):
        cli.main([*BASE, *extra])


def _local_files(polygons, tmp_path):
    path = tmp_path / "b.gpkg"
    polygons.to_file(path, driver="GPKG")
    return path


def _mock_grid(monkeypatch, polygons, tmp_path, calls, fail=False):
    xmin, _, _, ymax = polygons.total_bounds
    grid = tmp_path / "g.tif"
    from .test_population import _grid

    _grid(
        grid,
        np.full((40, 40), 5.0),
        crs=polygons.crs,
        x0=xmin - 500,
        y0=ymax + 500,
        size=50.0,
    )

    def fake(bbox, cache_dir=None, source="ghsl", offline=False, **kw):
        calls.append((list(bbox), cache_dir, source, offline))
        if fail:
            raise pop.PopulationConnectionError("offline in the test")
        return grid, {"source": "mock", "bbox_wgs84": list(bbox)}

    monkeypatch.setattr(pop, "fetch_population_grid", fake)


def _population_provenance(bundle):
    prov = bundle.metadata["provenance"]["extra"]
    return prov, prov["population"]


def _cli_bundle(monkeypatch, argv):
    import pysewer.pipeline as pl

    got = {}
    real = pl.generate

    def spy(*a, **k):
        got["inputs"] = a[0]
        got["kwargs"] = k
        got["bundle"] = real(*a, **k)
        return got["bundle"]

    monkeypatch.setattr(pl, "generate", spy)
    manager.reset_config()
    assert cli.main(argv) == 0
    return got


def _aoi_of(polygons):
    w, s, e, n = polygons.to_crs(4326).total_bounds
    return [
        round(w - 0.002, 5),
        round(s - 0.002, 5),
        round(e + 0.002, 5),
        round(n + 0.002, 5),
    ]


def _cli_argv(polygons, tmp_path, aoi, *extra):
    from .test_population import DEM, ROADS

    return [
        "run", "--dem", str(DEM), "--roads", str(ROADS),
        "--buildings", str(_local_files(polygons, tmp_path)),
        "--sink", "691350,2553250", "--progress", "none",
        "--aoi", ",".join(str(v) for v in aoi), *extra,
    ]  # fmt: skip


def test_aoi_sets_provenance_and_plans_ghsl(monkeypatch, tmp_path, polygons):
    calls: list = []
    _mock_grid(monkeypatch, polygons, tmp_path, calls)
    aoi = _aoi_of(polygons)
    got = _cli_bundle(monkeypatch, _cli_argv(polygons, tmp_path, aoi))
    assert got["inputs"].provenance == {"bbox_wgs84": aoi}
    assert got["kwargs"]["population"] is None  # the implicit default
    _, popu = _population_provenance(got["bundle"])
    assert popu["mode"] == "ghsl" and popu["method"] == "grid"
    assert popu["aoi"] == aoi  # edge scaling uses the given box
    assert calls[0][0] == aoi


def test_aoi_passes_cache_dir_and_offline(monkeypatch, tmp_path, polygons):
    calls: list = []
    _mock_grid(monkeypatch, polygons, tmp_path, calls)
    aoi = _aoi_of(polygons)
    argv = _cli_argv(
        polygons, tmp_path, aoi, "--cache-dir", str(tmp_path / "cc"), "--offline"
    )
    _cli_bundle(monkeypatch, argv)
    assert calls[0][1] == str(tmp_path / "cc") and calls[0][3] is True


def test_aoi_falls_back_to_floor_area_when_the_grid_fails(
    monkeypatch, tmp_path, polygons
):
    calls: list = []
    _mock_grid(monkeypatch, polygons, tmp_path, calls, fail=True)
    got = _cli_bundle(monkeypatch, _cli_argv(polygons, tmp_path, _aoi_of(polygons)))
    prov, popu = _population_provenance(got["bundle"])
    assert popu["mode"] == "ghsl" and popu["method"] == "floor_area"
    assert any("floor area" in n for n in prov["crs_notes"])


def test_cli_aoi_auto_equals_foreground_generate(monkeypatch, tmp_path, polygons):
    from .test_population import DEM, ROADS

    calls: list = []
    _mock_grid(monkeypatch, polygons, tmp_path, calls)
    aoi = _aoi_of(polygons)
    cli_got = _cli_bundle(
        monkeypatch, _cli_argv(polygons, tmp_path, aoi, "--population", "auto")
    )
    manager.reset_config()
    fg = generate(
        Inputs(DEM, ROADS, polygons, provenance={"bbox_wgs84": aoi}),
        sink=(691350, 2553250),
        population=None,
    )
    _, a = _population_provenance(cli_got["bundle"])
    _, b = _population_provenance(fg)
    keys = (
        "mode", "method", "aoi", "total_grid_population", "grid_population_unscaled",
        "assigned_population", "unassigned_population", "n_by_method",
        "n_by_use_reason", "n_buildings",
    )  # fmt: skip
    assert {k: a[k] for k in keys} == {k: b[k] for k in keys}
    assert a["assigned_population"] > 0


def test_local_files_without_aoi_still_plan_none(monkeypatch, tmp_path, polygons):

    argv = _cli_argv(polygons, tmp_path, [0, 0, 1, 1])
    i = argv.index("--aoi")
    del argv[i : i + 2]
    got = _cli_bundle(monkeypatch, argv)
    assert got["inputs"].provenance == {}
    assert "population" not in got["bundle"].metadata["provenance"]["extra"]
