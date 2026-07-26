"""
DTM2XYZ terrain core.

Reads OS Terrain 50 ASCII Grid tiles (EPSG:27700, 50 m posts), from any mix of:
  * loose .asc files at any folder depth,
  * per-square .zip files,
  * the whole-GB terr50_gagg_gb.zip left intact (zips nested inside zips).

Builds a tile catalogue, stitches an arbitrary bounding box into one seamless
grid across tile edges, runs marching-squares contouring, and iterates grid
posts for XYZ export. Pure standard library.
"""

import io
import json
import math
import os
import zipfile
from array import array

NODATA = -9999.0

# Recognised ESRI ASCII header keywords. Parsing is key-driven (not a fixed
# line count) so 5- or 6-line headers, corner-or-centre origins, and extra
# whitespace all work.
HEADER_KEYS = {"ncols", "nrows", "xllcorner", "xllcenter", "yllcorner",
               "yllcenter", "cellsize", "dx", "dy", "nodata_value"}


def _normalize_header(raw):
    """Turn a {keyword: string-value} header into the fields we use, or None."""
    try:
        ncols = int(float(raw["ncols"]))
        nrows = int(float(raw["nrows"]))
    except (KeyError, ValueError):
        return None
    cellsize = float(raw.get("cellsize", raw.get("dx", 50.0)))
    if "xllcorner" in raw:
        xll = float(raw["xllcorner"])
    elif "xllcenter" in raw:
        xll = float(raw["xllcenter"]) - cellsize / 2.0
    else:
        return None
    if "yllcorner" in raw:
        yll = float(raw["yllcorner"])
    elif "yllcenter" in raw:
        yll = float(raw["yllcenter"]) - cellsize / 2.0
    else:
        return None
    nodata = float(raw.get("nodata_value", NODATA))
    return {"ncols": ncols, "nrows": nrows, "xll": xll, "yll": yll,
            "cellsize": cellsize, "nodata": nodata}


# ---------------------------------------------------------------------------
# Tile sources - locate .asc grids and read them, zipped or not
# ---------------------------------------------------------------------------
def _open_bytes(source, root):
    """Return the raw bytes of the .asc for a source descriptor.

    The outer zip is opened lazily off disk (ZipFile seeks to the wanted member)
    rather than read whole into memory - essential for the ~180 MB whole-GB zip,
    which would otherwise be re-read in full on every tile load.
    """
    path = os.path.join(root, source["path"])
    if source["kind"] == "file":
        with open(path, "rb") as f:
            return f.read()
    with zipfile.ZipFile(path) as zf:
        cur = zf
        opened = []
        try:
            for inner in source.get("chain", []):
                cur = zipfile.ZipFile(io.BytesIO(cur.read(inner)))
                opened.append(cur)
            return cur.read(source["member"])
        finally:
            for z in opened:
                z.close()


def _iter_header_lines(source, root):
    """Yield the lines of an .asc without decompressing the whole grid."""
    path = os.path.join(root, source["path"])
    if source["kind"] == "file":
        with open(path, "r") as f:
            for line in f:
                yield line
        return
    with zipfile.ZipFile(path) as zf:
        cur = zf
        for inner in source.get("chain", []):
            cur = zipfile.ZipFile(io.BytesIO(cur.read(inner)))
        with cur.open(source["member"]) as raw:
            for bline in io.TextIOWrapper(raw, encoding="ascii"):
                yield bline


def parse_header(source, root):
    """Read the ESRI ASCII header (key-driven); return dict or None if not a grid."""
    hdr = {}
    for line in _iter_header_lines(source, root):
        parts = line.split()
        if len(parts) < 2 or parts[0].lower() not in HEADER_KEYS:
            break  # reached the data section (or a blank/bad line)
        hdr[parts[0].lower()] = parts[1]
    return _normalize_header(hdr)


