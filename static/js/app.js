/* SafeRoute map engine — lean build.
   Does four things: locate, paint zones, pin a destination, draw the walk.
   UI chrome (contacts, SOS, feelings) lives in shell.js. */
(function () {
  'use strict';

  var VOID = '#ff4757';
  var DUNE_CARD = '#ffffff';
  var DUNE_LINE = '#ff4757';
  var LAVA = '#ff4757';
  var INFO = '#1E90FF';

  var map = null;
  var userLoc = null;
  var userMarker = null;
  var zoneLayer = null;
  var destMarker = null;
  var destLoc = null;
  var routeLayers = [];
  var routing = false;

  function say(msg, bad) {
    if (window.SR && window.SR.toast) window.SR.toast(msg, bad);
  }
  function user() {
    try { if (typeof userLocation !== 'undefined' && userLocation) return userLocation; } catch (e) {}
    return userLoc;
  }

  document.addEventListener('DOMContentLoaded', function () {
    if (typeof L === 'undefined') {
      document.getElementById('map').innerHTML =
        '<div style="display:flex;height:100%;align-items:center;justify-content:center;color:#1E90FF;font-weight:600">Map could not load — check your connection and refresh.</div>';
      return;
    }
    initMap();
    locate();
    map.on('click', onMapTap);
    var clear = document.getElementById('destClear');
    if (clear) clear.addEventListener('click', clearDestination);
    setInterval(function () { loadZones(); }, 45000);
  });

  function initMap() {
    map = L.map('map', { zoomControl: false, attributionControl: false }).setView([20.59, 78.96], 5);
    L.control.attribution({ position: 'bottomright', prefix: false })
      .addAttribution('© OpenStreetMap contributors').addTo(map);
    L.control.zoom({ position: 'topright' }).addTo(map);
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19, subdomains: 'abc'
    }).addTo(map);
    window.__srMap = map;
  }

  function locate() {
    if (!('geolocation' in navigator)) {
      // No geolocation API at all — on phones this almost always means http:// (needs https://).
      failLoc(window.isSecureContext === false ? 'insecure' : 'missing');
      return;
    }
    if (window.isSecureContext === false) {
      setDestHint('Location needs HTTPS — reopen this page with the https:// address, then allow Location.');
    }
    navigator.geolocation.getCurrentPosition(
      function (pos) {
        userLoc = { lat: pos.coords.latitude, lng: pos.coords.longitude };
        try { userLocation = userLoc; } catch (e) {}
        map.setView([userLoc.lat, userLoc.lng], 15);
        if (userMarker) map.removeLayer(userMarker);
        userMarker = L.circleMarker([userLoc.lat, userLoc.lng], {
          radius: 9, fillColor: INFO, color: DUNE_CARD, weight: 3, fillOpacity: 1
        }).addTo(map).bindTooltip('You are here');
        var retry = document.getElementById('locRetry');
        if (retry) retry.remove();
        loadZones();
      },
      function (err) {
        failLoc(err && err.code);
      },
      { enableHighAccuracy: false, timeout: 15000, maximumAge: 60000 }
    );
  }

  function failLoc(code) {
    var msg;
    if (code === 'insecure' || code === 'missing') {
      msg = 'Location is blocked on plain HTTP — open the https:// address on your phone, accept the warning, then allow Location.';
    } else if (code === 1) {
      msg = 'Location is blocked — tap the tune/lock icon in the address bar, set Location to Allow, then retry.';
    } else if (code === 2) {
      msg = 'No position yet — switch on GPS / Wi-Fi location and retry.';
    } else if (code === 3) {
      msg = 'Location timed out — step into open sky and retry.';
    } else {
      msg = 'We could not find you — allow location, then tap where you are headed.';
    }
    setDestHint(msg);
    say(msg, true);
    var bar = document.querySelector('.dest-bar');
    if (bar && !document.getElementById('locRetry')) {
      var b = document.createElement('button');
      b.id = 'locRetry';
      b.type = 'button';
      b.textContent = 'Retry location';
      b.addEventListener('click', function () { b.remove(); locate(); });
      bar.appendChild(b);
    }
  }

  function loadZones() {
    var u = user();
    if (!u) return;
    fetch('/api/traffic?lat=' + u.lat + '&lng=' + u.lng)
      .then(function (r) { return r.json(); })
      .then(function (res) {
        if (!res.success) return;
        paintZones(res.data || []);
      })
      .catch(function () {});
  }

  function dotStyle(status, color) {
    if (status === 'unsafe') return 'width:14px;height:14px;background:' + LAVA + ';';
    if (status === 'moderate') return 'width:14px;height:14px;background:' + DUNE_CARD + ';border:2px solid ' + INFO + ';';
    return 'width:14px;height:14px;background:' + INFO + ';';
  }

  function paintZones(zones) {
    if (zoneLayer) map.removeLayer(zoneLayer);
    zoneLayer = L.layerGroup().addTo(map);
    zones.forEach(function (z) {
      var m = L.marker([z.lat, z.lng], {
        icon: L.divIcon({
          className: '',
          html: '<div class="zone-dot" style="' + dotStyle(z.status, z.color) + '"></div>',
          iconSize: [14, 14], iconAnchor: [7, 7]
        })
      });
      var comm = z.community
        ? '<div style="margin-top:6px;font-size:11px;">Tuned by ' + z.community_reports + ' women nearby.</div>'
        : '';
      m.bindPopup(
        '<div style="min-width:170px"><div style="font-weight:800;font-size:13px;">' + esc(z.name) + '</div>' +
        '<div style="font-size:12px;margin-top:2px;">' + z.safety_score + ' · ' + esc(z.crowd_level || '') + '</div>' + comm +
        '<button data-go="' + z.lat + ',' + z.lng + '" style="margin-top:8px;width:100%;padding:7px;border:1px solid ' + INFO + ';border-radius:8px;background:' + INFO + ';color:' + DUNE_CARD + ';font-size:12px;font-weight:700;cursor:pointer;">Walk here</button></div>'
      );
      m.on('popupopen', function () {
        var btns = document.querySelectorAll('[data-go]');
        btns.forEach(function (b) {
          if (b.__wired) return;
          b.__wired = true;
          b.addEventListener('click', function () {
            var parts = b.getAttribute('data-go').split(',');
            setDestination({ lat: parseFloat(parts[0]), lng: parseFloat(parts[1]) }, z.name);
            map.closePopup();
          });
        });
      });
      m.addTo(zoneLayer);
    });
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (m) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m];
    });
  }

  function onMapTap(e) {
    setDestination({ lat: e.latlng.lat, lng: e.latlng.lng }, null);
  }

  function km(a, b) {
    var R = 6371, dLat = (b.lat - a.lat) * Math.PI / 180, dLng = (b.lng - a.lng) * Math.PI / 180;
    var s = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
      Math.cos(a.lat * Math.PI / 180) * Math.cos(b.lat * Math.PI / 180) *
      Math.sin(dLng / 2) * Math.sin(dLng / 2);
    return 2 * R * Math.asin(Math.sqrt(s));
  }

  function setDestination(d, name) {
    var u = user();
    if (!u) { say('Waiting for your location — a moment.', true); return; }
    destLoc = d;
    if (destMarker) map.removeLayer(destMarker);
    destMarker = L.marker([d.lat, d.lng], {
      icon: L.divIcon({
        className: '',
        html: '<div style="width:22px;height:22px;border-radius:50%;background:' + LAVA + ';border:3px solid ' + DUNE_CARD + ';box-shadow:0 2px 10px rgba(255,71,87,.4);"></div>',
        iconSize: [22, 22], iconAnchor: [11, 11]
      })
    }).addTo(map);
    var dist = km(u, d);
    setDestHint((name ? esc(name) : 'Pinned stop') + ' · ' + dist.toFixed(1) + ' km from you');
    document.getElementById('destPin').classList.remove('idle');
    document.getElementById('destClear').style.display = '';
    fetchWalk();
  }

  function clearDestination() {
    destLoc = null;
    if (destMarker) { map.removeLayer(destMarker); destMarker = null; }
    routeLayers.forEach(function (l) { map.removeLayer(l); });
    routeLayers = [];
    setDestHint('Tap anywhere on the map — that is where you are headed.');
    document.getElementById('destPin').classList.add('idle');
    document.getElementById('destClear').style.display = 'none';
    document.getElementById('routeEmpty').style.display = '';
    document.getElementById('routeDone').style.display = 'none';
  }

  function setDestHint(t) {
    document.getElementById('destText').innerHTML = t;
  }

  function fetchWalk() {
    var u = user();
    if (!u || !destLoc || routing) return;
    routing = true;
    setDestHint('Finding the busy way…');
    fetch('/api/route', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        start_lat: u.lat, start_lng: u.lng,
        end_lat: destLoc.lat, end_lng: destLoc.lng
      })
    })
      .then(function (r) { return r.json(); })
      .then(function (res) {
        routing = false;
        if (!res.success || !res.routes || !res.routes.length) {
          setDestHint('No walk found — try a nearer stop.');
          say('No walk found for that stop.', true);
          return;
        }
        drawWalk(res.routes);
      })
      .catch(function () {
        routing = false;
        setDestHint('Something hiccuped — tap the stop again.');
      });
  }

  function drawWalk(routes) {
    routeLayers.forEach(function (l) { map.removeLayer(l); });
    routeLayers = [];
    var sorted = routes.slice().sort(function (a, b) { return a.safety_score - b.safety_score; });
    var bounds = [];
    sorted.forEach(function (route) {
      var coords = route.coordinates.map(function (c) { return [c.lat, c.lng]; });
      bounds = bounds.concat(coords);
      var best = route.safety_score === Math.max.apply(null, routes.map(function (r) { return r.safety_score; }));
      if (best) {
        routeLayers.push(L.polyline(coords, { color: DUNE_CARD, weight: 11, opacity: 1, lineCap: 'round' }).addTo(map));
        routeLayers.push(L.polyline(coords, { color: INFO, weight: 6, opacity: 1, lineCap: 'round' }).addTo(map));
      } else {
        routeLayers.push(L.polyline(coords, {
          color: LAVA, weight: 4, opacity: 0.8, dashArray: '7 9', lineCap: 'round'
        }).addTo(map));
      }
    });
    if (bounds.length) map.fitBounds(L.latLngBounds(bounds), { padding: [60, 60] });

    var best = sorted[sorted.length - 1];
    var others = sorted.slice(0, sorted.length - 1);
    var mins = Math.max(1, Math.ceil(best.time_seconds / 60));
    var kms = (best.distance_meters / 1000).toFixed(1);
    var u = user();
    var label = best.safety_level === 'safe' ? 'Busy way'
      : best.safety_level === 'moderate' ? 'Mixed way' : 'Quiet way';
    document.getElementById('routeEmpty').style.display = 'none';
    document.getElementById('routeDone').style.display = '';
    var tag = document.getElementById('routeTag');
    tag.textContent = label;
    tag.className = 'tag ' + (best.safety_level === 'safe' ? 'safe' : best.safety_level === 'moderate' ? 'mid' : 'avoid');
    document.getElementById('routeTime').textContent = mins + ' min';
    document.getElementById('routeDist').textContent = kms + ' km on foot';
    document.getElementById('routeNote').textContent = best.description || '';
    var avoidEl = document.getElementById('routeAvoid');
    var bad = others.filter(function (r) { return r.safety_level === 'unsafe'; })[0];
    if (bad) {
      avoidEl.style.display = '';
      avoidEl.innerHTML = '<b>Also found a quiet way (' + bad.safety_score + ').</b> ' + esc(bad.description || 'Best avoided.');
    } else {
      avoidEl.style.display = 'none';
    }
    var d = destLoc ? km(u, destLoc).toFixed(1) + ' km from you' : '';
    setDestHint('Suggested walk · ' + d);
  }
})();
