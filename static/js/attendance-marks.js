// The marking sheet (app/modules/attendance/templates/attendance/sheet.html): today's
// training and any other day's.
//
// The answers to several quick taps may come in any order, so the numbers are not taken
// from them: they are counted from the rows on the screen after each one.
(function () {
  "use strict";

  var rows = document.getElementById("att-rows");
  if (!rows) return;
  var sheet = rows.closest("[data-sheet]");
  var restBox = sheet.querySelector("[data-sheet-rest]");

  function each(selector, fn) {
    Array.prototype.forEach.call(rows.querySelectorAll(selector), fn);
  }
  function count(status) {
    return rows.querySelectorAll('[data-row][data-status="' + status + '"]').length;
  }

  // "Mark also those who are present on another sheet of the day": the coach's yes.
  function twice() {
    var box = restBox && restBox.querySelector("[data-rest-twice]");
    return !!(box && box.checked);
  }
  // Does "the rest present" leave this unmarked row alone?
  function kept(row) {
    return !!row.dataset.held && !(row.dataset.held === "elsewhere" && twice());
  }

  function recount() {
    var unmarked = count("");
    sheet.querySelector("[data-count-present]").textContent = count("present");
    sheet.querySelector("[data-count-unmarked]").textContent = unmarked;
    // Whoever left the group goes from the list with the mark.
    sheet.querySelector("[data-count-all]").textContent = rows.querySelectorAll("[data-row]").length;
    sheet.querySelector("[data-count-left]").hidden = unmarked === 0;
    if (restBox) {
      restBox.hidden = unmarked === 0;
      // Nobody left whom "the rest present" would mark: only those it does not decide about.
      var rest = 0;
      each('[data-row][data-status=""]', function (row) { if (!kept(row)) rest += 1; });
      restBox.querySelector('[data-rest="present"]').hidden = rest === 0;
      var ask = restBox.querySelector("[data-rest-ask]");
      if (ask) ask.hidden = !rows.querySelector('[data-row][data-status=""][data-held="elsewhere"]');
      // The names left for the coach go one by one as they are marked, and come back.
      var left = restBox.querySelector("[data-marks-left]");
      if (left) {
        var some = false;
        var resting = false;
        Array.prototype.forEach.call(left.querySelectorAll("[data-left]"), function (li) {
          var row = document.getElementById("a-" + li.dataset.left);
          li.hidden = !row || row.dataset.status !== "" || !kept(row);
          some = some || !li.hidden;
          resting = resting || (!li.hidden && li.hasAttribute("data-left-training"));
        });
        left.hidden = !some;
        left.querySelector("[data-left-some]").hidden = rest === 0;
        left.querySelector("[data-left-only]").hidden = rest > 0;
        left.querySelector("[data-left-excused]").hidden = !resting;
      }
    }
    var note = document.querySelector("[data-sheet-note]");
    if (note && unmarked < rows.children.length) note.hidden = false;
  }

  if (restBox) restBox.addEventListener("change", function (e) {
    if (e.target.matches("[data-rest-twice]")) recount();
  });

  // ---- the search box of a long list ----------------------------------------------------
  var box = document.getElementById("att-q");
  function words() {
    if (!box) return [];
    return box.value.toLowerCase().replace(/[\u2019\u02bc\u0060]/g, "'").split(/\s+/).filter(Boolean);
  }
  function filter() {
    var asked = words();
    each("[data-row]", function (row) {
      row.hidden = !asked.every(function (w) { return row.dataset.name.indexOf(w) >= 0; });
    });
  }
  if (box) {
    box.addEventListener("input", filter);
    box.addEventListener("keydown", function (e) { if (e.key === "Enter") e.preventDefault(); });
  }

  // ---- a sheet sent as a whole: the buttons choose, the form keeps the choice -------------
  if (sheet.hasAttribute("data-batch")) {
    var dirty = false;
    var set = function (row, status) {
      row.dataset.status = status;
      row.querySelector("[data-mark-value]").value = status;
      Array.prototype.forEach.call(row.querySelectorAll("[data-mark]"), function (b) {
        b.setAttribute("aria-pressed", String(b.dataset.mark === status));
      });
      var none = row.querySelector("[data-row-unmarked]");
      if (none) none.hidden = status !== "";
      dirty = true;
      sheet.querySelector("[data-unsaved]").hidden = false;
      recount();
    };
    each("[data-row]", function (row) { row.dataset.saved = row.dataset.status; });
    sheet.addEventListener("click", function (e) {
      var mark = e.target.closest("[data-mark]");
      if (mark) {
        var row = mark.closest("[data-row]");
        // Pressed again: back to what is recorded.
        set(row, row.dataset.status === mark.dataset.mark ? row.dataset.saved : mark.dataset.mark);
        return;
      }
      var rest = e.target.closest("[data-rest]");
      if (!rest) return;
      each('[data-row][data-status=""]', function (row) {
        // As MarkingService.mark_rest does it.
        var status = rest.dataset.rest;
        if (row.dataset.held === "notice") return;
        if (row.dataset.held === "training") {
          if (status === "present") return;
          status = "excused";
        }
        if (status === "present" && kept(row)) return;  // present elsewhere, not confirmed
        set(row, status);
      });
    });
    sheet.addEventListener("input", function (e) {
      if (e.target.name !== "note") return;
      dirty = true;
      sheet.querySelector("[data-unsaved]").hidden = false;
    });
    sheet.addEventListener("submit", function () { dirty = false; });
    window.addEventListener("beforeunload", function (e) { if (dirty) e.preventDefault(); });
    return;
  }

  // ---- a tap is saved at once -----------------------------------------------------------
  // Only the requests of the marks: the quick search of the top bar is on this page too.
  // Told by the address, for the button is gone from the page once its row is replaced.
  function isMark(e) {
    return e.detail.requestConfig.path === rows.dataset.markUrl;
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
  if (restBox) restBox.addEventListener("submit", function (e) {
    if (waiting === 0) return;
    e.preventDefault();
    hold({ form: restBox, button: e.submitter });
  });
  window.addEventListener("beforeunload", function (e) {
    if (waiting > 0) e.preventDefault();
  });

  // The training left the schedule, the right was taken away, the server failed: the
  // answer is a whole page that is not shown, so say that nothing was written.
  document.body.addEventListener("htmx:responseError", function (e) {
    if (!isMark(e)) return;
    window.dispatchEvent(new CustomEvent("app:toast", { detail: { level: "error", message: rows.dataset.failed } }));
  });

  document.body.addEventListener("htmx:afterSettle", function () {
    var button = document.getElementById(pressed);
    if (button && document.activeElement === document.body) button.focus({ preventScroll: true });
    if (box && box.value) filter();
    recount();
  });
  // A row that only goes (who left the group) settles nothing, so there is no such event.
  new MutationObserver(recount).observe(rows, { childList: true });
})();
