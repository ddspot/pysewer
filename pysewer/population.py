# SPDX-License-Identifier: GPL-3.0-only
"""
Give each building a number of inhabitants.

Fetched OSM or Overture buildings carry no population, so the engine assumes
``optimization.inhabitants_dwelling`` people for each building. This module
replaces that guess with a derived ``population`` column. The pipeline reads
it through ``optimization.inhabitants_dwelling_attribute_name = "population"``
(see :func:`pysewer.pipeline.generate`).

Three methods exist, in this order of preference:

* **Grid** (method "grid"): the people of each population grid cell are
  spread over the residential buildings that touch the cell. The weight of a
  building is its footprint area inside the cell times its number of floors.
  The sum over the buildings of a cell equals the cell count.
* **Building use**: only residential buildings get residents. The rules are
  in one place, :func:`classify_building_use` (Overture ``subtype``, then the
  building class, then the OSM use tags). Footprints below ``min_area_m2``
  get none.
* **Floor area** (method "floor_area", fallback): footprint area times floors,
  divided by ``m2_per_person``. It needs no grid. When a grid is used, the
  floor-area fallback takes the floor area per person from the buildings that
  the grid covers in the same run (see ``calibrate`` of
  :func:`assign_population`).

The global grid is GHS-POP E2025 (R2023A, 100 m, Mollweide ESRI:54009) from
the Joint Research Centre. In some countries a national census grid is more
accurate; pass its raster path as ``source``. The adapter contract is the
same as for the other optional inputs: optional, derived output only,
CRS-explicit, deterministic and count-conserving.

Heavy imports (rasterio, shapely, pyproj) happen inside the functions, so
``import pysewer.population`` stays light.
"""

from __future__ import annotations

import contextlib
import functools
import http.client
import json
import logging
import math
import os
import time
import urllib.error
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path

import geopandas as gpd
import numpy as np

from . import _io
from ._cache import cache_key as _key
from ._cache import default_cache_dir as _default_cache_dir
from .sources import FetchError, OfflineCacheMissError

__all__ = [
    "GHSL_ATTRIBUTION",
    "GHSL_RELEASE",
    "NON_RESIDENTIAL_CLASSES",
    "POPULATION_MODES",
    "POPULATION_UNITS",
    "RESIDENTIAL_CLASSES",
    "PopulationConnectionError",
    "assign_population",
    "classify_building",
    "classify_building_use",
    "fetch_population_grid",
    "ghsl_land_tiles",
    "ghsl_tile_name",
    "ghsl_tiles_for_bounds",
]

logger = logging.getLogger(__name__)
Progress = Callable[[str, float, str], None]

# --------------------------------------------------------------------------
# GHS-POP tiling (verified against the headers of the real tiles R3_C19,
# R14_C12, R5_C22 and R6_C22)
# --------------------------------------------------------------------------

GHSL_RELEASE = "GHS-POP E2025 R2023A (ESRI:54009, 100 m, V1-0)"
GHSL_URL_TEMPLATE = (
    "https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/GHS_POP_GLOBE_R2023A/"
    "GHS_POP_E2025_GLOBE_R2023A_54009_100/V1-0/tiles/"
    "GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0_R{row}_C{col}.zip"
)
GHSL_ATTRIBUTION = (
    "GHS-POP R2023A (E2025), Schiavina, Freire, Carioli, MacManus (2023), "
    "European Commission, Joint Research Centre (JRC), CC BY 4.0, "
    "https://human-settlement.emergency.copernicus.eu/ghs_pop2023.php"
)
_MOLLWEIDE = "ESRI:54009"
_TILE_M = 1_000_000.0  # tile size in metres
_CELL_M = 100.0
_ORIGIN_X = -18_041_000.0  # left edge of column 1
_ORIGIN_Y = 9_000_000.0  # top edge of row 1
_N_ROWS, _N_COLS = 18, 36
_NODATA = -200.0
_GRID_MARGIN_M = 300.0
_HTTP_TIMEOUT_S = 60

#: The named values of the ``population`` argument of
#: :func:`pysewer.pipeline.generate` and of ``pysewer run --population``. The
#: fifth form is the path of a local population raster. ``"auto"`` (and
#: ``None`` in Python) is the implicit default: ``"ghsl"`` if the inputs carry
#: an area of interest (``provenance["bbox_wgs84"]``; ``--bbox`` or ``--aoi``
#: in the CLI), else ``"none"``.
POPULATION_MODES: tuple[str, ...] = ("auto", "ghsl", "floor_area", "none")

#: Units of a local population raster: people per cell, or a density.
POPULATION_UNITS: tuple[str, ...] = ("count", "per_km2", "per_ha", "per_m2")
_UNIT_AREA_M2 = {"per_km2": 1e6, "per_ha": 1e4, "per_m2": 1.0}

# --------------------------------------------------------------------------
# Building use: the one place of the class table and the tag rules
# --------------------------------------------------------------------------

#: Building classes (OSM ``building=*``, Overture ``class``; lower case) that
#: are residential even if a use tag says otherwise. ``hut`` is here on
#: purpose: the OSM definition is a small, simple dwelling. The size filter
#: (``min_area_m2``) still applies.
RESIDENTIAL_CLASSES: frozenset[str] = frozenset(
    {
        "residential", "house", "apartments", "detached", "semidetached_house",
        "terrace", "bungalow", "dormitory", "hut", "cabin", "farm", "ger",
        "static_caravan", "houseboat",
    }
)  # fmt: skip

#: Building classes (lower case) that get no residents. A class that is in
#: neither table (``yes``, the empty class, an unknown value) is generic: the
#: Overture subtype and then the use tags decide, and without them it counts
#: as residential.
NON_RESIDENTIAL_CLASSES: frozenset[str] = frozenset(
    {
        # industry, storage and technical buildings
        "industrial", "warehouse", "factory", "manufacture", "storage_tank",
        "silo", "service", "transformer_tower", "military", "hangar",
        "slurry_tank", "digester", "water_tower", "tower", "bunker", "bridge",
        # vehicles
        "garage", "garages", "carport", "parking",
        # farm and small outbuildings
        "shed", "barn", "stable", "cowshed", "farm_auxiliary", "greenhouse",
        "glasshouse", "agricultural", "sty", "livestock", "outbuilding", "roof",
        "kiosk", "toilets", "container", "allotment_house", "boathouse",
        "guardhouse", "wayside_shrine",
        # commerce
        "commercial", "retail", "supermarket", "office", "hotel",
        # public and civic
        "school", "kindergarten", "university", "college", "hospital",
        "church", "chapel", "cathedral", "mosque", "synagogue", "temple",
        "monastery", "religious", "shrine", "civic", "government", "public",
        "fire_station", "train_station", "transportation", "stadium",
        "sports_hall", "sports_centre", "grandstand", "museum", "pavilion",
        "library", "post_office", "entertainment", "education", "medical",
        "construction", "ruins", "collapsed",
    }
)  # fmt: skip

#: Overture ``subtype`` values. They decide only for a generic or unknown class.
OVERTURE_RESIDENTIAL_SUBTYPES: frozenset[str] = frozenset({"residential"})
OVERTURE_NON_RESIDENTIAL_SUBTYPES: frozenset[str] = frozenset(
    {
        "commercial", "industrial", "civic", "education", "medical",
        "religious", "agricultural", "transportation", "service", "military",
        "entertainment", "outbuilding",
    }
)  # fmt: skip

#: ``tourism`` values of a ``building=yes`` that make it non-residential.
NON_RESIDENTIAL_TOURISM: frozenset[str] = frozenset({"hotel", "hostel", "guest_house"})
#: ``amenity`` values that do not make a ``building=yes`` non-residential
#: (people live there).
RESIDENTIAL_AMENITIES: frozenset[str] = frozenset({"social_facility"})

#: Reasons a building gets its use, as recorded in the provenance.
USE_REASONS: tuple[str, ...] = ("subtype", "class", "tag", "default")


def _text(value) -> str:
    """A value as stripped lower-case text; None, NaN, pd.NA and NaT give ``""``."""
    import pandas as pd

    if value is None:
        return ""
    try:
        if bool(pd.isna(value)):
            return ""
    except (TypeError, ValueError):  # a non-scalar (list, array): not missing
        pass
    return str(value).strip().lower()


