# SPDX-License-Identifier: GPL-3.0-only
"""Adversarial tests of the population rules (use, floors, calibration, tiles, CLI)."""

import itertools
import json
import os
import shutil
import subprocess
import sys
import threading
from importlib import resources
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from rasterio.transform import from_origin
from shapely.geometry import box

import pysewer
import pysewer.population as pop
from pysewer import _io, cli, sources
from pysewer.config import manager
from pysewer.sources import FetchError, OfflineCacheMissError

from . import test_population as tp
from .test_sources import FakeOSM, FakeOverture, tiles  # noqa: F401

CRS = "EPSG:32633"
X0, Y0 = 500_000.0, 5_000_000.0
LEIPZIG = [12.30, 51.31, 12.31, 51.315]
LEIPZIG_B = [12.32, 51.32, 12.33, 51.325]  # same tile R3_C19, other clip
YEREVAN = [44.50, 40.18, 44.51, 40.185]  # tile R5_C22
YEREVAN_B = [44.52, 40.19, 44.53, 40.195]  # same tile, other clip
REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean_config():
    manager.reset_config()
    yield
    manager.reset_config()


def test_the_package_under_test_is_the_worktree():
    assert Path(pysewer.__file__).resolve().is_relative_to(REPO)


def _bld(rows, **cols):
    geoms = [box(x, y, x + w, y + w) for x, y, w in rows]
    return gpd.GeoDataFrame({**cols}, geometry=geoms, crs=CRS)


# --------------------------------------------------------------------------
# classify_building_use: precedence and odd values
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        # subtype unknown is skipped, the class decides
        ({"building": "garage", "subtype": "unknown"}, (False, "class")),
        ({"building": "yes", "subtype": "unknown"}, (True, "default")),
        ({"building": "house", "subtype": "unknown"}, (True, "class")),
        # the class comes first (order change): a garage stays a garage and a
        # house stays a house, whatever the subtype says
        ({"building": "garage", "subtype": "residential"}, (False, "class")),
        ({"building": "house", "subtype": "commercial"}, (True, "class")),
        ({"building": "house", "subtype": "Commercial"}, (True, "class")),
        # the subtype decides a generic or unknown class
        ({"building": "zzz", "subtype": "commercial"}, (False, "subtype")),
        ({"building": "", "subtype": "outbuilding"}, (False, "subtype")),
        ({"building": "yes", "subtype": " RESIDENTIAL "}, (True, "subtype")),
        # a subtype beats the tags
        (
            {"building": "yes", "subtype": "residential", "shop": "bakery"},
            (True, "subtype"),
        ),
        # class case
        ({"building": "House"}, (True, "class")),
        ({"building": "APARTMENTS"}, (True, "class")),
        ({"building": "  Garage  "}, (False, "class")),
        # a residential class wins over a use tag
        ({"building": "house", "shop": "bakery"}, (True, "class")),
        ({"building": "apartments", "tourism": "hotel"}, (True, "class")),
        ({"building": "apartments", "amenity": "school"}, (True, "class")),
        # multi-part classes
        ({"building": "yes;garage"}, (True, "default")),
        ({"building": "garage;shed"}, (False, "class")),
        ({"building": "garage,shed"}, (False, "class")),
        ({"building": "Garage; Shed "}, (False, "class")),
        ({"building": "house;garage"}, (True, "class")),
        ({"building": "garage;house"}, (True, "class")),
        ({"building": "yes;garage", "shop": "bakery"}, (False, "tag")),
        # a non-residential class ignores harmless tags
        ({"building": "garage", "amenity": "social_facility"}, (False, "class")),
        # generic class with amenity
        ({"building": "yes", "amenity": "social_facility"}, (True, "default")),
        ({"building": "yes", "amenity": "Social_Facility"}, (True, "default")),
        ({"building": "yes", "amenity": "school"}, (False, "tag")),
        ({"building": "yes", "amenity": "social_facility;school"}, (False, "tag")),
        ({"building": "yes", "amenity": ""}, (True, "default")),
        ({"building": "", "amenity": "school"}, (False, "tag")),
        ({"building": None, "shop": "bakery"}, (False, "tag")),
        ({"building": "yes", "office": "lawyer"}, (False, "tag")),
        ({"building": "yes", "office": " "}, (True, "default")),
        # tourism: only hotel, hostel and guest_house count
        ({"building": "yes", "tourism": "hotel"}, (False, "tag")),
        ({"building": "yes", "tourism": "HOTEL"}, (False, "tag")),
        ({"building": "yes", "tourism": "hostel"}, (False, "tag")),
        ({"building": "yes", "tourism": "guest_house"}, (False, "tag")),
        ({"building": "yes", "tourism": "museum"}, (True, "default")),
        ({"building": "yes", "tourism": "apartment"}, (True, "default")),
        # an unknown class is generic: the tags decide
        ({"building": "zzz", "shop": "bakery"}, (False, "tag")),
        ({"building": "zzz"}, (True, "default")),
        # nothing at all
        ({}, (True, "default")),
    ],
)
def test_use_edge_cases(kwargs, expected):
    assert pop.classify_building_use(**kwargs) == expected