def _scan_zip(zf, root_path, chain, out):
    """Recurse through a zip, collecting .asc members (descriptors) into out."""
    for name in zf.namelist():
        low = name.lower()
        if low.endswith(".asc"):
            out.append({"kind": "zip", "path": root_path,
                        "chain": list(chain), "member": name})
        elif low.endswith(".zip"):
            try:
                inner = zipfile.ZipFile(io.BytesIO(zf.read(name)))
            except zipfile.BadZipFile:
                continue
            _scan_zip(inner, root_path, chain + [name], out)


def discover_sources(root):
    """Walk `root`, returning source descriptors for every .asc grid found."""
    sources = []
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            low = fn.lower()
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root)
            if low.endswith(".asc"):
                sources.append({"kind": "file", "path": rel})
            elif low.endswith(".zip"):
                try:
                    zf = zipfile.ZipFile(full)
                except zipfile.BadZipFile:
                    continue
                _scan_zip(zf, rel, [], sources)
    return sources


# ---------------------------------------------------------------------------
# Grid load (full tile) with a small LRU cache
# ---------------------------------------------------------------------------
def load_grid(source, root):
    """Return (header, values) where values is a flat array of nrows*ncols floats
    laid out row-major, row 0 = north (top), matching the ASCII file order."""
    raw = _open_bytes(source, root)
    tokens = raw.decode("ascii", "replace").split()

    # key-driven header: consume "keyword value" pairs until the first data token
    i = 0
    hdr = {}
    while i + 1 < len(tokens) and tokens[i].lower() in HEADER_KEYS:
        hdr[tokens[i].lower()] = tokens[i + 1]
        i += 2
    header = _normalize_header(hdr)
    if header is None:
        raise ValueError("unrecognised ASCII grid header in %s" % source.get("member", source.get("path")))

    ncols, nrows, nodata = header["ncols"], header["nrows"], header["nodata"]
    total = ncols * nrows
    vals = array("f", [nodata]) * total
    # tolerant fill: never read past the token list; short files pad with NODATA
    avail = min(total, len(tokens) - i)
    for k in range(avail):
        tok = tokens[i + k]
        try:
            vals[k] = float(tok)
        except ValueError:
            vals[k] = nodata
    return header, vals


