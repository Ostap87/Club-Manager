// Global UI behaviour: toasts, theme toggle, confirm dialogs, HTMX glue.
// No inline scripts are allowed by the CSP, so everything lives here.
(function () {
  "use strict";

  // ---- Sidebar: keep the current page visible when the menu is taller than the window --
  document.addEventListener("DOMContentLoaded", function () {
    var active = document.querySelector(".sidebar nav .nav-link-active");
    if (active) active.scrollIntoView({ block: "nearest" });
  });

  // ---- Toasts (Alpine component "toasts") --------------------------------------------
  var toastSeq = 0;
  document.addEventListener("alpine:init", function () {
    window.Alpine.data("toasts", function () {
      return {
        items: [],
        init: function () {
          var self = this;
          window.addEventListener("app:toast", function (e) { self.push(e.detail); });
          var flash = document.getElementById("flash");
          if (flash) self.push({ level: flash.dataset.level, message: flash.dataset.message });
        },
        push: function (t) {
          if (!t || !t.message) return;
          var id = ++toastSeq;
          this.items.push({ id: id, level: t.level || "info", message: t.message, visible: true });
          var self = this;
          setTimeout(function () { self.dismiss(id); }, t.level === "error" ? 8000 : 4000);
        },
        dismiss: function (id) {
          var self = this;
          this.items.forEach(function (t) { if (t.id === id) t.visible = false; });
          setTimeout(function () { self.items = self.items.filter(function (t) { return t.id !== id; }); }, 250);
        },
      };
    });
  });

  // HX-Trigger: {"toast": {...}} dispatches a "toast" event on the requesting element.
  document.addEventListener("toast", function (e) {
    window.dispatchEvent(new CustomEvent("app:toast", { detail: e.detail }));
  });

  // Printable sheets opened with ?print=1 open the print dialog once loaded.
  window.addEventListener("load", function () {
    if (document.querySelector("[data-auto-print]")) window.print();
  });

  // ---- <details data-fold-narrow="1">: open on a wide screen, folded on a phone --------
// (the choice above the attendance sheet, once a training is chosen).
document.addEventListener("DOMContentLoaded", function () {
  if (!window.matchMedia("(max-width: 639px)").matches) return;
  document.querySelectorAll('details[data-fold-narrow="1"]').forEach(function (el) {
    el.open = false;
  });
});

// ---- Theme toggle ------------------------------------------------------------------
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-print]")) { window.print(); return; }
    var btn = e.target.closest("[data-theme-toggle]");
    if (!btn) return;
    var dark = !document.documentElement.classList.contains("dark");
    document.documentElement.classList.toggle("dark", dark);
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = dark ? meta.dataset.dark : meta.dataset.light;
    try { localStorage.setItem("scm-theme", dark ? "dark" : "light"); } catch (err) { /* ignore */ }
  });

  // ---- Copy to clipboard: <button data-copy="text"> -----------------------------------
  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
    // Plain HTTP on a local network: the clipboard API is not available there.
    return new Promise(function (resolve, reject) {
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
      document.body.removeChild(area);
      if (ok) resolve(); else reject(new Error("copy"));
    });
  }
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-copy]");
    if (!btn) return;
    e.preventDefault();
    var root = document.documentElement.dataset;
    copyText(btn.dataset.copy).then(function () {
      btn.classList.add("copy-btn-done");
      setTimeout(function () { btn.classList.remove("copy-btn-done"); }, 1500);
      window.dispatchEvent(new CustomEvent("app:toast", { detail: { level: "success", message: root.copiedMessage || "Copied" } }));
    }, function () {
      window.dispatchEvent(new CustomEvent("app:toast", { detail: { level: "error", message: root.copyFailedMessage || "Copy failed" } }));
    });
  });

  // ---- Password rules: live checklist (core/partials/_password.html) ------------------
  // The same classes as password_policy_errors() in app/core/auth/passwords.py.
  function checkPasswordRules(box) {
    var input = document.getElementById(box.dataset.pwRules);
    if (!input) return;
    var value = input.value;
    var ok = {
      length: Array.from(value).length >= (parseInt(box.dataset.min, 10) || 0),
      upper: /\p{Lu}/u.test(value),
      lower: /\p{Ll}/u.test(value),
      digit: /\p{Nd}/u.test(value)
    };
    box.querySelectorAll("[data-rule]").forEach(function (li) {
      li.classList.toggle("pw-rule-ok", !!ok[li.dataset.rule]);
    });
  }
  document.addEventListener("input", function (e) {
    if (!e.target.id) return;
    document.querySelectorAll("[data-pw-rules]").forEach(function (box) {
      if (box.dataset.pwRules === e.target.id) checkPasswordRules(box);
    });
  });

  // ---- An eye button inside every password field: show / hide what was typed ---------
  // Added here for every <input type="password"> (also in HTMX swaps); the labels come
  // from <html data-password-show / data-password-hide>. Opt out with data-no-reveal.
  var EYE = "M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12Zm10 3a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z";
  var EYE_OFF = "M3 3l18 18M10.6 6.1A9.8 9.8 0 0 1 12 6c5 0 9 6 9 6a17 17 0 0 1-2.6 3.2M6.6 6.6C4.1 8.2 3 12 3 12s4 6 9 6a9 9 0 0 0 4.4-1.2M9.9 9.9a3 3 0 0 0 4.2 4.2";
  function eyeIcon(d) {
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.8");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    var path = document.createElementNS(ns, "path");
    path.setAttribute("d", d);
    svg.appendChild(path);
    return svg;
  }
  function setReveal(btn, input, show) {
    var root = document.documentElement.dataset;
    input.type = show ? "text" : "password";
    btn.setAttribute("aria-pressed", show ? "true" : "false");
    btn.setAttribute("aria-label", (show ? root.passwordHide : root.passwordShow) || "");
    btn.title = btn.getAttribute("aria-label");
    btn.replaceChildren(eyeIcon(show ? EYE_OFF : EYE));
  }
  function addReveal(input) {
    if (input.dataset.revealReady || input.hasAttribute("data-no-reveal")) return;
    input.dataset.revealReady = "1";
    var wrap = document.createElement("span");
    wrap.className = "pw-reveal";
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pw-reveal-btn";
    btn.setAttribute("data-pw-reveal", "");
    if (input.id) btn.setAttribute("aria-controls", input.id);
    setReveal(btn, input, false);
    wrap.appendChild(btn);
  }
  function addReveals(root) {
    if (root && root.querySelectorAll) root.querySelectorAll("input[type=password]").forEach(addReveal);
  }
  document.addEventListener("DOMContentLoaded", function () { addReveals(document); });
  document.addEventListener("htmx:load", function (e) { addReveals(e.detail && e.detail.elt); });
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-pw-reveal]");
    if (!btn) return;
    var input = btn.parentNode.querySelector("input");
    if (input) setReveal(btn, input, input.type === "password");
  });
  // Back to a password field before the form is sent, so that the browser treats the
  // value as a password and does not keep it with ordinary form entries.
  document.addEventListener("submit", function (e) {
    e.target.querySelectorAll("[data-pw-reveal][aria-pressed=true]").forEach(function (btn) {
      var input = btn.parentNode.querySelector("input");
      if (input) setReveal(btn, input, false);
    });
  }, true);

  // ---- "Select all / none" for a group of checkboxes: <button data-check-all="name" data-checked="1|0">
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-check-all]");
    if (!btn || !btn.form) return;
    var on = btn.dataset.checked === "1";
    btn.form.querySelectorAll('input[type=checkbox][name="' + btn.dataset.checkAll + '"]').forEach(function (c) { c.checked = on; });
  });

  // ---- Confirm dialogs ---------------------------------------------------------------
  function confirmDialog(message) {
    var dlg = document.getElementById("confirm-dialog");
    if (!dlg || typeof dlg.showModal !== "function") return Promise.resolve(window.confirm(message));
    dlg.querySelector("[data-confirm-message]").textContent = message;
    dlg.returnValue = "";
    dlg.showModal();
    return new Promise(function (resolve) {
      dlg.addEventListener("close", function () { resolve(dlg.returnValue === "ok"); }, { once: true });
    });
  }

  // <form data-confirm="..."> — ask before a regular submit.
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form.dataset || !form.dataset.confirm || form.dataset.confirmed === "1") return;
    e.preventDefault();
    var submitter = e.submitter;
    confirmDialog(form.dataset.confirm).then(function (ok) {
      if (!ok) return;
      form.dataset.confirmed = "1";
      if (form.requestSubmit) form.requestSubmit(submitter || undefined); else form.submit();
      form.dataset.confirmed = "";
    });
  }, true);

  // hx-confirm="..." — use the same dialog for HTMX requests.
  document.addEventListener("htmx:confirm", function (e) {
    if (!e.detail.question) return;
    e.preventDefault();
    confirmDialog(e.detail.question).then(function (ok) { if (ok) e.detail.issueRequest(true); });
  });

  // ---- Athlete progress history: collapsible blocks and the progress dialog ----------
  // <details data-progress-block="key"> remembers its open/closed state in this browser.
  function progressKey(key) { return "scm-progress:" + key; }
  function restoreProgress(root) {
    root.querySelectorAll("details[data-progress-block]").forEach(function (d) {
      var saved = null;
      try { saved = localStorage.getItem(progressKey(d.dataset.progressBlock)); } catch (err) { /* ignore */ }
      if (saved === "0") d.removeAttribute("open");
      else if (saved === "1") d.setAttribute("open", "");
    });
  }
  document.addEventListener("DOMContentLoaded", function () { restoreProgress(document); });
  document.addEventListener("toggle", function (e) {
    var d = e.target;
    if (!d.dataset || !d.dataset.progressBlock) return;
    try { localStorage.setItem(progressKey(d.dataset.progressBlock), d.open ? "1" : "0"); } catch (err) { /* ignore */ }
  }, true);

  // ---- Tabs: <div data-tabs="name"> with <button data-tab="key">, and panels
  // <div data-tab-panel="key">. The server renders one tab active; here the choice
  // follows the address (#section inside a panel, or #tab-key), then what the user
  // picked last in this browser tab for the same name.
  function showTab(bar, key, remember) {
    var found = false;
    bar.querySelectorAll("[data-tab]").forEach(function (btn) {
      var on = btn.dataset.tab === key;
      found = found || on;
    });
    if (!found) return false;
    bar.querySelectorAll("[data-tab]").forEach(function (btn) {
      var on = btn.dataset.tab === key;
      btn.classList.toggle("tab-active", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll("[data-tab-panel]").forEach(function (panel) {
      panel.classList.toggle("tab-panel-off", panel.dataset.tabPanel !== key);
    });
    if (remember) {
      try { sessionStorage.setItem("scm-tab:" + bar.dataset.tabs, key); } catch (err) { /* ignore */ }
    }
    return true;
  }
  function tabFromHash() {
    var id = decodeURIComponent(location.hash.slice(1));
    if (!id) return null;
    var target = document.getElementById(id);
    var panel = target && target.closest("[data-tab-panel]");
    return panel ? { key: panel.dataset.tabPanel, target: target } : null;
  }
  function initTabs(fromHashOnly) {
    var bar = document.querySelector("[data-tabs]");
    if (!bar) return;
    var hash = tabFromHash();
    if (hash) {
      if (showTab(bar, hash.key, true) && hash.target.dataset.tabPanel === undefined) {
        hash.target.scrollIntoView();
      }
      return;
    }
    if (fromHashOnly || /[?&]tab=/.test(location.search)) return;
    var saved = null;
    try { saved = sessionStorage.getItem("scm-tab:" + bar.dataset.tabs); } catch (err) { /* ignore */ }
    if (saved) showTab(bar, saved, false);
  }
  document.addEventListener("DOMContentLoaded", function () { initTabs(false); });
  window.addEventListener("hashchange", function () { initTabs(true); });
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-tab]");
    if (!btn) return;
    var bar = btn.closest("[data-tabs]");
    if (bar) showTab(bar, btn.dataset.tab, true);
  });

  // ---- Quick search: <dialog id="quick-search">, opened by [data-quick-search-open] or
  // Ctrl+K (Cmd+K). e.code, not e.key: the shortcut must work in a Cyrillic layout too.
  function quickSearch() { return document.getElementById("quick-search"); }
  function openQuickSearch() {
    var dlg = quickSearch();
    if (!dlg || dlg.open) return;
    dlg.showModal();
    var input = dlg.querySelector("input");
    if (input) { input.focus(); input.select(); }
  }
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-quick-search-open]")) { openQuickSearch(); return; }
    var dlg = quickSearch();
    if (!dlg || !dlg.open || e.target !== dlg) return;
    // A click on the backdrop targets the dialog too, and so does one on its padding.
    var box = dlg.getBoundingClientRect();
    var inside = e.clientX >= box.left && e.clientX <= box.right && e.clientY >= box.top && e.clientY <= box.bottom;
    if (!inside) dlg.close();
  });
  // While the user types, the list on screen belongs to the previous text: Enter must
  // not open one of those. It waits for the answer to what is typed now.
  var quickStale = false;
  var quickEnter = false;
  document.addEventListener("input", function (e) {
    if (e.target.id !== "quick-search-input") return;
    quickStale = true;
    quickEnter = false;
  });
  document.addEventListener("htmx:afterSwap", function (e) {
    if (e.target.id !== "quick-search-results") return;
    quickStale = false;
    if (!quickEnter) return;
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
    if (!dlg.open) return;
    if (quickStale) {
      if (e.key === "Enter" && e.target.tagName === "INPUT") { e.preventDefault(); quickEnter = true; }
      return;
    }
    var items = Array.prototype.slice.call(dlg.querySelectorAll("[data-quick-item]"));
    if (!items.length) return;
    var at = items.findIndex(function (el) { return el.classList.contains("quick-item-active"); });
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      var next = e.key === "ArrowDown" ? (at + 1) % items.length : (at - 1 + items.length) % items.length;
      items.forEach(function (el, i) { el.classList.toggle("quick-item-active", i === next); });
      items[next].scrollIntoView({ block: "nearest" });
    } else if (e.key === "Enter" && e.target.tagName === "INPUT") {
      e.preventDefault();
      items[at < 0 ? 0 : at].click();
    }
  });

  // ---- Menu groups: <details data-nav-group="key"> ----------------------------------------
  // The open groups go into a cookie, so the server renders the menu already in the
  // state the user left it (no jump after the page loads).
  document.addEventListener("toggle", function (e) {
    var d = e.target;
    if (!d.dataset || !d.dataset.navGroup) return;
    // A group the server opened only because the current page is inside it is not the
    // user's choice, until the user toggles that very group.
    d.removeAttribute("data-nav-forced");
    var open = [];
    document.querySelectorAll("details[data-nav-group]").forEach(function (g) {
      if (g.open && !g.hasAttribute("data-nav-forced")) open.push(g.dataset.navGroup);
    });
    document.cookie = "scm_nav_open=" + open.join(".") + "; path=/; max-age=31536000; samesite=lax";
  }, true);

  // <a data-progress-open="/athletes/{id}/progress"> opens the history in #progress-dialog;
  // without the dialog, or when loading fails, the link opens the history page instead.
  document.addEventListener("click", function (e) {
    var link = e.target.closest("[data-progress-open]");
    if (link) {
      var dlg = document.getElementById("progress-dialog");
      var url = link.dataset.progressOpen;
      if (!dlg || typeof dlg.showModal !== "function" || e.ctrlKey || e.metaKey || e.shiftKey || e.button) return;
      e.preventDefault();
      fetch(url, { headers: { "HX-Request": "true" }, credentials: "same-origin" })
        .then(function (r) { if (!r.ok) throw new Error(String(r.status)); return r.text(); })
        .then(function (html) {
          var body = document.getElementById("progress-dialog-body");
          body.innerHTML = html;
          restoreProgress(body);
          if (!dlg.open) dlg.showModal();
        })
        .catch(function () { window.location.href = url; });
      return;
    }
    var dialog = document.getElementById("progress-dialog");
    if (!dialog || !dialog.open) return;
    if (e.target.closest("[data-progress-close]")) { dialog.close(); return; }
    if (e.target !== dialog) return;
    var box = dialog.getBoundingClientRect();  // a click on the backdrop targets the dialog too
    var inside = e.clientX >= box.left && e.clientX <= box.right && e.clientY >= box.top && e.clientY <= box.bottom;
    if (!inside) dialog.close();
  });

  // ---- HTMX glue ---------------------------------------------------------------------
  // Show server validation errors (422/400) returned as HTML fragments.
  document.addEventListener("htmx:beforeSwap", function (e) {
    var status = e.detail.xhr.status;
    if ((status === 400 || status === 422) && e.detail.xhr.responseText) {
      e.detail.shouldSwap = true;
      e.detail.isError = false;
    }
  });
  // A failed matrix/toggle change must not leave the control showing an unsaved value.
  document.addEventListener("htmx:responseError", function (e) {
    var el = e.detail.elt;
    if (el && el.tagName === "SELECT") {
      for (var i = 0; i < el.options.length; i++) el.options[i].selected = el.options[i].defaultSelected;
    }
    if (el && el.tagName === "FORM") {
      el.querySelectorAll("input[type=checkbox]").forEach(function (c) { c.checked = c.defaultChecked; });
    }
  });
  document.addEventListener("htmx:sendError", function () {
    window.dispatchEvent(new CustomEvent("app:toast", {
      detail: { level: "error", message: document.documentElement.dataset.offlineMessage || "Network error" },
    }));
  });
})();