def test_residential_amenities_is_social_facility_only():
    assert frozenset({"social_facility"}) == pop.RESIDENTIAL_AMENITIES


@pytest.mark.parametrize("missing", [None, float("nan"), np.float64("nan"), ""])
def test_use_ignores_missing_values_in_every_argument(missing):
    got = pop.classify_building_use(
        missing, subtype=missing, amenity=missing, shop=missing, office=missing,
        tourism=missing,
    )  # fmt: skip
    assert got == (True, "default")


def test_use_nan_in_one_tag_does_not_hide_another():
    assert pop.classify_building_use("yes", shop=float("nan"), amenity="school") == (
        False,
        "tag",
    )
    assert pop.classify_building_use(float("nan"), subtype="commercial") == (
        False,
        "subtype",
    )


def test_use_pandas_na_counts_as_missing():
    # a nullable string column (pandas "string" dtype or pyarrow) holds pd.NA
    got = pop.classify_building_use(
        "yes", shop=pd.NA, amenity=pd.NA, office=pd.NA, tourism=pd.NA, subtype=pd.NA
    )
    assert got == (True, "default")


# --------------------------------------------------------------------------
# frames with missing or odd tag columns
# --------------------------------------------------------------------------


def test_frame_without_any_tag_columns_is_all_default_residential():
    b = _bld([(X0 + 30 * i, Y0 - 100, 10) for i in range(3)])  # no building column
    out = pop.assign_population(b, method="floor_area")
    assert out["population_method"].tolist() == ["floor_area"] * 3
    assert out.attrs["population_provenance"]["n_by_use_reason"] == {
        "subtype": 0, "class": 0, "tag": 0, "default": 3,
    }  # fmt: skip


def test_osm_frame_with_building_only():
    b = _bld([(X0, Y0 - 100, 10), (X0 + 30, Y0 - 100, 10)], building=["yes", "garage"])
    out = pop.assign_population(b, method="floor_area")
    assert out["population_method"].tolist() == ["floor_area", "non_residential"]


def test_overture_frame_with_subtype_only():
    b = _bld([(X0, Y0 - 100, 10), (X0 + 30, Y0 - 100, 10)], subtype=["civic", None])
    out = pop.assign_population(b, method="floor_area")
    assert out["population_method"].tolist() == ["non_residential", "floor_area"]
    assert out.attrs["population_provenance"]["n_by_use_reason"]["subtype"] == 1


def test_column_names_are_case_insensitive_and_nan_columns_are_fine():
    b = _bld(
        [(X0, Y0 - 100, 10), (X0 + 30, Y0 - 100, 10), (X0 + 60, Y0 - 100, 10)],
        BUILDING=["Yes", "YES", "Garage"],
        Shop=[np.nan, "bakery", np.nan],
        amenity=[None, None, None],
    )
    out = pop.assign_population(b, method="floor_area")
    assert out["population_method"].tolist() == [
        "floor_area", "non_residential", "non_residential",
    ]  # fmt: skip


def test_all_nan_float_tag_column():
    b = _bld(
        [(X0, Y0 - 100, 10), (X0 + 30, Y0 - 100, 10)],
        building=["yes", "yes"],
        shop=[np.nan, np.nan],
    )
    assert b["shop"].dtype == float
    out = pop.assign_population(b, method="floor_area")
    assert out["population_method"].tolist() == ["floor_area", "floor_area"]


@pytest.fixture
def osm(monkeypatch):
    return FakeOSM(monkeypatch)


@pytest.fixture
def ovt(monkeypatch):
    return FakeOverture(monkeypatch)


def test_osm_fetch_without_tag_columns_gives_empty_use_tags(osm, tiles, tmp_path):  # noqa: F811
    # the fake features have only the "building" column
    assert list(osm.feats.columns) == ["building", "geometry"]
    b = sources.fetch_inputs(LEIPZIG, cache_dir=tmp_path / "c").buildings
    for tag in ("amenity", "shop", "office", "tourism"):
        assert (b[tag] == "").all()
    b = b.to_crs(CRS) if b.crs.is_geographic else b
    out = pop.assign_population(b, method="floor_area", min_area_m2=1)
    assert (out["population_method"] == "floor_area").all()


def test_overture_fetch_without_subtype_and_class(ovt, tiles, tmp_path):  # noqa: F811
    ovt.buildings = ovt.buildings.drop(columns=["class"])
    assert "subtype" not in ovt.buildings
    b = sources.fetch_inputs(LEIPZIG, cache_dir=tmp_path / "c", source="overture")
    assert (b.buildings["subtype"] == "").all()
    assert (b.buildings["building"] == "").all()
    assert len(b.buildings) >= 1


# --------------------------------------------------------------------------
# floors
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("height", "floors"),
    [
        (2.9, 1.0),  # floor(0.9667) = 0 -> at least 1
        (3.0, 1.0),  # floor(1.0)
        (5.99, 1.0),  # floor(1.9967)
        (6.0, 2.0),  # floor(2.0)
        (8.99, 2.0),  # floor(2.9967)
        (9.0, 3.0),  # floor(3.0)
        (0.5, 1.0),  # at least 1
    ],
)
def test_floors_from_height(height, floors):
    b = _bld([(X0, Y0 - 100, 10)], height=[height])
    assert pop._floors(b, 1.0, 3.0).tolist() == [floors]