# ---------------------------------------------------------------------------
# Terrain index - the catalogue plus seamless windowed sampling
# ---------------------------------------------------------------------------
class TerrainIndex:
    def __init__(self, root, tiles, cellsize):
        self.root = root
        self.tiles = tiles          # list of catalogue dicts
        self.cellsize = cellsize
        self._cache = {}            # tile idx -> (header, values)
        self._order = []            # LRU order of tile idx
        self._cache_cap = 200

    # ---- persistence ----
    @classmethod
    def build(cls, root):
        sources = discover_sources(root)
        tiles, cellsize = [], None
        for src in sources:
            hdr = parse_header(src, root)
            if not hdr:
                continue
            cellsize = hdr["cellsize"]
            tiles.append({
                "source": src,
                "ncols": hdr["ncols"], "nrows": hdr["nrows"],
                "xll": hdr["xll"], "yll": hdr["yll"],
                "cellsize": hdr["cellsize"], "nodata": hdr["nodata"],
                # BNG bounds of the tile footprint
                "minx": hdr["xll"], "miny": hdr["yll"],
                "maxx": hdr["xll"] + hdr["ncols"] * hdr["cellsize"],
                "maxy": hdr["yll"] + hdr["nrows"] * hdr["cellsize"],
            })
        return cls(root, tiles, cellsize or 50.0)

    def to_json(self):
        return {"cellsize": self.cellsize, "tiles": self.tiles}

    @classmethod
    def from_json(cls, root, obj):
        return cls(root, obj["tiles"], obj.get("cellsize", 50.0))

    # ---- coverage ----
    def coverage(self):
        if not self.tiles:
            return None
        return {
            "minx": min(t["minx"] for t in self.tiles),
            "miny": min(t["miny"] for t in self.tiles),
            "maxx": max(t["maxx"] for t in self.tiles),
            "maxy": max(t["maxy"] for t in self.tiles),
            "tiles": len(self.tiles),
        }

    # ---- tile cache ----
    def _grid(self, idx):
        cached = self._cache.get(idx)
        if cached is not None:
            self._order.remove(idx)
            self._order.append(idx)
            return cached
        header, vals = load_grid(self.tiles[idx]["source"], self.root)
        self._cache[idx] = (header, vals)
        self._order.append(idx)
        if len(self._order) > self._cache_cap:
            drop = self._order.pop(0)
            self._cache.pop(drop, None)
        return header, vals

    def _tiles_in(self, minx, miny, maxx, maxy):
        for idx, t in enumerate(self.tiles):
            if t["maxx"] <= minx or t["minx"] >= maxx:
                continue
            if t["maxy"] <= miny or t["miny"] >= maxy:
                continue
            yield idx, t

    # ---- global lattice helpers (post centres) ----
    def gcol(self, easting):
        return int(round((easting - self.cellsize / 2.0) / self.cellsize))

    def grow(self, northing):  # increases northward
        return int(round((northing - self.cellsize / 2.0) / self.cellsize))

    def easting(self, gc):
        return (gc + 0.5) * self.cellsize

    def northing(self, gr):
        return (gr + 0.5) * self.cellsize

    def window(self, minx, miny, maxx, maxy, max_cells=1_500_000):
        """Stitch every tile touching the bbox into one north-up grid.

        Returns dict with:
          gc0, gr1        : global col of left edge, global row of top edge
          width, height   : dimensions
          z[j*width + i]  : elevation, row j=0 is north, or NODATA
        """
        cs = self.cellsize
        gc0 = int(math.floor((minx - cs / 2.0) / cs))
        gc1 = int(math.ceil((maxx - cs / 2.0) / cs))
        gr0 = int(math.floor((miny - cs / 2.0) / cs))
        gr1 = int(math.ceil((maxy - cs / 2.0) / cs))
        width = gc1 - gc0 + 1
        height = gr1 - gr0 + 1
        if width < 2 or height < 2:
            return None
        if width * height > max_cells:
            raise ValueError("requested area too large (%d cells)" % (width * height))

        z = array("f", [NODATA]) * (width * height)
        for idx, t in self._tiles_in(minx, miny, maxx, maxy):
            header, vals = self._grid(idx)
            tnc, tnr = header["ncols"], header["nrows"]
            t_gc0 = int(round(header["xll"] / cs))          # global col of tile col 0
            t_gr_top = int(round(header["yll"] / cs)) + tnr - 1  # global row of tile row 0 (north)
            tnodata = header["nodata"]
            for lr in range(tnr):                            # local row (0=north)
                gr = t_gr_top - lr
                j = gr1 - gr
                if j < 0 or j >= height:
                    continue
                base_local = lr * tnc
                base_win = j * width
                for lc in range(tnc):
                    gc = t_gc0 + lc
                    i = gc - gc0
                    if i < 0 or i >= width:
                        continue
                    v = vals[base_local + lc]
                    if v != tnodata:
                        z[base_win + i] = v
        return {"gc0": gc0, "gr1": gr1, "width": width, "height": height, "z": z}


# ---------------------------------------------------------------------------
# Marching squares over a window -> contour polylines in BNG
# ---------------------------------------------------------------------------
def _stitch(segments):
    """Join unordered [ (x1,y1),(x2,y2) ] segments into polylines by endpoints."""
    def key(p):
        return (round(p[0], 2), round(p[1], 2))

    ends = {}
    for si, seg in enumerate(segments):
        for e in (0, 1):
            ends.setdefault(key(seg[e]), []).append((si, e))
    used = [False] * len(segments)
    lines = []
    for si in range(len(segments)):
        if used[si]:
            continue
        used[si] = True
        line = [segments[si][0], segments[si][1]]
        # forward
        grow = True
        while grow:
            grow = False
            for j, e in ends.get(key(line[-1]), []):
                if used[j]:
                    continue
                line.append(segments[j][1 - e])
                used[j] = True
                grow = True
                break
        # backward
        grow = True
        while grow:
            grow = False
            for j, e in ends.get(key(line[0]), []):
                if used[j]:
                    continue
                line.insert(0, segments[j][1 - e])
                used[j] = True
                grow = True
                break
        lines.append(line)
    return lines


