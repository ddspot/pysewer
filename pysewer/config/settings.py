# SPDX-FileCopyrightText: 2023 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only

import logging
import os
import warnings
from dataclasses import asdict, dataclass, field
from pathlib import Path

import geopandas as gpd
import networkx as nx
import pandas as pd
import yaml

# get the directory of the current file
current_directory = Path(os.path.dirname(os.path.realpath(__file__)))

DEFAULT_SETTINGS_PATH = str(current_directory / "settings.yaml")


@dataclass
class Preprocessing:
    """Preprocessing settings."""

    dem_file_path: str | None = None
    roads_input_data: str | gpd.GeoDataFrame | None = None
    buildings_input_data: str | gpd.GeoDataFrame | None = None
    dx: int = 10
    pump_penalty: int = 1000
    max_connection_length: int = 30
    clustering: str = "none"
    connect_buildings: bool = True
    field_get_sinks: str = "type"
    field_get_buildings: str = "type"
    value_get_sinks: str = "sink"
    value_get_buildings: str = "building"
    add_private_sewer: bool = True
    combined_sewer_factor: float = 1.0
    max_plausible_gradient: float = 1.0


@dataclass
class Optimization:
    inhabitants_dwelling_attribute_name: str
    inhabitants_dwelling: int
    daily_wastewater_person: float
    peak_factor: float
    min_slope: float
    max_slope: float
    tmax: float
    tmin: float
    inflow_trench_depth: float
    min_trench_depth: float = 0.0
    diameters: list[float] = field(default_factory=list)
    roughness: float = 0.013
    pressurized_diameter: float = 0.2
    min_cover: float = 0.5
    min_pipe_length: float = 2.0
    velocity_min: float = 0.7
    velocity_max: float = 3.0
    # Design fill target d/D (see settings.yaml for the rationale): 0.70 sits
    # one notch below the Butler / BS EN 752 hydraulic-capacity limit of 0.75
    # so trunk sizing carries a practical reserve instead of landing exactly
    # at the limit on discrete commercial diameters.
    max_depth_ratio: float = 0.70
    # Peak-flow model (Butler & Davies ch. 9): "constant" uses peak_factor
    # everywhere; "babbitt"/"harman"/"gifft" vary the factor with cumulative
    # upstream population, capped at peak_factor_max (BS EN 752: 6).
    peak_factor_method: str = "constant"
    peak_factor_max: float = 6.0
    # Infiltration as a fraction of the domestic daily flow (Butler Eq. 9.1;
    # conventional 0.1). Added unfactored: Q_peak = PF*PG + I.
    infiltration_fraction: float = 0.0
    # Small-sewer (intermittent) regime: below this design flow [m3/s] the
    # steady velocity_min check is replaced by the BS EN 752
    # deemed-to-satisfy minimum gradient (Butler Table 9.8).
    small_sewer_flow_threshold: float = 0.001
    dts_min_gradient: float = 1 / 150
    # Minimum-gradient model for laying gravity pipes (see settings.yaml):
    # "self_cleansing" derives a diameter-dependent minimum slope from the
    # self-cleansing velocity (flatter for larger pipes), so trunks are not
    # over-buried on flat terrain (which forces excess lifting stations);
    # "uniform" keeps the legacy single `min_slope` for all diameters.
    min_slope_model: str = "self_cleansing"
    # Constructability floor magnitude (positive) for the self-cleansing model:
    # a laid slope never goes flatter than this regardless of diameter.
    min_slope_abs: float = 0.0005
    # Station-aware routing (route_and_design): the cost of one pumping or
    # lifting station in metres of gravity pipe, and the maximum number of
    # routings. Only route_and_design uses these settings.
    station_cost: float = 200.0
    station_max_iterations: int = 8
    # Placement of lifting stations in the design step (see settings.yaml):
    # "gravity_first" (default) uses the fewest stations, then the least
    # excavation; "greedy" lifts only where a pipe would pass tmax; "depth_aware" weighs
    # excavation against station_cost on the whole tree.
    design_method: str = "gravity_first"
    excavation_weight: float = 0.1


@dataclass
class Plotting:
    plot_connection_graph: bool
    plot_junction_graph: bool
    plot_sink: bool
    plot_sewer: bool
    hillshade: bool
    colormap: str
    sewer_graph: nx.Graph | None = None
    info_table: dict | None = None


@dataclass
class Export:
    file_format: str
    # Decimal places applied to float attribute columns (and profile tuples)
    # at export time; "default" covers columns not listed explicitly. None
    # disables rounding.
    round_decimals: dict | None = field(
        default_factory=lambda: {"default": 3, "peak_flow": 6, "slope": 5}
    )


@dataclass
class Config:
    preprocessing: Preprocessing
    optimization: Optimization
    plotting: Plotting
    export: Export


