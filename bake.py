#!/usr/bin/env python3
"""
Bake OS data into a static, browser-streamable tile set.

This is the one-time offline step that lets DTM2XYZ be hosted with **no
backend and no terrain data on the app server**. It reads the OS Terrain 50
and OS OpenMap Local data in data/ (via the same terrain.py / buildings.py
code the Flask app uses) and writes a folder of static files:

    web/data/
      index.json                 catalogue: cellsize, coverage, tile list
      tiles/<tx>_<ty>.bin        Int16 decimetre elevations, one per 10 km tile
      buildings/<tx>_<ty>.json   OpenMap Local buildings (WGS84 GeoJSON), per tile

Upload the whole `web/` folder to any static host / object storage / CDN
(S3, Cloudflare R2, GitHub Pages, Netlify...). The browser fetches only the
handful of tiles in view and does all contouring and XYZ export itself.

Tile encoding
-------------
Each .bin is a little-endian Int16 array, row-major, **north row first**
(matching the ASCII grid). Value = round(metres * 10); NODATA = -32768.
Decimetre precision matches OS Terrain 50's quoted resolution, keeps tiles
tiny (~80 KB / 200x200), and gzips further on the wire.

Usage:  python bake.py [--terrain DIR] [--buildings DIR] [--out DIR]
"""

import argparse
import json
import os
import sys
from array import array

import terrain

HERE = os.path.dirname(os.path.abspath(__file__))
NODATA_I16 = -32768


def _fresh_dir(path):
    """Create `path`, removing any files left by a previous bake."""
    import shutil
    if os.path.isdir(path):
        shutil.rmtree(path)
    os.makedirs(path, exist_ok=True)


def tile_key(xll, yll, cellsize):
    """Stable key from the tile's BNG origin in units of 10 km."""
    tx = int(round(xll / (cellsize * 200)))   # 200 posts * 50 m = 10 km
    ty = int(round(yll / (cellsize * 200)))
    return "%d_%d" % (tx, ty)


def encode_tile(header, vals):
    """Float elevations -> little-endian Int16 decimetre bytes."""
    nodata = header["nodata"]
    out = array("h", bytes(2 * len(vals)))
    for k, v in enumerate(vals):
        if v == nodata:
            out[k] = NODATA_I16
        else:
            iv = int(round(v * 10.0))
            out[k] = max(-32767, min(32767, iv))
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


def bake_terrain(terrain_dir, out_dir):
    idx = terrain.TerrainIndex.build(terrain_dir)
    if not idx.tiles:
        sys.exit("No OS Terrain 50 grids found in %s (see data/DATA.md)." % terrain_dir)

    tiles_out = os.path.join(out_dir, "tiles")
    _fresh_dir(tiles_out)   # clear stale tiles from any previous bake

    catalogue = []
    for n, t in enumerate(idx.tiles, 1):
        header, vals = terrain.load_grid(t["source"], idx.root)
        key = tile_key(header["xll"], header["yll"], header["cellsize"])
        with open(os.path.join(tiles_out, key + ".bin"), "wb") as f:
            f.write(encode_tile(header, vals))
        catalogue.append({
            "key": key,
            "xll": header["xll"], "yll": header["yll"],
            "ncols": header["ncols"], "nrows": header["nrows"],
        })
        if n % 100 == 0 or n == len(idx.tiles):
            print("  baked %d/%d tiles" % (n, len(idx.tiles)))
    return idx, catalogue


def bake_buildings(buildings_dir, catalogue, out_dir, cellsize):
    """Per-tile WGS84 GeoJSON so the browser needs no reprojection at runtime."""
    bdir = os.path.join(out_dir, "buildings")
    _fresh_dir(bdir)   # clear stale building tiles even if there are no buildings now
    if not buildings_dir or not os.path.isdir(buildings_dir):
        return 0
    from pyproj import Transformer
    from buildings import load_buildings
    to_wgs = Transformer.from_crs("EPSG:27700", "EPSG:4326", always_xy=True)
    made = 0
    for t in catalogue:
        minx, miny = t["xll"], t["yll"]
        maxx = minx + t["ncols"] * cellsize
        maxy = miny + t["nrows"] * cellsize
        rings_list = load_buildings(buildings_dir, minx, miny, maxx, maxy)
        if not rings_list:
            continue
        feats = []
        for rings in rings_list:
            wgs_rings = []
            for ring in rings:
                es = [p[0] for p in ring]; ns = [p[1] for p in ring]
                lngs, lats = to_wgs.transform(es, ns)
                wgs_rings.append([[round(x, 6), round(y, 6)] for x, y in zip(lngs, lats)])
            feats.append({"type": "Feature", "properties": {},
                          "geometry": {"type": "Polygon", "coordinates": wgs_rings}})
        with open(os.path.join(bdir, t["key"] + ".json"), "w") as f:
            json.dump({"type": "FeatureCollection", "features": feats}, f)
        made += 1
    return made


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--terrain", default=os.path.join(HERE, "data", "terrain50"))
    ap.add_argument("--buildings", default=os.path.join(HERE, "data", "openmap_local"))
    ap.add_argument("--out", default=os.path.join(HERE, "web", "data"))
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    print("Baking terrain from", args.terrain)
    idx, catalogue = bake_terrain(args.terrain, args.out)

    print("Baking buildings from", args.buildings)
    nb = bake_buildings(args.buildings, catalogue, args.out, idx.cellsize)
    print("  %d tiles have buildings" % nb)

    cov = idx.coverage()
    from pyproj import Transformer
    to_wgs = Transformer.from_crs("EPSG:27700", "EPSG:4326", always_xy=True)
    w, s = to_wgs.transform(cov["minx"], cov["miny"])
    e, n = to_wgs.transform(cov["maxx"], cov["maxy"])

    index = {
        "cellsize": idx.cellsize,
        "nodata": NODATA_I16,
        "scale": 10,                     # divide Int16 by this for metres
        "coverage_bng": [cov["minx"], cov["miny"], cov["maxx"], cov["maxy"]],
        "coverage_wgs": [w, s, e, n],
        "has_buildings": nb > 0,
        "tiles": catalogue,
    }
    with open(os.path.join(args.out, "index.json"), "w") as f:
        json.dump(index, f)

    # copy the frontend's vendored libs alongside, so `web/` is self-contained
    _copy_vendor()

    print("\nBaked %d tiles -> %s" % (len(catalogue), args.out))
    print("Host the whole `web/` folder as static files. No backend required.")


def _copy_vendor():
    import shutil
    src = os.path.join(HERE, "vendor")
    dst = os.path.join(HERE, "web", "vendor")
    if os.path.isdir(src) and not os.path.isdir(dst):
        shutil.copytree(src, dst)
        print("  copied vendor/ -> web/vendor/")


if __name__ == "__main__":
    main()
