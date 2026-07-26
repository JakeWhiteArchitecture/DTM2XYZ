"""
DTM2XYZ buildings reader.

Loads OS OpenMap Local *Building* polygons for a bounding box, from:
  * GeoPackage (.gpkg)         - preferred; SQLite + GeoPackageBinary/WKB
  * GeoJSON (.geojson/.json)   - if you pre-convert
  * ESRI Shapefile (.shp)      - the *_Building.shp layer

Everything is returned as polygon rings in British National Grid
(EPSG:27700) easting/northing; reprojection to WGS84 is the caller's job so a
single transformer is shared with the contour output. Pure standard library
(sqlite3, struct, json, zipfile) - no GDAL/geopandas required.
"""

import io
import json
import os
import sqlite3
import struct
import tempfile
import zipfile


# ---------------------------------------------------------------------------
# WKB geometry -> list of rings ([(x,y), ...])
# ---------------------------------------------------------------------------
def _parse_wkb(buf, off):
    rings = []

    def read_polygon(o):
        bo = buf[o]; o += 1
        endian = "<" if bo == 1 else ">"
        (_typ,) = struct.unpack_from(endian + "I", buf, o); o += 4
        (nrings,) = struct.unpack_from(endian + "I", buf, o); o += 4
        for _ in range(nrings):
            (npts,) = struct.unpack_from(endian + "I", buf, o); o += 4
            coords = struct.unpack_from(endian + "%dd" % (npts * 2), buf, o)
            o += npts * 2 * 8
            rings.append([(coords[k], coords[k + 1]) for k in range(0, len(coords), 2)])
        return o

    bo = buf[off]; off += 1
    endian = "<" if bo == 1 else ">"
    (gtype,) = struct.unpack_from(endian + "I", buf, off); off += 4
    base = gtype % 1000  # strip Z/M/SRID flags
    if base == 3:        # Polygon
        # rewind to let read_polygon re-read byte order + type
        read_polygon(off - 5)
    elif base == 6:      # MultiPolygon
        (npoly,) = struct.unpack_from(endian + "I", buf, off); off += 4
        for _ in range(npoly):
            off = read_polygon(off)
    return rings


def _gpb_wkb_offset(blob):
    """Skip a GeoPackageBinary header, returning the offset of the WKB."""
    # magic 'GP', version, flags, srs_id(4), envelope(variable)
    flags = blob[3]
    env_ind = (flags >> 1) & 0x07
    env_sizes = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}
    return 8 + env_sizes.get(env_ind, 0)


# ---------------------------------------------------------------------------
# GeoPackage
# ---------------------------------------------------------------------------
def _read_gpkg_bytes(gpkg_bytes, minx, miny, maxx, maxy):
    # sqlite needs a file path; write to a temp file
    with tempfile.NamedTemporaryFile(suffix=".gpkg", delete=False) as tmp:
        tmp.write(gpkg_bytes)
        tmp_path = tmp.name
    try:
        return _read_gpkg_path(tmp_path, minx, miny, maxx, maxy)
    finally:
        os.unlink(tmp_path)


def _read_gpkg_path(path, minx, miny, maxx, maxy):
    con = sqlite3.connect(path)
    con.text_factory = bytes
    cur = con.cursor()
    # find feature tables
    try:
        cur.execute("SELECT table_name FROM gpkg_contents WHERE data_type='features'")
        tables = [r[0].decode() for r in cur.fetchall()]
    except sqlite3.DatabaseError:
        con.close()
        return []
    target = None
    for t in tables:
        if "building" in t.lower():
            target = t
            break
    if target is None and tables:
        target = tables[0]
    if target is None:
        con.close()
        return []
    # geometry column
    cur.execute("SELECT column_name FROM gpkg_geometry_columns WHERE table_name=?",
                (target.encode(),))
    row = cur.fetchone()
    geom_col = row[0].decode() if row else "geometry"

    features = []
    cur.execute('SELECT "%s" FROM "%s"' % (geom_col, target))
    for (blob,) in cur:
        if not blob:
            continue
        try:
            off = _gpb_wkb_offset(blob)
            rings = _parse_wkb(blob, off)
        except (struct.error, IndexError):
            continue
        _keep_if_in_bbox(rings, minx, miny, maxx, maxy, features)
    con.close()
    return features