def load_settings(file_path: str) -> dict:
    """Load settings from a YAML file."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Settings file not found: {file_path}")

    with open(file_path) as file:
        settings = yaml.safe_load(file)
    return settings


def deep_merge(source: dict, destination: dict) -> dict:
    """
    Deep merge two dictionaries. Source values override destination values.

    Parameters
    ----------
    source : dict
        Dictionary with values to override
    destination : dict
        Dictionary with default values

    Returns
    -------
    dict
        Merged dictionary
    """
    for key, value in source.items():
        if isinstance(value, dict):
            node = destination.setdefault(key, {})
            if isinstance(node, dict):
                deep_merge(value, node)
            else:
                destination[key] = value
        else:
            destination[key] = value
    return destination


def validate_settings(settings: dict) -> None:
    """Validate the settings dictionary structure."""
    required_sections = ["preprocessing", "optimization", "plotting", "export"]
    for section in required_sections:
        if section not in settings:
            raise ValueError(f"Missing required section in settings: {section}")


def validate_config_values(config: "Config") -> None:
    """
    Sanity-check parameter values that would silently produce nonsense
    networks (e.g. negative trench depths — Elan bug report 2026-08-06).
    """
    if config.preprocessing.max_plausible_gradient <= 0:
        raise ValueError(
            "preprocessing.max_plausible_gradient must be > 0, got "
            f"{config.preprocessing.max_plausible_gradient}"
        )
    opt = config.optimization
    for name in (
        "tmin",
        "tmax",
        "inflow_trench_depth",
        "min_trench_depth",
        "min_cover",
        "min_pipe_length",
    ):
        value = getattr(opt, name)
        if value < 0:
            raise ValueError(
                f"optimization.{name} must be >= 0, got {value}"
            )
    if opt.tmax <= opt.tmin:
        raise ValueError(
            f"optimization.tmax ({opt.tmax}) must be greater than "
            f"optimization.tmin ({opt.tmin})"
        )
    # cover rule: the smallest pipe needs max(tmin, min_cover + diameter)
    if opt.diameters:
        shallowest = max(opt.tmin, opt.min_cover + min(opt.diameters))
        if opt.tmax <= shallowest:
            raise ValueError(
                f"optimization.tmax ({opt.tmax}) must be greater than the minimum "
                f"invert depth of the smallest pipe ({shallowest:g} m = max(tmin, "
                "min_cover + smallest diameter)); otherwise no pipe can be laid "
                "by gravity"
            )
    if opt.velocity_max <= opt.velocity_min:
        raise ValueError(
            f"optimization.velocity_max ({opt.velocity_max}) must be greater "
            f"than optimization.velocity_min ({opt.velocity_min})"
        )
    # roughness is Manning's n (~0.009-0.03 for pipes/channels). A value
    # below ~0.008 is almost certainly a Colebrook-White absolute roughness
    # height k_s (e.g. 0.0015 m) mistakenly used as n, which silently
    # inflates capacity and velocity ~8x.
    if not 0.008 <= opt.roughness <= 0.1:
        raise ValueError(
            f"optimization.roughness ({opt.roughness}) is outside the plausible "
            "Manning's n range [0.008, 0.1]. Note: this is Manning's n, not the "
            "Colebrook-White absolute roughness k_s (in metres)."
        )
    if opt.peak_factor_method not in ("constant", "babbitt", "harman", "gifft"):
        raise ValueError(
            f"optimization.peak_factor_method ({opt.peak_factor_method!r}) must "
            "be one of: constant, babbitt, harman, gifft"
        )
    if opt.peak_factor_max < 1:
        raise ValueError(
            f"optimization.peak_factor_max ({opt.peak_factor_max}) must be >= 1"
        )
    if not 0 <= opt.infiltration_fraction < 1:
        raise ValueError(
            f"optimization.infiltration_fraction ({opt.infiltration_fraction}) "
            "must be in [0, 1)"
        )
    if opt.small_sewer_flow_threshold < 0:
        raise ValueError(
            f"optimization.small_sewer_flow_threshold "
            f"({opt.small_sewer_flow_threshold}) must be >= 0"
        )
    if opt.dts_min_gradient <= 0:
        raise ValueError(
            f"optimization.dts_min_gradient ({opt.dts_min_gradient}) must be > 0"
        )
    # Design fill target must be a proportional depth in (0, 1]. Above the
    # Butler / BS EN 752 capacity limit of 0.75 the pipe is designed beyond
    # its usable gravity capacity, so warn rather than silently oversurcharge.
    if not 0 < opt.max_depth_ratio <= 1:
        raise ValueError(
            f"optimization.max_depth_ratio ({opt.max_depth_ratio}) must be "
            "in (0, 1] (proportional flow depth d/D)"
        )
    if opt.max_depth_ratio > 0.75:
        warnings.warn(
            f"optimization.max_depth_ratio ({opt.max_depth_ratio}) exceeds the "
            "Butler / BS EN 752 capacity limit of 0.75; pipes will be sized "
            "with no reserve below full-bore flow.",
            stacklevel=2,
        )
    if opt.station_cost < 0:
        raise ValueError(f"optimization.station_cost ({opt.station_cost}) must be >= 0")
    if opt.design_method not in ("greedy", "gravity_first", "depth_aware"):
        raise ValueError(
            f"optimization.design_method ({opt.design_method!r}) must be "
            "'greedy', 'gravity_first' or 'depth_aware'"
        )
    if opt.excavation_weight < 0:
        raise ValueError(
            f"optimization.excavation_weight ({opt.excavation_weight}) must be >= 0"
        )
    if opt.station_max_iterations < 1:
        raise ValueError(
            f"optimization.station_max_iterations ({opt.station_max_iterations}) must be >= 1"
        )
    if opt.min_slope_model not in ("uniform", "self_cleansing"):
        raise ValueError(
            f"optimization.min_slope_model ({opt.min_slope_model!r}) must be "
            "'uniform' or 'self_cleansing'"
        )
    if opt.min_slope_abs <= 0:
        raise ValueError(
            f"optimization.min_slope_abs ({opt.min_slope_abs}) must be > 0 "
            "(slope magnitude)"
        )
    # The constructability floor should not be steeper than the smallest-pipe
    # deemed-to-satisfy gradient, or it would clamp the flatter large-diameter
    # self-cleansing grades and defeat the purpose of the model.
    if opt.min_slope_abs > opt.dts_min_gradient:
        warnings.warn(
            f"optimization.min_slope_abs ({opt.min_slope_abs}) is steeper than "
            f"dts_min_gradient ({opt.dts_min_gradient}); it will clamp the "
            "diameter-dependent self-cleansing slopes for larger pipes.",
            stacklevel=2,
        )


def override_settings(
    custom_path: str | None = None, custom_setting_dict: dict | None = None
) -> dict:
    """
    Override default settings with custom settings.

    Parameters
    ----------
    custom_path : str, optional
        Path to custom settings YAML file
    custom_setting_dict : dict, optional
        Dictionary with custom settings

    Returns
    -------
    dict
        Merged settings dictionary
    """
    # Load default settings
    settings = load_settings(DEFAULT_SETTINGS_PATH)

    if custom_path and custom_setting_dict:
        raise ValueError("Provide either custom_path or custom_setting_dict, not both")

    if custom_path:
        custom_settings = load_settings(custom_path)
        settings = deep_merge(custom_settings, settings)
    elif custom_setting_dict:
        settings = deep_merge(custom_setting_dict, settings)

    validate_settings(settings)
    return settings


def dict_to_config(settings_dict: dict) -> Config:
    """Convert settings dictionary to Config object."""
    try:
        preprocessing_config = Preprocessing(**settings_dict["preprocessing"])
        optimization_config = Optimization(**settings_dict["optimization"])
        plotting_config = Plotting(**settings_dict["plotting"])
        export_config = Export(**settings_dict["export"])

        return Config(
            preprocessing=preprocessing_config,
            optimization=optimization_config,
            plotting=plotting_config,
            export=export_config,
        )
    except TypeError as e:
        raise ValueError(f"Invalid settings structure: {e!s}") from e


def load_config(
    custom_path: str | None = None, custom_setting_dict: dict | None = None
) -> Config:
    """
    Load configuration with optional overrides.
    """
    logger = logging.getLogger(__name__)

    if custom_path and custom_setting_dict:
        raise ValueError("Provide either custom_path or custom_setting_dict, not both")

    # Load default settings
    base_settings_dict = load_settings(DEFAULT_SETTINGS_PATH)
    merged_settings = base_settings_dict

    # If custom path is provided, load and deep-merge with defaults
    if custom_path:
        logger.info(f"Loading custom settings from: {custom_path}")
        custom_settings_dict = load_settings(custom_path)
        merged_settings = deep_merge(custom_settings_dict, base_settings_dict)
    # If custom settings dict is provided, deep-merge with defaults
    elif custom_setting_dict:
        logger.info("Applying custom settings dictionary")
        merged_settings = deep_merge(custom_setting_dict, base_settings_dict)

    config = dict_to_config(merged_settings)
    validate_config_values(config)

    logger.debug("Settings loaded:")
    logger.debug(f"  tmax: {config.optimization.tmax}")
    logger.debug(f"  tmin: {config.optimization.tmin}")
    logger.debug(f"  min_slope: {config.optimization.min_slope}")
    logger.debug(f"  pump_penalty: {config.preprocessing.pump_penalty}")

    return config


def config_to_dict(config: Config) -> dict:
    """Convert Config object to dictionary."""
    return asdict(config)


def flatten_config(config_dict, parent_key="", sep="_"):
    items = {}
    for k, v in config_dict.items():
        new_key = f"{parent_key}{sep}{k}" if parent_key else k
        if isinstance(v, dict):
            items.update(flatten_config(v, new_key, sep=sep))
        else:
            items[new_key] = v
    return items


def config_to_dataframe(config: Config) -> pd.DataFrame:
    config_dict = config_to_dict(config)
    flat_config = flatten_config(config_dict)
    df = pd.DataFrame(list(flat_config.items()), columns=["Setting", "Value"])
    return df


# view defaults settings
def view_default_settings():
    default_settings = load_config(DEFAULT_SETTINGS_PATH)
    df = config_to_dataframe(default_settings)
    return df


# if __name__ == "__main__":
#     # test the deault settings using config class

#     Config1 = load_config()
#     print(Config1)
#     print(type(Config1))

#     # assessing values
#     print(Config1.preprocessing.dx)

#     print("Done!!")
