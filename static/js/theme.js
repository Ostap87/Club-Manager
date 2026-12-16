// The theme. Stage 2, task A owns this file.
//
// Final behaviour: three choices ("light", "dark", "auto": as on the device) made with
// the [data-theme-choice] segments of the user menu and of the page of personal
// settings; the choice changes the page at once, goes into localStorage["scm-theme"] and
// to the account (POST /account/settings), and "auto" follows the device live.
// [data-theme-toggle] stays the hook of the contract: every page with a theme control
// (the layout, the sign-in and setup pages) carries one element with it, wherever the
// control lives, and a click on it switches between light and dark at once. Tests click
// it (tests/e2e/test_storage_cloud.py).
// static/js/theme-init.js applies the theme before the first paint.
//
// Until task A: the two-state toggle, moved here unchanged from static/js/app.js.
(function () {
  "use strict";

  // ---- Theme toggle ------------------------------------------------------------------
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-theme-toggle]");
    if (!btn) return;
    var dark = !document.documentElement.classList.contains("dark");
    document.documentElement.classList.toggle("dark", dark);
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = dark ? meta.dataset.dark : meta.dataset.light;
    try { localStorage.setItem("scm-theme", dark ? "dark" : "light"); } catch (err) { /* ignore */ }
  });
})();
