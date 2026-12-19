/* SafeRoute shell — contacts, SOS toggle, street feelings.
   Map engine lives in app.js. Exposes window.SR.toast for map notices. */
(function () {
  'use strict';

  function toast(msg, bad) {
    var box = document.getElementById('toasts');
    if (!box) return;
    var el = document.createElement('div');
    el.className = 'toast' + (bad ? ' bad' : '');
    el.textContent = msg;
    box.appendChild(el);
    while (box.children.length > 3) box.removeChild(box.firstChild);
    setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 4600);
  }
  window.SR = { toast: function (m, b) { toast(m, !!b); } };

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (m) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m];
    });
  }
  function loc() {
    try { if (typeof userLocation !== 'undefined' && userLocation) return userLocation; } catch (e) {}
    return null;
  }

  /* ---------- contacts ---------- */
  function loadCircle() {
    var box = document.getElementById('circleList');
    if (!box) return;
    fetch('/api/contacts')
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j.success || !j.contacts.length) {
          box.innerHTML = '<p class="muted">Nobody yet — add the first person below.</p>';
          return;
        }
        box.innerHTML = j.contacts.map(function (c) {
          return '<div class="circle-row"><div><b>' + esc(c.name) + '</b><small>' + esc(c.email) + '</small></div>' +
            '<button data-del="' + c.id + '" type="button">Remove</button></div>';
        }).join('');
        box.querySelectorAll('[data-del]').forEach(function (b) {
          b.addEventListener('click', function () {
            if (!confirm('Remove ' + b.parentNode.querySelector('b').textContent + '?')) return;
            fetch('/api/contacts/' + b.getAttribute('data-del'), { method: 'DELETE' })
              .then(function (r) { return r.json(); })
              .then(function () { toast('Removed.'); loadCircle(); })
              .catch(function () { toast('Could not remove.', true); });
          });
        });
      })
      .catch(function () { box.innerHTML = '<p class="muted">Could not load your people.</p>'; });
  }

  /* ---------- SOS toggle: flip it and it goes ---------- */
  var rec = null, stream = null, chunks = [], timer = null, left = 0;
  var liveTimer = null, liveUrl = null;
  var recMime = 'audio/webm', recExt = 'webm';

  function sosLabel(t) { document.getElementById('sosLabel').textContent = t; }
  function sosCard(show) { document.getElementById('sosCard').style.display = show ? '' : 'none'; }
  function sosStatus(t, bad) {
    var el = document.getElementById('sosStatus');
    el.textContent = t;
    el.className = 'sos-status' + (bad ? ' bad' : '');
  }
  function toggleOn(on) { document.getElementById('sosToggle').checked = on; }
  function armed(on) { document.getElementById('sosToggleWrap').classList.toggle('armed', on); }

  function stopTracks() {
    try { if (stream) stream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) {}
    stream = null; rec = null;
    if (timer) { clearInterval(timer); timer = null; }
    if (liveTimer) { clearInterval(liveTimer); liveTimer = null; }
  }

  function onToggle() {
    var on = document.getElementById('sosToggle').checked;
    if (on) startSos();
    else cancelSos(liveUrl ? 'Live sharing stopped — your people see SOS ended.' : 'SOS stood down.');
  }

  function cancelSos(msg) {
    stopTracks();
    if (liveUrl) {
      fetch('/api/sos/stop', { method: 'POST' }).catch(function () {});
      liveUrl = null;
    }
    var copy = document.getElementById('liveCopy');
    if (copy) copy.remove();
    toggleOn(false); armed(false);
    sosCard(false); sosLabel('SOS');
    if (msg) toast(msg);
  }

  function currentPos() {
    var l = loc();
    if (l) return Promise.resolve(l);
    return new Promise(function (res) {
      if (!navigator.geolocation) return res(null);
      navigator.geolocation.getCurrentPosition(
        function (p) { res({ lat: p.coords.latitude, lng: p.coords.longitude }); },
        function () { res(null); },
        { timeout: 8000 }
      );
    });
  }

  function startSos() {
    armed(true); sosCard(true);
    sosStatus('Getting your location…');
    sosLabel('SOS…');
    currentPos().then(function (pos) {
      if (!document.getElementById('sosToggle').checked) return; // stood down meanwhile
      // Mic is best-effort: no mic still sends location.
      // (On phones the mic needs HTTPS too — same as Location.)
      if (!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia)) {
        return { pos: pos, stream: null, micWhy: 'unavailable' };
      }
      return navigator.mediaDevices.getUserMedia({ audio: true }).then(
        function (s) { return { pos: pos, stream: s, micWhy: null }; },
        function (err) {
          return { pos: pos, stream: null,
                   micWhy: (err && err.name === 'NotAllowedError') ? 'blocked' : 'unavailable' };
        }
      );
    }).then(function (ctx) {
      if (!ctx || !document.getElementById('sosToggle').checked) return;
      stream = ctx.stream;
      if (stream) {
        chunks = [];
        // iPhones record mp4, most others webm — ask for whatever works
        // so the attached voice clip actually plays for your people.
        recMime = 'audio/webm'; recExt = 'webm';
        var recOpts = null;
        try {
          if (window.MediaRecorder && MediaRecorder.isTypeSupported) {
            if (MediaRecorder.isTypeSupported('audio/webm')) recOpts = { mimeType: 'audio/webm' };
            else if (MediaRecorder.isTypeSupported('audio/mp4')) recOpts = { mimeType: 'audio/mp4' };
          }
        } catch (e) { recOpts = null; }
        try { rec = recOpts ? new MediaRecorder(stream, recOpts) : new MediaRecorder(stream); }
        catch (e) { rec = null; }
        try {
          if (rec && rec.mimeType && rec.mimeType.indexOf('mp4') !== -1) {
            recMime = 'audio/mp4'; recExt = 'mp4';
          }
        } catch (e) {}
        if (rec) {
          rec.ondataavailable = function (e) { if (e.data && e.data.size) chunks.push(e.data); };
          rec.start(250);
        }
      }
      left = 10;
      sosLabel('SOS ' + left);
      sosStatus(stream
        ? 'Recording 10 seconds, then this sends itself to your people.'
        : (ctx.micWhy === 'blocked'
            ? 'Microphone is blocked — allow it in the site settings; location still sends in 10 seconds.'
            : 'No microphone here (needs HTTPS) — your location still sends in 10 seconds.'));
      timer = setInterval(function () {
        left--;
        if (left <= 0) { clearInterval(timer); timer = null; sendSos(ctx.pos); }
        else sosLabel('SOS ' + left);
      }, 1000);
    }).catch(function () { cancelSos(); toast('SOS could not start.', true); });
  }

  function sendSos(pos) {
    sosLabel('SOS…');
    sosStatus('Sending…');
    var done = function () {
      try { if (rec && rec.state !== 'inactive') rec.stop(); } catch (e) {}
    };
    // Give the recorder a beat to flush, then send.
    setTimeout(function () {
      done();
      stopTracks();
      var fd = new FormData();
      if (pos) { fd.append('lat', pos.lat); fd.append('lng', pos.lng); }
      if (chunks.length) fd.append('audio', new Blob(chunks, { type: recMime }), 'sos-audio.' + recExt);
      fetch('/api/sos', { method: 'POST', body: fd })
        .then(function (r) { return r.json().then(function (j) { return { s: r.status, j: j }; }); })
        .then(function (out) {
          if (out.j.track_url) {
            // Live mode: keep sharing position until she flips SOS off.
            liveUrl = out.j.track_url;
            toggleOn(true); armed(true); sosLabel('LIVE');
            var n = (out.j.sent_to && out.j.sent_to.length) || 0;
            if (out.j.email_sent) {
              sosStatus('Sharing live location with ' + n + (n === 1 ? ' person' : ' people') + '. Flip SOS off to stop.');
              toast('SOS sent — live location sharing on.');
            } else {
              sosStatus('Email failed (' + (out.j.message || 'no mail server') + ') — live link still works. Flip SOS off to stop.');
              toast('Email failed — live link still active.', true);
            }
            addCopyBtn();
            startLive();
            return;
          }
          toggleOn(false); armed(false); sosLabel('SOS');
          sosStatus(out.j.message || out.j.error || 'Could not send.', true);
          toast(out.j.message || 'SOS failed.', true);
        })
        .catch(function () {
          toggleOn(false); armed(false); sosLabel('SOS');
          sosStatus('Network trouble — try the toggle again.', true);
        });
    }, 400);
  }

  /* Live sharing: upload position every 10s while SOS stays on. */
  function startLive() {
    if (liveTimer) clearInterval(liveTimer);
    var ping = function () {
      if (!liveUrl || !document.getElementById('sosToggle').checked) return;
      currentPos().then(function (pos) {
        if (!pos || !liveUrl) return;
        fetch('/api/sos/location', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ lat: pos.lat, lng: pos.lng })
        }).catch(function () {});
      });
    };
    ping();
    liveTimer = setInterval(ping, 10000);
  }

  function addCopyBtn() {
    if (document.getElementById('liveCopy') || !liveUrl) return;
    var b = document.createElement('button');
    b.id = 'liveCopy';
    b.type = 'button';
    b.className = 'btn';
    b.style.marginTop = '8px';
    b.textContent = 'Copy live link';
    b.addEventListener('click', function () {
      var done = function () { toast('Live link copied — share it on WhatsApp.'); };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(liveUrl).then(done, function () { toast(liveUrl, true); });
      } else {
        toast(liveUrl, true);
      }
    });
    document.getElementById('sosCard').appendChild(b);
  }

  /* ---------- street feelings (federated) ---------- */
  function feel(kind) {
    var l = loc();
    if (!l) { toast('Waiting for your location — a moment.', true); return; }
    var btn = document.getElementById(kind === 'calm' ? 'feelSafe' : 'feelUneasy');
    btn.disabled = true;
    fetch('/api/fl-signal', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ lat: l.lat, lng: l.lng, feeling: kind })
    })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        btn.disabled = false;
        if (!j.success) { toast('Noted trouble — try again.', true); return; }
        toast(j.reports < 2
          ? 'Noted. Once a neighbour agrees, this street retunes for everyone.'
          : 'Thank you — this street just retuned for everyone.');
      })
      .catch(function () { btn.disabled = false; toast('Noted trouble — try again.', true); });
  }

  document.addEventListener('DOMContentLoaded', function () {
    document.getElementById('sosToggle').addEventListener('change', onToggle);
    document.getElementById('feelSafe').addEventListener('click', function () { feel('calm'); });
    document.getElementById('feelUneasy').addEventListener('click', function () { feel('uneasy'); });
    var add = document.getElementById('cAdd');
    if (add) add.addEventListener('click', function () {
      var name = document.getElementById('cName').value.trim();
      var email = document.getElementById('cEmail').value.trim();
      if (!email) { toast('Add her email first.', true); return; }
      add.disabled = true;
      fetch('/api/contacts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: name, email: email })
      })
        .then(function (r) { return r.json(); })
        .then(function (j) {
          add.disabled = false;
          if (!j.success) { toast(j.error || 'Could not add.', true); return; }
          document.getElementById('cName').value = '';
          document.getElementById('cEmail').value = '';
          toast('She is on your list.');
          loadCircle();
        })
        .catch(function () { add.disabled = false; toast('Could not add.', true); });
    });
    loadCircle();
  });
})();
