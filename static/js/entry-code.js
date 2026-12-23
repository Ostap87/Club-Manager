// The code for the entrance in the personal cabinet
// (app/modules/portal/templates/portal/_entry_code.html): opens it, asks the server whether
// it has been read, says what came of it and folds it.
(function () {
  "use strict";

  var dialog = document.querySelector("[data-entry-code]");
  if (!dialog || !dialog.showModal) return;

  var EVERY = 1500;            // ms between two questions
  var ASK_FOR = 5 * 60 * 1000; // a phone left with the code open stops asking
  var FOLD_AFTER = 2500;       // long enough to read "Marked"

  var result = dialog.querySelector("[data-entry-code-result]");
  var hint = dialog.querySelector("[data-entry-code-hint]");
  var since = 0;       // scans after this moment are news
  var openedAt = 0;
  var round = 0;       // an answer to an earlier opening is not looked at
  var asking = null;
  var folding = null;
  var lock = null;

  function all(name) { return Array.from(dialog.querySelectorAll("[" + name + "]")); }

  function pick(id) {
    var panes = all("data-entry-code-pane");
    if (!panes.some(function (p) { return p.dataset.entryCodePane === id; })) return false;
    panes.forEach(function (p) { p.hidden = p.dataset.entryCodePane !== id; });
    all("data-entry-code-tab").forEach(function (t) {
      var on = t.dataset.entryCodeTab === id;
      t.classList.toggle("tab-active", on);
      t.setAttribute("aria-pressed", String(on));
    });
    return true;
  }

  // The child chosen on the pages of the cabinet (app/modules/portal/pages.py).
  function lastChild() {
    var m = document.cookie.match(/(?:^|; )scm_child=([^;]*)/);
    return m ? decodeURIComponent(m[1]) : "";
  }

  function clear() {
    result.hidden = true;
    hint.hidden = false;
    delete dialog.dataset.tone;
  }

  // The screen must not go dark in the queue. Not every browser can; then it is as before.
  function stayAwake() {
    if (!navigator.wakeLock || document.hidden) return;
    var mine = round;
    navigator.wakeLock.request("screen").then(function (l) {
      if (dialog.open && mine === round) lock = l; else l.release();
    }).catch(function () {});
  }

  function open(id) {
    if (dialog.open) return;
    round += 1;
    clear();
    [id, new URLSearchParams(location.search).get("a"), lastChild()].some(pick);
    dialog.showModal();
    dialog.scrollTop = 0; // the focus on "Close" must not scroll the code away
    since = openedAt = Date.now();
    stayAwake();
    later();
  }

  function later() {
    clearTimeout(asking);
    if (dialog.open && Date.now() - openedAt < ASK_FOR) asking = setTimeout(ask, EVERY);
  }

  function ask() {
    if (document.hidden) { later(); return; }
    var mine = round;
    fetch(dialog.dataset.scans, { headers: { Accept: "application/json" }, redirect: "error" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (mine !== round || !dialog.open) return;
        var now = Date.now();
        var news = ((data && data.scans) || []).filter(function (s) { return s.age * 1000 < now - since; });
        news.sort(function (a, b) { return a.age - b.age; });
        if (news.length) { since = now; tell(news[0]); }
      })
      .catch(function () {})  // no connection: the code works all the same
      .then(function () { if (mine === round) later(); });
  }

  function tell(scan) {
    pick(scan.athlete);
    var name = "";
    if (all("data-entry-code-pane").length > 1) {
      var pane = dialog.querySelector("[data-entry-code-pane]:not([hidden])");
      name = pane ? pane.dataset.name + ": " : "";
    }
    dialog.querySelector("[data-entry-code-message]").textContent = name + scan.message;
    dialog.querySelector("[data-entry-code-training]").textContent = scan.training;
    dialog.querySelector("[data-entry-code-notice]").textContent = scan.notice;
    dialog.dataset.tone = scan.tone;
    hint.hidden = true;
    result.hidden = false;
    if (navigator.vibrate) navigator.vibrate(100);
    clearTimeout(folding);
    // Anything the person has to read or do stays until they close it.
    var done = (scan.result === "marked" || scan.result === "already") && !scan.notice;
    if (done) folding = setTimeout(function () { dialog.close(); }, FOLD_AFTER);
  }

  dialog.addEventListener("close", function () {
    round += 1;
    clearTimeout(asking);
    clearTimeout(folding);
    if (lock) { lock.release().catch(function () {}); lock = null; }
  });
  dialog.addEventListener("click", function (e) {
    var tab = e.target.closest("[data-entry-code-tab]");
    if (tab) pick(tab.dataset.entryCodeTab);
    // The dialog itself is hit only beside its box.
    else if (e.target === dialog || e.target.closest("[data-entry-code-close]")) dialog.close();
  });
  document.addEventListener("click", function (e) {
    var opener = e.target.closest("[data-entry-code-open]");
    if (opener) open(opener.dataset.entryCodeOpen);
  });
  // The browser drops the lock when the page is left; back on the page, take it again.
  document.addEventListener("visibilitychange", function () {
    if (dialog.open && !document.hidden) stayAwake();
  });
})();
