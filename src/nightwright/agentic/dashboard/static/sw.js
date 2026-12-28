/* SPEC-0836: the service worker. A push carries only a count and a stuck flag; the text is
 * made here. It caches nothing and intercepts no request. */
(function () {
  "use strict";

  function text(d) {
    var parts = [];
    if (d.waiting > 0) parts.push(d.waiting + " decision(s) waiting");
    if (d.stuck) parts.push("the queue is stuck");
    return "nightwright: " + (parts.join("; ") || "test notification");
  }

  self.addEventListener("push", function (e) {
    var d = {};
    try { d = e.data.json() || {}; } catch (err) { d = {}; }   /* still show something */
    e.waitUntil(self.registration.showNotification(text(d),
      { tag: "nightwright", renotify: true, icon: "/icon-192.png" }));
  });

  self.addEventListener("notificationclick", function (e) {
    e.notification.close();
    e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true })
      .then(function (list) {
        return list.length ? list[0].focus() : self.clients.openWindow("/");
      }));
  });
})();