def _parts(value) -> list[str]:
    """Split a value joined by ``;`` or ``,`` into lower-case non-empty parts."""
    return [
        p for p in (s.strip() for s in _text(value).replace(",", ";").split(";")) if p
    ]


def classify_building_use(
    building=None,
    *,
    subtype=None,
    amenity=None,
    shop=None,
    office=None,
    tourism=None,
) -> tuple[bool, str]:
    """
    Tell if a building is residential, and which rule decided.

    The rules apply in this order. All lookups are case-insensitive. Several
    values joined by ``;`` or ``,`` are residential if any one is.

    1. ``building`` (OSM value or Overture class): a class in
       :data:`RESIDENTIAL_CLASSES` makes the building residential, also
       when use tags or a subtype exist. Classes that are all in
       :data:`NON_RESIDENTIAL_CLASSES` make it non-residential (reason
       ``class``).
    2. ``subtype`` (Overture), only when the class is generic or unknown (in
       neither table, for example ``yes``, empty or a new value): a value in
       :data:`OVERTURE_RESIDENTIAL_SUBTYPES` or
       :data:`OVERTURE_NON_RESIDENTIAL_SUBTYPES` decides (reason
       ``subtype``). An unknown or empty subtype is skipped.
    3. Tags, for a generic or unknown class: a non-empty ``shop`` or
       ``office``, an ``amenity`` that is not in
       :data:`RESIDENTIAL_AMENITIES`, or ``tourism`` in
       :data:`NON_RESIDENTIAL_TOURISM` makes it non-residential
       (reason ``tag``).
    4. Else the building counts as residential (reason ``default``).

    Returns
    -------
    (bool, str)
        ``(is_residential, reason)`` with a reason of :data:`USE_REASONS`.
    """
    parts = _parts(building)
    if any(p in RESIDENTIAL_CLASSES for p in parts):
        return True, "class"
    if parts and all(p in NON_RESIDENTIAL_CLASSES for p in parts):
        return False, "class"
    # a generic or unknown class: the subtype, then the tags decide
    sub = _text(subtype)
    if sub in OVERTURE_RESIDENTIAL_SUBTYPES:
        return True, "subtype"
    if sub in OVERTURE_NON_RESIDENTIAL_SUBTYPES:
        return False, "subtype"
    if _parts(shop) or _parts(office):
        return False, "tag"
    if any(a not in RESIDENTIAL_AMENITIES for a in _parts(amenity)):
        return False, "tag"
    if any(t in NON_RESIDENTIAL_TOURISM for t in _parts(tourism)):
        return False, "tag"
    return True, "default"


def classify_building(value) -> bool:
    """
    Tell if a building class is residential (class table only, no tags).

    Parameters
    ----------
    value : str or None
        An OSM ``building`` value or an Overture ``class``, in any case.

    Returns
    -------
    bool
        False for a class in :data:`NON_RESIDENTIAL_CLASSES`, else True.
        See :func:`classify_building_use` for the full rules.
    """
    return classify_building_use(value)[0]


def _column_values(gdf: gpd.GeoDataFrame, name: str) -> list:
    """Values of the column ``name`` (case-insensitive), or ``None`` for each row."""
    lower = {str(c).lower(): c for c in gdf.columns}
    col = lower.get(name)
    return list(gdf[col]) if col is not None else [None] * len(gdf)


