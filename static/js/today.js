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

  // Only the requests of the marks: the quick search of the top bar is on this page too.
  // Told by the address, for the button is gone from the page once its row is replaced.
  function isMark(e) {
    return e.detail.requestConfig.path === "/today/mark";
  }

  // The row is replaced by the answer: the keyboard stays on the button that was pressed.
  // And a page left while marks are on their way would lose them without a word.
  var waiting = 0;
  var pressed = "";
  document.body.addEventListener("htmx:beforeSend", function (e) {
    if (!isMark(e)) return;
    waiting += 1;
    pressed = e.detail.elt.id;
  });
  document.body.addEventListener("htmx:afterRequest", function (e) {
    if (!isMark(e)) return;
    waiting -= 1;
    if (!e.detail.successful) hold(null);  // told below; the rest is for the coach to decide
    if (held && waiting === 0) {
      var rest = held;
      hold(null);
      rest.form.requestSubmit(rest.button);
    }
  });

  // "The rest present" right after quick taps: it waits for them, or those just marked
  // would count as the rest, and leaving the page would lose their marks.
  var held = null;
  function hold(next) {
    if (held && held.button) held.button.removeAttribute("aria-busy");
    held = next;
    if (held && held.button) held.button.setAttribute("aria-busy", "true");
  }
  var restForm = document.querySelector("[data-today-rest]");
  if (restForm) restForm.addEventListener("submit", function (e) {
    if (waiting === 0) return;
    e.preventDefault();
    hold({ form: restForm, button: e.submitter });
  });
  window.addEventListener("beforeunload", function (e) {
    if (waiting > 0) e.preventDefault();
  });

  // The training left today's schedule, the right was taken away, the server failed: the
  // answer is a whole page that is not shown, so say that nothing was written.
  document.body.addEventListener("htmx:responseError", function (e) {
    if (!isMark(e)) return;
    window.dispatchEvent(new CustomEvent("app:toast", { detail: { level: "error", message: rows.dataset.failed } }));
  });

  document.body.addEventListener("htmx:afterSettle", function () {
    var button = document.getElementById(pressed);
    if (button && document.activeElement === document.body) button.focus({ preventScroll: true });
    var unmarked = count("");
    document.querySelector("[data-today-present]").textContent = count("present");
    document.querySelector("[data-today-unmarked]").textContent = unmarked;
    document.querySelector("[data-today-left]").hidden = unmarked === 0;
    var rest = document.querySelector("[data-today-rest]");
    if (rest) rest.hidden = unmarked === 0;
  });
})();