def test_floors_from_height_end_to_end():
    # 10 m x 10 m = 100 m2; height 6.0 -> 2 floors; 200 m2 / 35 m2 per person
    b = _bld([(X0, Y0 - 100, 10)], height=[6.0], building=["house"])
    out = pop.assign_population(b, method="floor_area")
    assert out["population"].iloc[0] == pytest.approx(200 / 35, rel=1e-12)


def test_floor_height_parameter():
    b = _bld([(X0, Y0 - 100, 10)], height=[8.0])
    assert pop._floors(b, 1.0, 4.0).tolist() == [2.0]  # floor(8 / 4)
    assert pop._floors(b, 1.0, 2.5).tolist() == [3.0]  # floor(3.2)


@pytest.mark.parametrize("height", [-3.0, -0.1, np.nan, None])
def test_bad_height_gives_the_default_floors(height):
    b = _bld([(X0, Y0 - 100, 10)], height=[height])
    assert pop._floors(b, 2.0, 3.0).tolist() == [2.0]


def test_building_height_column_is_used():
    b = _bld([(X0, Y0 - 100, 10)], **{"building:height": [9.0]})
    assert pop._floors(b, 1.0, 3.0).tolist() == [3.0]
    b2 = _bld([(X0, Y0 - 100, 10)], height=[6.0], **{"building:height": [9.0]})
    assert pop._floors(b2, 1.0, 3.0).tolist() == [2.0]  # "height" comes first


@pytest.mark.parametrize(
    ("levels", "floors"),
    [("3;4", 3.0), ("2.5", 2.5), ("3", 3.0), (" 4 ", 4.0), ("0", 1.0), (5, 5.0)],
)
def test_levels_with_odd_text(levels, floors):
    b = _bld([(X0, Y0 - 100, 10)], levels=[levels])
    assert pop._floors(b, 1.0, 3.0).tolist() == [floors]


def test_levels_text_without_a_number_falls_back_to_height():
    b = _bld([(X0, Y0 - 100, 10)], levels=["many"], height=[9.0])
    assert pop._floors(b, 1.0, 3.0).tolist() == [3.0]


def test_levels_win_over_height_and_nan_levels_do_not():
    b = _bld(
        [(X0, Y0 - 100, 10), (X0 + 30, Y0 - 100, 10)],
        levels=["3;4", None],
        height=[30.0, 12.0],
    )
    assert pop._floors(b, 1.0, 3.0).tolist() == [3.0, 4.0]


# --------------------------------------------------------------------------
# calibration
# --------------------------------------------------------------------------


def _single(cell_people, size=20.0, **kw):
    """One building of ``size`` x ``size`` m inside one 100 m cell, one far away."""
    rows = [(X0 + 10, Y0 - 90, size), (X0 + 400, Y0 - 90, size)]
    b = _bld(rows, building=["house", "house"], **kw)
    data = np.full((1, 1), float(cell_people))
    return b, (data, from_origin(X0, Y0, 100.0, 100.0), CRS)


def _cal(out):
    return out.attrs["population_provenance"]["calibration"]


@pytest.mark.parametrize(
    ("people", "value"),
    [
        (40.0, 10.0),  # 400 m2 / 40 people = 10, the lower bound
        (2.0, 200.0),  # 400 m2 / 2 people = 200, the upper bound
        (4.0, 100.0),  # 400 / 4
    ],
)
def test_calibration_at_the_bounds_is_used(people, value):
    b, grid = _single(people)
    out = pop.assign_population(b, grid, calibration_min_buildings=1)
    cal = _cal(out)
    assert cal["used"] is True and cal["reason"] == "calibrated"
    assert cal["m2_per_person"] == pytest.approx(value, rel=1e-12)
    # the fallback building: 400 m2 / value people
    assert out["population"].iloc[1] == pytest.approx(400.0 / value, rel=1e-12)
    assert out["population_method"].tolist() == ["grid", "floor_area"]


def test_calibration_just_above_200_is_not_used():
    b, grid = _single(1.99)  # 400 / 1.99 = 201.0 m2 per person
    out = pop.assign_population(b, grid, calibration_min_buildings=1)
    cal = _cal(out)
    assert cal["used"] is False and cal["n_covered_buildings"] == 1
    assert cal["m2_per_person"] == pytest.approx(400 / 1.99, rel=1e-12)
    assert "outside" in cal["reason"]
    # falls back to the parameter: 400 / 35
    assert out["population"].iloc[1] == pytest.approx(400 / 35, rel=1e-12)
    assert out.attrs["population_provenance"]["m2_per_person_used"] == 35.0