def _classify_frame(gdf: gpd.GeoDataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(residential, reason)`` arrays for the rows of ``gdf``."""
    n = len(gdf)
    cols = {
        k: _column_values(gdf, k)
        for k in ("building", "subtype", "amenity", "shop", "office", "tourism")
    }
    res = np.ones(n, dtype=bool)
    why = np.full(n, "default", dtype=object)
    for i in range(n):
        res[i], why[i] = classify_building_use(
            cols["building"][i],
            subtype=cols["subtype"][i],
            amenity=cols["amenity"][i],
            shop=cols["shop"][i],
            office=cols["office"][i],
            tourism=cols["tourism"][i],
        )
    return res, why


# --------------------------------------------------------------------------
# Tile maths
# --------------------------------------------------------------------------


def ghsl_tile_name(row: int, col: int) -> str:
    """File stem of the GHS-POP E2025 tile ``(row, col)`` (rows 1-18, columns 1-36)."""
    return f"GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0_R{row}_C{col}"


def ghsl_tiles_for_bounds(bounds_mollweide) -> list[tuple[int, int]]:
    """
    List the ``(row, col)`` of the tiles that cover Mollweide bounds.

    Tiles are 1000 km squares. Row 1 starts at northing 9 000 000 m and goes
    south; column 1 starts at easting -18 041 000 m and goes east.

    Parameters
    ----------
    bounds_mollweide : tuple of float
        ``(xmin, ymin, xmax, ymax)`` in ESRI:54009 metres.

    Raises
    ------
    ValueError
        If the bounds are outside the tile grid.
    """
    xmin, ymin, xmax, ymax = bounds_mollweide
    eps = 1e-6
    c0 = math.floor((xmin - _ORIGIN_X) / _TILE_M) + 1
    c1 = math.floor((xmax - _ORIGIN_X - eps) / _TILE_M) + 1
    r0 = math.floor((_ORIGIN_Y - ymax) / _TILE_M) + 1
    r1 = math.floor((_ORIGIN_Y - ymin - eps) / _TILE_M) + 1
    if c0 < 1 or c1 > _N_COLS or r0 < 1 or r1 > _N_ROWS:
        raise ValueError(f"Bounds outside the GHS-POP tile grid: {bounds_mollweide}")
    return [(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)]


@functools.lru_cache(maxsize=1)
def ghsl_land_tiles() -> frozenset[tuple[int, int]]:
    """
    Return the ``(row, col)`` of the GHS-POP E2025 tiles that exist on the server.

    The list is the directory listing of the release, stored in
    ``pysewer/data/ghsl_pop_tiles.json`` (375 land tiles of 648). A tile that
    is not in the list is open sea: it has no file and holds no people.
    """
    from importlib import resources

    raw = json.loads(
        (resources.files("pysewer") / "data" / "ghsl_pop_tiles.json").read_text(
            encoding="utf-8"
        )
    )
    return frozenset(
        (int(row), int(col))
        for row, cols in raw["columns_by_row"].items()
        for col in cols
    )


# --------------------------------------------------------------------------
# Fetch
# --------------------------------------------------------------------------


class PopulationConnectionError(FetchError, ConnectionError):
    """The population server could not be reached (a network failure)."""


def _clip_cache_path(cache_dir: Path, bbox) -> Path:
    return (
        cache_dir
        / f"population_ghsl_{_key('ghsl', GHSL_RELEASE, _io.round_bbox(bbox))}.tif"
    )


# A partial clip (some tiles missing on the server) is returned to the caller,
# who reads it after the call, so it cannot be deleted at once. Later fetches
# delete the partial clips older than this.
_PARTIAL_MAX_AGE_S = 24 * 3600


def _prune_partial_clips(cache_dir: Path, keep: Path | None = None) -> None:
    """Delete partial clips in ``cache_dir`` older than ``_PARTIAL_MAX_AGE_S``."""
    cutoff = time.time() - _PARTIAL_MAX_AGE_S
    for old in cache_dir.glob("population_ghsl_*.partial.tif"):
        if old == keep:
            continue
        with contextlib.suppress(OSError):
            if old.stat().st_mtime < cutoff:
                old.unlink()


def _tile_url(row: int, col: int) -> str:
    return GHSL_URL_TEMPLATE.format(row=row, col=col)


def _tile_zip_path(cache_dir: Path, row: int, col: int) -> Path:
    """Place of the cached zip of tile ``(row, col)``: ``<cache>/ghsl/<name>.zip``."""
    return cache_dir / "ghsl" / f"{ghsl_tile_name(row, col)}.zip"


def _tile_vsi_path(zip_path: Path, row: int, col: int) -> str:
    """GDAL path of the GeoTIFF inside a local tile zip (any file name)."""
    # the braces let GDAL open an archive whose name does not end with .zip
    return f"/vsizip/{{{zip_path}}}/{ghsl_tile_name(row, col)}.tif"


class _TileNotFound(Exception):
    """The server has no file for a tile of the index (a 404)."""


def _download(url: str, dest: Path) -> None:
    """Stream ``url`` to ``dest``. A 404 raises ``urllib.error.HTTPError``."""
    import shutil
    import urllib.request

    req = urllib.request.Request(url, headers=_io.http_headers())
    with (
        urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_S) as resp,
        open(dest, "wb") as out,
    ):
        shutil.copyfileobj(resp, out, length=1 << 20)


def _is_transient_read(exc: Exception) -> bool:
    """True for a connection failure of a tile download (it is retried)."""
    return isinstance(exc, PopulationConnectionError)


def _check_tile_zip(zip_path: Path, row: int, col: int) -> None:
    """Raise ``FetchError`` unless ``zip_path`` is a zip whose GeoTIFF opens."""
    import rasterio
    from rasterio.errors import RasterioError

    name = ghsl_tile_name(row, col)
    if not zipfile.is_zipfile(zip_path):
        raise FetchError(
            f"The GHS-POP tile {name} is not a valid zip archive (truncated or "
            "corrupt). Try again later."
        )
    try:
        with rasterio.open(_tile_vsi_path(zip_path, row, col)) as src:
            if src.crs is None or src.width < 1:
                raise FetchError(f"The GHS-POP tile {name} has no usable raster.")
    except (RasterioError, OSError, EOFError, zlib.error) as exc:
        raise FetchError(
            f"The GHS-POP tile {name} could not be read (corrupt or truncated "
            f"archive): {exc}"
        ) from exc


def _ensure_tile_zip(
    cache_dir: Path, row, col, offline, download, retries, retry_wait, stats
) -> Path:
    """
    Return the local zip of a tile; download it once if it is not cached.

    The download goes to a unique temporary file, is checked (zip and GeoTIFF
    open), and then replaces the final name atomically. A corrupt or partial
    download is never kept.

    Raises
    ------
    _TileNotFound
        The server answered 404.
    PopulationConnectionError
        A network failure after the retries.
    FetchError
        The downloaded file is corrupt.
    OfflineCacheMissError
        ``offline`` and the tile is not cached.
    """
    name = ghsl_tile_name(row, col)
    zip_path = _tile_zip_path(cache_dir, row, col)
    if zip_path.exists():
        stats["hits"].append(name)
        return zip_path
    if offline:
        raise OfflineCacheMissError(
            f"offline=True and the GHS-POP tile {name} is not cached ({zip_path})."
        )
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _io.unique_tmp(zip_path)

    def attempt():
        try:
            download(_tile_url(row, col), tmp)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise _TileNotFound(name) from exc
            raise PopulationConnectionError(
                f"The GHS-POP server answered {exc.code} for tile {name}."
            ) from exc
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            http.client.HTTPException,  # IncompleteRead, BadStatusLine, ...
        ) as exc:
            raise PopulationConnectionError(
                f"Could not download GHS-POP tile {name} (check the internet "
                f"connection): {exc!r}"
            ) from exc

    try:
        _io.with_retry(
            attempt, retries, retry_wait, _is_transient_read, f"GHS-POP tile {name}"
        )
        _check_tile_zip(tmp, row, col)
        size = tmp.stat().st_size
        os.replace(tmp, zip_path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
    stats["misses"].append(name)
    stats["bytes_downloaded"] += size
    return zip_path


def _read_tile_window(zip_path: Path, row: int, col: int, target, out) -> None:
    """Copy the part of a cached tile that overlaps ``target`` into ``out``."""
    import rasterio
    from rasterio.errors import RasterioError
    from rasterio.windows import Window

    name = ghsl_tile_name(row, col)
    x0, y0, nx, ny = target  # left, top, columns, rows of the mosaic
    try:
        with rasterio.open(_tile_vsi_path(zip_path, row, col)) as src:
            left, top = src.bounds.left, src.bounds.top
            # overlap in pixel indices (the 100 m grids are aligned)
            c_lo = max(round((x0 - left) / _CELL_M), 0)
            c_hi = min(round((x0 + nx * _CELL_M - left) / _CELL_M), src.width)
            r_lo = max(round((top - y0) / _CELL_M), 0)
            r_hi = min(round((top - (y0 - ny * _CELL_M)) / _CELL_M), src.height)
            if c_hi <= c_lo or r_hi <= r_lo:
                return
            window = Window(c_lo, r_lo, c_hi - c_lo, r_hi - r_lo)
            block = src.read(1, window=window).astype("float32")
    except (RasterioError, EOFError, OSError, zlib.error) as exc:
        raise FetchError(
            f"The cached GHS-POP tile {name} could not be read ({exc}). The "
            "cached tile was removed; run again to download it."
        ) from exc
    oc = round((left + c_lo * _CELL_M - x0) / _CELL_M)
    orow = round((y0 - (top - r_lo * _CELL_M)) / _CELL_M)
    out[orow : orow + block.shape[0], oc : oc + block.shape[1]] = block


def _mark_tile_nodata(mosaic, origin, row: int, col: int) -> None:
    """Set the area of tile ``(row, col)`` in the mosaic to no data."""
    x0, y0 = origin
    tile_left = _ORIGIN_X + (col - 1) * _TILE_M
    tile_top = _ORIGIN_Y - (row - 1) * _TILE_M
    c_lo = max(round((tile_left - x0) / _CELL_M), 0)
    c_hi = min(round((tile_left + _TILE_M - x0) / _CELL_M), mosaic.shape[1])
    r_lo = max(round((y0 - tile_top) / _CELL_M), 0)
    r_hi = min(round((y0 - (tile_top - _TILE_M)) / _CELL_M), mosaic.shape[0])
    if c_hi > c_lo and r_hi > r_lo:
        mosaic[r_lo:r_hi, c_lo:c_hi] = _NODATA


def _fetch_ghsl(
    bbox, cache_dir: Path, offline, download, progress, retries, retry_wait
) -> tuple[Path, dict]:
    from pyproj import Transformer
    from rasterio.transform import from_origin

    path = _clip_cache_path(cache_dir, bbox)
    prov = {
        "source": "GHS-POP",
        "release": GHSL_RELEASE,
        "resolution_m": _CELL_M,
        "crs": _MOLLWEIDE,
        "url": "https://human-settlement.emergency.copernicus.eu/ghs_pop2023.php",
        "license": "CC BY 4.0",
        "attribution": GHSL_ATTRIBUTION,
        "bbox_wgs84": _io.round_bbox(bbox),
        "path": str(path),
    }
    if path.exists():
        return path, {
            **prov,
            "cache_hit": True,
            "tile_cache": {"hits": [], "misses": [], "bytes_downloaded": 0},
        }
    w, s, e, n = bbox
    xmin, ymin, xmax, ymax = Transformer.from_crs(
        4326, _MOLLWEIDE, always_xy=True
    ).transform_bounds(w, s, e, n, densify_pts=21)
    xmin, ymin, xmax, ymax = (
        xmin - _GRID_MARGIN_M,
        ymin - _GRID_MARGIN_M,
        xmax + _GRID_MARGIN_M,
        ymax + _GRID_MARGIN_M,
    )
    try:
        tiles = ghsl_tiles_for_bounds((xmin, ymin, xmax, ymax))
    except ValueError as exc:
        raise FetchError(f"No GHS-POP tile covers this area: {exc}") from exc
    # snap the mosaic outwards to the 100 m grid
    gx0 = _ORIGIN_X + math.floor((xmin - _ORIGIN_X) / _CELL_M) * _CELL_M
    gy0 = _ORIGIN_Y - math.floor((_ORIGIN_Y - ymax) / _CELL_M) * _CELL_M  # top
    nx = math.ceil((xmax - gx0) / _CELL_M)
    ny = math.ceil((gy0 - ymin) / _CELL_M)
    mosaic = np.zeros((ny, nx), dtype="float32")
    download = download or _download
    land = ghsl_land_tiles()
    sea = [ghsl_tile_name(r, c) for r, c in tiles if (r, c) not in land]
    land_needed = [(r, c) for r, c in tiles if (r, c) in land]
    missing: list[str] = []
    cache_dir.mkdir(parents=True, exist_ok=True)
    stats: dict = {"hits": [], "misses": [], "bytes_downloaded": 0}
    for i, (row, col) in enumerate(land_needed):
        name = ghsl_tile_name(row, col)
        if progress is not None:
            progress(
                "fetch:population",
                i / max(len(land_needed), 1),
                f"Reading GHS-POP tile R{row}_C{col}",
            )
        try:
            zip_path = _ensure_tile_zip(
                cache_dir, row, col, offline, download, retries, retry_wait, stats
            )
            _read_tile_window(zip_path, row, col, (gx0, gy0, nx, ny), mosaic)
        except _TileNotFound:
            # A tile of the index with no file is a server or release
            # problem, not open sea: mark it as no data.
            logger.warning("No GHS-POP tile %s on the server (404)", name)
            missing.append(name)
            _mark_tile_nodata(mosaic, (gx0, gy0), row, col)
        except FetchError as exc:
            if isinstance(exc, OfflineCacheMissError | PopulationConnectionError):
                raise
            # a cached zip that cannot be read is removed, so a retry downloads it again
            if stats["hits"] and stats["hits"][-1] == name:
                with contextlib.suppress(OSError):
                    _tile_zip_path(cache_dir, row, col).unlink()
            raise
    if sea:
        logger.info(
            "GHS-POP tiles %s are not in the land index (open sea): zero people",
            ", ".join(sea),
        )
    if land_needed and len(missing) == len(land_needed):
        r0, c0 = land_needed[0]
        raise FetchError(
            f"No GHS-POP tile found for {_io.round_bbox(bbox)} "
            "(W,S,E,N; EPSG:4326). The GHS-POP server or release may have "
            f"changed: {_tile_url(r0, c0)}"
        )
    partial_path = path.with_name(path.stem + ".partial.tif")
    _prune_partial_clips(cache_dir, keep=partial_path)
    if missing:
        # An incomplete clip must never become a clean cache hit.
        path = partial_path
        logger.warning(
            "GHS-POP tiles missing (%s): their area is no data and is not cached.",
            ", ".join(missing),
        )
    # write atomically (the temporary name is unique per process and thread)
    tmp_tif = _io.unique_tmp(path)
    try:
        _io.write_tif(
            tmp_tif,
            mosaic,
            _MOLLWEIDE,
            from_origin(gx0, gy0, _CELL_M, _CELL_M),
            _NODATA,
        )
        os.replace(tmp_tif, path)
        if path != partial_path:
            # a complete clip replaces the partial clip of the same box
            with contextlib.suppress(OSError):
                partial_path.unlink()
    finally:
        with contextlib.suppress(OSError):
            tmp_tif.unlink()
    return path, {
        **prov,
        "cache_hit": False,
        "tiles": [ghsl_tile_name(r, c) for r, c in tiles],
        "sea_tiles": sea,
        "missing_tiles": missing,
        "tile_cache": {
            "hits": stats["hits"],
            "misses": stats["misses"],
            "bytes_downloaded": stats["bytes_downloaded"],
        },
        "path": str(path),
    }


def fetch_population_grid(
    bbox_wgs84,
    cache_dir: str | os.PathLike | None = None,
    source: str | os.PathLike = "ghsl",
    offline: bool = False,
    *,
    download: Callable[[str, Path], None] | None = None,
    progress: Progress | None = None,
    retries: int = 2,
    retry_wait: float = 2.0,
) -> tuple[Path, dict]:
    """
    Get a population grid for a bounding box.

    Parameters
    ----------
    bbox_wgs84 : tuple of float
        ``(west, south, east, north)`` in degrees (EPSG:4326).
    cache_dir : str or os.PathLike, optional
        Cache folder. Default: the folder of :func:`pysewer.sources.fetch_inputs`.
    source : "ghsl" or path, default "ghsl"
        ``"ghsl"`` reads the GHS-POP E2025 R2023A 100 m tiles from the JRC
        server and caches a clip of the box plus 300 m as a small GeoTIFF.
        The GHSL tiles are single deflate streams, so a partial read does not
        save data. pysewer therefore downloads each needed tile zip (about
        40 MB) once into ``<cache>/ghsl/`` and clips every box from that local
        file. Later boxes in the same tile need no download, also with
        ``offline=True``. To free the space, delete the folder
        ``<cache>/ghsl``. A tile that is not
        in the land index (:func:`ghsl_land_tiles`) is open sea: it counts as
        zero people, makes no request, and the clip is still complete.
        Any other value is the path of a local raster in any CRS (for example
        WorldPop or a census grid). It is used as is.
    offline : bool, default False
        Use the cache only. The clip, or else every needed tile zip, must be
        cached; otherwise raise :class:`~pysewer.sources.OfflineCacheMissError`.
    download : callable, optional
        ``download(url, dest_path)`` writes the tile zip; default streams with
        ``urllib`` and the pysewer User-Agent. For tests.
    progress : callable, optional
        ``progress(stage, fraction, message)`` with stage ``fetch:population``.
    retries, retry_wait : int, float
        The download of a tile has a timeout of 60 s per network read (not per
        download). A connection failure of a tile download is retried ``retries`` times; the
        waits double from ``retry_wait`` seconds.

    Returns
    -------
    path : pathlib.Path
        The raster file. Cell values are people per cell; negative values and
        ``nodata`` are no data.
    provenance : dict
        Source, release, licence, attribution, tiles, ``sea_tiles`` (not in
        the land index), ``cache_hit``, ``tile_cache`` (``hits`` and ``misses`` of
        the tile zips, ``bytes_downloaded`` in this call). If some indexed
        tiles are missing on the server (404), ``missing_tiles`` lists them,
        their area is no data, and the clip is not cached: it is written as
        ``*.partial.tif``, and later fetches delete partial clips older than
        one day.

    Raises
    ------
    FetchError
        No tile covers the area, the server has none of the needed tiles, or a
        downloaded tile is corrupt (it is not kept).
    PopulationConnectionError
        The server is unreachable (also a ``ConnectionError``).
    OfflineCacheMissError
        ``offline=True`` and the clip and a needed tile zip are not cached.
    ValueError
        Invalid box or a ``source`` that is neither ``"ghsl"`` nor a file.
    """
    w, s, e, n = _io.validate_bbox(bbox_wgs84)
    if isinstance(source, str) and source.lower() == "ghsl":
        cache = Path(cache_dir) if cache_dir is not None else _default_cache_dir()
        return _fetch_ghsl(
            (w, s, e, n), cache, offline, download, progress, retries, retry_wait
        )
    path = Path(source)
    if not path.is_file():
        raise ValueError(
            f"The population source must be 'ghsl' or the path of a raster file, got {source!r}."
        )
    return path, {
        "source": "file",
        "path": str(path),
        "bbox_wgs84": [w, s, e, n],
        "cache_hit": False,
    }


# --------------------------------------------------------------------------
# Assign population
# --------------------------------------------------------------------------


def buildings_bbox_wgs84(
    buildings: gpd.GeoDataFrame,
) -> tuple[float, float, float, float]:
    """Bounds of ``buildings`` as ``(west, south, east, north)`` in EPSG:4326."""
    if buildings.crs is None:
        raise ValueError("The buildings have no CRS.")
    w, s, e, n = buildings.to_crs(4326).total_bounds
    return float(w), float(s), float(e), float(n)


def _first_numeric(buildings: gpd.GeoDataFrame, names: tuple[str, ...]) -> np.ndarray:
    """
    Return the first positive number of the columns ``names``, per row.

    A value of 0 or below counts as missing (the next column or rule applies).
    """
    import pandas as pd

    out = np.full(len(buildings), np.nan)
    lower = {str(c).lower(): c for c in buildings.columns}
    for name in names:
        col = lower.get(name)
        if col is None:
            continue
        # OSM levels can be "3", "3;4" or "2.5": keep the leading number
        vals = pd.to_numeric(
            buildings[col].astype(str).str.extract(r"^\s*(-?\d+(?:\.\d+)?)")[0],
            errors="coerce",
        ).to_numpy(dtype=float)
        fill = np.isnan(out) & np.isfinite(vals) & (vals > 0)
        out[fill] = vals[fill]
    return out


def _floors(buildings, default_floors: float, floor_height: float) -> np.ndarray:
    """
    Number of floors of each building (at least 1).

    Order: ``levels`` columns, then ``floor(height / floor_height)``, then
    ``default_floors``. A level or height of 0 or below counts as missing. A height is rounded down: a 4.6 m house with a pitched
    roof has 1 floor, 6.2 m has 2 (the roof adds height, not a storey).
    """
    levels = _first_numeric(buildings, ("levels", "num_floors", "building:levels"))
    height = _first_numeric(buildings, ("height", "building:height"))
    with np.errstate(invalid="ignore"):
        # the small term keeps an exact multiple (9.0 / 3.0) from falling short
        from_height = np.floor(height / floor_height + 1e-9)
    floors = np.where(np.isfinite(levels), levels, from_height)
    floors = np.where(np.isfinite(floors), floors, default_floors)
    return np.maximum(floors, 1.0)


def _read_grid(grid, bounds, bcrs):
    """Return ``(values, transform, crs)`` of the part of ``grid`` near ``bounds``."""
    import rasterio
    from pyproj import CRS
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window, from_bounds

    if isinstance(grid, tuple):
        data, transform, crs = grid
        return (
            np.asarray(data, dtype="float64"),
            transform,
            CRS.from_user_input(crs),
            None,
        )
    with rasterio.open(grid) as src:
        if src.crs is None:
            raise ValueError(f"The population raster has no CRS: {grid}")
        b = transform_bounds(bcrs, src.crs, *bounds, densify_pts=21)
        win = from_bounds(*b, transform=src.transform)
        c0 = max(math.floor(win.col_off) - 1, 0)
        r0 = max(math.floor(win.row_off) - 1, 0)
        c1 = min(math.ceil(win.col_off + win.width) + 1, src.width)
        r1 = min(math.ceil(win.row_off + win.height) + 1, src.height)
        if c1 <= c0 or r1 <= r0:  # the grid does not reach the buildings
            return np.empty((0, 0)), src.transform, src.crs, src.nodata
        win = Window(c0, r0, c1 - c0, r1 - r0)
        data = src.read(1, window=win).astype("float64")
        return data, src.window_transform(win), src.crs, src.nodata


def _cell_polygons(data, transform, grid_crs, target_crs, nodata):
    """Polygons (in ``target_crs``) of the valid cells; returns ``(polys, values)``."""
    import shapely
    from pyproj import CRS, Transformer

    valid = np.isfinite(data) & (data >= 0)
    if nodata is not None and not math.isnan(nodata):
        valid &= data != nodata
    rows, cols = np.nonzero(valid)
    if rows.size == 0:
        return np.empty(0, dtype=object), np.empty(0)
    corners = []
    for dc, dr in ((0, 0), (1, 0), (1, 1), (0, 1)):
        c = cols + dc
        r = rows + dr
        x = transform.a * c + transform.b * r + transform.c
        y = transform.d * c + transform.e * r + transform.f
        corners.append((x, y))
    if not CRS.from_user_input(grid_crs).equals(CRS.from_user_input(target_crs)):
        tr = Transformer.from_crs(grid_crs, target_crs, always_xy=True)
        corners = [tr.transform(x, y) for x, y in corners]
    coords = np.stack([np.stack(p, axis=-1) for p in corners], axis=1)  # (n, 4, 2)
    return shapely.polygons(coords), data[rows, cols]


def _polygon_parts(geom) -> list:
    """Return the non-empty polygons inside ``geom`` (lines and points are dropped)."""
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    if hasattr(geom, "geoms"):
        return [p for g in geom.geoms for p in _polygon_parts(g)]
    return []


def _repair_footprints(gdf: gpd.GeoDataFrame) -> tuple[gpd.GeoDataFrame, dict]:
    """
    Make every footprint a valid polygon, one row per part.

    The engine keeps only valid, non-empty polygons. A footprint that is
    repaired here keeps its people all the way to the engine.
    """
    import shapely

    geoms = np.asarray(gdf.geometry.values, dtype=object)
    present = ~shapely.is_missing(geoms)
    invalid = np.zeros(len(geoms), bool)
    invalid[present] = ~shapely.is_valid(geoms[present])
    fixed = geoms.copy()
    if invalid.any():
        fixed[invalid] = shapely.make_valid(geoms[invalid])
    rows: list[int] = []
    parts: list = []
    for i, g in enumerate(fixed):
        for part in _polygon_parts(g):
            rows.append(i)
            parts.append(part)
    out = gdf.iloc[rows].reset_index(drop=True).copy()
    out[gdf.geometry.name] = gpd.GeoSeries(parts, crs=gdf.crs)
    stats = {
        "n_repaired": int(invalid.sum()),
        "n_dropped_no_polygon": int(len(geoms) - len(set(rows))),
    }
    return out, stats


def _class_rank(value) -> int:
    """Rank a building class: 0 empty, 1 generic ``yes``, 2 specific."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return 0
    text = str(value).strip().lower()
    if not text:
        return 0
    return 1 if text == "yes" else 2


def _drop_duplicate_footprints(gdf: gpd.GeoDataFrame) -> tuple[gpd.GeoDataFrame, int]:
    """Drop exact duplicate footprints; keep the one with the most specific class."""
    import shapely

    if len(gdf) < 2:
        return gdf, 0
    keys = shapely.to_wkb(shapely.normalize(np.asarray(gdf.geometry.values)))
    ranks = (
        [_class_rank(v) for v in gdf["building"]]
        if "building" in gdf
        else [0] * len(gdf)
    )
    best: dict = {}
    for i, key in enumerate(keys):
        if key not in best or ranks[i] > ranks[best[key]]:
            best[key] = i
    keep = np.zeros(len(gdf), bool)
    keep[list(best.values())] = True
    if keep.all():
        return gdf, 0
    return gdf[keep].reset_index(drop=True).copy(), int((~keep).sum())


def _merge_coincident_centroids(
    gdf: gpd.GeoDataFrame, pop: np.ndarray, how: np.ndarray
) -> tuple[gpd.GeoDataFrame, np.ndarray, np.ndarray, int]:
    """
    Merge buildings whose centroids have identical coordinates.

    The engine keys a building node by its exact centroid ``(x, y)``, so such
    buildings collapse to one node. Their people are summed into the first row.
    The merged row keeps the geometry of the first row: the union of the
    footprints could move the centroid, which is the key of the engine. The
    density cap acts on each footprint before the merge, so a merged building
    can hold up to the sum of the caps of its members. The node stands for
    all of its footprints.
    """
    import shapely

    xy = shapely.get_coordinates(shapely.centroid(np.asarray(gdf.geometry.values)))
    groups: dict = {}
    for i, key in enumerate(map(tuple, xy.tolist())):
        groups.setdefault(key, []).append(i)
    merged = [g for g in groups.values() if len(g) > 1]
    if not merged:
        return gdf, pop, how, 0
    pop, how = pop.copy(), how.copy()
    gdf = gdf.copy()
    red = (
        gdf["population_redistributed"].to_numpy(dtype=float).copy()
        if "population_redistributed" in gdf
        else None
    )
    drop = np.zeros(len(gdf), bool)
    for g in merged:
        first = g[0]
        # the method of the first row that carries people, else of the first row
        lead = next((i for i in g if pop[i] > 0), first)
        total = pop[g].sum()
        pop[first], how[first] = total, how[lead]
        if red is not None:
            red[first] = red[g].sum()
        drop[g[1:]] = True
    if red is not None:
        gdf["population_redistributed"] = red
    keep = ~drop
    return (
        gdf[keep].reset_index(drop=True).copy(),
        pop[keep],
        how[keep],
        int(drop.sum()),
    )


def _cell_area_m2(data_shape, transform, crs) -> np.ndarray:
    """Area of each cell in m2: a row vector (n_rows, 1) or a scalar array."""
    from pyproj import CRS

    crs = CRS.from_user_input(crs)
    if not (crs.is_projected or crs.is_geographic):
        raise ValueError(
            "units other than 'count' need a projected or geographic CRS; "
            f"the population raster has {crs.to_string()!r}."
        )
    if crs.is_projected:
        factor = crs.axis_info[0].unit_conversion_factor or 1.0
        return np.array(
            [[abs(transform.a * transform.e - transform.b * transform.d)]]
        ) * (factor**2)
    geod = crs.get_geod()
    areas = np.empty((data_shape[0], 1))
    for r in range(data_shape[0]):
        ring = [
            (transform.a * c + transform.b * rr + transform.c,
             transform.d * c + transform.e * rr + transform.f)
            for c, rr in ((0, r), (1, r), (1, r + 1), (0, r + 1))
        ]  # fmt: skip
        lons, lats = zip(*ring, strict=True)
        areas[r, 0] = abs(geod.polygon_area_perimeter(lons, lats)[0])
    return areas


def _density_to_counts(data, transform, crs, nodata, units: str) -> np.ndarray:
    """Convert a density raster to people per cell. Invalid cells become NaN."""
    valid = np.isfinite(data) & (data >= 0)
    if nodata is not None and not math.isnan(nodata):
        valid &= data != nodata
    cell = _cell_area_m2(data.shape, transform, crs)
    out = np.where(valid, data * cell / _UNIT_AREA_M2[units], np.nan)
    return out


#: Width (m) of the distance rings used by the redistribution.
_RING_M = 25.0
_EPS = 1e-9


def _check_aoi(aoi):
    """
    Validate ``aoi``; return ``None``, a tuple of 4 floats or a valid polygon.

    A bounding box is ``(west, south, east, north)`` in EPSG:4326 with finite
    numbers, ``west < east`` and ``south < north``. A polygon must be a
    non-empty Polygon or MultiPolygon. An invalid polygon is repaired with
    ``shapely.make_valid`` (its polygonal part is kept). Every other value
    raises ``ValueError``.
    """
    import shapely

    if aoi is None:
        return None
    if hasattr(aoi, "geom_type"):
        if aoi.is_empty:
            raise ValueError("aoi is an empty geometry.")
        if aoi.geom_type not in ("Polygon", "MultiPolygon"):
            raise ValueError(f"aoi must be a polygon, got a {aoi.geom_type}.")
        if not aoi.is_valid:
            fixed = shapely.make_valid(aoi)
            parts = _polygon_parts(fixed)
            if not parts or shapely.area(fixed) <= 0:
                raise ValueError("aoi is an invalid polygon that cannot be repaired.")
            aoi = shapely.union_all(parts)
        return aoi
    try:
        w, s, e, n = (float(v) for v in aoi)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "aoi must be a shapely polygon or four numbers (west, south, east, north)."
        ) from exc
    if not (-180 <= w < e <= 180 and -90 <= s < n <= 90):
        raise ValueError(
            "Invalid aoi bounding box: need finite numbers with -180 <= west < "
            f"east <= 180 and -90 <= south < north <= 90, got {tuple(aoi)}."
        )
    return (w, s, e, n)