def contour_lines(win, index, level):
    """Contour polylines (list of [(E,N), ...]) for one elevation level."""
    w, h = win["width"], win["height"]
    z = win["z"]
    cs = index.cellsize
    gc0, gr1 = win["gc0"], win["gr1"]

    def E(i):  # fractional col -> easting
        return (gc0 + i + 0.5) * cs

    def N(j):  # fractional row (0=north) -> northing
        return (gr1 - j + 0.5) * cs

    def interp(i1, j1, v1, i2, j2, v2):
        t = (level - v1) / (v2 - v1)
        return (i1 + (i2 - i1) * t, j1 + (j2 - j1) * t)

    segs = []
    for j in range(h - 1):
        for i in range(w - 1):
            tl = z[j * w + i]
            tr = z[j * w + i + 1]
            br = z[(j + 1) * w + i + 1]
            bl = z[(j + 1) * w + i]
            if (tl == NODATA or tr == NODATA or br == NODATA or bl == NODATA):
                continue
            idx = 0
            if tl > level: idx |= 8
            if tr > level: idx |= 4
            if br > level: idx |= 2
            if bl > level: idx |= 1
            if idx == 0 or idx == 15:
                continue
            top = lambda: interp(i, j, tl, i + 1, j, tr)
            right = lambda: interp(i + 1, j, tr, i + 1, j + 1, br)
            bottom = lambda: interp(i, j + 1, bl, i + 1, j + 1, br)
            left = lambda: interp(i, j, tl, i, j + 1, bl)
            if idx in (1, 14): segs.append((left(), bottom()))
            elif idx in (2, 13): segs.append((bottom(), right()))
            elif idx in (3, 12): segs.append((left(), right()))
            elif idx in (4, 11): segs.append((top(), right()))
            elif idx in (6, 9): segs.append((top(), bottom()))
            elif idx in (7, 8): segs.append((left(), top()))
            elif idx == 5:
                segs.append((left(), top())); segs.append((bottom(), right()))
            elif idx == 10:
                segs.append((top(), right())); segs.append((left(), bottom()))

    lines = _stitch(segs)
    out = []
    for line in lines:
        out.append([(E(i), N(j)) for (i, j) in line])
    return out


def window_minmax(win):
    mn, mx = math.inf, -math.inf
    for v in win["z"]:
        if v == NODATA:
            continue
        if v < mn: mn = v
        if v > mx: mx = v
    if mn is math.inf:
        return None
    return mn, mx


# ---------------------------------------------------------------------------
# XYZ export - iterate posts inside an optional BNG polygon ring
# ---------------------------------------------------------------------------
def point_in_ring(x, y, ring):
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def iter_posts(index, minx, miny, maxx, maxy, ring=None):
    """Yield (easting, northing, elevation) for every post in the bbox,
    optionally filtered to those inside `ring` (BNG coordinates)."""
    win = index.window(minx, miny, maxx, maxy, max_cells=50_000_000)
    if win is None:
        return
    w, h = win["width"], win["height"]
    z = win["z"]
    cs = index.cellsize
    gc0, gr1 = win["gc0"], win["gr1"]
    for j in range(h):
        n = (gr1 - j + 0.5) * cs
        base = j * w
        for i in range(w):
            v = z[base + i]
            if v == NODATA:
                continue
            e = (gc0 + i + 0.5) * cs
            if ring is not None and not point_in_ring(e, n, ring):
                continue
            yield e, n, v
