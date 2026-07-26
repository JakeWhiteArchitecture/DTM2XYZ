/* ======================================================================
   DTM2XYZ - static build. Everything runs in the browser:
   fetch per-viewport elevation tiles, stitch, contour (marching squares),
   and export XYZ. No backend; `web/` is just static files on a CDN.
   ====================================================================== */
(function () {
  "use strict";

  proj4.defs("EPSG:27700",
    "+proj=tmerc +lat_0=49 +lon_0=-2 +k=0.9996012717 +x_0=400000 +y_0=-100000 " +
    "+ellps=airy +towgs84=446.448,-125.157,542.06,0.15,0.247,0.842,-20.489 +units=m +no_defs");
  var toWGS = proj4("EPSG:27700", "EPSG:4326");
  var toBNG = proj4("EPSG:4326", "EPSG:27700");
  function bngToLatLng(e, n) { var p = toWGS.forward([e, n]); return [p[1], p[0]]; }
  function latLngToBNG(lat, lng) { return toBNG.forward([lng, lat]); }

  var NODATA = -9999;
  var MIN_ZOOM_FETCH = 12;   // set from the data's resolution once index.json loads
  var MAX_EXPORT_CELLS = 8000000;

  // Finer grids carry vastly more points, so only fetch/contour once the
  // viewport is small enough to stay responsive. 50 m -> z12, 1 m -> z15.
  function minZoomFor(cs) { return cs >= 25 ? 12 : cs >= 10 ? 13 : cs >= 5 ? 14 : 15; }

  // Build the point-spacing dropdown from the actual grid resolution: native
  // posts, plus finer (bilinear-densified) and coarser (thinned) options.
  function populateSpacing(cs) {
    var sel = document.getElementById("spacing");
    if (!sel) return;
    sel.innerHTML = "";
    var opts = [{ v: 0, t: cs + " m (native posts)" }];
    [1, 2, 5, 10, 25, 50].forEach(function (s) {
      if (s === cs) return;
      if (s * 10 < cs || s > cs * 25) return;    // densify to ~cs/10, thin to ~25x
      opts.push({ v: s, t: s + " m (" + (s < cs ? "interpolated" : "thinned") + ")" });
    });
    opts.forEach(function (o) {
      var el = document.createElement("option");
      el.value = o.v; el.textContent = o.t; sel.appendChild(el);
    });
  }

  var CELL = 50, SCALE = 10, TILE_NODATA = -32768;
  var TILES = [];            // catalogue from index.json
  var HAS_BUILDINGS = false;
  var tileCache = new Map(); // key -> Float32Array (metres, NODATA holes) or 'missing'
  var buildingCache = new Map();

  /* ---- status toast ---- */
  var statusEl = document.getElementById("status"), statusTimer = null;
  function status(msg, sticky) {
    statusEl.innerHTML = msg; statusEl.classList.add("show");
    if (statusTimer) clearTimeout(statusTimer);
    if (!sticky) statusTimer = setTimeout(function () { statusEl.classList.remove("show"); }, 2400);
  }

  /* ---- map ---- */
  var map = L.map("map", { zoomControl: true }).setView([50.995, -0.10], 14);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    { maxZoom: 19, attribution: "&copy; OpenStreetMap contributors" }).addTo(map);
  var contourLayer = L.layerGroup().addTo(map);
  var buildingLayer = L.layerGroup().addTo(map);
  var drawnItems = new L.FeatureGroup().addTo(map);

  /* ---- tile fetching + decode ---- */
  function tileBounds(t) {
    return { minx: t.xll, miny: t.yll,
             maxx: t.xll + t.ncols * CELL, maxy: t.yll + t.nrows * CELL };
  }
  function tilesIntersecting(minx, miny, maxx, maxy) {
    var out = [];
    for (var i = 0; i < TILES.length; i++) {
      var b = tileBounds(TILES[i]);
      if (b.maxx <= minx || b.minx >= maxx || b.maxy <= miny || b.miny >= maxy) continue;
      out.push(TILES[i]);
    }
    return out;
  }
  function decodeTile(buf) {
    var raw = new Int16Array(buf);
    var out = new Float32Array(raw.length);
    for (var k = 0; k < raw.length; k++)
      out[k] = (raw[k] === TILE_NODATA) ? NODATA : raw[k] / SCALE;
    return out;
  }
  function ensureTiles(list) {
    // fetch any tiles not yet cached; resolve when all present
    var jobs = [];
    list.forEach(function (t) {
      if (tileCache.has(t.key)) return;
      tileCache.set(t.key, "pending");
      jobs.push(fetch("data/tiles/" + t.key + ".bin")
        .then(function (r) { return r.ok ? r.arrayBuffer() : null; })
        .then(function (buf) { tileCache.set(t.key, buf ? decodeTile(buf) : "missing"); })
        .catch(function () { tileCache.set(t.key, "missing"); }));
    });
    return Promise.all(jobs);
  }

  /* ---- stitch a seamless window across tiles (BNG, north-up) ---- */
  function buildWindow(minx, miny, maxx, maxy, maxCells) {
    var cs = CELL;
    var gc0 = Math.floor((minx - cs / 2) / cs), gc1 = Math.ceil((maxx - cs / 2) / cs);
    var gr0 = Math.floor((miny - cs / 2) / cs), gr1 = Math.ceil((maxy - cs / 2) / cs);
    var width = gc1 - gc0 + 1, height = gr1 - gr0 + 1;
    if (width < 2 || height < 2) return null;
    if (maxCells && width * height > maxCells) return { tooBig: true, cells: width * height };
    var z = new Float32Array(width * height); z.fill(NODATA);
    tilesIntersecting(minx, miny, maxx, maxy).forEach(function (t) {
      var vals = tileCache.get(t.key);
      if (!vals || vals === "missing" || vals === "pending") return;
      var tnc = t.ncols, tnr = t.nrows;
      var tgc0 = Math.round(t.xll / cs), tgrTop = Math.round(t.yll / cs) + tnr - 1;
      for (var lr = 0; lr < tnr; lr++) {
        var gr = tgrTop - lr, j = gr1 - gr;
        if (j < 0 || j >= height) continue;
        var bl = lr * tnc, bw = j * width;
        for (var lc = 0; lc < tnc; lc++) {
          var gc = tgc0 + lc, i = gc - gc0;
          if (i < 0 || i >= width) continue;
          var v = vals[bl + lc];
          if (v !== NODATA) z[bw + i] = v;
        }
      }
    });
    return { gc0: gc0, gr1: gr1, width: width, height: height, z: z };
  }

  /* ---- marching squares -> polylines in BNG ---- */
  function marchingSquares(win, level) {
    var w = win.width, h = win.height, z = win.z, cs = CELL, gc0 = win.gc0, gr1 = win.gr1;
    function interp(i1, j1, v1, i2, j2, v2) {
      var t = (level - v1) / (v2 - v1);
      return [i1 + (i2 - i1) * t, j1 + (j2 - j1) * t];
    }
    var segs = [];
    for (var j = 0; j < h - 1; j++) {
      for (var i = 0; i < w - 1; i++) {
        var tl = z[j * w + i], tr = z[j * w + i + 1], br = z[(j + 1) * w + i + 1], bl = z[(j + 1) * w + i];
        if (tl === NODATA || tr === NODATA || br === NODATA || bl === NODATA) continue;
        var idx = 0;
        if (tl > level) idx |= 8;
        if (tr > level) idx |= 4;
        if (br > level) idx |= 2;
        if (bl > level) idx |= 1;
        if (idx === 0 || idx === 15) continue;
        var top = function () { return interp(i, j, tl, i + 1, j, tr); };
        var right = function () { return interp(i + 1, j, tr, i + 1, j + 1, br); };
        var bottom = function () { return interp(i, j + 1, bl, i + 1, j + 1, br); };
        var left = function () { return interp(i, j, tl, i, j + 1, bl); };
        if (idx === 1 || idx === 14) segs.push([left(), bottom()]);
        else if (idx === 2 || idx === 13) segs.push([bottom(), right()]);
        else if (idx === 3 || idx === 12) segs.push([left(), right()]);
        else if (idx === 4 || idx === 11) segs.push([top(), right()]);
        else if (idx === 6 || idx === 9) segs.push([top(), bottom()]);
        else if (idx === 7 || idx === 8) segs.push([left(), top()]);
        else if (idx === 5) { segs.push([left(), top()]); segs.push([bottom(), right()]); }
        else if (idx === 10) { segs.push([top(), right()]); segs.push([left(), bottom()]); }
      }
    }
    var lines = stitch(segs);
    // fractional (i,j) -> BNG
    return lines.map(function (line) {
      return line.map(function (p) {
        return [(gc0 + p[0] + 0.5) * cs, (gr1 - p[1] + 0.5) * cs];
      });
    });
  }

  function stitch(segs) {
    function key(p) { return Math.round(p[0] * 100) / 100 + "," + Math.round(p[1] * 100) / 100; }
    var ends = new Map();
    segs.forEach(function (s, si) {
      [0, 1].forEach(function (e) {
        var k = key(s[e]); if (!ends.has(k)) ends.set(k, []); ends.get(k).push([si, e]);
      });
    });
    var used = new Array(segs.length).fill(false), lines = [];
    for (var si = 0; si < segs.length; si++) {
      if (used[si]) continue;
      used[si] = true;
      var line = [segs[si][0], segs[si][1]], grow = true;
      while (grow) {
        grow = false;
        var cand = ends.get(key(line[line.length - 1])) || [];
        for (var a = 0; a < cand.length; a++) {
          var j = cand[a][0], e = cand[a][1];
          if (used[j]) continue;
          line.push(segs[j][1 - e]); used[j] = true; grow = true; break;
        }
      }
      grow = true;
      while (grow) {
        grow = false;
        var cand2 = ends.get(key(line[0])) || [];
        for (var b = 0; b < cand2.length; b++) {
          var j2 = cand2[b][0], e2 = cand2[b][1];
          if (used[j2]) continue;
          line.unshift(segs[j2][1 - e2]); used[j2] = true; grow = true; break;
        }
      }
      lines.push(line);
    }
    return lines;
  }

  function windowMinMax(win) {
    var mn = Infinity, mx = -Infinity;
    for (var k = 0; k < win.z.length; k++) {
      var v = win.z[k]; if (v === NODATA) continue;
      if (v < mn) mn = v; if (v > mx) mx = v;
    }
    return mn === Infinity ? null : [mn, mx];
  }

  /* ---- viewport bbox in BNG (sample corners + centre) ---- */
  function viewportBNG() {
    var b = map.getBounds();
    var pts = [[b.getSouth(), b.getWest()], [b.getSouth(), b.getEast()],
               [b.getNorth(), b.getWest()], [b.getNorth(), b.getEast()],
               [b.getCenter().lat, b.getCenter().lng]];
    var xs = [], ys = [];
    pts.forEach(function (p) { var e = latLngToBNG(p[0], p[1]); xs.push(e[0]); ys.push(e[1]); });
    return { minx: Math.min.apply(null, xs) - CELL, miny: Math.min.apply(null, ys) - CELL,
             maxx: Math.max.apply(null, xs) + CELL, maxy: Math.max.apply(null, ys) + CELL };
  }

  /* ---- render contours for the current view ---- */
  function refreshContours() {
    contourLayer.clearLayers();
    if (!document.getElementById("showContours").checked) return;
    if (map.getZoom() < MIN_ZOOM_FETCH) {
      document.getElementById("viewStat").textContent = "Zoom in to load contours.";
      return;
    }
    var bb = viewportBNG();
    var need = tilesIntersecting(bb.minx, bb.miny, bb.maxx, bb.maxy);
    if (!need.length) { document.getElementById("viewStat").textContent = "No terrain tiles here."; return; }
    document.getElementById("viewStat").textContent = "Loading tiles…";
    var interval = parseFloat(document.getElementById("interval").value);
    ensureTiles(need).then(function () {
      var win = buildWindow(bb.minx, bb.miny, bb.maxx, bb.maxy, 4000000);
      if (!win || win.tooBig) { document.getElementById("viewStat").textContent = "Zoom in a little."; return; }
      var mm = windowMinMax(win);
      if (!mm) { document.getElementById("viewStat").textContent = "No data in view."; return; }
      var start = interval * (Math.floor(mm[0] / interval) + 1), count = 0, drawn = 0;
      for (var lvl = start; lvl < mm[1] && count < 500; lvl += interval, count++) {
        var major = Math.round(lvl) % (interval * 5) === 0;
        var lines = marchingSquares(win, lvl);
        for (var li = 0; li < lines.length; li++) {
          var latlngs = lines[li].map(function (p) { return bngToLatLng(p[0], p[1]); });
          if (latlngs.length < 2) continue;
          L.polyline(latlngs, { color: major ? "#8a4b12" : "#b07a3c",
                                weight: major ? 1.6 : 0.9, opacity: 0.85 }).addTo(contourLayer);
          drawn++;
          if (major && latlngs.length > 3) {
            L.marker(latlngs[Math.floor(latlngs.length / 2)], {
              icon: L.divIcon({ className: "contour-label", html: Math.round(lvl) + "m" }),
              interactive: false }).addTo(contourLayer);
          }
        }
      }
      document.getElementById("viewStat").innerHTML = "<strong>" + drawn + "</strong> contour lines in view.";
    });
  }

  /* ---- buildings (pre-baked WGS84 GeoJSON per tile) ---- */
  function refreshBuildings() {
    buildingLayer.clearLayers();
    if (!HAS_BUILDINGS || !document.getElementById("showBuildings").checked) return;
    if (map.getZoom() < MIN_ZOOM_FETCH) return;
    var bb = viewportBNG();
    tilesIntersecting(bb.minx, bb.miny, bb.maxx, bb.maxy).forEach(function (t) {
      if (buildingCache.has(t.key)) { drawBuildings(buildingCache.get(t.key)); return; }
      buildingCache.set(t.key, null);
      fetch("data/buildings/" + t.key + ".json")
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (fc) { buildingCache.set(t.key, fc); if (fc) drawBuildings(fc); })
        .catch(function () {});
    });
  }
  function drawBuildings(fc) {
    if (!fc) return;
    L.geoJSON(fc, { style: { color: "#334155", weight: 1, fillColor: "#64748b", fillOpacity: 0.55 } })
      .addTo(buildingLayer);
  }

  var refreshTimer = null;
  function refresh() {
    if (refreshTimer) clearTimeout(refreshTimer);
    refreshTimer = setTimeout(function () { refreshContours(); refreshBuildings(); }, 300);
  }
  map.on("moveend", refresh);
  document.getElementById("interval").onchange = refreshContours;
  document.getElementById("showContours").onchange = refreshContours;
  document.getElementById("showBuildings").onchange = refreshBuildings;

  /* ---- snippet polygon ---- */
  var drawer = new L.Draw.Polygon(map, {
    shapeOptions: { color: "#b91c1c", weight: 2, fillOpacity: 0.06 },
    allowIntersection: false, showArea: false });
  var currentPolygon = null; // [[lng,lat],...]
  map.on(L.Draw.Event.CREATED, function (e) {
    drawnItems.clearLayers(); drawnItems.addLayer(e.layer);
    currentPolygon = e.layer.getLatLngs()[0].map(function (ll) { return [ll.lng, ll.lat]; });
    document.getElementById("exportBtn").disabled = false;
    document.getElementById("clearBtn").disabled = false;
    document.getElementById("polyStat").innerHTML = "Snippet captured (<strong>" +
      currentPolygon.length + "</strong> vertices). Ready to export.";
    status("Snippet area captured.");
  });
  document.getElementById("drawBtn").onclick = function () {
    drawer.enable(); status("Click to place points; double-click to finish.", true);
  };
  document.getElementById("clearBtn").onclick = function () {
    drawnItems.clearLayers(); currentPolygon = null;
    document.getElementById("exportBtn").disabled = true;
    document.getElementById("clearBtn").disabled = true;
    document.getElementById("polyStat").textContent = "No area drawn.";
  };

  /* ---- export (all client-side) ---- */
  function ringToBNG(poly) {
    var ring = poly.map(function (p) { return latLngToBNG(p[1], p[0]); });
    if (ring[0][0] !== ring[ring.length - 1][0] || ring[0][1] !== ring[ring.length - 1][1]) ring.push(ring[0]);
    return ring;
  }
  function pointInRing(x, y, ring) {
    var inside = false;
    for (var i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      var xi = ring[i][0], yi = ring[i][1], xj = ring[j][0], yj = ring[j][1];
      if (((yi > y) !== (yj > y)) && (x < (xj - xi) * (y - yi) / (yj - yi) + xi)) inside = !inside;
    }
    return inside;
  }
  function bilinear(win, e, n) {
    var cs = CELL, fi = e / cs - 0.5 - win.gc0, fj = win.gr1 - (n / cs - 0.5);
    var i0 = Math.floor(fi), j0 = Math.floor(fj);
    if (i0 < 0 || j0 < 0 || i0 + 1 >= win.width || j0 + 1 >= win.height) return null;
    var z = win.z, w = win.width;
    var v00 = z[j0 * w + i0], v10 = z[j0 * w + i0 + 1], v01 = z[(j0 + 1) * w + i0], v11 = z[(j0 + 1) * w + i0 + 1];
    if (v00 === NODATA || v10 === NODATA || v01 === NODATA || v11 === NODATA) return null;
    var tx = fi - i0, ty = fj - j0;
    var a = v00 + (v10 - v00) * tx, b = v01 + (v11 - v01) * tx;
    return a + (b - a) * ty;
  }
  function collectLines(win, minx, miny, maxx, maxy, ring, spacing) {
    var lines = [];
    if (spacing && spacing !== CELL) {   // resample on a spacing grid (densify or thin)
      for (var e = minx; e <= maxx; e += spacing)
        for (var n = miny; n <= maxy; n += spacing) {
          if (ring && !pointInRing(e, n, ring)) continue;
          var z = bilinear(win, e, n);
          if (z !== null) lines.push(e.toFixed(2) + " " + n.toFixed(2) + " " + z.toFixed(2));
        }
    } else {
      var w = win.width, hgt = win.height, cs = CELL;
      for (var j = 0; j < hgt; j++) {
        var nn = (win.gr1 - j + 0.5) * cs, base = j * w;
        for (var i = 0; i < w; i++) {
          var v = win.z[base + i]; if (v === NODATA) continue;
          var ee = (win.gc0 + i + 0.5) * cs;
          if (ring && !pointInRing(ee, nn, ring)) continue;
          lines.push(ee.toFixed(2) + " " + nn.toFixed(2) + " " + v.toFixed(2));
        }
      }
    }
    return lines;
  }
  function download(name, text) {
    var url = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
    var a = document.createElement("a"); a.href = url; a.download = name;
    document.body.appendChild(a); a.click(); document.body.removeChild(a); URL.revokeObjectURL(url);
  }

  document.getElementById("exportBtn").onclick = function () {
    var scope = document.getElementById("scope").value;
    var spacing = parseFloat(document.getElementById("spacing").value) || 0;
    var ring = currentPolygon ? ringToBNG(currentPolygon) : null;
    var minx, miny, maxx, maxy;
    if (ring) {
      var xs = ring.map(function (p) { return p[0]; }), ys = ring.map(function (p) { return p[1]; });
      minx = Math.min.apply(null, xs); maxx = Math.max.apply(null, xs);
      miny = Math.min.apply(null, ys); maxy = Math.max.apply(null, ys);
    } else if (scope === "all") {
      var bb = viewportBNG(); minx = bb.minx; miny = bb.miny; maxx = bb.maxx; maxy = bb.maxy;
    } else { status("Draw a snippet area first."); return; }

    var step = spacing && spacing < CELL ? spacing : CELL;
    if (((maxx - minx) / step + 1) * ((maxy - miny) / step + 1) > MAX_EXPORT_CELLS) {
      status("Area too large — draw smaller or increase spacing.", true); return;
    }
    status("Fetching tiles and building export…", true);
    var need = tilesIntersecting(minx, miny, maxx, maxy);
    ensureTiles(need).then(function () {
      var win = buildWindow(minx - CELL, miny - CELL, maxx + CELL, maxy + CELL, MAX_EXPORT_CELLS);
      if (!win || win.tooBig) { status("Area too large.", true); return; }
      if (scope === "split") {
        var inside = collectLines(win, minx, miny, maxx, maxy, ring, spacing);
        var outside = collectLines(win, minx, miny, maxx, maxy, null, spacing).filter(function (l) {
          var p = l.split(" "); return !pointInRing(parseFloat(p[0]), parseFloat(p[1]), ring);
        });
        download("dtm2xyz_inside.xyz", inside.join("\n") + "\n");
        download("dtm2xyz_outside.xyz", outside.join("\n") + "\n");
        status((inside.length + outside.length).toLocaleString() + " points (2 files).");
      } else {
        var useRing = scope === "inside" ? ring : null;
        var lines = collectLines(win, minx, miny, maxx, maxy, useRing, spacing);
        download(scope === "inside" ? "dtm2xyz_snippet.xyz" : "dtm2xyz_area.xyz", lines.join("\n") + "\n");
        status(lines.length.toLocaleString() + " points exported.");
      }
    });
  };

  /* ---- boot ---- */
  var coverageBounds = null;
  fetch("data/index.json").then(function (r) { return r.json(); }).then(function (idx) {
    CELL = idx.cellsize || 50; SCALE = idx.scale || 10; TILE_NODATA = idx.nodata || -32768;
    TILES = idx.tiles || []; HAS_BUILDINGS = !!idx.has_buildings;
    MIN_ZOOM_FETCH = minZoomFor(CELL);
    populateSpacing(CELL);
    var ds = document.getElementById("datasetStat"), foot = document.getElementById("foot");
    if (!TILES.length) {
      ds.innerHTML = "<strong>No tiles found.</strong>";
      foot.className = "foot warn";
      foot.innerHTML = "Run <code>python bake.py</code> to generate <code>web/data/</code>, then re-deploy.";
      return;
    }
    ds.innerHTML = "<strong>" + TILES.length + "</strong> tile" + (TILES.length > 1 ? "s" : "") +
      " @ " + CELL + " m" + (HAS_BUILDINGS ? " &middot; buildings" : " &middot; <em>no buildings</em>");
    foot.innerHTML = "Static build — contours &amp; XYZ generated in your browser. " +
      "Elevation: OS&nbsp;Terrain&nbsp;50 (OGL). Buildings: OS&nbsp;OpenMap&nbsp;Local (OGL).";
    var c = idx.coverage_wgs;
    if (c) {
      coverageBounds = L.latLngBounds([c[1], c[0]], [c[3], c[2]]);
      document.getElementById("zoomCoverage").disabled = false;
      map.fitBounds(coverageBounds, { padding: [20, 20], maxZoom: 15 });
    }
    refresh();
    status("Ready. Verify alignment, then draw a snippet area.");
  }).catch(function (e) {
    document.getElementById("datasetStat").textContent = "Failed to load data/index.json: " + e.message;
  });

  document.getElementById("zoomCoverage").onclick = function () {
    if (coverageBounds) map.fitBounds(coverageBounds, { padding: [20, 20], maxZoom: 15 });
  };
})();