def _aoi_polygon(aoi, crs):
    """
    Return the validated AOI (see :func:`_check_aoi`) as a polygon in ``crs``.

    A polygon is already in ``crs``. The edges of a bounding box get 21 points
    each before they are reprojected, so that they follow the curvature of
    the target CRS.
    """
    import shapely
    from pyproj import Transformer

    if hasattr(aoi, "geom_type"):
        return aoi
    w, s, e, n = aoi
    t = np.linspace(0.0, 1.0, 21)
    xs = np.concatenate(
        [w + (e - w) * t, np.full(21, e), e - (e - w) * t, np.full(21, w)]
    )
    ys = np.concatenate(
        [np.full(21, s), s + (n - s) * t, np.full(21, n), n - (n - s) * t]
    )
    x, y = Transformer.from_crs(4326, crs, always_xy=True).transform(xs, ys)
    return shapely.Polygon(np.column_stack([x, y]))


def _waterfill(pool: float, weight: np.ndarray, room: np.ndarray) -> np.ndarray:
    """
    Share ``pool`` by ``weight`` without exceeding ``room`` (array, may be inf).

    A building whose share exceeds its room is filled and leaves the round;
    the rest is shared again among the others. The result sums to
    ``min(pool, room.sum())``.
    """
    alloc = np.zeros(len(weight))
    active = room > _EPS
    while pool > _EPS and active.any():
        share = pool * weight[active] / weight[active].sum()
        over = share >= room[active] - _EPS
        ids = np.nonzero(active)[0]
        if not over.any():
            alloc[ids] += share
            return alloc
        full = ids[over]
        alloc[full] += room[full]
        pool -= float(room[full].sum())
        room = room.copy()
        room[full] = 0.0
        active[full] = False
    return alloc


