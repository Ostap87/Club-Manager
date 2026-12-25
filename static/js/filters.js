// The filters of a list page (core/partials/_filter_bar.html, app/core/filters.py): the
// panel and its phone sheet, the chips, the loading and error states of the results. The
// form sends itself by HTMX; without scripts it is a form and links that work the same.
(function () {
  "use strict";

  var WIDE = "(min-width: 1024px)";
  var lastToggle = null;

  function form() { return document.querySelector("[data-filter-form]"); }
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

  // Typing in the search line asks for the results by itself ("input"). The "change" that
  // follows when the line is left would ask for the same again and take the results away
  // from under the finger: the first tap on them would be lost.
  document.addEventListener("change", function (e) {
    if (e.target.id === "q" && e.target.closest("[data-filter-form]")) e.stopPropagation();
  }, true);

  // A choice that takes the place of another one empties its control before the form goes.
  document.addEventListener("change", function (e) {
    var other = e.target.getAttribute && e.target.getAttribute("data-filter-clears");
    if (other && e.target.value) clearControl(other);
  }, true);

  // Only what is chosen goes into the address: it can be read and sent.
  document.addEventListener("htmx:configRequest", function (e) {
    var data = e.detail && e.detail.formData;
    if (!data || !e.target.matches || !e.target.matches("[data-filter-form]")) return;
    Array.from(new Set(data.keys())).forEach(function (name) {
      var kept = data.getAll(name).filter(function (v) { return v !== ""; });
      data.delete(name);
      kept.forEach(function (v) { data.append(name, v); });
    });
  });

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
    if (wide()) setCookie(form().getAttribute("data-panel-cookie"), open ? "1" : "0");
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
    // The folds save the height of a phone; a wider screen has room for all of them.
    if (!sheet()) p.querySelectorAll(".filter-section").forEach(function (d) { d.open = true; });
  }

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
      if (el.id === "sort" || el.id === "view-input" || el.name === "deleted" || el.hasAttribute("data-filter-keep")) return;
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
    // data-filter-go: a link that also leaves what the page keeps (another tab).
    var reset = e.target.closest("[data-filter-reset]:not([data-filter-go])");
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

  // ---- a long list of choices that lies over the page closes by a click elsewhere --------
  document.addEventListener("click", function (e) {
    if (!wide()) return;
    document.querySelectorAll(".filter-primary .filter-long[open]").forEach(function (d) {
      if (!d.contains(e.target)) d.open = false;
    });
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    var open = document.querySelector(".filter-primary .filter-long[open]");
    if (!open || !wide()) return;
    open.open = false;
    open.querySelector("summary").focus();
  });

  // ---- loading, errors, focus after a swap ----------------------------------------------
  function fromList(e) {
    var target = e.detail && e.detail.target;
    return !!form() && !!target && target.id === "results";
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

  // The style of a chosen date looks at the attribute: a control keeps only its value.
  function markDates() {
    document.querySelectorAll("[data-filter-form] input[type=date]").forEach(function (d) {
      d.setAttribute("value", d.value);
    });
  }

  document.addEventListener("htmx:afterSettle", function (e) {
    if (!fromList(e)) return;
    clearError();
    markDates();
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
  });

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", initPanel);
  else initPanel();
})();
