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

  // Scrolls the row itself, never the page, so the current item is visible.
  function showActive(row) {
    var item = row.querySelector("[aria-current]");
    if (!item || row.scrollWidth <= row.clientWidth) return;
    var box = row.getBoundingClientRect();
    var r = item.getBoundingClientRect();
    if (r.left < box.left) row.scrollLeft -= box.left - r.left + 24;
    else if (r.right > box.right) row.scrollLeft += r.right - box.right + 24;
  }

  function init() {
    document.querySelectorAll("[data-settings-row]").forEach(function (row) {
      showActive(row);
      fade(row);
      row.addEventListener("scroll", function () { fade(row); }, { passive: true });
      window.addEventListener("resize", function () { fade(row); });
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
