# SPDX-License-Identifier: GPL-3.0-only
"""
Small I/O helpers shared by ``pysewer.sources`` and ``pysewer.population``.

The module has no heavy import at load time. ``pysewer.sources`` keeps its old
private names as thin aliases of these functions, so cache keys and file names
do not change.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

REPO_URL = "https://codebase.helmholtz.cloud/wasp/pysewer"

#: Lower-case fragments of a GDAL error message that mean a network failure.
NETWORK_MARKERS = (
    "curl error",
    "could not resolve host",
    "timed out",
    "timeout",
    "connection refused",
    "connection reset",
    "network is unreachable",
)


def validate_bbox(
    bbox,
    max_area_km2: float | None = None,
    *,
    area_error: type[Exception] = ValueError,
) -> tuple[float, float, float, float]:
    """
    Check a WGS84 bounding box and return it as four floats.

    Parameters
    ----------
    bbox : sequence of 4 numbers
        ``(west, south, east, north)`` in degrees (EPSG:4326).
    max_area_km2 : float, optional
        Largest geodesic area of the box. ``None`` sets no limit.
    area_error : type of Exception, default ValueError
        Exception class raised when the box is larger than ``max_area_km2``.

    Raises
    ------
    ValueError
        Not four numbers, non-finite values, or an invalid range.
    """
    try:
        w, s, e, n = (float(v) for v in bbox)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "bbox_wgs84 must be four numbers (west, south, east, north)."
        ) from exc
    if not all(math.isfinite(v) for v in (w, s, e, n)):
        raise ValueError("bbox_wgs84 contains non-finite values.")
    if not (-180 <= w < e <= 180):
        raise ValueError(
            f"bbox_wgs84 needs -180 <= west < east <= 180, got west={w}, east={e}."
        )
    if not (-90 <= s < n <= 90):
        raise ValueError(
            f"bbox_wgs84 needs -90 <= south < north <= 90, got south={s}, north={n}."
        )
    if max_area_km2 is not None:
        from pyproj import Geod
        from shapely.geometry import box

        area, _ = Geod(ellps="WGS84").geometry_area_perimeter(box(w, s, e, n))
        area_km2 = abs(area) / 1e6
        if area_km2 > max_area_km2:
            raise area_error(
                f"The bounding box covers {area_km2:.2f} km2, more than the limit "
                f"of {max_area_km2:g} km2. Use a smaller box or raise max_area_km2."
            )
    return w, s, e, n


def round_bbox(bbox) -> list[float]:
    """Round the values of a box to 5 decimals (about 1 m); used in cache keys."""
    return [round(v, 5) for v in bbox]


def with_retry(
    call: Callable,
    retries: int,
    retry_wait: float,
    is_transient: Callable[[Exception], bool],
    what: str = "request",
):
    """
    Call ``call()``; retry while ``is_transient(exc)`` is true.

    The waits double (``retry_wait``, ``2 * retry_wait``, ...) but the total
    sleep time never exceeds ``retries * retry_wait``.
    """
    slept = 0.0
    budget = retries * retry_wait
    for i in range(retries + 1):
        try:
            return call()
        except Exception as exc:
            if not is_transient(exc) or i == retries:
                raise
            delay = min(retry_wait * 2**i, budget - slept)
            logger.warning("%s failed (%s); retrying in %.1f s", what, exc, delay)
            time.sleep(delay)
            slept += delay


def http_headers() -> dict:
    """Headers with a ``pysewer/<version> (+repo URL)`` User-Agent."""
    try:
        from importlib.metadata import version

        ver = version("pysewer")
    except Exception:
        ver = "unknown"
    ua = f"pysewer/{ver} (+{REPO_URL})"
    try:
        from osmnx._http import _get_http_headers

        return dict(_get_http_headers(user_agent=ua))
    except (ImportError, AttributeError, TypeError):
        return {
            "User-Agent": ua,
            "Accept": "*/*",
            "Accept-Encoding": "gzip, deflate",
            "Referer": REPO_URL,
        }


def write_tif(path: Path, data, crs, transform, nodata) -> None:
    """Write a single-band float32 GeoTIFF (deflate)."""
    import rasterio

    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=data.shape[0],
        width=data.shape[1],
        count=1,
        dtype="float32",
        crs=crs,
        transform=transform,
        nodata=nodata,
        compress="deflate",
    ) as ds:
        ds.write(data, 1)


def unique_tmp(path: Path, suffix: str = ".tmp") -> Path:
    """
    Return a temporary path next to ``path`` that no other process or thread shares.

    The name carries the process id, the thread id and a random token.
    """
    token = f"{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}"
    return path.with_name(f"{path.name}.{token}{suffix}")
