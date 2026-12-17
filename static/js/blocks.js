// The athlete profile: its blocks and its tab bar (athletes/_block.html, profile.html).
//
// Blocks are <details data-block="key">. The state the user picks by clicking a head (or
// Enter / Space on it) is remembered in this browser per key, for every athlete:
// localStorage["scm-block:<key>"] = "1" (open) or "0" (closed). Under 640 px every block
// starts closed except the first one of each tab; a remembered choice wins. The block
// holding the address fragment (after a save) is opened without changing the remembered
// choice. Printing opens every block and puts them back afterwards.
//
// The tab bar [data-tabs] (switching and its memory live in app.js) also moves with
// ArrowLeft, ArrowRight, Home and End, keeps the active tab in view and fades its cut edge.
(function () {
  "use strict";

  var NARROW = "(max-width: 639px)";

  function storeKey(key) { return "scm-block:" + key; }
  function remembered(key) {
    try { return localStorage.getItem(storeKey(key)); } catch (err) { return null; }
  }
  function remember(key, open) {
    try { localStorage.setItem(storeKey(key), open ? "1" : "0"); } catch (err) { /* ignore */ }
  }
  function blocks() { return document.querySelectorAll("details[data-block]"); }

  function firstOfEachTab() {
    var first = [];
    var panels = document.querySelectorAll("[data-tab-panel]");
    if (!panels.length) panels = [document];
    Array.prototype.forEach.call(panels, function (panel) {
      var d = panel.querySelector("details[data-block]");
      if (d) first.push(d);
    });
    return first;
  }

  function blockOfHash() {
    var id = "";
    try { id = decodeURIComponent(location.hash.slice(1)); } catch (err) { return null; }
    if (!id) return null;
    var target = document.getElementById(id);
    if (!target) return null;
    return { target: target, block: target.closest("details[data-block]") };
  }

  function openHash() {
    var hit = blockOfHash();
    if (!hit || !hit.block) return;
    var wasOpen = hit.block.open;
    hit.block.open = true;
    if (!wasOpen) hit.target.scrollIntoView();
  }

  function init() {
    var first = window.matchMedia(NARROW).matches ? firstOfEachTab() : null;
    blocks().forEach(function (d) {
      var saved = remembered(d.dataset.block);
      if (saved === "1") d.open = true;
      else if (saved === "0") d.open = false;
      else if (first) d.open = first.indexOf(d) >= 0 && d.dataset.blockDefault !== "0";
    });
    openHash();
  }

  // A click on the head (the keyboard's Enter and Space click it too) is the user's choice;
  // the state after it is the opposite of the state now.
  document.addEventListener("click", function (e) {
    var head = e.target.closest("details[data-block] > summary");
    if (!head) return;
    var d = head.parentElement;
    setTimeout(function () { if (!e.defaultPrevented) remember(d.dataset.block, d.open); }, 0);
  });

  var beforePrint = null;
  window.addEventListener("beforeprint", function () {
    beforePrint = [];
    blocks().forEach(function (d) {
      beforePrint.push([d, d.open]);
      d.open = true;
    });
  });
  window.addEventListener("afterprint", function () {
    if (!beforePrint) return;
    beforePrint.forEach(function (pair) { pair[0].open = pair[1]; });
    beforePrint = null;
  });

  // ---- Tab bar ------------------------------------------------------------------------
  function tabBar() { return document.querySelector("[data-tabs]"); }
  function tabs(bar) { return Array.prototype.slice.call(bar.querySelectorAll("[data-tab]")); }

  function fade(bar) {
    var max = bar.scrollWidth - bar.clientWidth;
    var left = bar.scrollLeft > 1;
    var right = bar.scrollLeft < max - 1;
    var state = left && right ? "both" : left ? "start" : right ? "end" : "";
    if (state) bar.dataset.overflow = state;
    else delete bar.dataset.overflow;
  }

  function showActive(bar) {
    var btn = bar.querySelector(".tab-active");
    if (!btn) return;
    var box = bar.getBoundingClientRect();
    var r = btn.getBoundingClientRect();
    if (r.left < box.left) bar.scrollLeft -= box.left - r.left + 16;
    else if (r.right > box.right) bar.scrollLeft += r.right - box.right + 16;
    fade(bar);
  }

  document.addEventListener("keydown", function (e) {
    var btn = e.target.closest && e.target.closest("[data-tab]");
    var bar = btn && btn.closest("[data-tabs]");
    if (!bar) return;
    var all = tabs(bar);
    var i = all.indexOf(btn);
    var next = null;
    if (e.key === "ArrowRight") next = all[(i + 1) % all.length];
    else if (e.key === "ArrowLeft") next = all[(i - 1 + all.length) % all.length];
    else if (e.key === "Home") next = all[0];
    else if (e.key === "End") next = all[all.length - 1];
    if (!next) return;
    e.preventDefault();
    next.focus();
    next.click();
  });

  document.addEventListener("click", function (e) {
    var bar = e.target.closest("[data-tabs]");
    if (bar && e.target.closest("[data-tab]")) setTimeout(function () { showActive(bar); }, 0);
  });

  document.addEventListener("DOMContentLoaded", function () {
    init();
    var bar = tabBar();
    if (!bar) return;
    bar.addEventListener("scroll", function () { fade(bar); }, { passive: true });
    window.addEventListener("resize", function () { fade(bar); });
    showActive(bar);
  });
  window.addEventListener("hashchange", function () {
    openHash();
    var bar = tabBar();
    if (bar) showActive(bar);
  });
})();