// The search of the top bar. Stage 2, task B owns this file.
//
// Final behaviour: the dialog searches one entity at a time (pills [data-search-scope]);
// the chosen entity is remembered in localStorage["scm-search-scope"]; the input is a
// combobox whose active row is exposed through aria-activedescendant; a failed request
// shows an error with "retry"; "nothing found" offers the same text in the other
// entities.
//
// Until task B: the quick search of athletes, moved here unchanged from static/js/app.js.
(function () {
  "use strict";

  // ---- Quick search: <dialog id="quick-search">, opened by [data-quick-search-open] or
  // Ctrl+K (Cmd+K). e.code, not e.key: the shortcut must work in a Cyrillic layout too.
  function quickSearch() { return document.getElementById("quick-search"); }
  function openQuickSearch() {
    var dlg = quickSearch();
    if (!dlg || dlg.open) return;
    dlg.showModal();
    var input = dlg.querySelector("input");
    if (input) { input.focus(); input.select(); }
  }
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-quick-search-open]")) { openQuickSearch(); return; }
    var dlg = quickSearch();
    if (!dlg || !dlg.open || e.target !== dlg) return;
    // A click on the backdrop targets the dialog too, and so does one on its padding.
    var box = dlg.getBoundingClientRect();
    var inside = e.clientX >= box.left && e.clientX <= box.right && e.clientY >= box.top && e.clientY <= box.bottom;
    if (!inside) dlg.close();
  });
  // While the user types, the list on screen belongs to the previous text: Enter must
  // not open one of those. It waits for the answer to what is typed now.
  var quickStale = false;
  var quickEnter = false;
  document.addEventListener("input", function (e) {
    if (e.target.id !== "quick-search-input") return;
    quickStale = true;
    quickEnter = false;
  });
  document.addEventListener("htmx:afterSwap", function (e) {
    if (e.target.id !== "quick-search-results") return;
    quickStale = false;
    if (!quickEnter) return;
    quickEnter = false;
    var first = e.target.querySelector("[data-quick-item]");
    if (first) first.click();
  });
  document.addEventListener("keydown", function (e) {
    var dlg = quickSearch();
    if (!dlg) return;
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.code === "KeyK") {
      e.preventDefault();
      openQuickSearch();
      return;
    }
    if (!dlg.open) return;
    if (quickStale) {
      if (e.key === "Enter" && e.target.tagName === "INPUT") { e.preventDefault(); quickEnter = true; }
      return;
    }
    var items = Array.prototype.slice.call(dlg.querySelectorAll("[data-quick-item]"));
    if (!items.length) return;
    var at = items.findIndex(function (el) { return el.classList.contains("quick-item-active"); });
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      var next = e.key === "ArrowDown" ? (at + 1) % items.length : (at - 1 + items.length) % items.length;
      items.forEach(function (el, i) { el.classList.toggle("quick-item-active", i === next); });
      items[next].scrollIntoView({ block: "nearest" });
    } else if (e.key === "Enter" && e.target.tagName === "INPUT") {
      e.preventDefault();
      items[at < 0 ? 0 : at].click();
    }
  });
})();
