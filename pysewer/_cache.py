# SPDX-License-Identifier: GPL-3.0-only
"""Small cache helpers shared by ``pysewer.sources`` and ``pysewer.population``."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path


def default_cache_dir() -> Path:
    """Return the default cache folder of the fetch functions."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        return Path(base) / "pysewer" / "sources"
    base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "pysewer" / "sources"


def cache_key(*parts) -> str:
    """Return a stable 16-character key for ``parts`` (used in cache file names)."""
    blob = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()[:16]
