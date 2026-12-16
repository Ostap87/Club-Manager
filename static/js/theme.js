// The theme: "light", "dark" or "auto" (as on the device).
//
// The [data-theme-choice] controls choose it: the segments of the user menu (buttons)
// and the radios of the page of personal settings. The choice changes the page at once,
// goes into localStorage["scm-theme"] and to the account: the menu's buttons send
// POST /account/settings themselves (a failure is ignored: this device keeps the
// choice), the radios are in a form that htmx sends. In "auto" the page follows the
// device live.
// [data-theme-toggle] is the hook of the contract: every page with a theme control (the
// layout, the sign-in and setup pages) carries one element with it, and a click on it,
// also one made by a script, switches between light and dark at once. Tests click it
// (tests/e2e/test_storage_cloud.py).
// static/js/theme-init.js applies the theme before the first paint.
(function () {
  "use strict";

  var root = document.documentElement;
  var media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function current() {
    var choice = root.getAttribute("data-theme-choice");
    return choice === "light" || choice === "dark" ? choice : "auto";
  }

  function apply(choice) {
    var dark = choice === "dark" || (choice === "auto" && !!media && media.matches);
    root.setAttribute("data-theme-choice", choice);
    root.classList.toggle("dark", dark);
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = dark ? meta.dataset.dark : meta.dataset.light;
    document.querySelectorAll("[data-theme-choice]").forEach(function (el) {
      var on = el.dataset.themeChoice === choice;
      if (el.tagName === "INPUT") { el.checked = on; return; }
      el.setAttribute("aria-checked", on ? "true" : "false");
      el.classList.toggle("segmented-active", on);
    });
  }

  function remember(choice) {
    try { localStorage.setItem("scm-theme", choice); } catch (err) { /* private mode */ }
  }

  function token() {
    try {
      return JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-CSRF-Token"] || "";
    } catch (err) { return ""; }
  }

  // Only a signed-in page (it has the user menu) keeps the choice with the account.
  function save(choice) {
    if (!document.getElementById("user-menu-btn") || !window.fetch) return;
    var body = new URLSearchParams();
    body.set("theme", choice);
    fetch("/account/settings", {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRF-Token": token(), "HX-Request": "true" },
      body: body,
    }).catch(function () { /* ignored: this device keeps the choice */ });
  }

  function choose(choice, send) {
    apply(choice);
    remember(choice);
    if (send) save(choice);
  }

  document.addEventListener("click", function (e) {
    var segment = e.target.closest("button[data-theme-choice]");
    if (segment) { choose(segment.dataset.themeChoice, true); return; }
    if (e.target.closest("[data-theme-toggle]")) {
      choose(root.classList.contains("dark") ? "light" : "dark", true);
    }
  });

  // The radios of the settings page: their form saves the choice.
  document.addEventListener("change", function (e) {
    var radio = e.target.closest("input[data-theme-choice]");
    if (radio && radio.checked) choose(radio.value, false);
  });

  if (media) {
    var follow = function () { if (current() === "auto") apply("auto"); };
    if (media.addEventListener) media.addEventListener("change", follow);
    else if (media.addListener) media.addListener(follow);
  }

  // The controls drawn by the server show the saved choice; this device may hold another.
  apply(current());
  document.addEventListener("htmx:load", function () { apply(current()); });
})();