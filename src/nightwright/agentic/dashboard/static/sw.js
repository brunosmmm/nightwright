/* SPEC-0836: the service worker. A push carries only counts and a stuck flag; the text is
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
    var opts = { icon: "/icon-192.png" }, title;
    if (d.mail > 0) {                       /* SPEC-0842: no tag, so mail notices stack */
      title = "nightwright: " + d.mail + " new message(s)";
    } else {
      title = text(d);
      opts.tag = "nightwright";
      opts.renotify = true;
    }
    e.waitUntil(self.registration.showNotification(title, opts));
  });

  self.addEventListener("notificationclick", function (e) {
    e.notification.close();
    e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true })
      .then(function (list) {
        return list.length ? list[0].focus() : self.clients.openWindow("/");
      }));
  });
})();
