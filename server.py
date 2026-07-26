#!/usr/bin/env python3
"""
DTM2XYZ backend.

Serves the Leaflet frontend and four JSON/text APIs backed by the real OS
Terrain 50 + OpenMap Local data in data/. Only the tiles intersecting the
requested viewport are ever loaded, so the whole-GB dataset works without
loading it all into memory.

    python server.py            # http://localhost:5000
    python server.py --port 8000
"""

import argparse
import io
import json
import os
import zipfile

from flask import (Flask, Response, jsonify, request,
                   send_from_directory, stream_with_context)
from pyproj import Transformer

import terrain
from buildings import load_buildings

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
# Folders can be overridden (used by the test fixtures) without moving the
# user's real-data directories.
TERRAIN_DIR = os.environ.get("DTM2XYZ_TERRAIN", os.path.join(DATA, "terrain50"))
BUILDINGS_DIR = os.environ.get("DTM2XYZ_BUILDINGS", os.path.join(DATA, "openmap_local"))
INDEX_JSON = os.environ.get("DTM2XYZ_INDEX", os.path.join(DATA, "index.json"))

app = Flask(__name__, static_folder=None)

# Coordinate transformers (thread-safe, reused)
_to_bng = Transformer.from_crs("EPSG:4326", "EPSG:27700", always_xy=True)
_to_wgs = Transformer.from_crs("EPSG:27700", "EPSG:4326", always_xy=True)

# Terrain index, loaded once
_index = None


def get_index():
    global _index
    if _index is None:
        if os.path.exists(INDEX_JSON):
            with open(INDEX_JSON) as f:
                _index = terrain.TerrainIndex.from_json(TERRAIN_DIR, json.load(f))
        else:
            _index = terrain.TerrainIndex.build(TERRAIN_DIR)
    return _index


def wgs_bbox_to_bng(w, s, e, n, margin=0.0):
    """Project a WGS84 bbox to a BNG bbox (sampling all four corners + edges)."""
    xs, ys = [], []
    for lng in (w, e, (w + e) / 2):
        for lat in (s, n, (s + n) / 2):
            x, y = _to_bng.transform(lng, lat)
            xs.append(x); ys.append(y)
    return (min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin)


@app.errorhandler(Exception)
def _json_errors(err):
    """Return JSON for API failures so the frontend can surface them, and let
    a single bad tile degrade gracefully instead of spraying HTML 500s."""
    from werkzeug.exceptions import HTTPException
    if request.path.startswith("/api/"):
        code = err.code if isinstance(err, HTTPException) else 500
        app.logger.exception("API error on %s", request.path)
        return jsonify({"error": str(err)}), code
    raise err


# ---------------------------------------------------------------------------
# Static
# ---------------------------------------------------------------------------
@app.route("/")
def home():
    return send_from_directory(HERE, "index.html")


@app.route("/static/<path:p>")
def static_files(p):
    return send_from_directory(os.path.join(HERE, "static"), p)


@app.route("/vendor/<path:p>")
def vendor_files(p):
    return send_from_directory(os.path.join(HERE, "vendor"), p)


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@app.route("/api/status")
def status():
    idx = get_index()
    cov = idx.coverage()
    has_buildings = False
    if os.path.isdir(BUILDINGS_DIR):
        with os.scandir(BUILDINGS_DIR) as it:
            has_buildings = any(e.name != ".gitkeep" for e in it)
    out = {"cellsize": idx.cellsize, "tiles": len(idx.tiles),
           "buildings": has_buildings}
    if cov:
        w, s = _to_wgs.transform(cov["minx"], cov["miny"])
        e, n = _to_wgs.transform(cov["maxx"], cov["maxy"])
        out["coverage_bng"] = [cov["minx"], cov["miny"], cov["maxx"], cov["maxy"]]
        out["coverage_wgs"] = [w, s, e, n]
    else:
        out["coverage_bng"] = None
        out["coverage_wgs"] = None
    return jsonify(out)


def _parse_bbox():
    raw = request.args.get("bbox", "")
    try:
        w, s, e, n = [float(x) for x in raw.split(",")]
        return w, s, e, n
    except ValueError:
        return None


