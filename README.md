# DTM2XYZ

Turn free **OS Terrain 50** elevation data into **XYZ point clouds for CAD** —
in the browser, with **OS OpenMap Local** buildings overlaid so you can *see*
that the terrain is correctly georeferenced before you export.

Draw a snippet area over your site, hit **Export XYZ**, and drop the file
straight into AutoCAD, SketchUp, Rhino or any tool that reads XYZ points for
surface generation.

```
523450.00 134250.00 87.32     <- easting  northing  elevation (m AOD), BNG / EPSG:27700
523500.00 134250.00 88.14
```

---

## Why this exists

Architects, surveyors and planners routinely need terrain for feasibility,
cross-sections and pre-app work. The usual options are paying for licensed OS
Terrain 5, hand-downloading ASCII tiles and wrestling them through GIS, or
commissioning a full topo survey. For early-stage work a 50 m surface is plenty
to understand gradients and level changes — the data is free, the missing piece
was an accessible tool that overlays it, lets you draw a boundary, and exports
what you need. This is that tool.

The OpenMap Local buildings are the trust check: if the outlines sit where the
buildings really are relative to the contours, the exported coordinates are
sound.

## How it works

A small **Flask** backend indexes whatever OS data you drop into `data/` and
serves only the tiles inside the current map view, so the **whole-GB** download
works without loading it all at once.

```
Browser (Leaflet + proj4)                 Flask backend
  viewport bbox  ──/api/contours──▶  stitch tiles ▶ marching squares ▶ GeoJSON
                 ──/api/buildings─▶  OpenMap Local (GeoPackage) ▶ GeoJSON
  draw red line  ──/api/export────▶  point-in-polygon over grid posts ▶ XYZ
```

Everything is standard library on the backend except Flask and pyproj; the
frontend libraries (Leaflet, Leaflet.draw, proj4) are **vendored in `vendor/`**,
so no CDN is required. The only thing that needs the internet at runtime is the
OpenStreetMap base map.

## Quick start

```bash
pip install -r requirements.txt

# 1. Add data — see data/DATA.md for exactly what to download and where.
#    Terrain  -> data/terrain50/     (OS Terrain 50, "ASCII Grid" format)
#    Buildings-> data/openmap_local/  (OS OpenMap Local, GeoPackage)
#    Zips can be left exactly as downloaded; no need to extract.

# 2. Build the tile catalogue (fast — reads headers only)
python ingest.py

# 3. Run it
python server.py            # http://localhost:5000
```

Only want one area? Drop a single 100 km square (e.g. `tq.zip`) or a handful of
`.asc` tiles — the tool indexes whatever is present and zooms to it.

## Using it

1. The map opens on your data's coverage, OSM base with **OpenMap Local
   buildings** overlaid.
2. **Contours** render for the visible area (interval selectable 1–25 m).
3. **Verify alignment** — buildings should sit correctly against the contours.
4. **Draw area** — trace a closed polygon (the red line). Draw generously; at
   50 m resolution the value is the surrounding terrain context.
5. **Export XYZ** — choose:
   - *Inside red line only* — posts within your polygon
   - *Whole drawn area* — every post in the polygon's bounding box
   - *Split inside / outside* — two files, zipped
   - Optional **point spacing** (25/10/5 m) bilinear-interpolates a denser grid
     than the native 50 m posts.

## Try it without the real data

A generator builds real-structure sample data (two adjacent tiles in the actual
nested-zip layout + a genuine GeoPackage) so the whole pipeline runs offline:

```bash
# 1. build the sample data and its catalogue
python tests/make_fixtures.py
python ingest.py --data tests/fixtures/terrain50 --out tests/fixtures/index.json

# 2. run the server against the fixtures (folders overridable via env vars)
DTM2XYZ_TERRAIN=tests/fixtures/terrain50 \
DTM2XYZ_BUILDINGS=tests/fixtures/openmap_local \
DTM2XYZ_INDEX=tests/fixtures/index.json \
python server.py

# 3. or just run the 15 end-to-end checks
python tests/test_pipeline.py
```

## Layout

```
server.py            Flask app + API endpoints
ingest.py            build data/index.json from the terrain folder
terrain.py           .asc parsing, tile index, seamless windowing, marching squares, XYZ
buildings.py         OpenMap Local reader (GeoPackage / GeoJSON / Shapefile)
index.html           the tool
static/app.js|.css   frontend
vendor/              Leaflet, Leaflet.draw, proj4 (no CDN needed)
data/                your OS downloads go here (see data/DATA.md)
tests/               fixture generator + pipeline test
```

## Data & licensing

OS Terrain 50 and OS OpenMap Local are © Crown copyright and database right, made
available under the **Open Government Licence**. You download them yourself from
the OS Data Hub; they are not redistributed in this repository. Both share
British National Grid (EPSG:27700), so they align natively. Coverage is Great
Britain (not Northern Ireland).

Vendored frontend libraries: Leaflet (BSD-2-Clause), Leaflet.draw (MIT),
proj4js (MIT).

## Coordinate systems

- Map display: WGS84 (EPSG:4326), OSM tiles.
- Elevation, building overlay, XYZ output: British National Grid (EPSG:27700).
- Conversion: proj4js in the browser, pyproj on the backend.