def _redistribute(pools, centres, rgeoms, rweight, rroom, radius_m):
    """
    Place the people of each cell pool on the receivers within ``radius_m``.

    Cells are handled in the given order (the raster order, so independent of
    the order of the buildings). For a cell, the receivers within the radius
    are grouped in rings of ``_RING_M`` by the distance from the cell centre
    to their footprint (0 inside the footprint). The nearest ring is filled
    first: its people are shared by weight (floor area) up to the room of each
    building; what is left goes to the next ring, and so on.

    Returns ``(received, placed)``: people per receiver and the total placed.
    ``rroom`` is changed in place (the room that is left).
    """
    import shapely
    from shapely import STRtree

    received = np.zeros(len(rgeoms))
    if len(rgeoms) == 0 or len(pools) == 0:
        return received, 0.0
    tree = STRtree(rgeoms)
    ci, ri = tree.query(centres, predicate="dwithin", distance=radius_m)
    if len(ci) == 0:
        return received, 0.0
    dist = shapely.distance(centres[ci], rgeoms[ri])
    ring = np.floor(dist / _RING_M).astype(int)
    order = np.lexsort((ri, ring, ci))
    ci, ri, ring = ci[order], ri[order], ring[order]
    bounds = np.searchsorted(ci, np.arange(len(pools) + 1))
    placed = 0.0
    for c in range(len(pools)):
        lo, hi = bounds[c], bounds[c + 1]
        if lo == hi:
            continue
        pool = float(pools[c])
        rr, rids = ring[lo:hi], ri[lo:hi]
        edges = np.nonzero(np.diff(rr))[0] + 1
        for grp in np.split(np.arange(len(rids)), edges):
            if pool <= _EPS:
                break
            ids = rids[grp]
            alloc = _waterfill(pool, rweight[ids], rroom[ids].copy())
            received[ids] += alloc
            rroom[ids] -= alloc
            pool -= float(alloc.sum())
        placed += float(pools[c]) - max(pool, 0.0)
    return received, placed


