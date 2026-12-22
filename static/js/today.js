// The coach's page of one training (app/modules/today/templates/today/training.html).
//
// The answers to several quick taps may come in any order, so the numbers are not taken
// from them: they are counted from the rows on the screen after each one.
(function () {
  "use strict";

  var rows = document.getElementById("today-rows");
  if (!rows) return;

  function count(status) {
    return rows.querySelectorAll('[data-today-row][data-status="' + status + '"]').length;
  }

  document.body.addEventListener("htmx:afterSettle", function () {
    var unmarked = count("");
    document.querySelector("[data-today-present]").textContent = count("present");
    document.querySelector("[data-today-unmarked]").textContent = unmarked;
    document.querySelector("[data-today-left]").hidden = unmarked === 0;
    var rest = document.querySelector("[data-today-rest]");
    if (rest) rest.hidden = unmarked === 0;
  });
})();
