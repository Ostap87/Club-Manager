// The athlete list (/athletes): the filter panel and its phone sheet, the chips, the
// sort headers, the view switch, the selection (actions, CSV) and the error state of
// the results. Everything here enhances links and a GET form that work without it.
(function () {
  "use strict";

  var WIDE = "(min-width: 1024px)";
  var PANEL_COOKIE = "scm_athletes_filters";
  var VIEW_COOKIE = "scm_athletes_view";
  var lastToggle = null;

  function form() { return document.getElementById("athlete-filters"); }
  function panel() { return document.getElementById("filter-panel"); }
  function toggle() { return document.querySelector("[data-filter-toggle]"); }
  function results() { return document.getElementById("results"); }
  function wide() { return window.matchMedia(WIDE).matches; }
  function sheet() { return !window.matchMedia("(min-width: 640px)").matches; }

  function setCookie(name, value) {
    document.cookie = name + "=" + value + "; path=/; max-age=31536000; samesite=lax";
  }

  function fire(el) {
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function csrfToken() {
    try {
      return JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-CSRF-Token"] || "";
    } catch (e) {
      return "";
    }
  }

  function toast(level, message) {
    if (message) window.dispatchEvent(new CustomEvent("app:toast", { detail: { level: level, message: message } }));
  }

  // ---- the panel ----------------------------------------------------------------------
  function siblingsInert(on) {
    var p = panel();
    if (!p) return;
    var node = p;
    while (node && node !== document.body) {
      var parent = node.parentElement;
      if (!parent) break;
      Array.prototype.forEach.call(parent.children, function (child) {
        if (child !== node && child.tagName !== "SCRIPT") {
          if (on) child.setAttribute("inert", "");
          else child.removeAttribute("inert");
        }
      });
      node = parent;
    }
  }

  // An open sheet holds the page: the rest is inert and does not scroll. Returns whether
  // the panel is a sheet at this width.
  function holdPage(open) {
    var isSheet = sheet();
    siblingsInert(open && isSheet);
    document.documentElement.classList.toggle("filter-sheet-open", open && isSheet);
    return isSheet;
  }

  function setOpen(open, opts) {
    var p = panel();
    var t = toggle();
    if (!p || !t) return;
    p.classList.toggle("is-open", open);
    p.classList.remove("is-remembered");
    t.setAttribute("aria-expanded", open ? "true" : "false");
    var param = form() && form().querySelector("[data-panel-param]");
    if (param) param.remove();
    if (wide()) setCookie(PANEL_COOKIE, open ? "1" : "0");
    var isSheet = holdPage(open);
    if (open && isSheet) {
      var first = p.querySelector("input, select, button, a[href]");
      if (first) first.focus();
    } else if (!open && opts && opts.returnFocus && lastToggle) {
      lastToggle.focus();
    }
  }

  function isOpen() {
    var p = panel();
    return !!p && (p.classList.contains("is-open") || (wide() && p.classList.contains("is-remembered")));
  }

  document.addEventListener("click", function (e) {
    var t = e.target.closest("[data-filter-toggle]");
    if (t) {
      e.preventDefault();
      lastToggle = t;
      setOpen(!isOpen(), { returnFocus: true });
      return;
    }
    var close = e.target.closest("[data-filter-close]");
    if (close) {
      e.preventDefault();
      lastToggle = toggle();
      setOpen(false, { returnFocus: true });
    }
  });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && isOpen() && sheet()) {
      e.preventDefault();
      lastToggle = toggle();
      setOpen(false, { returnFocus: true });
    }
  });

  // A phone turned while the sheet is open: a wider screen shows the panel as a card and
  // gives the page back; a narrower one makes the open card a sheet again.
  window.matchMedia("(min-width: 640px)").addEventListener("change", function () {
    var p = panel();
    if (p && p.classList.contains("is-open")) holdPage(true);
  });

  // A remembered panel (from 1024 px) is shown by CSS; under 1024 px it starts closed.
  function initPanel() {
    var p = panel();
    var t = toggle();
    if (!p || !t) return;
    if (p.classList.contains("is-remembered") && wide()) {
      p.classList.add("is-open");
      t.setAttribute("aria-expanded", "true");
    }
    p.classList.remove("is-remembered");
    if (p.classList.contains("is-open") && sheet()) setOpen(true);
  }

  // ---- the club switch: one choice replaces several clubs of the address ---------------
  document.addEventListener("change", function (e) {
    if (e.target.matches && e.target.matches("[data-club-switch] input[type=radio]")) {
      document.querySelectorAll("[data-club-hidden]").forEach(function (h) { h.remove(); });
    }
  }, true);

  // ---- chips and reset ----------------------------------------------------------------
  function clearControl(name, value) {
    var f = form();
    if (!f) return;
    var gone = [];
    Array.prototype.forEach.call(f.elements, function (el) {
      if (el.name !== name) return;
      if (el.type === "checkbox") {
        if (!value || el.value === value) el.checked = false;
      } else if (el.type === "radio") {
        el.checked = el.value === "";
      } else if (el.tagName === "SELECT") {
        el.value = "";
      } else if (el.type === "hidden") {
        if (name === "club" && (!value || el.value === value)) gone.push(el);
      } else {
        el.value = "";
      }
    });
    gone.forEach(function (el) { el.remove(); });
  }

  function resetAll() {
    var f = form();
    if (!f) return;
    Array.prototype.forEach.call(f.querySelectorAll("input, select"), function (el) {
      if (el.id === "sort" || el.id === "view-input" || el.name === "deleted") return;
      if (el.type === "checkbox") el.checked = false;
      else if (el.type === "radio") el.checked = el.value === "";
      else if (el.tagName === "SELECT") el.value = "";
      else if (el.type === "hidden") { if (el.name === "club" || el.name === "panel") el.remove(); }
      else el.value = "";
    });
  }

  var focusAfterSwap = null;

  document.addEventListener("click", function (e) {
    var remove = e.target.closest("[data-filter-remove]");
    var reset = e.target.closest("[data-filter-reset]");
    if (!form() || (!remove && !reset)) return;
    e.preventDefault();
    if (remove) {
      var item = remove.closest("li");
      var next = item && (item.nextElementSibling || item.previousElementSibling);
      focusAfterSwap = next ? { chip: next.querySelector("[data-filter-remove]").getAttribute("aria-label") } : { toggle: true };
      remove.getAttribute("data-filter-name").split(" ").forEach(function (n) {
        clearControl(n, remove.getAttribute("data-filter-value"));
      });
    } else {
      focusAfterSwap = { toggle: true };
      resetAll();
    }
    fire(form());
  });

  // ---- sort headers and the view switch -------------------------------------------------
  document.addEventListener("click", function (e) {
    var head = e.target.closest("[data-sort-set]");
    var sort = document.getElementById("sort");
    if (head && sort && form()) {
      var value = head.getAttribute("data-sort-set");
      if (sort.querySelector('option[value="' + value + '"]')) {
        e.preventDefault();
        sort.value = value;
        fire(sort);
      }
      return;
    }
    var view = e.target.closest("[data-view]");
    var input = document.getElementById("view-input");
    if (view && input && form()) {
      e.preventDefault();
      var v = view.getAttribute("data-view");
      input.value = v;
      setCookie(VIEW_COOKIE, v);
      document.querySelectorAll("[data-view]").forEach(function (b) {
        var on = b === view;
        b.classList.toggle("segmented-active", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
      fire(form());
    }
  });

  // ---- the selection and the bar of its actions (needs JavaScript) ----------------------
  function swapBasket(html) {
    var box = document.createElement("div");
    box.innerHTML = html;
    var fresh = box.querySelector("#csv-selection-link");
    var old = document.getElementById("csv-selection-link");
    if (fresh && old) {
      fresh.removeAttribute("hx-swap-oob");
      old.replaceWith(fresh);
    }
    var bar = box.querySelector("#bulk-bar");
    var oldBar = document.getElementById("bulk-bar");
    if (bar && oldBar) oldBar.replaceWith(bar);
    window.dispatchEvent(new CustomEvent("app:bar")); // a message on the screen makes room
  }

  // The menu of actions (phone) closes by a click elsewhere and by Escape.
  function closeBulkMenu(focus) {
    var menu = document.querySelector("[data-bulk-menu][open]");
    if (!menu) return;
    menu.removeAttribute("open");
    if (focus) menu.querySelector("summary").focus();
  }
  document.addEventListener("click", function (e) {
    if (!e.target.closest("[data-bulk-menu]")) closeBulkMenu(false);
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") closeBulkMenu(true);
  });

  function syncPageBox() {
    var all = document.querySelector("[data-select-page]");
    if (!all) return;
    var boxes = document.querySelectorAll("[data-select-athlete]");
    var checked = document.querySelectorAll("[data-select-athlete]:checked");
    all.checked = boxes.length > 0 && checked.length === boxes.length;
    all.indeterminate = checked.length > 0 && checked.length < boxes.length;
  }

  function select(boxes, on, source) {
    var body = new URLSearchParams();
    boxes.forEach(function (b) { body.append("a", b.value); });
    if (on) body.append("on", "1");
    var before = boxes.map(function (b) { return b.checked; });
    boxes.forEach(function (b) { b.checked = on; });
    var undo = function () {
      boxes.forEach(function (b, i) { b.checked = before[i]; });
      if (source) source.checked = !on;
      syncPageBox();
    };
    fetch("/athletes/csv/select", {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRF-Token": csrfToken(), "HX-Request": "true" },
      body: body,
    }).then(function (resp) {
      return resp.text().then(function (html) {
        if (html) swapBasket(html);
        if (!resp.ok) {
          undo();
          var message = "";
          try { message = JSON.parse(resp.headers.get("HX-Trigger") || "{}").toast.message; } catch (err) { message = ""; }
          toast("error", message || document.documentElement.dataset.offlineMessage);
        } else {
          boxes.forEach(function (b) { b.defaultChecked = on; });
          syncPageBox();
          // Some athletes could not be added (deleted or out of reach): the server says so.
          try {
            var note = JSON.parse(resp.headers.get("HX-Trigger") || "{}").toast;
            if (note) toast(note.level, note.message);
          } catch (err) { /* no note */ }
        }
      });
    }).catch(function () {
      undo();
      toast("error", document.documentElement.dataset.offlineMessage || "Network error");
    });
  }

  document.addEventListener("change", function (e) {
    var t = e.target;
    if (t.matches("[data-select-athlete]")) {
      e.stopPropagation();
      select([t], t.checked, null);
    } else if (t.matches("[data-select-page]")) {
      e.stopPropagation();
      var boxes = Array.prototype.slice.call(document.querySelectorAll("[data-select-athlete]"))
        .filter(function (b) { return b.checked !== t.checked; });
      if (boxes.length) select(boxes, t.checked, t);
    }
  }, true);

  // The form only sends the selection without JavaScript: it is never submitted here.
  document.addEventListener("submit", function (e) {
    if (e.target.matches("[data-select-form]")) e.preventDefault();
  });

  // ---- loading, errors, focus after a swap ----------------------------------------------
  function fromList(e) {
    var target = e.detail && e.detail.target;
    return target && target.id === "results";
  }

  function clearError() {
    document.querySelectorAll("[data-results-error]").forEach(function (el) { el.remove(); });
  }

  function showError() {
    var r = results();
    var tpl = document.getElementById("results-error");
    if (!r || !tpl) return;
    clearError();
    r.parentNode.insertBefore(tpl.content.cloneNode(true), r);
  }

  document.addEventListener("htmx:beforeRequest", function (e) {
    if (fromList(e)) results().setAttribute("aria-busy", "true");
  });
  document.addEventListener("htmx:afterRequest", function (e) {
    if (fromList(e)) results().removeAttribute("aria-busy");
  });
  document.addEventListener("htmx:responseError", function (e) {
    if (fromList(e)) showError();
  });
  document.addEventListener("htmx:sendError", function (e) {
    if (fromList(e)) showError();
  });
  document.addEventListener("click", function (e) {
    if (!e.target.closest("[data-results-retry]")) return;
    clearError();
    if (form()) htmx.trigger(form(), "submit");
  });

  var pageLink = false;
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-page-link]")) pageLink = true;
  });

  document.addEventListener("htmx:afterSettle", function (e) {
    if (!fromList(e)) return;
    clearError();
    var f = form();
    if (f) {
      // The current state becomes the one a failed request returns to (static/js/app.js).
      f.querySelectorAll("input[type=checkbox], input[type=radio]").forEach(function (c) { c.defaultChecked = c.checked; });
    }
    if (focusAfterSwap) {
      var want = focusAfterSwap;
      focusAfterSwap = null;
      var target = null;
      if (want.chip) {
        document.querySelectorAll("[data-filter-remove]").forEach(function (a) {
          if (!target && a.getAttribute("aria-label") === want.chip) target = a;
        });
        target = target || document.querySelector("[data-filter-remove]");
      }
      (target || toggle() || document.getElementById("q")).focus();
    } else if (pageLink) {
      var count = document.getElementById("results-count");
      if (count) {
        count.focus({ preventScroll: true });
        count.scrollIntoView({ block: "start", behavior: "smooth" });
      }
    }
    pageLink = false;
    syncPageBox();
  });

  // The chosen club is scrolled into view of its row.
  function initClub() {
    var chosen = document.querySelector("[data-club-switch] input:checked");
    if (chosen && chosen.parentElement.scrollIntoView) {
      chosen.parentElement.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  }

  function init() {
    initPanel();
    initClub();
    syncPageBox();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