#: Bounds (m2 per person) of a calibrated floor area per person.
_CAL_M2_MIN, _CAL_M2_MAX = 10.0, 200.0


def _calibrate(
    requested: bool,
    covered: np.ndarray,
    direct: np.ndarray,
    floor_area: np.ndarray,
    min_buildings: int,
    lower: float,
) -> dict:
    """
    Floor area per person from the buildings that the grid covers.

    ``covered`` marks the buildings that a cell with people covers, ``direct``
    their people before the redistribution and ``floor_area`` footprint area
    times floors. The value is used only if there are at least
    ``min_buildings`` covered buildings and it lies in ``[lower, 200]`` m2.
    """
    n_cov = int(covered.sum())
    info = {
        "requested": bool(requested),
        "used": False,
        "reason": "",
        "n_covered_buildings": n_cov,
        "m2_per_person": None,
    }
    if not requested:
        info["reason"] = "calibration switched off"
        return info
    people = float(direct[covered].sum())
    floor = float(floor_area[covered].sum())
    if n_cov < min_buildings:
        info["reason"] = f"fewer than {min_buildings} covered buildings"
        return info
    if people <= 0 or floor <= 0:
        info["reason"] = "no people or no floor area in the covered buildings"
        return info
    value = floor / people
    info["m2_per_person"] = value
    if not (lower <= value <= _CAL_M2_MAX):
        info["reason"] = f"calibrated value outside [{lower:g}, {_CAL_M2_MAX:g}] m2"
        return info
    info["used"] = True
    info["reason"] = "calibrated"
    return info


