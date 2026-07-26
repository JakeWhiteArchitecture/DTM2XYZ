/* ======================================================================
   DTM2XYZ frontend - Leaflet map, viewport contour/building loading,
   snippet polygon, XYZ export. Talks to the Flask backend.
   ====================================================================== */
(function () {
  "use strict";

  var MIN_ZOOM_FETCH = 12; // set from data resolution once /api/status loads
  // Finer grids carry far more points; only contour once the view is small
  // enough to stay responsive. 50 m -> z12, 1 m LIDAR -> z15.
  function minZoomFor(cs) { return cs >= 25 ? 12 : cs >= 10 ? 13 : cs >= 5 ? 14 : 15; }

  // Point-spacing options built from the real grid resolution.
  function populateSpacing(cs) {
    var sel = document.getElementById("spacing");
    if (!sel) return;
    sel.innerHTML = "";
    var opts = [{ v: 0, t: cs + " m (native posts)" }];
    [1, 2, 5, 10, 25, 50].forEach(function (s) {
      if (s === cs || s * 10 < cs || s > cs * 25) return;
      opts.push({ v: s, t: s + " m (" + (s < cs ? "interpolated" : "thinned") + ")" });
    });
    opts.forEach(function (o) {
      var el = document.createElement("option");
      el.value = o.v; el.textContent = o.t; sel.appendChild(el);
    });
  }

  var statusEl = document.getElementById("status");
  var statusTimer = null;
  function status(msg, sticky) {
    statusEl.innerHTML = msg;
    statusEl.classList.add("show");
    if (statusTimer) clearTimeout(statusTimer);
    if (!sticky) statusTimer = setTimeout(function () {
      statusEl.classList.remove("show");
    }, 2400);
  }

  /* ---- map ---- */
  var map = L.map("map", { zoomControl: true }).setView([50.995, -0.10], 14);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, attribution: "&copy; OpenStreetMap contributors"
  }).addTo(map);

  var contourLayer = L.layerGroup().addTo(map);
  var buildingLayer = L.layerGroup().addTo(map);
  var drawnItems = new L.FeatureGroup().addTo(map);

  /* ---- helpers ---- */
  function bboxParam() {
    var b = map.getBounds();
    return [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].join(",");
  }

  var contourAbort = null, buildingAbort = null;

  function loadContours() {
    contourLayer.clearLayers();
    if (!document.getElementById("showContours").checked) return;
    if (map.getZoom() < MIN_ZOOM_FETCH) {
      document.getElementById("viewStat").textContent =
        "Zoom in to load contours (currently too broad).";
      return;
    }
    var interval = document.getElementById("interval").value;
    if (contourAbort) contourAbort.abort();
    contourAbort = new AbortController();
    document.getElementById("viewStat").textContent = "Loading contours…";
    fetch("/api/contours?bbox=" + bboxParam() + "&interval=" + interval,
          { signal: contourAbort.signal })
      .then(function (r) { return r.json(); })
      .then(function (fc) {
        if (fc.error) { document.getElementById("viewStat").textContent = fc.error; return; }
        renderContours(fc);
        document.getElementById("viewStat").innerHTML =
          "<strong>" + fc.features.length + "</strong> contour lines in view.";
      })
      .catch(function (e) { if (e.name !== "AbortError") console.error(e); });
  }

  function renderContours(fc) {
    fc.features.forEach(function (f) {
      var latlngs = f.geometry.coordinates.map(function (c) { return [c[1], c[0]]; });
      var major = f.properties.major;
      L.polyline(latlngs, {
        color: major ? "#8a4b12" : "#b07a3c",
        weight: major ? 1.6 : 0.9, opacity: 0.85
      }).addTo(contourLayer);
      if (major && latlngs.length > 3) {
        var mid = latlngs[Math.floor(latlngs.length / 2)];
        L.marker(mid, {
          icon: L.divIcon({ className: "contour-label", html: f.properties.elevation + "m" }),
          interactive: false
        }).addTo(contourLayer);
      }
    });
  }

  function loadBuildings() {
    buildingLayer.clearLayers();
    if (!document.getElementById("showBuildings").checked) return;
    if (map.getZoom() < MIN_ZOOM_FETCH) return;
    if (buildingAbort) buildingAbort.abort();
    buildingAbort = new AbortController();
    fetch("/api/buildings?bbox=" + bboxParam(), { signal: buildingAbort.signal })
      .then(function (r) { return r.json(); })
      .then(function (fc) {
        if (fc.error) return;
        L.geoJSON(fc, {
          style: { color: "#334155", weight: 1, fillColor: "#64748b", fillOpacity: 0.55 }
        }).addTo(buildingLayer);
      })
      .catch(function (e) { if (e.name !== "AbortError") console.error(e); });
  }

  var refreshTimer = null;
  function refresh() {
    if (refreshTimer) clearTimeout(refreshTimer);
    refreshTimer = setTimeout(function () { loadContours(); loadBuildings(); }, 300);
  }
  map.on("moveend", refresh);

  /* ---- toggles ---- */
  document.getElementById("interval").onchange = loadContours;
  document.getElementById("showContours").onchange = loadContours;
  document.getElementById("showBuildings").onchange = loadBuildings;

  /* ---- snippet polygon ---- */
  var drawer = new L.Draw.Polygon(map, {
    shapeOptions: { color: "#b91c1c", weight: 2, fillOpacity: 0.06 },
    allowIntersection: false, showArea: false
  });
  var currentPolygon = null; // array of [lng,lat]

  map.on(L.Draw.Event.CREATED, function (e) {
    drawnItems.clearLayers();
    drawnItems.addLayer(e.layer);
    currentPolygon = e.layer.getLatLngs()[0].map(function (ll) { return [ll.lng, ll.lat]; });
    document.getElementById("exportBtn").disabled = false;
    document.getElementById("clearBtn").disabled = false;
    document.getElementById("polyStat").innerHTML = "Snippet captured (<strong>" +
      currentPolygon.length + "</strong> vertices). Ready to export.";
    status("Snippet area captured.");
  });

  document.getElementById("drawBtn").onclick = function () {
    drawer.enable();
    status("Click to place points; double-click to finish.", true);
  };
  document.getElementById("clearBtn").onclick = function () {
    drawnItems.clearLayers();
    currentPolygon = null;
    document.getElementById("exportBtn").disabled = true;
    document.getElementById("clearBtn").disabled = true;
    document.getElementById("polyStat").textContent = "No area drawn.";
  };

  /* ---- export ---- */
  document.getElementById("exportBtn").onclick = function () {
    var scope = document.getElementById("scope").value;
    var spacing = parseFloat(document.getElementById("spacing").value) || 0;
    if (scope !== "all" && !currentPolygon) {
      status("Draw a snippet area first."); return;
    }
    var body = { scope: scope, spacing: spacing };
    if (currentPolygon) body.polygon = currentPolygon;
    else body.bbox = [map.getBounds().getWest(), map.getBounds().getSouth(),
                      map.getBounds().getEast(), map.getBounds().getNorth()];
    status("Building XYZ export…", true);
    fetch("/api/export", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    }).then(function (r) {
      if (!r.ok) return r.json().then(function (j) { throw new Error(j.error || r.status); });
      var name = r.headers.get("Content-Disposition");
      name = name ? name.split("filename=")[1] : "dtm2xyz.xyz";
      return r.blob().then(function (blob) { return { blob: blob, name: name }; });
    }).then(function (res) {
      var url = URL.createObjectURL(res.blob);
      var a = document.createElement("a");
      a.href = url; a.download = res.name;
      document.body.appendChild(a); a.click(); document.body.removeChild(a);
      URL.revokeObjectURL(url);
      status("Export downloaded (" + res.name + ").");
    }).catch(function (e) { status("Export failed: " + e.message, true); });
  };

  /* ---- boot: dataset status ---- */
  var coverageBounds = null;
  fetch("/api/status").then(function (r) { return r.json(); }).then(function (st) {
    var ds = document.getElementById("datasetStat");
    var foot = document.getElementById("foot");
    if (!st.tiles) {
      ds.innerHTML = "<strong>No terrain data found.</strong>";
      foot.className = "foot warn";
      foot.innerHTML = "Drop OS Terrain 50 into <code>data/terrain50/</code> and " +
        "OS OpenMap Local into <code>data/openmap_local/</code>, then run " +
        "<code>python ingest.py</code>. See <code>data/DATA.md</code>.";
      return;
    }
    MIN_ZOOM_FETCH = minZoomFor(st.cellsize);
    populateSpacing(st.cellsize);
    ds.innerHTML = "<strong>" + st.tiles + "</strong> terrain tile" +
      (st.tiles > 1 ? "s" : "") + " @ " + st.cellsize + " m" +
      (st.buildings ? " &middot; buildings loaded" : " &middot; <em>no buildings</em>");
    foot.innerHTML = "Elevation: OS&nbsp;Terrain&nbsp;50 (OGL). Buildings: " +
      "OS&nbsp;OpenMap&nbsp;Local (OGL). Verify buildings sit on the contours " +
      "before trusting an export.";
    if (st.coverage_wgs) {
      var c = st.coverage_wgs;
      coverageBounds = L.latLngBounds([c[1], c[0]], [c[3], c[2]]);
      document.getElementById("zoomCoverage").disabled = false;
      map.fitBounds(coverageBounds, { padding: [20, 20], maxZoom: 15 });
    }
    refresh();
    status("Ready. Verify alignment, then draw a snippet area.");
  }).catch(function (e) {
    document.getElementById("datasetStat").textContent = "Backend error: " + e.message;
  });

  document.getElementById("zoomCoverage").onclick = function () {
    if (coverageBounds) map.fitBounds(coverageBounds, { padding: [20, 20], maxZoom: 15 });
  };
})();
