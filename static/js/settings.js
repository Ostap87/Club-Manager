// The settings pages (settings.md, task A): the page select under 768 px opens the page it
// names; the rows of sections and pages keep the current item in view and fade their cut edge.
(function () {
  "use strict";

  function fade(row) {
    var max = row.scrollWidth - row.clientWidth;
    var left = row.scrollLeft > 1;
    var right = row.scrollLeft < max - 1;
    var state = left && right ? "both" : left ? "start" : right ? "end" : "";
    if (state) row.dataset.overflow = state;
    else delete row.dataset.overflow;
  }

  // The 24 px fade at a cut edge plus a little air: the current item stays clear of it.
  var CLEAR = 32;

  // Scrolls the row itself, never the page, so the current item is wholly visible and out
  // of the fade. The row snaps only once the user scrolls it (data-snap), so a snap point
  // cannot pull the item back under the edge after load.
  function showActive(row) {
    var item = row.querySelector("[aria-current]");
    if (!item || row.scrollWidth <= row.clientWidth) return;
    var box = row.getBoundingClientRect();
    var r = item.getBoundingClientRect();
    var left = r.left - box.left + row.scrollLeft;
    var target = row.scrollLeft;
    if (r.right > box.right - CLEAR) target = left + r.width - row.clientWidth + CLEAR;
    if (left - target < CLEAR) target = left - CLEAR;
    row.scrollLeft = Math.max(0, Math.min(target, row.scrollWidth - row.clientWidth));
    fade(row);
  }

  function snapOnUse(row) {
    function on() { row.dataset.snap = ""; }
    ["pointerdown", "wheel", "touchstart", "keydown"].forEach(function (type) {
      row.addEventListener(type, on, { passive: true, once: true });
    });
  }

  function init() {
    var rows = document.querySelectorAll("[data-settings-row]");
    rows.forEach(function (row) {
      showActive(row);
      fade(row);
      snapOnUse(row);
      row.addEventListener("scroll", function () { fade(row); }, { passive: true });
      window.addEventListener("resize", function () { fade(row); });
    });
    // Widths change once the web font arrives: place the current item again.
    function again() { rows.forEach(function (row) { if (!("snap" in row.dataset)) showActive(row); }); }
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(again);
    window.addEventListener("load", again);
    // Back from the next page (bfcache, a restored form) would show the page just left:
    // the select names the page it was rendered for again.
    window.addEventListener("pageshow", function () {
      document.querySelectorAll("[data-settings-select]").forEach(function (select) {
        var options = Array.prototype.slice.call(select.options);
        var current = options.filter(function (o) { return o.defaultSelected; })[0] || options[0];
        if (current) select.value = current.value;
      });
    });
    document.querySelectorAll("[data-settings-select]").forEach(function (select) {
      select.addEventListener("change", function () {
        var option = select.options[select.selectedIndex];
        var href = option && option.dataset.href;
        if (href) window.location.href = href;
      });
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
