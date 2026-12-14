// The application on a home screen: registers the service worker and offers to install.
//
// The offer is the card [data-install] of the layout. It opens by itself once on a phone
// (until it is closed) and from the "install" entry of the menu at any time. What it says
// depends on the browser:
//   prompt   the browser can install by itself (Chrome, Edge over HTTPS): a button;
//   ios      Safari on an iPhone or iPad: where "Add to Home Screen" is;
//   android  Android without HTTPS: where the browser's own menu entry is.
(function () {
  "use strict";

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(function () {
        /* not available (private window, old browser): the application works without it */
      });
    });
  }

  var KEY = "scm-install-closed";
  var ua = navigator.userAgent || "";
  var ios = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  var android = /Android/i.test(ua);
  var installed = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  var deferred = null; // the browser's own install prompt, when it offered one
  var kind = "";

  function closed() {
    try { return localStorage.getItem(KEY) === "1"; } catch (e) { return false; }
  }
  function remember() {
    try { localStorage.setItem(KEY, "1"); } catch (e) { /* ignore */ }
  }

  function card() { return document.querySelector("[data-install]"); }

  function setKind(value) {
    kind = value;
    document.querySelectorAll("[data-install-open]").forEach(function (el) { el.hidden = !kind; });
    var box = card();
    if (!box) return;
    box.querySelectorAll("[data-install-text]").forEach(function (el) {
      el.hidden = el.dataset.installText !== kind;
    });
    var go = box.querySelector("[data-install-go]");
    if (go) go.hidden = kind !== "prompt";
    if (!kind) box.hidden = true;
  }

  function show() {
    var box = card();
    if (box && kind) box.hidden = false;
  }

  // By itself: on a phone or tablet only, once, and not on top of a guided tour.
  function offer() {
    if (!kind || closed()) return;
    if (!window.matchMedia("(pointer: coarse)").matches) return;
    var tour = document.getElementById("tour");
    if (tour && tour.dataset.tourAuto) return;
    show();
  }

  window.addEventListener("beforeinstallprompt", function (e) {
    e.preventDefault();
    deferred = e;
    setKind("prompt");
    offer();
  });
  window.addEventListener("appinstalled", function () {
    deferred = null;
    remember();
    setKind("");
  });

  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-install-open]")) { show(); return; }
    if (e.target.closest("[data-install-close]")) {
      remember();
      var box = card();
      if (box) box.hidden = true;
      return;
    }
    if (e.target.closest("[data-install-go]") && deferred) {
      var prompt = deferred;
      deferred = null;
      prompt.prompt();
      prompt.userChoice.then(function () {
        // Installed or refused: the card does not come back by itself. The browser may
        // have offered again meanwhile (the menu entry then stays); if not, there is
        // nothing to show.
        remember();
        if (deferred) { var box = card(); if (box) box.hidden = true; }
        else setKind("");
      }).catch(function () { /* ignore */ });
    }
  });

  document.addEventListener("DOMContentLoaded", function () {
    if (installed || kind) return;
    if (ios) setKind("ios");
    else if (android && !window.isSecureContext) setKind("android");
    offer();
  });
})();
