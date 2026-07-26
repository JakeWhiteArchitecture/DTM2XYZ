#!/usr/bin/env python3
"""
Build the tile catalogue for the terrain data in data/terrain50/.

Reads only the six-line header of every .asc grid it finds (loose, zipped, or
nested inside the whole-GB zip) and writes data/index.json. Fast even on the
full-GB download because grid bodies are never decompressed here.

Usage:  python ingest.py [--data DIR]
Re-run whenever you add, remove, or swap terrain tiles.
"""

import argparse
import json
import os
import sys
import time

from terrain import TerrainIndex

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(HERE, "data", "terrain50"),
                    help="folder containing OS Terrain 50 data")
    ap.add_argument("--out", default=os.path.join(HERE, "data", "index.json"))
    args = ap.parse_args()

    if not os.path.isdir(args.data):
        sys.exit("terrain folder not found: %s" % args.data)

    t0 = time.time()
    print("Scanning %s ..." % args.data)
    index = TerrainIndex.build(args.data)
    cov = index.coverage()
    if not cov:
        print("No OS Terrain 50 .asc grids found.")
        print("See data/DATA.md for what to download and where to put it.")
    with open(args.out, "w") as f:
        json.dump(index.to_json(), f)

    dt = time.time() - t0
    print("Indexed %d tiles in %.1fs -> %s" %
          (len(index.tiles), dt, os.path.relpath(args.out, HERE)))
    if cov:
        print("Coverage (BNG): %.0f,%.0f -> %.0f,%.0f  (%.1f x %.1f km)" % (
            cov["minx"], cov["miny"], cov["maxx"], cov["maxy"],
            (cov["maxx"] - cov["minx"]) / 1000.0,
            (cov["maxy"] - cov["miny"]) / 1000.0))


if __name__ == "__main__":
    main()
