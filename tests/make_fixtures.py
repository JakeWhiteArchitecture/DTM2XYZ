#!/usr/bin/env python3
"""
Generate real-structure test fixtures for DTM2XYZ.

Creates, under tests/fixtures/:
  terrain50/terr50_sample.zip
      -> data/tq/tq32_OST50GRID_2026.zip -> TQ32.asc   (nested, like the real product)
      -> data/tq/tq42_OST50GRID_2026.zip -> TQ42.asc
  openmap_local/sample.gpkg               (a genuine GeoPackage with a Building layer)

The two terrain tiles are horizontally adjacent (TQ32 + TQ42) with a continuous
elevation field across their shared edge, so the seamless cross-tile stitching
and contouring can be verified. This is throwaway test data, not the real OS
download - it lets the full pipeline run end to end here.
"""

import io
import math
import os
import random
import sqlite3
import struct
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
NCOLS = NROWS = 200
CS = 50.0
SEED = 4242


# ---- continuous elevation field over absolute BNG coords ------------------
def _hash(ix, iy):
    n = (ix * 374761393 + iy * 668265263) ^ SEED
    n = (n ^ (n >> 13)) * 1274126177
    n ^= (n >> 16)
    return (n & 0xFFFFFFFF) / 0xFFFFFFFF


def _smooth(t): return t * t * (3 - 2 * t)


def _vnoise(x, y):
    ix, iy = math.floor(x), math.floor(y)
    fx, fy = x - ix, y - iy
    v00, v10 = _hash(ix, iy), _hash(ix + 1, iy)
    v01, v11 = _hash(ix, iy + 1), _hash(ix + 1, iy + 1)
    sx, sy = _smooth(fx), _smooth(fy)
    a = v00 + (v10 - v00) * sx
    b = v01 + (v11 - v01) * sx
    return a + (b - a) * sy


def _fbm(x, y):
    tot, amp, freq, nrm = 0.0, 1.0, 1.0, 0.0
    for _ in range(5):
        tot += amp * _vnoise(x * freq, y * freq)
        nrm += amp; amp *= 0.5; freq *= 2.0
    return tot / nrm


def elevation(e, n):
    # normalise to km from an origin in the TQ square
    nx = (e - 530000) / 1000.0
    ny = (n - 120000) / 1000.0
    ridge = 95.0 + 22.0 * math.sin((ny / 8.0) * math.pi) - 8.0 * ((nx - 8.0) / 12.0) ** 2
    hills = 20.0 * (_fbm(nx * 0.5, ny * 0.5) - 0.5)
    valley_x = 6.0 + 1.2 * math.sin(ny * 0.8)
    valley = -16.0 * math.exp(-((nx - valley_x) ** 2) / 0.6)
    return max(20.0, min(140.0, ridge + hills + valley))


def make_asc(xll, yll):
    lines = [
        "ncols        %d" % NCOLS,
        "nrows        %d" % NROWS,
        "xllcorner    %.1f" % xll,
        "yllcorner    %.1f" % yll,
        "cellsize     %.1f" % CS,
        "NODATA_value -9999",
    ]
    for row in range(NROWS):
        n = yll + (NROWS - 1 - row + 0.5) * CS
        vals = []
        for col in range(NCOLS):
            e = xll + (col + 0.5) * CS
            vals.append("%.2f" % elevation(e, n))
        lines.append(" ".join(vals))
    return ("\n".join(lines) + "\n").encode("ascii")


def build_terrain():
    tdir = os.path.join(FIX, "terrain50")
    os.makedirs(tdir, exist_ok=True)
    tiles = {"TQ32.asc": (530000.0, 120000.0), "TQ42.asc": (540000.0, 120000.0)}

    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w", zipfile.ZIP_DEFLATED) as oz:
        for name, (xll, yll) in tiles.items():
            inner = io.BytesIO()
            with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED) as iz:
                iz.writestr(name, make_asc(xll, yll))
            square = name[:2].lower()
            tilecode = name[:4].lower()
            oz.writestr("data/%s/%s_OST50GRID_2026.zip" % (square, tilecode),
                        inner.getvalue())
    with open(os.path.join(tdir, "terr50_sample.zip"), "wb") as f:
        f.write(outer.getvalue())
    print("wrote terrain50/terr50_sample.zip (TQ32 + TQ42, nested)")