def test_calibration_below_10_needs_no_density_cap():
    # no cap: the cell may put 44 people on 400 m2 (9.09 m2 per person)
    b, grid = _single(44.0)
    out = pop.assign_population(
        b, grid, calibration_min_buildings=1, max_density_m2_per_person=None
    )
    cal = _cal(out)
    assert cal["used"] is False and cal["m2_per_person"] == pytest.approx(400 / 44)
    assert out["population"].iloc[0] == pytest.approx(44.0, rel=1e-12)
    assert out["population"].iloc[1] == pytest.approx(400 / 35, rel=1e-12)


def test_calibration_with_cap_none_has_lower_bound_10():
    b, grid = _single(40.0)  # exactly 10
    out = pop.assign_population(
        b, grid, calibration_min_buildings=1, max_density_m2_per_person=None
    )
    assert _cal(out)["used"] is True
    assert out["population"].iloc[1] == pytest.approx(400 / 10, rel=1e-12)


def test_calibration_lower_bound_follows_a_higher_cap():
    # cap 50: the cell gives 400 / 50 = 8 people at most, so the value is 50
    b, grid = _single(100.0)
    out = pop.assign_population(
        b,
        grid,
        calibration_min_buildings=1,
        max_density_m2_per_person=50.0,
        m2_per_person=60.0,
    )
    cal = _cal(out)
    assert cal["m2_per_person"] == pytest.approx(50.0, rel=1e-9)
    assert out["population"].iloc[0] == pytest.approx(8.0, rel=1e-9)  # 400 / 50


def _many(n_covered, cell_people, n_far=1):
    rows = []
    for k in range(n_covered):
        i, j = divmod(k, 5)
        rows.append((X0 + 1 + 20 * i, Y0 - 99 + 20 * j, 18.0))
    rows += [(X0 + 300 + 30 * k, Y0 - 50, 18.0) for k in range(n_far)]
    b = _bld(rows, building=["house"] * len(rows))
    data = np.full((1, 1), float(cell_people))
    return b, (data, from_origin(X0, Y0, 100.0, 100.0), CRS)


def test_calibration_19_buildings_not_used_20_used():
    # 324 m2 each; 20 buildings: 6480 m2 / 80 people = 81 m2 per person
    b, grid = _many(20, 80.0)
    cal = _cal(pop.assign_population(b, grid))
    assert cal["used"] is True and cal["n_covered_buildings"] == 20
    assert cal["m2_per_person"] == pytest.approx(81.0, rel=1e-12)
    # 19 buildings: 6156 m2 / 76 people = 81 m2 per person, but too few buildings
    b, grid = _many(19, 76.0)
    out = pop.assign_population(b, grid)
    cal = _cal(out)
    assert cal["used"] is False and cal["n_covered_buildings"] == 19
    assert "20" in cal["reason"]
    assert out["population"].iloc[-1] == pytest.approx(324 / 35, rel=1e-12)


def test_calibration_min_buildings_is_a_parameter():
    b, grid = _many(19, 76.0)
    assert _cal(pop.assign_population(b, grid, calibration_min_buildings=19))["used"]
    assert not _cal(pop.assign_population(b, grid, calibration_min_buildings=20))[
        "used"
    ]


def test_calibration_applied_to_a_fallback_building_uses_its_floors():
    b, grid = _many(20, 80.0)
    b["levels"] = [None] * 20 + [3]  # the far building has 3 floors
    out = pop.assign_population(b, grid)
    # calibrated value: the covered buildings have 1 floor: 6480 / 80 = 81;
    # fallback: 324 m2 x 3 floors / 81 = 12 people
    assert _cal(out)["m2_per_person"] == pytest.approx(81.0, rel=1e-12)
    assert out["population"].iloc[-1] == pytest.approx(12.0, rel=1e-12)
    assert out.attrs["population_provenance"]["m2_per_person_used"] == pytest.approx(
        81.0, rel=1e-12
    )


def test_calibrated_fallback_never_exceeds_the_density_cap():
    # lowest possible value: exactly the cap (10 m2 per person)
    b, grid = _single(40.0)
    b["levels"] = [None, 5]
    out = pop.assign_population(b, grid, calibration_min_buildings=1)
    assert _cal(out)["used"] is True
    # 400 m2 x 5 floors / 10 = 200 people = the cap of that building
    cap = 400.0 * 5 / 10.0
    assert out["population"].iloc[1] <= cap * (1 + 1e-12)
    assert out["population"].iloc[1] == pytest.approx(200.0, rel=1e-12)


def test_calibration_method_grid_is_not_used_and_says_so():
    b, grid = _many(25, 100.0)
    out = pop.assign_population(b, grid, method="grid")
    cal = _cal(out)
    assert cal["requested"] is True and cal["used"] is False
    assert "grid" in cal["reason"]
    assert out["population_method"].iloc[-1] == "grid_uncovered"
    assert out["population"].iloc[-1] == 0.0


def test_calibration_off_and_without_grid_say_so():
    b, grid = _many(25, 100.0)
    off = _cal(pop.assign_population(b, grid, calibrate=False))
    assert off["requested"] is False and off["used"] is False and off["reason"]
    none = _cal(pop.assign_population(b, method="floor_area"))
    assert none["used"] is False and none["reason"] == "no grid"