@app.route("/api/contours")
def contours():
    idx = get_index()
    bbox = _parse_bbox()
    if not bbox:
        return jsonify({"error": "bad bbox"}), 400
    interval = float(request.args.get("interval", 5))
    w, s, e, n = bbox
    minx, miny, maxx, maxy = wgs_bbox_to_bng(w, s, e, n, margin=idx.cellsize)
    try:
        win = idx.window(minx, miny, maxx, maxy)
    except ValueError as ex:
        return jsonify({"error": str(ex)}), 413
    features = []
    if win is not None:
        mm = terrain.window_minmax(win)
        if mm:
            mn, mx = mm
            start = interval * (int(mn // interval) + 1)
            level = start
            count = 0
            while level < mx and count < 500:
                major = round(level) % (interval * 5) == 0
                for line in terrain.contour_lines(win, idx, level):
                    if len(line) < 2:
                        continue
                    es = [p[0] for p in line]
                    ns = [p[1] for p in line]
                    lngs, lats = _to_wgs.transform(es, ns)
                    coords = [[round(lng, 6), round(lat, 6)]
                              for lng, lat in zip(lngs, lats)]
                    features.append({
                        "type": "Feature",
                        "properties": {"elevation": round(level, 2), "major": major},
                        "geometry": {"type": "LineString", "coordinates": coords},
                    })
                level += interval
                count += 1
    return jsonify({"type": "FeatureCollection", "features": features})


@app.route("/api/buildings")
def buildings():
    bbox = _parse_bbox()
    if not bbox:
        return jsonify({"error": "bad bbox"}), 400
    if not os.path.isdir(BUILDINGS_DIR):
        return jsonify({"type": "FeatureCollection", "features": []})
    w, s, e, n = bbox
    minx, miny, maxx, maxy = wgs_bbox_to_bng(w, s, e, n)
    rings_list = load_buildings(BUILDINGS_DIR, minx, miny, maxx, maxy)
    features = []
    for rings in rings_list:
        wgs_rings = []
        for ring in rings:
            es = [p[0] for p in ring]
            ns = [p[1] for p in ring]
            lngs, lats = _to_wgs.transform(es, ns)
            wgs_rings.append([[round(lng, 6), round(lat, 6)]
                              for lng, lat in zip(lngs, lats)])
        features.append({
            "type": "Feature", "properties": {},
            "geometry": {"type": "Polygon", "coordinates": wgs_rings},
        })
    return jsonify({"type": "FeatureCollection", "features": features})


def _ring_wgs_to_bng(polygon):
    lngs = [p[0] for p in polygon]
    lats = [p[1] for p in polygon]
    xs, ys = _to_bng.transform(lngs, lats)
    ring = list(zip(xs, ys))
    if ring[0] != ring[-1]:
        ring.append(ring[0])
    return ring


def _bilinear(win, cs, gc0, gr1, e, n):
    """Sample the window at an arbitrary BNG point by bilinear interpolation."""
    fi = e / cs - 0.5 - gc0
    fj = gr1 - (n / cs - 0.5)
    i0, j0 = int(fi), int(fj)
    if i0 < 0 or j0 < 0 or i0 + 1 >= win["width"] or j0 + 1 >= win["height"]:
        return None
    z = win["z"]; w = win["width"]
    v00 = z[j0 * w + i0]; v10 = z[j0 * w + i0 + 1]
    v01 = z[(j0 + 1) * w + i0]; v11 = z[(j0 + 1) * w + i0 + 1]
    if terrain.NODATA in (v00, v10, v01, v11):
        return None
    tx, ty = fi - i0, fj - j0
    a = v00 + (v10 - v00) * tx
    b = v01 + (v11 - v01) * tx
    return a + (b - a) * ty


def _export_lines(idx, minx, miny, maxx, maxy, ring, spacing):
    """Yield 'E N Z' strings. A spacing other than the native cellsize resamples
    on that spacing grid by bilinear interpolation (densify or thin)."""
    if spacing and spacing != idx.cellsize:
        win = idx.window(minx - idx.cellsize, miny - idx.cellsize,
                         maxx + idx.cellsize, maxy + idx.cellsize,
                         max_cells=50_000_000)
        if win is None:
            return
        cs = idx.cellsize
        gc0, gr1 = win["gc0"], win["gr1"]
        e = minx
        while e <= maxx:
            n = miny
            while n <= maxy:
                if ring is None or terrain.point_in_ring(e, n, ring):
                    z = _bilinear(win, cs, gc0, gr1, e, n)
                    if z is not None:
                        yield "%.2f %.2f %.2f" % (e, n, z)
                n += spacing
            e += spacing
    else:
        for e, n, z in terrain.iter_posts(idx, minx, miny, maxx, maxy, ring):
            yield "%.2f %.2f %.2f" % (e, n, z)


@app.route("/api/export", methods=["POST"])
def export():
    idx = get_index()
    body = request.get_json(force=True, silent=True) or {}
    scope = body.get("scope", "inside")
    spacing = body.get("spacing")
    spacing = float(spacing) if spacing else None

    polygon = body.get("polygon")
    ring = _ring_wgs_to_bng(polygon) if polygon else None

    if ring is not None:
        xs = [p[0] for p in ring]; ys = [p[1] for p in ring]
        minx, miny, maxx, maxy = min(xs), min(ys), max(xs), max(ys)
    elif body.get("bbox"):
        w, s, e, n = body["bbox"]
        minx, miny, maxx, maxy = wgs_bbox_to_bng(w, s, e, n)
    else:
        return jsonify({"error": "polygon or bbox required"}), 400

    # sanity cap on requested extent
    cells = ((maxx - minx) / idx.cellsize + 1) * ((maxy - miny) / idx.cellsize + 1)
    if spacing:
        cells = ((maxx - minx) / spacing + 1) * ((maxy - miny) / spacing + 1)
    if cells > 8_000_000:
        return jsonify({"error": "area too large; draw a smaller snippet or "
                                 "increase spacing"}), 413

    if scope == "split":
        inside = "\n".join(_export_lines(idx, minx, miny, maxx, maxy, ring, spacing))
        outside_lines = []
        for e, n, z in terrain.iter_posts(idx, minx, miny, maxx, maxy, None):
            if ring is None or not terrain.point_in_ring(e, n, ring):
                outside_lines.append("%.2f %.2f %.2f" % (e, n, z))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("dtm2xyz_inside.xyz", inside + "\n")
            zf.writestr("dtm2xyz_outside.xyz", "\n".join(outside_lines) + "\n")
        buf.seek(0)
        return Response(buf.read(), mimetype="application/zip",
                        headers={"Content-Disposition":
                                 "attachment; filename=dtm2xyz_split.zip"})

    use_ring = ring if scope == "inside" else None
    name = "dtm2xyz_snippet.xyz" if scope == "inside" else "dtm2xyz_area.xyz"

    def generate():
        for line in _export_lines(idx, minx, miny, maxx, maxy, use_ring, spacing):
            yield line + "\n"

    return Response(stream_with_context(generate()), mimetype="text/plain",
                    headers={"Content-Disposition": "attachment; filename=" + name})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    print("DTM2XYZ  ->  http://%s:%d" % (args.host, args.port))
    app.run(host=args.host, port=args.port, threaded=True)
