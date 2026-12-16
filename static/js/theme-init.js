// Applied before the first paint (loaded synchronously in <head>) to avoid a theme flash.
// The choice: the one saved with the account (<html data-theme>, mirrored into the
// browser's storage), then what the browser's storage holds, then "auto" (as on the
// device). static/js/theme.js keeps "auto" in step with the device afterwards.
(function () {
  var root = document.documentElement;
  var choice = root.getAttribute("data-theme") || "";
  try {
    if (choice) localStorage.setItem("scm-theme", choice);
    else choice = localStorage.getItem("scm-theme") || "";
  } catch (e) { /* storage unavailable: the saved choice or "auto" */ }
  if (choice !== "light" && choice !== "dark") choice = "auto";
  var dark = choice === "dark";
  if (choice === "auto") {
    try { dark = window.matchMedia("(prefers-color-scheme: dark)").matches; } catch (e) { dark = false; }
  }
  root.setAttribute("data-theme-choice", choice);
  root.classList.toggle("dark", dark);
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.content = dark ? meta.dataset.dark : meta.dataset.light;
})();