# ---- GeoPackage buildings -------------------------------------------------
def _gpb(ring):
    """Build a GeoPackageBinary blob (little-endian, no envelope) for a polygon."""
    hdr = b"GP" + bytes([0, 0x01]) + struct.pack("<i", 27700)  # magic,ver,flags,srs
    wkb = struct.pack("<BI", 1, 3)                 # LE, Polygon
    wkb += struct.pack("<I", 1)                    # 1 ring
    wkb += struct.pack("<I", len(ring))
    for x, y in ring:
        wkb += struct.pack("<dd", x, y)
    return hdr + wkb


def _rect(cx, cy, w, h, rot):
    ca, sa = math.cos(rot), math.sin(rot)
    ring = []
    for dx, dy in [(-w/2, -h/2), (w/2, -h/2), (w/2, h/2), (-w/2, h/2)]:
        ring.append((round(cx + dx*ca - dy*sa, 2), round(cy + dx*sa + dy*ca, 2)))
    ring.append(ring[0])
    return ring


def build_gpkg():
    bdir = os.path.join(FIX, "openmap_local")
    os.makedirs(bdir, exist_ok=True)
    path = os.path.join(bdir, "sample.gpkg")
    if os.path.exists(path):
        os.unlink(path)
    con = sqlite3.connect(path)
    cur = con.cursor()
    cur.execute("PRAGMA application_id = 0x47504B47")  # 'GPKG'
    cur.executescript("""
      CREATE TABLE gpkg_spatial_ref_sys (
        srs_name TEXT, srs_id INTEGER PRIMARY KEY, organization TEXT,
        organization_coordsys_id INTEGER, definition TEXT, description TEXT);
      CREATE TABLE gpkg_contents (
        table_name TEXT PRIMARY KEY, data_type TEXT, identifier TEXT,
        description TEXT, last_change TEXT, min_x REAL, min_y REAL,
        max_x REAL, max_y REAL, srs_id INTEGER);
      CREATE TABLE gpkg_geometry_columns (
        table_name TEXT, column_name TEXT, geometry_type_name TEXT,
        srs_id INTEGER, z TINYINT, m TINYINT);
      CREATE TABLE "Building" (
        fid INTEGER PRIMARY KEY AUTOINCREMENT, geometry BLOB);
    """)
    cur.execute("INSERT INTO gpkg_spatial_ref_sys VALUES "
                "('British National Grid',27700,'EPSG',27700,'',NULL)")
    cur.execute("INSERT INTO gpkg_contents (table_name,data_type,identifier,srs_id) "
                "VALUES ('Building','features','Building',27700)")
    cur.execute("INSERT INTO gpkg_geometry_columns VALUES "
                "('Building','geometry','POLYGON',27700,0,0)")

    rng = random.Random(SEED)
    # clusters spread across both tiles (including near the shared 540000 edge)
    clusters = [(533000, 124000, 70), (536000, 126000, 40),
                (539500, 123000, 35), (541500, 125000, 40), (544000, 122000, 30)]
    count = 0
    for cx, cy, num in clusters:
        for _ in range(num):
            bx = cx + rng.gauss(0, 500)
            by = cy + rng.gauss(0, 500)
            ring = _rect(bx, by, rng.uniform(8, 16), rng.uniform(8, 18),
                         rng.uniform(0, math.pi))
            cur.execute("INSERT INTO Building (geometry) VALUES (?)",
                        (_gpb(ring),))
            count += 1
    con.commit()
    con.close()
    print("wrote openmap_local/sample.gpkg (%d buildings)" % count)


if __name__ == "__main__":
    os.makedirs(FIX, exist_ok=True)
    build_terrain()
    build_gpkg()
    print("fixtures ready at", FIX)