def test_calibration_is_computed_before_redistribution():
    # the cell has 2 buildings of 18 x 18 and a third one in the next, empty
    # cell; the pool of the full cell goes to the third by the redistribution.
    # The calibration counts only the 2 buildings that the cell covers
    # directly (min 2 buildings).
    rows = [
        (X0 + 5, Y0 - 50, 18.0),
        (X0 + 40, Y0 - 50, 18.0),
        (X0 + 130, Y0 - 50, 18.0),
    ]
    b = _bld(rows, building=["house"] * 3)
    data = np.array([[100.0, 0.0]])
    grid = (data, from_origin(X0, Y0, 100.0, 100.0), CRS)
    out = pop.assign_population(
        b, grid, calibration_min_buildings=2, max_density_m2_per_person=1.0
    )
    cal = _cal(out)
    assert cal["n_covered_buildings"] == 2
    # direct people 100 on 648 m2 -> 6.48 m2 per person (cap 1 allows it)
    assert cal["m2_per_person"] == pytest.approx(648.0 / 100.0, rel=1e-12)
    assert cal["used"] is False  # 6.48 < 10


def test_calibration_property_group_2_invariant_holds():
    used = 0
    for seed in range(30):
        rng = np.random.default_rng(seed)
        n = 45
        xs = X0 + rng.uniform(-30, 430, n)
        ys = Y0 - rng.uniform(-30, 430, n)
        ws = rng.uniform(4.0, 22.0, n)
        b = _bld(
            list(zip(xs, ys, ws, strict=True)),
            building=rng.choice(["house", "yes", "garage", "apartments"], n),
            levels=rng.choice([None, "1", "2", "4;5", "3"], n),
        )
        data = np.where(rng.random((4, 4)) < 0.25, 0.0, rng.uniform(5, 400, (4, 4)))
        grid = (data, from_origin(X0, Y0, 100.0, 100.0), CRS)
        # the buildings only overlap a part of the 4 x 4 cells: their bounding
        # box decides which cells count
        for cap in (10.0, None, 25.0):
            out = pop.assign_population(
                b,
                grid,
                calibration_min_buildings=3,
                max_density_m2_per_person=cap,
                m2_per_person=35.0 if cap != 25.0 else 40.0,
            )
            prov = out.attrs["population_provenance"]
            lhs = (
                out["population"].sum()
                - prov["floor_area_population"]
                + prov["unassigned_population"]
            )
            assert lhs == pytest.approx(
                prov["total_grid_population"], rel=1e-9, abs=1e-7
            )
            assert (out["population"] >= 0).all()
            assert np.isfinite(out["population"]).all()
            used += int(prov["calibration"]["used"])
    assert used >= 5  # the loop really exercises the calibration


def test_calibration_property_fallback_stays_under_the_cap():
    checked = 0
    for seed in range(30):
        rng = np.random.default_rng(100 + seed)
        n = 40
        xs = X0 + rng.uniform(-30, 430, n)
        ys = Y0 - rng.uniform(-30, 430, n)
        ws = rng.uniform(6.0, 20.0, n)
        b = _bld(list(zip(xs, ys, ws, strict=True)), building=["house"] * n)
        data = rng.uniform(5, 300, (4, 4))
        grid = (data, from_origin(X0, Y0, 100.0, 100.0), CRS)
        out = pop.assign_population(b, grid, calibration_min_buildings=3)
        prov = out.attrs["population_provenance"]
        fb = (out["population_method"] == "floor_area").to_numpy()
        if not fb.any():
            continue
        # floors are 1 here: people <= footprint area / cap (10 m2 per person)
        room = out.geometry.area.to_numpy() / 10.0
        assert (out["population"].to_numpy()[fb] <= room[fb] * (1 + 1e-12)).all()
        checked += int(prov["calibration"]["used"])
    assert checked >= 3


# --------------------------------------------------------------------------
# retry helper
# --------------------------------------------------------------------------


