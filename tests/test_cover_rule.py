# SPDX-FileCopyrightText: 2025 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only
"""The cover rule: each pipe lies at least at max(tmin, min_cover + diameter)."""

from pathlib import Path

import pytest

import pysewer
from pysewer.bundle import NetworkBundle
from pysewer.config.manager import get_config, reset_config, set_config
from pysewer.config.settings import validate_config_values
from pysewer.optimization import _lay_edge, min_invert_depth

TEST_DATA = Path("tests") / "test_data"
SINK = (691350, 2553250)
EPS = 1e-6


@pytest.fixture(autouse=True)
def _clean_config():
    reset_config()
    yield
    reset_config()


def _flat(length=100.0, z=100.0, n=11):
    return [(length * i / (n - 1), z) for i in range(n)]


# ------------------------------------------------------------ min_invert_depth
@pytest.mark.parametrize(
    ("diameter", "tmin", "min_cover", "expected"),
    [
        (0.2, 0.25, 0.25, 0.45),  # cover governs
        (0.5, 0.25, 0.25, 0.75),
        (0.2, 1.0, 0.25, 1.0),  # tmin governs
        (0.3, 0.25, 1.0, 1.3),
        (0.0, 0.25, 0.0, 0.25),
    ],
)
def test_min_invert_depth(diameter, tmin, min_cover, expected):
    assert min_invert_depth(diameter, tmin=tmin, min_cover=min_cover) == pytest.approx(expected)


def test_min_invert_depth_reads_the_config():
    set_config(custom_settings_dict={"optimization": {"tmin": 0.3, "min_cover": 0.9}})
    assert min_invert_depth(0.2) == pytest.approx(1.1)


def test_default_tmax_is_6_m():
    assert get_config().optimization.tmax == 6.0


# ------------------------------------------------------------------ _lay_edge
def test_gravity_pipe_starts_at_its_minimum_depth():
    kind, out, td, head = _lay_edge(
        _flat(), inflow_depth=0.0, min_slope=-0.005,
        t_gravity=0.75, t_pressure=0.55, start_depth=0.25,
    )
    assert kind == "gravity" and head == pytest.approx(0.75)
    # the invert is 0.75 m below the ground at the start, then falls at the slope
    assert 100.0 - td[0][1] == pytest.approx(0.75)
    assert out == pytest.approx(0.75 + 100 * 0.005)


def test_gravity_pipe_never_shallower_than_its_minimum_depth():
    # falling ground: the pipe follows the ground at the minimum depth
    profile = [(10.0 * i, 100.0 - 0.5 * i) for i in range(11)]
    kind, _, td, _ = _lay_edge(
        profile, inflow_depth=0.0, min_slope=-0.005,
        t_gravity=0.6, t_pressure=0.55, start_depth=0.25,
    )
    assert kind == "gravity"
    assert all(z - inv >= 0.6 - EPS for (_, z), (_, inv) in zip(profile, td, strict=True))


def test_deep_inflow_continues_without_station():
    kind, out, td, _ = _lay_edge(
        _flat(), inflow_depth=2.0, min_slope=-0.005,
        t_gravity=0.45, t_pressure=0.55, start_depth=0.25,
    )
    assert kind == "gravity"
    assert 100.0 - td[0][1] == pytest.approx(2.0)
    assert out == pytest.approx(2.5)


def test_lifting_station_restarts_at_minimum_depth():
    # tmax 6 m: an inflow at 5.8 m cannot fall 0.5 m more on flat ground
    kind, out, td, head = _lay_edge(
        _flat(), inflow_depth=5.8, min_slope=-0.005,
        t_gravity=0.45, t_pressure=0.55, start_depth=0.25,
    )
    assert kind == "lift" and head == pytest.approx(0.45)
    assert 100.0 - td[0][1] == pytest.approx(0.45)
    assert out == pytest.approx(0.95)


def test_pressure_main_lies_at_its_own_minimum_depth():
    # rising ground: gravity is impossible even from the minimum depth
    profile = [(10.0 * i, 100.0 + 1.0 * i) for i in range(11)]
    kind, out, td, _ = _lay_edge(
        profile, inflow_depth=0.0, min_slope=-0.005,
        t_gravity=0.45, t_pressure=0.55, start_depth=0.25,
    )
    assert kind == "pump" and out == 0
    assert 100.0 - td[0][1] == pytest.approx(0.55)
    assert 110.0 - td[-1][1] == pytest.approx(0.55)


# -------------------------------------------------------------- whole network
def _design(**optimization):
    set_config(custom_settings_dict={"optimization": optimization} if optimization else None)
    md = pysewer.ModelDomain(
        TEST_DATA / "dem.tif",
        TEST_DATA / "roads_clipped.shp",
        TEST_DATA / "buildings_clipped.shp",
    )
    md.add_sink(SINK)
    sinks = md.get_sinks()
    G = pysewer.calculate_hydraulic_parameters(
        pysewer.estimate_peakflow(pysewer.rsph_tree(md.generate_connection_graph(), sinks)),
        sinks=sinks,
    )
    return NetworkBundle.from_graph(G, name="cover", sinks=sinks), get_config().optimization


@pytest.mark.parametrize("min_cover", [0.25, 1.0])
def test_every_pipe_has_the_minimum_cover(min_cover):
    b, opt = _design(min_cover=min_cover)
    pipes = b.pipes
    gravity = pipes[pipes.pipe_type == "gravity"]
    assert len(gravity) > 0
    for end in ("up", "down"):
        cover = gravity[f"depth_{end}"] - gravity["diameter"]
        assert (cover >= min_cover - EPS).all(), cover.min()
        assert (gravity[f"depth_{end}"] <= opt.tmax + EPS).all()
    pressurized = pipes[pipes.pipe_type == "pressurized"]
    for end in ("up", "down"):
        depth = pressurized[f"depth_{end}"]
        assert (depth >= min_cover + opt.pressurized_diameter - EPS).all()


def test_no_crown_above_ground():
    # before the cover rule, 10 of 114 pipes of this network had the crown
    # above the ground (tmin 0.25 m < DN300)
    b, _ = _design()
    gravity = b.pipes[b.pipes.pipe_type == "gravity"]
    assert ((gravity["depth_up"] - gravity["diameter"]) > 0).all()
    assert ((gravity["depth_down"] - gravity["diameter"]) > 0).all()


def test_larger_cover_gives_deeper_pipes():
    shallow, _ = _design(min_cover=0.25)
    deep, _ = _design(min_cover=1.0)
    g0 = shallow.pipes[shallow.pipes.pipe_type == "gravity"]
    g1 = deep.pipes[deep.pipes.pipe_type == "gravity"]
    assert g1["depth_up"].min() > g0["depth_up"].min()


# ------------------------------------------------------------ configuration
def test_tmax_must_leave_room_for_the_smallest_pipe():
    with pytest.raises(ValueError, match="minimum invert depth of the smallest pipe"):
        set_config(custom_settings_dict={"optimization": {"tmax": 1.0, "min_cover": 0.9}})
        validate_config_values(get_config())
