// The athlete list (/athletes): the club switch, the sort headers, the view switch and the
// selection (actions, CSV). The filters are static/js/filters.js. Everything here enhances
// links and a GET form that work without it.
(function () {
  "use strict";

  var VIEW_COOKIE = "scm_athletes_view";

  function form() { return document.getElementById("athlete-filters"); }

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

  // ---- the club switch: one choice replaces several clubs of the address ---------------
  document.addEventListener("change", function (e) {
    if (e.target.matches && e.target.matches("[data-club-switch] input[type=radio]")) {
      document.querySelectorAll("[data-club-hidden]").forEach(function (h) { h.remove(); });
    }
  }, true);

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

  document.addEventListener("htmx:afterSettle", function (e) {
    if (e.detail && e.detail.target && e.detail.target.id === "results") syncPageBox();
  });

  // The chosen club is scrolled into view of its row.
  function initClub() {
    var chosen = document.querySelector("[data-club-switch] input:checked");
    if (chosen && chosen.parentElement.scrollIntoView) {
      chosen.parentElement.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  }

  function init() {
    initClub();
    syncPageBox();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