def test_with_retry_waits_double_and_are_capped_by_the_budget(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(_io.time, "sleep", sleeps.append)
    calls = []

    def boom():
        calls.append(1)
        raise ConnectionError("down")

    with pytest.raises(ConnectionError):
        _io.with_retry(boom, 3, 1.0, lambda e: True)
    # budget 3 x 1 = 3 s: waits 1, 2, then min(4, 3 - 3) = 0
    assert sleeps == [1.0, 2.0, 0.0] and len(calls) == 4


def test_with_retry_does_not_retry_a_permanent_error_and_returns_a_value(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(_io.time, "sleep", sleeps.append)
    state = {"n": 0}

    def flaky():
        state["n"] += 1
        if state["n"] < 3:
            raise ConnectionError("x")
        return "ok"

    assert _io.with_retry(flaky, 5, 0.5, lambda e: True) == "ok"
    assert sleeps == [0.5, 1.0]  # budget 2.5: 0.5, 1.0
    with pytest.raises(ValueError, match="bad"):
        _io.with_retry(lambda: (_ for _ in ()).throw(ValueError("bad")), 5, 1.0,
                       lambda e: False)  # fmt: skip
    assert sleeps == [0.5, 1.0]


def test_with_retry_zero_retries_calls_once(monkeypatch):
    monkeypatch.setattr(_io.time, "sleep", lambda s: pytest.fail("slept"))
    n = []
    with pytest.raises(OSError):
        _io.with_retry(lambda: n.append(1) or (_ for _ in ()).throw(OSError()), 0,
                       1.0, lambda e: True)  # fmt: skip
    assert n == [1]


def test_tile_download_retries_with_capped_doubling_wait(monkeypatch, tmp_path):
    import urllib.error

    sleeps: list[float] = []
    monkeypatch.setattr(_io.time, "sleep", sleeps.append)
    calls: list[str] = []

    def download(url, dest):
        calls.append(url)
        raise urllib.error.URLError("no route")

    with pytest.raises(pop.PopulationConnectionError):
        pop.fetch_population_grid(
            LEIPZIG, tmp_path / "c", download=download, retries=2, retry_wait=0.5
        )
    # 3 calls; budget 2 x 0.5 = 1.0: waits 0.5, then min(1.0, 0.5) = 0.5
    assert len(calls) == 3 and sleeps == [0.5, 0.5]
    assert not list((tmp_path / "c" / "ghsl").glob("*"))


# --------------------------------------------------------------------------
# tile cache
# --------------------------------------------------------------------------


def _urls_tile(calls):
    return [tp._tile_name_of(c).rsplit("_V1_0_", 1)[1] for c in calls]


def test_two_boxes_in_two_tiles_download_twice_then_work_offline(tmp_path):
    calls: list[str] = []
    dl = tp._fake_download(tmp_path, calls)
    cache = tmp_path / "cache"
    pop.fetch_population_grid(LEIPZIG, cache, download=dl)
    pop.fetch_population_grid(YEREVAN, cache, download=dl)
    assert _urls_tile(calls) == ["R3_C19", "R5_C22"]
    assert len(list((cache / "ghsl").glob("*.zip"))) == 2
    # new boxes in both tiles: no new request, also offline
    for bbox in (LEIPZIG_B, YEREVAN_B):
        path, prov = pop.fetch_population_grid(bbox, cache, offline=True)
        assert path.exists() and prov["cache_hit"] is False
        assert prov["tile_cache"]["bytes_downloaded"] == 0
        assert (
            prov["tile_cache"]["misses"] == [] and len(prov["tile_cache"]["hits"]) == 1
        )
    pop.fetch_population_grid(LEIPZIG_B, cache, download=dl)  # online, cached clip
    pop.fetch_population_grid(YEREVAN_B, cache, download=dl)
    assert len(calls) == 2


def test_html_page_instead_of_a_zip_is_a_fetch_error_and_leaves_nothing(tmp_path):
    cache = tmp_path / "cache"

    def download(url, dest):
        dest.write_text("<!DOCTYPE html><html><body>Service unavailable</body></html>")

    with pytest.raises(FetchError, match="R3_C19"):
        pop.fetch_population_grid(LEIPZIG, cache, download=download)
    assert not list((cache / "ghsl").glob("*"))
    assert not list(cache.glob("population_ghsl_*"))
    assert not list(cache.rglob("*.tmp"))


def test_failed_download_does_not_poison_the_next_try(tmp_path):
    cache = tmp_path / "cache"
    calls: list[str] = []
    with pytest.raises(FetchError):
        pop.fetch_population_grid(
            LEIPZIG,
            cache,
            download=tp._fake_download(tmp_path, calls, behave={"R3_C19": "truncated"}),
        )
    path, _ = pop.fetch_population_grid(
        LEIPZIG, cache, download=tp._fake_download(tmp_path, calls)
    )
    assert path.exists() and len(calls) == 2


def test_cached_zip_corrupted_on_disk_is_removed_and_downloaded_again(tmp_path):
    cache = tmp_path / "cache"
    calls: list[str] = []
    dl = tp._fake_download(tmp_path, calls)
    pop.fetch_population_grid(LEIPZIG, cache, download=dl)
    (zp,) = (cache / "ghsl").glob("*.zip")
    good = zp.read_bytes()
    zp.write_bytes(good[: len(good) // 2])  # a half-written file
    with pytest.raises(FetchError, match="R3_C19"):
        pop.fetch_population_grid(LEIPZIG_B, cache, download=dl)
    assert not zp.exists()
    assert len(calls) == 1  # the failing call did not download in the same run
    path, prov = pop.fetch_population_grid(LEIPZIG_B, cache, download=dl)
    assert len(calls) == 2 and zp.exists() and path.exists()
    assert prov["tile_cache"]["misses"] != []


def test_cached_zip_of_zero_bytes_is_removed(tmp_path):
    cache = tmp_path / "cache"
    pop.fetch_population_grid(LEIPZIG, cache, download=tp._fake_download(tmp_path, []))
    (zp,) = (cache / "ghsl").glob("*.zip")
    zp.write_bytes(b"")
    with pytest.raises(FetchError):
        pop.fetch_population_grid(LEIPZIG_B, cache, offline=True)
    assert not zp.exists()


def test_offline_without_any_cache_raises_and_makes_no_request(tmp_path):
    def download(url, dest):
        pytest.fail("offline must not download")

    with pytest.raises(OfflineCacheMissError):
        pop.fetch_population_grid(
            YEREVAN, tmp_path / "c", offline=True, download=download
        )


def test_unique_tmp_names_across_threads(tmp_path):
    base = tmp_path / "x.tif"
    names: list[Path] = []
    lock = threading.Lock()
    barrier = threading.Barrier(8)

    def work():
        barrier.wait()
        mine = [_io.unique_tmp(base) for _ in range(100)]
        with lock:
            names.extend(mine)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(names) == 800 and len(set(names)) == 800
    assert all(n.parent == base.parent and n != base for n in names)
    assert all(n.name.startswith("x.tif.") and n.name.endswith(".tmp") for n in names)


def test_unique_tmp_suffix_and_pid_in_name():
    p = _io.unique_tmp(Path("d/a.zip"), ".part")
    assert p.name.endswith(".part") and f".{os.getpid()}." in p.name
    assert p.parent == Path("d")


# --------------------------------------------------------------------------
# land index
# --------------------------------------------------------------------------


def _raw_index():
    path = resources.files("pysewer") / "data" / "ghsl_pop_tiles.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_land_index_has_the_four_city_tiles():
    land = pop.ghsl_land_tiles()
    for name, tile in {"Leipzig": (3, 19), "Yerevan": (5, 22), "Santiago": (14, 12),
                       "Amman": (6, 22)}.items():  # fmt: skip
        assert tile in land, name


def test_land_index_has_no_duplicates_and_matches_its_header():
    raw = _raw_index()
    pairs = [(int(r), c) for r, cols in raw["columns_by_row"].items() for c in cols]
    assert len(pairs) == len(set(pairs)) == len(pop.ghsl_land_tiles()) == raw["n_tiles"]
    for cols in raw["columns_by_row"].values():
        assert cols == sorted(cols)
    # the grid has 18 rows and 36 columns (648 tiles)
    assert all(1 <= r <= 18 and 1 <= c <= 36 for r, c in pairs)
    assert len(pairs) < 648


def test_land_index_is_cached_and_immutable():
    assert pop.ghsl_land_tiles() is pop.ghsl_land_tiles()
    assert isinstance(pop.ghsl_land_tiles(), frozenset)


def test_open_sea_tile_is_not_in_the_index():
    assert (8, 25) not in pop.ghsl_land_tiles()  # the sea tile of the fetch tests


# --------------------------------------------------------------------------
# packaging and imports
# --------------------------------------------------------------------------


def test_pyproject_ships_the_tile_index():
    import tomllib

    cfg = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    assert "data/*.json" in cfg["tool"]["setuptools"]["package-data"]["pysewer"]
    assert (REPO / "pysewer" / "data" / "ghsl_pop_tiles.json").is_file()


@pytest.mark.skipif(
    not (REPO / ".git").exists() or shutil.which("git") is None,
    reason="needs a git checkout and the git command",
)
def test_gitignore_does_not_hide_the_tile_index():
    r = subprocess.run(
        ["git", "check-ignore", "-q", "pysewer/data/ghsl_pop_tiles.json"],
        cwd=REPO,
        capture_output=True,
    )
    assert r.returncode == 1  # 1 = not ignored


@pytest.mark.parametrize("module", ["pysewer", "pysewer._io", "pysewer.population"])
def test_import_stays_light(module):
    code = (
        f"import sys, {module}; "
        "bad = [m for m in ('matplotlib', 'osmnx') if m in sys.modules]; "
        "print(','.join(bad)); sys.exit(1 if bad else 0)"
    )
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    r = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )
    assert r.returncode == 0, f"{module} loaded: {r.stdout} {r.stderr[-300:]}"


# --------------------------------------------------------------------------
# cache names of unchanged sources
# --------------------------------------------------------------------------


def test_roads_cache_names_equal_the_values_before_the_change():
    # computed with pysewer at origin/main (e2e734c), before pysewer._io existed
    c = Path("c")
    assert (
        sources._roads_cache_path(c, LEIPZIG, sources.DEFAULT_HIGHWAY).name
        == "roads_ac2876a864fc8e78.gpkg"
    )
    assert (
        sources._roads_cache_path(c, LEIPZIG, ["residential"]).name
        == "roads_08c1b5abd645d75e.gpkg"
    )
    assert (
        sources._roads_cache_path(
            c, [-0.5, 0.2, -0.4, 0.3], ["service", "primary"]
        ).name
        == "roads_dde17505c644b64f.gpkg"
    )  # the highway list is sorted for the key


def test_roads_cache_name_rounds_the_box_to_five_decimals():
    c = Path("c")
    a = sources._roads_cache_path(
        c, [12.300001, 51.310001, 12.31, 51.315], ["residential"]
    )
    assert a.name == "roads_08c1b5abd645d75e.gpkg"
    assert _io.round_bbox([12.300004, 51.3, 12.31, 51.3150049]) == [
        12.3,
        51.3,
        12.31,
        51.315,
    ]


# --------------------------------------------------------------------------
# CLI rejection matrix, against docs/source/user_guide/cli.rst (Population block)
# --------------------------------------------------------------------------

FLAGS = {
    "--population-units": "per_ha",
    "--population-max-density": "15",
    "--population-radius": "100",
    "--population-m2-per-person": "40",
    "--population-min-area": "12",
    "--population-no-calibration": None,
    "--population": None,  # placeholder, replaced below
}
PATH_ARG = "zensus.tif"


def _documented_ok(flag, population, bbox):
    """
    The rules of docs/source/user_guide/cli.rst, "Population" block.

    * units: needs a raster path.
    * max-density, radius, no-calibration: need a grid (ghsl or a path); the
      default with --bbox is ghsl; not floor_area, not none, not absent with
      own files.
    * m2-per-person, min-area: need the estimate (everything except none, and
      absent with own files).
    """
    effective = population
    if population is None and bbox:
        effective = "ghsl"
    if flag == "--population-units":
        return population == "PATH"
    if flag in (
        "--population-max-density",
        "--population-radius",
        "--population-no-calibration",
    ):
        return effective in ("ghsl", "PATH")
    return effective in ("ghsl", "floor_area", "PATH")


def _argv(flag, population, bbox):
    argv = ["run", "--sink", "1,2"]
    if bbox:
        argv += ["--bbox", "12.30,51.31,12.31,51.315"]
    else:
        argv += ["--dem", "d", "--roads", "r", "--buildings", "b"]
    if population is not None:
        argv += ["--population", PATH_ARG if population == "PATH" else population]
    value = FLAGS[flag]
    argv += [flag] + ([value] if value is not None else [])
    return argv


MATRIX = list(
    itertools.product(
        [f for f in FLAGS if f != "--population"],
        [None, "none", "floor_area", "ghsl", "PATH"],
        [True, False],
    )
)


@pytest.mark.parametrize(("flag", "population", "bbox"), MATRIX)
def test_cli_rejection_matrix_matches_the_docs(flag, population, bbox, capsys):
    p = cli.build_parser()
    args = p.parse_args(_argv(flag, population, bbox))
    if _documented_ok(flag, population, bbox):
        cli._check_run_args(p, args)
    else:
        with pytest.raises(SystemExit) as ei:
            cli._check_run_args(p, args)
        assert ei.value.code == 2
        assert flag in capsys.readouterr().err


def test_cli_matrix_covers_all_documented_flags():
    text = (REPO / "docs" / "source" / "user_guide" / "cli.rst").read_text(encoding="utf-8")
    for flag in FLAGS:
        if flag != "--population":
            assert f"``{flag}" in text
    assert len(MATRIX) == 6 * 5 * 2


@pytest.mark.parametrize("population", ["NONE", "None", "Floor_Area", "GHSL"])
def test_cli_population_mode_is_case_insensitive_in_the_rules(population, capsys):
    p = cli.build_parser()
    flag = "--population-radius"
    args = p.parse_args(
        [*_argv(flag, None, False)[:-2], "--population", population, flag, "5"]
    )
    bad = population.lower() in ("none", "floor_area")
    if bad:
        with pytest.raises(SystemExit):
            cli._check_run_args(p, args)
    else:
        cli._check_run_args(p, args)


@pytest.mark.parametrize("flag", ["--population-max-density", "--population-radius"])
def test_cli_zero_switches_off_and_is_accepted_with_a_grid(flag):
    p = cli.build_parser()
    args = p.parse_args(
        ["run", "--bbox", "12.30,51.31,12.31,51.315", "--sink", "1,2", flag, "0"]
    )
    cli._check_run_args(p, args)
    opts = cli._population_options(args)
    key = {
        "--population-max-density": "max_density_m2_per_person",
        "--population-radius": "redistribute_radius_m",
    }[flag]
    assert not opts[key]  # None for the cap, 0 for the radius


@pytest.mark.parametrize(
    "flag", ["--population-m2-per-person", "--population-min-area"]
)
@pytest.mark.parametrize("value", ["0", "-0.5", "-100", "nan"])
def test_cli_rejects_non_positive_and_nan_values(flag, value, capsys):
    p = cli.build_parser()
    args = p.parse_args(
        ["run", "--bbox", "12.30,51.31,12.31,51.315", "--sink", "1,2", flag, value]
    )
    with pytest.raises(SystemExit) as ei:
        cli._check_run_args(p, args)
    assert ei.value.code == 2
    assert flag in capsys.readouterr().err


def test_cli_all_new_flags_together_with_a_grid_pass():
    p = cli.build_parser()
    args = p.parse_args(
        ["run", "--bbox", "12.30,51.31,12.31,51.315", "--sink", "1,2",
         "--population-m2-per-person", "40", "--population-min-area", "12",
         "--population-no-calibration"]
    )  # fmt: skip
    cli._check_run_args(p, args)
    assert cli._population_options(args) == {
        "m2_per_person": 40.0,
        "min_area_m2": 12.0,
        "calibrate": False,
    }


def test_cli_no_population_flag_gives_no_options():
    p = cli.build_parser()
    args = p.parse_args(["run", "--bbox", "12.30,51.31,12.31,51.315", "--sink", "1,2"])
    assert cli._population_options(args) is None