# ---------------------------------------------------------------------------
# GeoJSON
# ---------------------------------------------------------------------------
def _read_geojson(obj, minx, miny, maxx, maxy):
    features = []
    for feat in obj.get("features", []):
        geom = feat.get("geometry") or {}
        gtype = geom.get("type")
        coords = geom.get("coordinates")
        if gtype == "Polygon":
            _keep_if_in_bbox([[tuple(p) for p in ring] for ring in coords],
                             minx, miny, maxx, maxy, features)
        elif gtype == "MultiPolygon":
            for poly in coords:
                _keep_if_in_bbox([[tuple(p) for p in ring] for ring in poly],
                                 minx, miny, maxx, maxy, features)
    return features


# ---------------------------------------------------------------------------
# Shapefile (polygon, shapeType 5)
# ---------------------------------------------------------------------------
def _read_shp_bytes(data, minx, miny, maxx, maxy):
    features = []
    n = len(data)
    off = 100  # skip main header
    while off + 8 <= n:
        # record header (big-endian)
        _recnum, clen = struct.unpack_from(">II", data, off)
        off += 8
        rec_start = off
        (shape_type,) = struct.unpack_from("<I", data, off)
        if shape_type == 5:  # Polygon
            numparts, numpoints = struct.unpack_from("<II", data, off + 36)
            p = off + 44
            parts = list(struct.unpack_from("<%dI" % numparts, data, p))
            p += numparts * 4
            pts = struct.unpack_from("<%dd" % (numpoints * 2), data, p)
            xy = [(pts[k], pts[k + 1]) for k in range(0, len(pts), 2)]
            parts.append(numpoints)
            rings = [xy[parts[i]:parts[i + 1]] for i in range(numparts)]
            _keep_if_in_bbox(rings, minx, miny, maxx, maxy, features)
        off = rec_start + clen * 2  # clen is in 16-bit words
    return features


# ---------------------------------------------------------------------------
# Shared bbox filter
# ---------------------------------------------------------------------------
def _keep_if_in_bbox(rings, minx, miny, maxx, maxy, out):
    if not rings or not rings[0]:
        return
    xs = [p[0] for p in rings[0]]
    ys = [p[1] for p in rings[0]]
    if max(xs) < minx or min(xs) > maxx or max(ys) < miny or min(ys) > maxy:
        return
    out.append(rings)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def load_buildings(root, minx, miny, maxx, maxy, limit=6000):
    """Return building polygons (list of ring-lists, BNG) intersecting the bbox.

    Scans `root` for the first usable buildings source: .gpkg (loose or zipped),
    .geojson/.json, or *_Building.shp. Stops once `limit` polygons are gathered.
    """
    features = []

    def add(new):
        features.extend(new)
        return len(features) >= limit

    # 1) GeoPackage, loose or inside a zip
    for dirpath, _dirs, files in os.walk(root):
        for fn in sorted(files):
            low = fn.lower()
            full = os.path.join(dirpath, fn)
            if low.endswith(".gpkg"):
                if add(_read_gpkg_path(full, minx, miny, maxx, maxy)):
                    return features[:limit]
            elif low.endswith(".zip"):
                try:
                    zf = zipfile.ZipFile(full)
                except zipfile.BadZipFile:
                    continue
                for member in zf.namelist():
                    if member.lower().endswith(".gpkg"):
                        if add(_read_gpkg_bytes(zf.read(member), minx, miny, maxx, maxy)):
                            return features[:limit]
    if features:
        return features[:limit]

    # 2) GeoJSON
    for dirpath, _dirs, files in os.walk(root):
        for fn in sorted(files):
            low = fn.lower()
            if low.endswith(".geojson") or low.endswith(".json"):
                try:
                    with open(os.path.join(dirpath, fn)) as f:
                        obj = json.load(f)
                except (ValueError, OSError):
                    continue
                if add(_read_geojson(obj, minx, miny, maxx, maxy)):
                    return features[:limit]
    if features:
        return features[:limit]

    # 3) Shapefile - prefer the Building layer
    shp_files = []
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            if fn.lower().endswith(".shp"):
                shp_files.append(os.path.join(dirpath, fn))
    shp_files.sort(key=lambda p: (0 if "building" in os.path.basename(p).lower() else 1, p))
    for shp in shp_files:
        try:
            with open(shp, "rb") as f:
                data = f.read()
        except OSError:
            continue
        if add(_read_shp_bytes(data, minx, miny, maxx, maxy)):
            return features[:limit]

    return features[:limit]
