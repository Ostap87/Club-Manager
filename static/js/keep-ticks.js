// Choosing people for a group (groups/group.html) or a team (teams/team.html): the search
// asks the server for the names and replaces the box marked data-keep-ticks. Whoever is
// ticked in it stays ticked and in the form, found by the next search or not.
(function () {
  "use strict";

  var ticked = [];

  function box(e) {
    var target = e.detail && e.detail.target;
    var found = target && target.id && document.getElementById(target.id);
    return found && found.hasAttribute("data-keep-ticks") ? found : null;
  }

  document.addEventListener("htmx:beforeSwap", function (e) {
    if (!box(e) || !e.detail.shouldSwap) return;
    ticked = Array.from(box(e).querySelectorAll("[data-candidates] input:checked"), function (c) {
      return c.closest("li");
    });
  });

  document.addEventListener("htmx:afterSwap", function (e) {
    var list = box(e) && box(e).querySelector("[data-candidates]");
    if (!list) return;
    ticked.reverse().forEach(function (row) {
      var id = row.querySelector("input").value;
      var found = Array.from(list.querySelectorAll("input")).find(function (c) { return c.value === id; });
      if (found) row = found.closest("li");
      row.querySelector("input").checked = true;
      list.prepend(row);
    });
    ticked = [];
    // The number on the button counts them again.
    if (list.querySelector("input")) list.querySelector("input").dispatchEvent(new Event("change", { bubbles: true }));
  });

  // Enter in the search line of a group would send the form: add the ticked ones too early.
  document.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && e.target.id === "candidates-q") e.preventDefault();
  });
})();
