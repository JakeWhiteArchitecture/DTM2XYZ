# Where to put the OS Open data

DTM2XYZ reads OS Open data straight out of this folder. Nothing here is
redistributed with the tool — you download it once from the OS Data Hub (free,
OGL licence) and drop it in. Both products share the same British National Grid
(EPSG:27700) so they line up natively.

The ingester (`python ingest.py`) accepts the files **either zipped exactly as
downloaded, or unzipped** — you do not have to extract anything.

---

## 1. Terrain (elevation) → `data/terrain50/`

**Product:** OS Terrain 50
**Page:** https://osdatahub.os.uk/downloads/open/Terrain50
**Format to choose:** **ASCII Grid and GML (Grid)** — *not* the "Contours" variant.
**File you get:** `terr50_gagg_gb.zip` (whole GB, ~180 MB) — a zip of per‑100 km
zips, each holding `.asc` grid tiles.

Drop the download in here, any of these layouts works:

```
data/terrain50/
├── terr50_gagg_gb.zip        ← simplest: just leave the whole zip here
```
or unzip one level:
```
data/terrain50/
├── data/
│   ├── hp/hp00_OST50GRID_xxxx.zip
│   ├── tq/tq22_OST50GRID_xxxx.zip
│   └── ...
```
or fully extracted `.asc` files (any folder depth):
```
data/terrain50/
├── TQ22.asc
├── TQ32.asc
└── ...
```

You don't need all of GB. If you only want one area, grab a single 100 km square
(e.g. drop just `tq.zip`, or a few `TQ*.asc` tiles) — the tool indexes whatever
is present and the map zooms to the coverage it finds.

## 2. Buildings & boundaries (alignment overlay) → `data/openmap_local/`

**Product:** OS OpenMap Local
**Page:** https://osdatahub.os.uk/downloads/open/OpenMapLocal
**Format to choose:** **GeoPackage (.gpkg)** (preferred). ESRI Shapefile also works.
**File you get:** `opmplc_gb.zip` (whole GB GeoPackage) or per‑square shapefiles.

Drop it in here:

```
data/openmap_local/
├── opmplc_gb.zip             ← the GeoPackage zip, left as-is
```
or the extracted GeoPackage:
```
data/openmap_local/
├── OS_OpenMap_Local.gpkg
```
or shapefiles (the ingester looks for the *Building* layer):
```
data/openmap_local/
├── TQ_Building.shp (+ .dbf .shx .prj)
└── ...
```

Only the **Building** layer is used (that's the alignment overlay). Other layers
in the GeoPackage are ignored.

---

## Then

```bash
python ingest.py        # builds data/index.json (tile catalogue) — re-run after adding data
python server.py        # starts the tool at http://localhost:5000
```

`ingest.py` only reads tile headers, so it is fast even on the full‑GB download.
Re-run it whenever you add or swap data.