def assign_population(
    buildings: gpd.GeoDataFrame,
    grid=None,
    *,
    method: str = "auto",
    residential_filter: bool = True,
    m2_per_person: float = 35.0,
    default_floors: float = 1.0,
    floor_height: float = 3.0,
    min_area_m2: float = 25.0,
    units: str = "count",
    aoi=None,
    max_density_m2_per_person: float | None = 10.0,
    redistribute_radius_m: float | None = 200.0,
    calibrate: bool = True,
    calibration_min_buildings: int = 20,
) -> gpd.GeoDataFrame:
    """
    Add ``population`` and ``population_method`` to building footprints.

    Parameters
    ----------
    buildings : geopandas.GeoDataFrame
        Polygon footprints in a projected CRS (metres). The column ``building``
        (OSM tag or Overture class) and, if present, ``subtype``, ``amenity``,
        ``shop``, ``office`` and ``tourism`` set the use (see
        :func:`classify_building_use`). Floors come from the first
        numeric of ``levels``, ``num_floors``, ``building:levels``; else
        ``floor(height / floor_height)`` (at least 1); else
        ``default_floors``. Multi-part
        footprints are split into one row per part, so that each point of the
        engine gets its own share. Invalid footprints are repaired
        (``shapely.make_valid``, polygonal parts only), exact duplicates are
        dropped, and buildings with an identical centroid are merged (their
        people are summed), so that no person is lost between this module and
        the engine. The returned geometry is the repaired one.
    grid : path, (array, transform, crs) or None
        Population raster (people per cell, any CRS). ``None`` means no grid.
    method : {"auto", "grid", "floor_area"}, default "auto"
        ``"auto"`` uses the grid if one is given, else floor area. With
        ``"grid"``, a residential building that no valid cell covers gets 0
        (method ``"grid_uncovered"``). In ``"auto"`` such a building uses floor
        area.
    residential_filter : bool, default True
        Give 0 to non-residential classes and to footprints under
        ``min_area_m2``. False treats every building as residential.
    m2_per_person : float, default 35.0
        Floor area per person for the floor-area method. With ``calibrate``
        it is only the value of the last resort.
    default_floors, floor_height : float
        Floors without data and the storey height used to derive floors from
        a height (m).
    min_area_m2 : float, default 25.0
        Footprints below this area get 0 residents. Informal or rural areas
        with small dwellings may need a lower value.
    units : {"count", "per_km2", "per_ha", "per_m2"}, default "count"
        Unit of the cell values of ``grid``. A density is multiplied by the
        cell area (from the transform in a projected CRS, geodesic per row in
        a geographic CRS). GHS-POP is always a count.
    aoi : (west, south, east, north), shapely polygon or None
        The area of interest (AOI). A 4-tuple is a bounding box in EPSG:4326
        (finite, west < east, south < north); a polygon is in the CRS of
        ``buildings`` (an invalid polygon is repaired). Anything else raises
        ``ValueError``, also when there is no grid. The count of each cell is multiplied by
        ``area(cell and aoi) / area(cell)``, so a cell at the edge only counts
        the part inside the area. ``None`` (default) does not scale.
    max_density_m2_per_person : float or None, default 10.0
        Density cap of the grid method: a building gets at most
        ``footprint area x floors / max_density_m2_per_person`` people. The
        excess goes to the redistribution. ``None`` switches the density cap off.
        The floor-area method stays below the density cap as long as ``m2_per_person`` is
        not smaller than this value (a warning is logged otherwise).
    redistribute_radius_m : float or None, default 200.0
        People of a cell that no eligible building can take (the cell has no
        eligible building, or the density cap cut them) go to the nearest eligible
        buildings within this distance of the cell centre. ``None`` or 0
        switches the redistribution off.
    calibrate : bool, default True
        With a grid, the floor-area fallback (buildings that no cell with
        people covers) uses the floor area per person that the grid gives in
        this run: the floor area of the buildings that a cell with people
        covers, divided by the people that the cells give them directly
        (before the redistribution). It replaces ``m2_per_person`` only if
        at least ``calibration_min_buildings`` such buildings exist and the
        value lies between 10 and 200 m2 per person (and not below
        ``max_density_m2_per_person``), so that the fallback stays under the
        density cap. The result is in ``population_provenance["calibration"]``.
    calibration_min_buildings : int, default 20
        Fewest covered buildings for the calibration.

    Returns
    -------
    geopandas.GeoDataFrame
        A copy in the CRS of ``buildings`` with ``population`` (float) and
        ``population_method`` (``grid``, ``floor_area``, ``grid_uncovered``,
        ``grid_zero``, ``non_residential``, ``too_small``). The summary is in
        ``result.attrs["population_provenance"]`` (grid total, assigned,
        unassigned, counts).

    Notes
    -----
    The grid method is one redistribution step, in this order:

    1. *Edge scaling* (``aoi``): each cell count is scaled to the part of the
       cell inside the area.
    2. *Weights*: the people of a cell go to the residential buildings that
       touch it, split by (footprint area in the cell) x floors.
    3. *Density cap*: a building above ``area x floors / max_density_m2_per_person``
       keeps the density cap; the excess of each cell goes to the pool of that cell.
       Cells with people but no eligible building also give their pool.
    4. *Redistribution*: each pool goes to the eligible buildings within
       ``redistribute_radius_m`` of the cell centre (distance to the repaired
       footprint). See :func:`_redistribute`: rings of 25 m, nearest first,
       shared by floor area, up to the density cap. A building that is a floor-area
       fallback does not receive people.
    5. What cannot be placed stays in ``unassigned_population``.

    With the grid method, ``sum(population) - floor_area_population +
    unassigned_population == total_grid_population``. ``total_grid_population``
    sums the (scaled) cells that touch the bounding box of the buildings.
    The column ``population_redistributed`` gives the people that a building
    received from step 4 (included in ``population``). Buildings with the
    floor-area fallback are outside the invariant and are summed in
    ``floor_area_population``.
    """
    if method not in ("auto", "grid", "floor_area"):
        raise ValueError(
            f"method must be 'auto', 'grid' or 'floor_area', got {method!r}."
        )
    if buildings.crs is None or not buildings.crs.is_projected:
        raise ValueError(
            "assign_population needs buildings in a projected CRS (metres); "
            f"got {None if buildings.crs is None else buildings.crs.to_string()}."
        )
    for label, value in (
        ("m2_per_person", m2_per_person),
        ("min_area_m2", min_area_m2),
        ("floor_height", floor_height),
        ("default_floors", default_floors),
        ("max_density_m2_per_person", max_density_m2_per_person),
        ("redistribute_radius_m", redistribute_radius_m),
    ):
        if value is not None and not math.isfinite(value):
            raise ValueError(f"{label} must be a finite number, got {value}.")
    if m2_per_person <= 0 or floor_height <= 0:
        raise ValueError("m2_per_person and floor_height must be positive.")
    if method == "grid" and grid is None:
        raise ValueError("method='grid' needs a grid.")
    if units not in POPULATION_UNITS:
        raise ValueError(f"units must be one of {POPULATION_UNITS}, got {units!r}.")
    if max_density_m2_per_person is not None and max_density_m2_per_person <= 0:
        raise ValueError("max_density_m2_per_person must be positive or None.")
    if redistribute_radius_m is not None and redistribute_radius_m < 0:
        raise ValueError("redistribute_radius_m must be >= 0 or None.")
    if calibration_min_buildings < 1:
        raise ValueError("calibration_min_buildings must be at least 1.")
    aoi = _check_aoi(aoi)
    radius = float(redistribute_radius_m or 0.0)
    if (
        max_density_m2_per_person is not None
        and m2_per_person < max_density_m2_per_person
    ):
        logger.warning(
            "m2_per_person (%s) is below max_density_m2_per_person (%s): the "
            "floor-area method can exceed the density cap.",
            m2_per_person,
            max_density_m2_per_person,
        )
    use_grid = grid is not None and method in ("auto", "grid")

    gdf, repair = _repair_footprints(buildings)
    gdf, n_duplicates = _drop_duplicate_footprints(gdf)
    n = len(gdf)
    area = gdf.geometry.area.to_numpy()
    floors = _floors(gdf, default_floors, floor_height)
    if residential_filter:
        res, reason = _classify_frame(gdf)
        big = area >= min_area_m2
    else:
        res = np.ones(n, bool)
        reason = np.full(n, "default", dtype=object)
        big = np.ones(n, bool)
    use_counts = {
        k: int((reason == k).sum()) for k in USE_REASONS
    }  # of the footprints before the merge of equal centroids
    eligible = res & big

    pop = np.zeros(n)
    how = np.full(n, "", dtype=object)
    how[~res] = "non_residential"
    how[res & ~big] = "too_small"

    summary: dict = {
        "method": "grid" if use_grid else "floor_area",
        "m2_per_person": m2_per_person,
        "default_floors": default_floors,
        "floor_height": floor_height,
        "min_area_m2": min_area_m2,
        "residential_filter": residential_filter,
        "units": units,
        "max_density_m2_per_person": max_density_m2_per_person,
        "redistribute_radius_m": radius if radius > 0 else None,
        "n_by_use_reason": use_counts,
        "calibration": {
            "requested": bool(calibrate),
            "used": False,
            "reason": "no grid" if not use_grid else "",
            "n_covered_buildings": 0,
            "m2_per_person": None,
        },
        **repair,
        "n_duplicates_dropped": n_duplicates,
    }
    covered = np.zeros(n, bool)
    if use_grid and n:
        import shapely
        from shapely import STRtree

        data, transform, gcrs, nodata = _read_grid(
            grid, tuple(gdf.total_bounds), gdf.crs
        )
        if units != "count":
            data = _density_to_counts(data, transform, gcrs, nodata, units)
        polys, vals = _cell_polygons(data, transform, gcrs, gdf.crs, nodata)
        unscaled = vals
        aoi_geom = None
        if aoi is not None and len(polys):
            aoi_geom = _aoi_polygon(aoi, gdf.crs)
            cell_area = shapely.area(polys)
            inside = shapely.area(shapely.intersection(polys, aoi_geom))
            frac = np.divide(
                inside, cell_area, out=np.zeros_like(inside), where=cell_area > 0
            )
            vals = vals * np.clip(frac, 0.0, 1.0)
        geoms = gdf.geometry.values
        # the building index only has eligible buildings
        idx = np.nonzero(eligible)[0]
        elig_geoms = shapely.make_valid(np.asarray(geoms[idx], dtype=object))
        tree = STRtree(elig_geoms)
        ci, bi = (
            tree.query(polys, predicate="intersects")
            if len(polys)
            else (np.empty(0, int), np.empty(0, int))
        )
        inter = (
            shapely.area(shapely.intersection(polys[ci], elig_geoms[bi]))
            if len(ci)
            else np.empty(0)
        )
        weight = inter * floors[idx][bi]
        cell_w = np.bincount(ci, weights=weight, minlength=len(polys))
        share = np.divide(
            weight, cell_w[ci], out=np.zeros_like(weight), where=cell_w[ci] > 0
        )
        contrib = vals[ci] * share  # people of cell ci on building bi
        touched = np.zeros(n, bool)  # overlaps a valid cell
        touched[idx[bi[inter > 0]]] = True
        positive = np.zeros(n, bool)  # overlaps a cell with people
        positive[idx[bi[(inter > 0) & (vals[ci] > 0)]]] = True
        # cap: a building keeps at most area x floors / max_density
        room_all = np.full(len(idx), np.inf)
        if max_density_m2_per_person is not None:
            room_all = area[idx] * floors[idx] / max_density_m2_per_person
        got = np.bincount(bi, weights=contrib, minlength=len(idx))
        keep = np.divide(room_all, got, out=np.ones(len(idx)), where=got > room_all)
        capped_b = got > room_all * (1 + 1e-12)
        keep = np.where(capped_b, keep, 1.0)
        kept = contrib * keep[bi]
        np.add.at(pop, idx[bi], kept)
        # pools: the cells without a building weight and the cap excess
        pools = np.bincount(ci, weights=contrib - kept, minlength=len(polys))
        pools = pools + np.where(cell_w <= 0, np.maximum(vals, 0.0), 0.0)
        # people in the cells that touch the bounding box of all buildings
        xmin, ymin, xmax, ymax = gdf.total_bounds
        rect = shapely.box(xmin, ymin, xmax, ymax)
        in_rect = shapely.intersects(polys, rect) if len(polys) else np.empty(0, bool)
        total_grid = float(vals[in_rect].sum()) if len(polys) else 0.0
        pools = np.where(in_rect, pools, 0.0)
        placed = 0.0
        received_all = np.zeros(n)
        if radius > 0 and (pools > _EPS).any():
            # receivers: eligible buildings that are not a floor-area fallback
            recv = eligible & (positive | (method == "grid"))
            rpos = np.nonzero(recv[idx])[0]  # positions in idx
            cells = np.nonzero(pools > _EPS)[0]
            rweight = area[idx[rpos]] * floors[idx[rpos]]
            rroom = np.maximum(room_all[rpos] - pop[idx[rpos]], 0.0)
            got_r, placed = _redistribute(
                pools[cells],
                shapely.centroid(polys[cells]),
                elig_geoms[rpos],
                rweight,
                rroom,
                radius,
            )
            pop[idx[rpos]] += got_r
            received_all[idx[rpos]] = got_r
        direct_positive = positive.copy()  # a cell with people covers it
        positive |= received_all > 0
        covered = positive
        assigned_grid = float(pop[idx].sum())
        how[idx[positive[idx]]] = "grid"
        summary.update(
            total_grid_population=total_grid,
            grid_population_unscaled=float(unscaled[in_rect].sum())
            if len(polys)
            else 0.0,
            aoi=(
                None
                if aoi is None
                else ("polygon" if hasattr(aoi, "geom_type") else list(aoi))
            ),
            unassigned_population=max(total_grid - assigned_grid, 0.0),
            n_capped=int(capped_b.sum()),
            capped_population=float((contrib - kept).sum()),
            n_received=int((received_all > 0).sum()),
            redistributed_population=placed,
            n_cells=int(in_rect.sum()) if len(polys) else 0,
        )
        rest = eligible & ~covered
        if method == "grid":
            summary["calibration"]["reason"] = (
                "method='grid' has no floor-area fallback"
            )
            how[rest & touched] = "grid_zero"
            how[rest & ~touched] = "grid_uncovered"
        else:
            m2_used = m2_per_person
            cal = _calibrate(
                calibrate,
                direct_positive & eligible,
                pop - received_all,
                area * floors,
                calibration_min_buildings,
                max(_CAL_M2_MIN, max_density_m2_per_person or 0.0),
            )
            summary["calibration"] = cal
            if cal["used"]:
                # the bounds of _calibrate keep the fallback under the density cap
                m2_used = cal["m2_per_person"]
            summary["m2_per_person_used"] = m2_used
            pop[rest] = area[rest] * floors[rest] / m2_used
            how[rest] = "floor_area"
        summary["floor_area_population"] = (
            float(pop[rest].sum()) if method != "grid" else 0.0
        )
        gdf["population_redistributed"] = received_all
    elif eligible.any():
        pop[eligible] = area[eligible] * floors[eligible] / m2_per_person
        how[eligible] = "floor_area"
        summary["floor_area_population"] = float(pop.sum())
    if "population_redistributed" not in gdf:
        gdf["population_redistributed"] = 0.0
    summary.setdefault("floor_area_population", 0.0)
    summary.setdefault("m2_per_person_used", m2_per_person)
    gdf, pop, how, n_merged = _merge_coincident_centroids(gdf, pop, how)
    # all counts come after the merge: they add up to n_buildings
    counts = {
        "n_residential": int((~np.isin(how, ["non_residential", "too_small"])).sum()),
        "n_non_residential": int((how == "non_residential").sum()),
        "n_too_small": int((how == "too_small").sum()),
    }
    out = gdf
    out["population"] = pop.astype(float)
    out["population_method"] = how
    summary.update(
        assigned_population=float(pop.sum()),
        n_buildings=len(out),
        n_centroid_merged=n_merged,
        **counts,
        n_by_method={
            k: int(v) for k, v in zip(*np.unique(how, return_counts=True), strict=True)
        },
    )
    summary.setdefault("total_grid_population", None)
    summary.setdefault("grid_population_unscaled", None)
    summary.setdefault("aoi", None)
    summary.setdefault("unassigned_population", None)
    out.attrs["population_provenance"] = summary
    return out
