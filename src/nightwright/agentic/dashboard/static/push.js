/* SPEC-0836: the header's bell turns Web Push on or off for this device. Hidden unless the
 * server says push is enabled. Messages go to the page's banner (`window.nwPushNote`, which
 * app.js keeps while it has nothing of its own to say). */
(function () {
  "use strict";
  var btn = document.getElementById("push-btn");
  if (!btn) return;
  var meta = document.querySelector('meta[name="nw-csrf"]');
  var info = null, current = null, noteTimer = null, busy = false;

  function note(msg) {
    var banner = document.getElementById("banner");
    window.nwPushNote = msg;
    banner.textContent = msg;
    banner.classList.toggle("hidden", !msg);
    if (noteTimer) clearTimeout(noteTimer);
    noteTimer = msg ? setTimeout(function () { note(""); }, 20000) : null;
  }

  function show(sub) {
    current = sub || null;
    btn.setAttribute("aria-pressed", current ? "true" : "false");
    btn.title = current ? "Notifications on for this device: tap to turn off"
      : "Enable notifications";
  }

  function load() {
    return fetch("/api/push/key").then(function (r) { return r.ok ? r.json() : null; });
  }

  function send(path, body) {
    return fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-NW-CSRF": meta.content },
      body: JSON.stringify(body)
    }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
      });
    });
  }

  function keyBytes(b64) {
    var raw = atob(b64.replace(/-/g, "+").replace(/_/g, "/"));
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  function iosOutsideHomeScreen() {
    var ios = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    return ios && !(navigator.standalone === true ||
      window.matchMedia("(display-mode: standalone)").matches);
  }

  function off() {
    var sub = current;
    return send("/api/push/unsubscribe", { endpoint: sub.endpoint })
      .then(function () { return sub.unsubscribe(); })
      .then(function () { show(null); note("Notifications are off for this device."); });
  }

  function on() {
    /* asked first: Safari only allows it straight from the tap */
    return Notification.requestPermission().then(function (perm) {
      if (perm !== "granted") {
        note("Notifications are blocked in this browser's settings.");
        return null;
      }
      return navigator.serviceWorker.register("/sw.js")
        .then(function () { return navigator.serviceWorker.ready; })
        .then(function (reg) {
          return reg.pushManager.subscribe(
            { userVisibleOnly: true, applicationServerKey: keyBytes(info.public_key) });
        })
        .then(function (sub) {
          return send("/api/push/subscribe", { subscription: sub.toJSON() }).then(function () {
            show(sub);
            note("Notifications are on for this device.");
          }, function (e) {
            return sub.unsubscribe().then(function () { throw e; });
          });
        });
    });
  }

  function tap() {
    if (!window.isSecureContext) {
      return load().then(function (j) {
        info = j || info;
        note(info.secure_url ? "Open " + info.secure_url + " to turn on notifications."
          : "Notifications need the HTTPS address: " + (info.reason || "not ready yet"));
      });
    }
    if (iosOutsideHomeScreen()) {
      note("Add this page to the home screen first, then turn notifications on there.");
    } else if (!navigator.serviceWorker || !window.PushManager) {
      note("This browser cannot receive notifications.");
    } else {
      return current ? off() : on();
    }
    return Promise.resolve();
  }

  btn.addEventListener("click", function () {
    if (busy) return;
    busy = true;
    tap().catch(function (e) { note("Notifications: " + e.message); })
      .then(function () { busy = false; });
  });

  show(null);
  load().then(function (j) {
    if (!j || !j.enabled) return;
    info = j;
    btn.hidden = false;
    if (window.isSecureContext && navigator.serviceWorker && window.PushManager) {
      return navigator.serviceWorker.getRegistration("/")
        .then(function (reg) { return reg && reg.pushManager.getSubscription(); })
        .then(show);
    }
  }).catch(function () {});          /* no button is the safe answer */
})();
