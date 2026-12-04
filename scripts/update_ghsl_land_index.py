#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-only
"""
Update the land-tile index of GHS-POP E2025 (``pysewer/data/ghsl_pop_tiles.json``).

The script reads the directory listing of the release on the JRC server and
writes the tiles that exist. pysewer treats a tile that is not in the index as
open sea. Run the script when JRC publishes a new release or changes the tiles.

    python scripts/update_ghsl_land_index.py          # write the file
    python scripts/update_ghsl_land_index.py --check  # compare, exit 1 if different

The script uses only the standard library.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
import urllib.request
from pathlib import Path

RELEASE = "GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0"
SOURCE_URL = (
    "https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/GHS_POP_GLOBE_R2023A/"
    "GHS_POP_E2025_GLOBE_R2023A_54009_100/V1-0/tiles/"
)
TARGET = (
    Path(__file__).resolve().parents[1] / "pysewer" / "data" / "ghsl_pop_tiles.json"
)
_TILE_RE = re.compile(rf"{RELEASE}_R(\d+)_C(\d+)\.zip")


def fetch_columns_by_row(url: str = SOURCE_URL) -> dict[str, list[int]]:
    """Read the listing at ``url``; return ``{row: [columns]}`` (strings as keys)."""
    req = urllib.request.Request(url, headers={"User-Agent": "pysewer-index-update"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        html = resp.read().decode("utf-8", errors="replace")
    rows: dict[int, set[int]] = {}
    for m in _TILE_RE.finditer(html):
        rows.setdefault(int(m.group(1)), set()).add(int(m.group(2)))
    if not rows:
        raise SystemExit(f"No tile names found at {url}")
    return {str(r): sorted(rows[r]) for r in sorted(rows)}


def build_document(columns_by_row: dict[str, list[int]]) -> dict:
    """The content of the JSON file."""
    return {
        "release": RELEASE,
        "source": f"directory listing of {SOURCE_URL}",
        "retrieved": datetime.date.today().isoformat(),
        "n_tiles": sum(len(v) for v in columns_by_row.values()),
        "columns_by_row": columns_by_row,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="compare, do not write")
    ap.add_argument("--target", type=Path, default=TARGET, help="JSON file")
    args = ap.parse_args(argv)
    server = fetch_columns_by_row()
    if args.check:
        shipped = json.loads(args.target.read_text(encoding="utf-8"))
        old = shipped["columns_by_row"]
        old_set = {(int(r), c) for r, cols in old.items() for c in cols}
        new_set = {(int(r), c) for r, cols in server.items() for c in cols}
        if old_set == new_set and shipped.get("release") == RELEASE:
            print(f"OK: {len(new_set)} tiles, the shipped index matches the server.")
            return 0
        for r, c in sorted(new_set - old_set):
            print(f"on the server, not shipped: R{r}_C{c}")
        for r, c in sorted(old_set - new_set):
            print(f"shipped, not on the server: R{r}_C{c}")
        print("The shipped index differs from the server.")
        return 1
    doc = build_document(server)
    args.target.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    print(f"Wrote {doc['n_tiles']} tiles to {args.target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
