// The search of the top bar (app/core/templates/core/partials/_search.html).
//
// The dialog <dialog id="quick-search"> searches one entity at a time: the pills
// (radios name="scope") choose it, and the choice is remembered on the device in
// localStorage["scm-search-scope"]. The input is a combobox: the active row is exposed
// through aria-activedescendant. A failed request shows an error with "retry"; "nothing
// found" offers the same text in the other entities.
(function () {
  "use strict";

  var STORE = "scm-search-scope";

  function quickSearch() { return document.getElementById("quick-search"); }
  function searchInput() { return document.getElementById("quick-search-input"); }
  function results() { return document.getElementById("quick-search-results"); }

  // ---- Opening and closing: [data-quick-search-open] or Ctrl+K (Cmd+K). e.code, not
  // e.key: the shortcut must work in a Cyrillic layout too.
  function openQuickSearch() {
    var dlg = quickSearch();
    if (!dlg || dlg.open) return;
    quickEnter = false;  // the "close" event may still be on its way
    dlg.showModal();
    var input = searchInput();
    if (input) { input.focus(); input.select(); }
  }

  // ---- The entity searched.
  function store(key) {
    try { window.localStorage.setItem(STORE, key); } catch (err) { /* private mode */ }
  }
  function stored() {
    try { return window.localStorage.getItem(STORE); } catch (err) { return null; }
  }
  function applyScope(radio) {
    var input = searchInput();
    if (!input || !radio) return;
    if (radio.dataset.placeholder !== undefined) input.placeholder = radio.dataset.placeholder;
    if (radio.dataset.label) input.setAttribute("aria-label", radio.dataset.label);
  }
  function restoreScope() {
    var dlg = quickSearch();
    if (!dlg) return;
    var key = stored();
    var radio = key ? dlg.querySelector('[data-search-scope="' + key.replace(/"/g, "") + '"]') : null;
    if (radio) radio.checked = true;
    var chosen = dlg.querySelector("[data-search-scope]:checked");
    applyScope(chosen);
    var hint = dlg.querySelector("#quick-search-results [data-quick-hint]");
    if (radio && hint && chosen && chosen.dataset.scopeHint) hint.textContent = chosen.dataset.scopeHint;
  }
  function search() {
    var input = searchInput();
    if (input && window.htmx) window.htmx.trigger(input, "search-scope");
  }
  function chooseScope(key) {
    var dlg = quickSearch();
    var radio = dlg && dlg.querySelector('[data-search-scope="' + key + '"]');
    if (!radio) return;
    radio.checked = true;
    radio.dispatchEvent(new Event("change", { bubbles: true }));
    var input = searchInput();
    if (input) input.focus();
  }

  document.addEventListener("change", function (e) {
    var radio = e.target.closest && e.target.closest("[data-search-scope]");
    if (!radio || !radio.checked) return;
    store(radio.value);
    applyScope(radio);
    var pill = radio.closest("label");
    if (pill) pill.scrollIntoView({ block: "nearest", inline: "nearest" });
    quickEnter = false;
    search();
  });

  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-quick-search-open]")) { openQuickSearch(); return; }
    var dlg = quickSearch();
    if (!dlg || !dlg.open) return;
    if (e.target.closest("[data-quick-search-close]")) { dlg.close(); return; }
    var other = e.target.closest("[data-search-elsewhere]");
    if (other) { chooseScope(other.dataset.searchElsewhere); return; }
    if (e.target.closest("[data-search-retry]")) { search(); return; }
    if (e.target !== dlg) return;
    // A click on the backdrop targets the dialog too, and so does one on its padding.
    var box = dlg.getBoundingClientRect();
    var inside = e.clientX >= box.left && e.clientX <= box.right && e.clientY >= box.top && e.clientY <= box.bottom;
    if (!inside) dlg.close();
  });

  // ---- The request: a spinner after 150 ms, an error with "retry" when it fails.
  var busyTimer = null;
  function setBusy(on) {
    var dlg = quickSearch();
    var box = results();
    if (busyTimer) { window.clearTimeout(busyTimer); busyTimer = null; }
    if (!dlg || !box) return;
    if (on) {
      busyTimer = window.setTimeout(function () {
        dlg.classList.add("quick-search-busy");
        box.setAttribute("aria-busy", "true");
      }, 150);
    } else {
      dlg.classList.remove("quick-search-busy");
      box.removeAttribute("aria-busy");
    }
  }
  function showError() {
    var box = results();
    var tpl = document.getElementById("quick-search-error");
    answered = null;
    quickEnter = false;
    if (!box || !tpl) return;
    box.replaceChildren(tpl.content.cloneNode(true));
    afterResults(box);
  }
  // The field that asked. Not detail.elt: "htmx:beforeSwap" names the target there.
  function fromSearch(e) {
    var elt = e.detail && ((e.detail.requestConfig && e.detail.requestConfig.elt) || e.detail.elt);
    return !!elt && elt.id === "quick-search-input";
  }
  // An error is shown for what is asked now; after a newer text its own answer follows.
  function failed(e) { if (asked.get(e.detail.xhr) === question()) showError(); }
  document.addEventListener("htmx:beforeRequest", function (e) {
    if (!fromSearch(e)) return;
    asked.set(e.detail.xhr, question());
    setBusy(true);
  });
  document.addEventListener("htmx:afterRequest", function (e) { if (fromSearch(e)) setBusy(false); });
  document.addEventListener("htmx:beforeSwap", function (e) {
    if (!fromSearch(e)) return;
    var status = e.detail.xhr ? e.detail.xhr.status : 0;
    if (status === 403) {
      // The scope is no longer offered: the answer says so.
      e.detail.shouldSwap = true;
      e.detail.isError = false;
    } else if (status >= 400) {
      e.detail.shouldSwap = false;
      failed(e);
    }
  });
  document.addEventListener("htmx:sendError", function (e) { if (fromSearch(e)) { setBusy(false); failed(e); } });
  document.addEventListener("htmx:timeout", function (e) { if (fromSearch(e)) { setBusy(false); failed(e); } });

  // ---- After an answer: the status for a screen reader and the combobox state.
  function options() {
    var dlg = quickSearch();
    return dlg ? Array.prototype.slice.call(dlg.querySelectorAll("[data-quick-item]")) : [];
  }
  function activate(items, at) {
    var input = searchInput();
    items.forEach(function (el, i) {
      el.classList.toggle("quick-item-active", i === at);
      el.setAttribute("aria-selected", i === at ? "true" : "false");
    });
    if (input) input.setAttribute("aria-activedescendant", at >= 0 && items[at] ? items[at].id : "");
  }
  function afterResults(box) {
    var input = searchInput();
    var status = document.getElementById("quick-search-status");
    var text = box.querySelector("[data-quick-status]");
    if (status) status.textContent = text ? text.textContent : "";
    var items = options();
    if (input) input.setAttribute("aria-expanded", items.length ? "true" : "false");
    activate(items, items.length ? 0 : -1);
  }

  // While the user types, the list on screen belongs to the previous text: Enter must
  // not open one of those. It waits for the answer to what is typed now. An older answer
  // may still come before that (the field waits 200 ms, only then htmx drops the older
  // request), so each request remembers what it asked. A search that was closed no longer
  // waits: its late answer only fills the list.
  var quickEnter = false;
  var asked = new WeakMap();
  var answered = null;
  function question() {
    var input = searchInput();
    var dlg = quickSearch();
    var scope = dlg && dlg.querySelector("[name=scope]:checked, [name=scope][type=hidden]");
    return (scope ? scope.value : "") + "\n" + (input ? input.value : "");
  }
  // "close" does not bubble. Escape, the button, the backdrop and a script all end in it.
  document.addEventListener("close", function (e) {
    if (e.target.id === "quick-search") quickEnter = false;
  }, true);
  document.addEventListener("input", function (e) {
    if (e.target.id !== "quick-search-input") return;
    quickEnter = false;
  });
  document.addEventListener("htmx:afterSwap", function (e) {
    if (e.target.id !== "quick-search-results") return;
    afterResults(e.target);
    answered = asked.get(e.detail.xhr);
    var dlg = quickSearch();
    if (!quickEnter || answered !== question() || !dlg || !dlg.open) return;
    quickEnter = false;
    var first = e.target.querySelector("[data-quick-item]");
    if (first) first.click();
  });
  document.addEventListener("keydown", function (e) {
    var dlg = quickSearch();
    if (!dlg) return;
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.code === "KeyK") {
      e.preventDefault();
      openQuickSearch();
      return;
    }
    if (!dlg.open || e.target.id !== "quick-search-input") return;
    if (answered !== question()) {
      if (e.key === "Enter") { e.preventDefault(); quickEnter = true; }
      return;
    }
    var items = options();
    if (!items.length) return;
    var at = items.findIndex(function (el) { return el.classList.contains("quick-item-active"); });
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      var next = e.key === "ArrowDown" ? (at + 1) % items.length : (at - 1 + items.length) % items.length;
      activate(items, next);
      items[next].scrollIntoView({ block: "nearest" });
    } else if (e.key === "Enter") {
      e.preventDefault();
      items[at < 0 ? 0 : at].click();
    }
  });

  // ---- On load: the remembered entity, and the mark of the shortcut on a Mac.
  function init() {
    restoreScope();
    var mac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || "");
    if (mac) {
      Array.prototype.forEach.call(document.querySelectorAll("[data-quick-kbd]"), function (el) {
        el.textContent = "\u2318 K";
      });
    }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();