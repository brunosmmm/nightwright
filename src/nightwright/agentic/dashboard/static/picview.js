/* SPEC-1005: a stored picture's thumbnail opens a popup on the same page. `open` shows one entry's
   pictures in a modal <dialog> that hangs from body, outside every part a refresh redraws, and adds
   one history entry so that going back closes it. Text goes in through textContent; styling is by
   class (app.css). */
(function () {
  "use strict";

  var LOAD_ERROR = "The picture could not be loaded";
  var shown = null;            /* the open popup */
  var pending = false;         /* closed, and our history.back() has not arrived yet */

  /* where a picture of natW x natH is drawn in a stage of stageW x stageH: scaled to fit with its
     shape kept, and centered. null when there is nothing to draw. */
  function drawnRect(stageW, stageH, natW, natH) {
    if (!(stageW > 0 && stageH > 0 && natW > 0 && natH > 0)) return null;
    var scale = Math.min(stageW / natW, stageH / natH);
    var width = natW * scale, height = natH * scale;
    return { left: (stageW - width) / 2, top: (stageH - height) / 2, width: width, height: height };
  }

  /* the full-size scroll that puts the point (x, y) of a fitted picture in the stage's middle */
  function fullScroll(rect, x, y, stageW, stageH, natW, natH) {
    return { left: Math.max(0, (x - rect.left) / rect.width * natW - stageW / 2),
             top: Math.max(0, (y - rect.top) / rect.height * natH - stageH / 2) };
  }

  /* `pictures`: [{url, caption, role}]; `opener`: the thumbnail link */
  function open(doc, pictures, index, opener) {
    if (shown || pending || !pictures.length) return;
    var win = doc.defaultView, history = win.history, root = doc.documentElement;
    var several = pictures.length > 1, at = index, full = false, img = null;
    var key = opener ? opener.nwKey : undefined;     /* read now: a redraw may replace the node */

    function el(tag, cls, text) {
      var e = doc.createElement(tag);
      if (cls) cls.split(" ").forEach(function (c) { e.classList.add(c); });
      if (text !== undefined) e.textContent = String(text);
      return e;
    }
    function button(cls, text, fn) {
      var b = el("button", "picview-btn " + cls, text);
      b.type = "button";
      b.addEventListener("click", fn);
      return b;
    }

    var dialog = el("dialog", "picview"), top = el("div", "picview-top"), stage = el("div", "picview-stage");
    var foot = el("div", "picview-foot"), count = el("span", "picview-count"), caption = el("div", "picview-caption");
    var prev = several ? button("picview-prev", "Previous", function () { step(-1); }) : null;
    var next = several ? button("picview-next", "Next", function () { step(1); }) : null;
    dialog.setAttribute("tabindex", "-1");           /* a click on a bar leaves the focus inside */
    dialog.setAttribute("aria-label", "Picture");
    stage.setAttribute("tabindex", "-1");
    top.appendChild(count);
    top.appendChild(button("picview-close", "Close", function () { close(); }));
    if (prev) foot.appendChild(prev);
    foot.appendChild(caption);
    if (next) foot.appendChild(next);
    dialog.appendChild(top);
    dialog.appendChild(stage);
    dialog.appendChild(foot);

    function fit() {
      full = false;
      dialog.classList.remove("is-full");
      stage.scrollLeft = 0;
      stage.scrollTop = 0;
    }

    function show() {
      var p = pictures[at], mine = el("img");
      fit();
      mine.alt = p.caption || p.role || "";
      mine.draggable = false;
      mine.addEventListener("error", function () {
        if (img !== mine) return;
        img = null;
        fit();
        stage.replaceChildren(el("p", "picview-error", LOAD_ERROR));
      });
      mine.src = p.url;
      img = mine;
      stage.replaceChildren(mine);
      caption.textContent = [p.caption, p.role].filter(Boolean).join(" · ");
      if (!several) return;
      count.textContent = "Picture " + (at + 1) + " of " + pictures.length;
      prev.setAttribute("aria-disabled", at === 0 ? "true" : "false");
      next.setAttribute("aria-disabled", at === pictures.length - 1 ? "true" : "false");
    }

    function step(by) {
      if (at + by < 0 || at + by >= pictures.length) return;
      at += by;
      show();
    }

    function onStage(ev) {
      if (full) {
        if (ev.target === img) fit();
        return;
      }
      var box = stage.getBoundingClientRect();
      var w = box.right - box.left, h = box.bottom - box.top;
      var x = ev.clientX - box.left, y = ev.clientY - box.top;
      var r = img ? drawnRect(w, h, img.naturalWidth, img.naturalHeight) : null;
      if (!r || x < r.left || x > r.left + r.width || y < r.top || y > r.top + r.height) return close();
      full = true;
      dialog.classList.add("is-full");
      var to = fullScroll(r, x, y, w, h, img.naturalWidth, img.naturalHeight);
      stage.scrollLeft = to.left;
      stage.scrollTop = to.top;
      stage.focus({ preventScroll: true });          /* the arrows scroll the picture */
    }

    stage.addEventListener("click", onStage);
    dialog.addEventListener("click", function (ev) {
      ev.stopPropagation();
      if (ev.target !== dialog) return;              /* the backdrop's clicks are the dialog's */
      var r = dialog.getBoundingClientRect();
      if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) close();
    });
    dialog.addEventListener("keydown", function (ev) {
      ev.stopPropagation();
      var modified = ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey;     /* Alt+Left goes back */
      if (ev.key === "Escape") {
        ev.preventDefault();
        close();
      } else if (!full && !modified && (ev.key === "ArrowLeft" || ev.key === "ArrowRight")) {
        ev.preventDefault();
        step(ev.key === "ArrowLeft" ? -1 : 1);
      }
    });
    dialog.addEventListener("cancel", function (ev) { ev.preventDefault(); close(); });
    dialog.addEventListener("close", function () { close(); });

    var restoration = history.scrollRestoration;

    function onPop() {
      if (shown === mineState) hide();               /* the reader went back */
      else if (!pending) return;
      pending = false;
      win.removeEventListener("popstate", onPop);
      history.scrollRestoration = restoration;
    }

    /* takes the popup off the page and gives the thumbnail the focus */
    function hide() {
      shown = null;
      if (dialog.open) dialog.close();
      doc.body.removeChild(dialog);
      root.classList.remove("picview-open");
      root.classList.remove("picview-gutter");
      var to = opener && opener.isConnected ? opener : key === undefined ? null :
        Array.prototype.filter.call(doc.querySelectorAll("a.pane-pic"), function (a) { return a.nwKey === key; })[0];
      if (to) to.focus({ preventScroll: true });
    }

    /* the reader closed it: our history entry is taken away */
    function close() {
      if (shown !== mineState) return;
      pending = true;
      hide();
      history.back();
    }

    var mineState = {};
    show();
    history.scrollRestoration = "manual";            /* before the push: both entries keep it */
    history.pushState({ nwPicView: true }, "");
    win.addEventListener("popstate", onPop);
    /* a gutter only where a scrollbar shows now, so a page without one does not shift */
    if (win.innerWidth > root.clientWidth) root.classList.add("picview-gutter");
    root.classList.add("picview-open");
    doc.body.appendChild(dialog);
    shown = mineState;
    dialog.showModal();
  }

  var api = { open: open, drawnRect: drawnRect, fullScroll: fullScroll };
  if (typeof window !== "undefined") window.nwPicView = api;
  else module.exports = api;
})();
