#!/usr/bin/env python3
"""
End-to-end pipeline test for DTM2XYZ. No pytest required:

    python tests/make_fixtures.py     # once, to create fixtures
    python tests/test_pipeline.py

Exercises the real code paths against real-structure fixtures:
  * nested-zip tile discovery + header indexing
  * seamless multi-tile window stitching across the TQ32/TQ42 boundary
  * marching-squares contouring
  * GeoPackage (GPB/WKB) building reads with bbox filtering
  * XYZ post iteration and point-in-polygon export
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import terrain
from buildings import load_buildings

HERE = os.path.dirname(os.path.abspath(__file__))
TDIR = os.path.join(HERE, "fixtures", "terrain50")
BDIR = os.path.join(HERE, "fixtures", "openmap_local")

_passed = 0


def check(name, cond):
    global _passed
    status = "PASS" if cond else "FAIL"
    print("[%s] %s" % (status, name))
    if not cond:
        sys.exit("FAILED: " + name)
    _passed += 1


def main():
    if not os.path.isdir(TDIR):
        sys.exit("fixtures missing - run: python tests/make_fixtures.py")

    idx = terrain.TerrainIndex.build(TDIR)
    check("discovers 2 nested-zip tiles", len(idx.tiles) == 2)
    check("cellsize is 50 m", idx.cellsize == 50.0)

    cov = idx.coverage()
    check("coverage spans both tiles (20 km wide)",
          abs((cov["maxx"] - cov["minx"]) - 20000) < 1)

    # JSON round-trip (what ingest.py writes / server.py reads)
    idx2 = terrain.TerrainIndex.from_json(TDIR, json.loads(json.dumps(idx.to_json())))
    check("index JSON round-trips", len(idx2.tiles) == 2)

    # window straddling the TQ32/TQ42 seam at easting 540000
    win = idx.window(538000, 123000, 542000, 126000)
    check("window stitches across seam", win is not None and win["width"] > 2)
    mn, mx = terrain.window_minmax(win)
    check("window has sane elevations", 20 <= mn <= mx <= 140)

    # a contour within range must exist and cross the seam
    lvl = round((mn + mx) / 2)
    lines = terrain.contour_lines(win, idx, float(lvl))
    check("contours generated at mid level", len(lines) > 0)
    crosses = any(abs(p[0] - 540000) < 300 for ln in lines for p in ln)
    check("a contour crosses the tile seam", crosses)

    # no NODATA holes inside the covered window interior
    holes = sum(1 for v in win["z"] if v == terrain.NODATA)
    check("no gaps inside covered window", holes == 0)

    # export: posts inside a cross-seam ring, all inside the ring
    ring = [(539000, 124000), (541000, 124000), (541000, 125000),
            (539000, 125000), (539000, 124000)]
    posts = list(terrain.iter_posts(idx, 539000, 124000, 541000, 125000, ring))
    check("export yields posts inside ring", len(posts) > 100)
    check("every exported post is inside the ring",
          all(terrain.point_in_ring(e, n, ring) for e, n, _ in posts))
    check("XYZ triples are (E,N,Z) BNG",
          all(500000 < e < 560000 and 110000 < n < 135000 for e, n, _ in posts))

    # buildings from the GeoPackage
    b_all = load_buildings(BDIR, 530000, 120000, 550000, 130000)
    check("GeoPackage buildings load", len(b_all) > 50)
    b_small = load_buildings(BDIR, 532500, 123500, 533500, 124500)
    check("bbox filter narrows building set", 0 < len(b_small) < len(b_all))
    ring0 = b_all[0][0]
    check("building rings are closed", ring0[0] == ring0[-1])

    print("\nAll %d checks passed." % _passed)


if __name__ == "__main__":
    main()
