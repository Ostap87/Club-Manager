// «Додати спортсменів» of a group (groups/group.html): the search asks the server for the
// names (groups/_candidates.html), and whoever is ticked stays ticked and in the form,
// found by the next search or not.
(function () {
  "use strict";

  var SEARCH = "candidates-q";
  var ticked = [];

  function box() { return document.getElementById("candidates"); }

  function ours(e) {
    return !!e.detail && !!e.detail.target && e.detail.target.id === "candidates";
  }

  document.addEventListener("htmx:beforeSwap", function (e) {
    if (!ours(e) || !e.detail.shouldSwap) return;
    ticked = Array.from(box().querySelectorAll("input[name=athlete_id]:checked"), function (c) {
      return c.closest("li");
    });
  });

  document.addEventListener("htmx:afterSwap", function (e) {
    var list = box() && box().querySelector("[data-candidates]");
    if (!ours(e) || !list) return;
    ticked.reverse().forEach(function (row) {
      var id = row.querySelector("input").value;
      var found = Array.from(list.querySelectorAll("input")).find(function (c) { return c.value === id; });
      if (found) row = found.closest("li");
      row.querySelector("input").checked = true;
      list.prepend(row);
    });
    ticked = [];
  });

  // Enter in the search line would send the form: add the ticked ones too early.
  document.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && e.target.id === SEARCH) e.preventDefault();
  });
})();
