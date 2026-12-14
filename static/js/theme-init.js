// Applied before first paint (loaded synchronously in <head>) to avoid a theme flash.
(function () {
  try {
    var stored = localStorage.getItem("scm-theme");
    var dark = stored ? stored === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.classList.toggle("dark", dark);
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = dark ? meta.dataset.dark : meta.dataset.light;
  } catch (e) { /* storage unavailable: keep default */ }
})();
