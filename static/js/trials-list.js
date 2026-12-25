// «Пробні заняття» (trials/list.html): the numbers of the period come anew with the list. On
// a phone they stay as they were: one line, or opened.
(function () {
  "use strict";

  var open = false;

  function stats() { return document.querySelector("#results [data-trial-stats]"); }
  function ours(e) { return !!e.detail && !!e.detail.target && e.detail.target.id === "results"; }

  document.addEventListener("htmx:beforeSwap", function (e) {
    if (ours(e) && stats()) open = stats().open;
  });

  document.addEventListener("htmx:afterSwap", function (e) {
    if (ours(e) && stats() && window.matchMedia("(max-width: 639px)").matches) stats().open = open;
  });
})();
