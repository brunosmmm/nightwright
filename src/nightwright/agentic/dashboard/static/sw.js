/* SPEC-0836: the service worker. A push carries only counts, a stuck flag and (SPEC-0874) an
 * absent conductor's state and times; the text is made here. It caches nothing and intercepts no
 * request. */
(function () {
  "use strict";

  /* local HH:MM, with the date when it is not today */
  function clock(iso) {
    var t = new Date(iso);
    function two(n) { return (n < 10 ? "0" : "") + n; }
    if (isNaN(t.getTime())) return "?";
    var hm = two(t.getHours()) + ":" + two(t.getMinutes());
    return t.toDateString() === new Date().toDateString() ? hm
      : t.getFullYear() + "-" + two(t.getMonth() + 1) + "-" + two(t.getDate()) + " " + hm;
  }

  function conductorText(c) {
    var words = c.state === "out_of_usage" ? "out of usage until " + clock(c.until)
      : (c.state === "not_following" ? "not watching" : "unresponsive") + " since " + clock(c.since);
    return "conductor " + words + "; " + (c.waiting || 0) + " waiting";
  }

  function text(d) {
    var parts = [];
    if (d.waiting > 0) parts.push(d.waiting + " decision(s) waiting");
    if (d.stuck) parts.push("the queue is stuck");
    if (d.conductor) parts.push(conductorText(d.conductor));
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
      if (d.conductor && !(d.waiting > 0) && !d.stuck) {          /* SPEC-0874: the only item */
        title = "nightwright: conductor absent";
        opts.body = conductorText(d.conductor);
      }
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
