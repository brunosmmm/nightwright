"use strict";
/* SPEC-0646: the header's theme picker: Auto (follow the OS), Light or Dark, remembered per
   browser. A classic script run in <head> before the stylesheet, so a stored choice is on <html>
   before the first paint. Every touch of localStorage is inside `try`: it may throw or be absent. */

(function () {
  var KEY = "nw-dashboard-theme";

  /* anything but the two stored values is Auto */
  function valid(value) { return value === "light" || value === "dark" ? value : "auto"; }

  function stored() {
    try { return valid(window.localStorage.getItem(KEY)); } catch (e) { return "auto"; }
  }

  function store(choice) {
    try {
      if (choice === "auto") window.localStorage.removeItem(KEY);
      else window.localStorage.setItem(KEY, choice);
    } catch (e) { /* the choice holds until reload */ }
  }

  var current;

  function apply(choice) {
    current = choice;
    var root = document.documentElement;
    if (choice === "auto") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", choice);
    /* the canvas painted before the stylesheet arrives follows the meta */
    var meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.setAttribute("content", choice === "auto" ? "light dark" : choice);
  }

  apply(stored());

  function show() {
    var select = document.getElementById("theme");
    if (select) select.value = current;
  }

  document.addEventListener("DOMContentLoaded", function () {
    var select = document.getElementById("theme");
    if (!select) return;
    show();
    select.addEventListener("change", function () {
      apply(valid(select.value));
      store(current);
    });
  });

  /* another tab chose, or cleared the storage (key null) */
  window.addEventListener("storage", function (event) {
    if (event.key !== KEY && event.key !== null) return;
    apply(valid(event.newValue));
    show();
  });
})();
