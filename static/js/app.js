// Global UI behaviour: toasts, confirm dialogs, tabs, HTMX glue, and the behaviour of every
// page (docs/interface.md, "Page behaviour"): no second submit, the loading bar, the focus
// on form errors, controls restored when offline, tabs by keyboard.
// No inline scripts are allowed by the CSP, so everything lives here and in the files of
// the shell next to it: theme.js, menu.js, search.js, hints.js.
(function () {
  "use strict";

  // ---- Sidebar: keep the current page visible when the menu is taller than the window --
  document.addEventListener("DOMContentLoaded", function () {
    var active = document.querySelector(".sidebar nav .nav-link-active");
    if (active) active.scrollIntoView({ block: "nearest" });
  });

  // ---- Toasts (Alpine component "toasts") --------------------------------------------
  var toastSeq = 0;
  // On a wide screen the messages stand above the bar with the actions on the chosen athletes
  // (and above its open menu), wherever it is now: it sticks to the bottom of the window or
  // ends a short page.
  function liftToasts() {
    var bar = document.querySelector("[data-bulk-bar]");
    var box = bar && bar.getBoundingClientRect();
    var lift = 0;
    var stack = document.querySelector("[data-toasts]");
    var room = (stack ? stack.offsetHeight : 0) + 32; // under a bar that is higher they fit
    if (box && box.height && box.top < window.innerHeight && window.innerHeight - box.bottom < room) {
      var menu = bar.querySelector("[data-bulk-menu][open] > ul");
      var list = menu && menu.getBoundingClientRect();
      var top = list && list.height ? Math.min(box.top, list.top) : box.top;
      lift = Math.max(0, window.innerHeight - top - 8);
    }
    document.documentElement.style.setProperty("--toast-lift", lift + "px");
  }
  document.addEventListener("alpine:init", function () {
    window.Alpine.data("toasts", function () {
      return {
        items: [],
        following: false,
        since: 0,
        from: null, // where the focus was before it came to a message
        init: function () {
          var self = this;
          window.addEventListener("app:toast", function (e) { self.push(e.detail); });
          var flash = document.getElementById("flash");
          if (flash) self.push({ level: flash.dataset.level, message: flash.dataset.message });
        },
        push: function (t) {
          if (!t || !t.message) return;
          var level = t.level || "info";
          // The same message again stands in the place of the old one: a repeated action
          // does not make a pile. A new element, so that a screen reader says it once more.
          this.items = this.items.filter(function (x) { return x.level !== level || x.message !== t.message; });
          var item = {
            id: ++toastSeq, level: level, message: t.message, visible: true, timer: 0,
            stays: level === "error" || level === "warning", // until it is closed
          };
          this.items.push(item);
          this.makeRoom();
          if (!this.held()) this.wait(item);
          this.since = Date.now();
          this.follow();
        },
        // So few at once that they do not cover the page: the newest of those that stay, and
        // one that goes away by itself. News never takes the place of an unread error.
        makeRoom: function () {
          var narrow = window.matchMedia("(max-width: 767px)").matches;
          var shown = this.items.filter(function (t) { return t.visible; });
          var stay = shown.filter(function (t) { return t.stays; });
          var pass = shown.filter(function (t) { return !t.stays; });
          stay.slice(0, narrow ? -2 : -3).concat(pass.slice(0, -1)).forEach(function (t) {
            this.dismiss(t.id);
          }, this);
        },
        wait: function (item) {
          if (item.stays) return;
          var self = this;
          clearTimeout(item.timer);
          item.timer = setTimeout(function () { self.dismiss(item.id); }, 4000);
        },
        // While the pointer or the focus is on a message, none of them goes away.
        held: function () { return !!this.$root.querySelector(":hover, :focus"); },
        hold: function (e) {
          if (e.type === "focusin" && !this.$root.contains(e.relatedTarget)) this.from = e.relatedTarget;
          this.items.forEach(function (t) { clearTimeout(t.timer); });
        },
        release: function (e) {
          if (this.$root.contains(e.relatedTarget) || this.held()) return;
          this.items.forEach(this.wait, this);
        },
        // Closed from the keyboard: the focus goes to the next message, or back to where it was.
        close: function (id) {
          var root = this.$root;
          var shown = this.items.filter(function (t) { return t.visible && t.id !== id; });
          var keyboard = !!root.querySelector(".toast-close:focus-visible");
          this.dismiss(id);
          // The pointer has nothing to leave any more: the others go on waiting.
          if (!keyboard) return shown.forEach(this.wait, this);
          var next = shown.length ? root.querySelector('[data-toast="' + shown[0].id + '"] .toast-close') : this.from;
          if (next && next.isConnected && next.focus) next.focus({ preventScroll: true });
        },
        // While a message is shown: the page may scroll, grow or get the bar at any moment.
        // One that stays is followed less often after a while: a phone need not work for it.
        follow: function () {
          if (this.following) return;
          this.following = true;
          var self = this;
          (function step() {
            liftToasts();
            self.following = self.items.length > 0;
            if (!self.following) return;
            if (Date.now() - self.since < 8000) window.requestAnimationFrame(step);
            else setTimeout(step, 250);
          })();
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
  var narrow = window.matchMedia("(max-width: 639px)");
  function set(open) {
    document.querySelectorAll('details[data-fold-narrow="1"]').forEach(function (el) { el.open = open; });
  }
  if (narrow.matches) set(false);
  // A phone turned on its side has no line to open them with: they are shown.
  narrow.addEventListener("change", function () { if (!narrow.matches) set(true); });
});

  // ---- <details class="fold">: the row the address names opens by itself -----------------
  // (/admin/options#logo, /admin/modules#fn-shop), whether the name is the row's own or of
  // something inside it, however deep.
  function openFold() {
    var id = "";
    try { id = decodeURIComponent(location.hash.slice(1)); } catch (err) { return; }
    var target = id && document.getElementById(id);
    if (!target) return;
    // What is folded on a phone only (core/partials/_rows.html): its handle stands beside it.
    var part = target.closest(".row-list > tbody > tr, .phone-fold");
    var handle = part && part.querySelector(".row-toggle");
    if (handle) handle.open = true;
    var fold = target.closest("details.fold-item");
    if (!fold && !handle) return;
    for (; fold; fold = fold.parentElement && fold.parentElement.closest("details.fold-item")) fold.open = true;
    target.scrollIntoView();
  }
  document.addEventListener("DOMContentLoaded", openFold);
  window.addEventListener("hashchange", openFold);
  // The same link again, after the row was closed: the address does not change.
  document.addEventListener("click", function (e) {
    var link = e.target.closest && e.target.closest("a[href^='#']");
    if (link && link.hash && link.hash === location.hash) openFold();
  });

  // A field the browser refuses (too short, required) inside a closed row: the row opens, or
  // the browser has nowhere to show the reason and the button seems to do nothing.
  function openAround(field) {
    for (var el = field.parentElement; el; el = el.parentElement) {
      if (el.tagName === "DETAILS") el.open = true;
      if (el.matches(".row-list > tbody > tr, .phone-fold")) {
        var handle = el.querySelector(".row-toggle");
        if (handle) handle.open = true;
      }
    }
  }
  document.addEventListener("invalid", function (e) { openAround(e.target); }, true);

  // A closed row of a form says whether it holds something: [data-fold-filled] in its line
  // is true to the fields while they are filled, and when the browser's Back brings them back.
  function tellFilled(fold) {
    var mark = fold && fold.querySelector(":scope > summary [data-fold-filled]");
    if (!mark || fold.querySelector("[data-fold-holds]")) return; // a scan that is already kept
    mark.hidden = !Array.prototype.some.call(fold.querySelectorAll("input, select, textarea"), function (el) {
      if (el.type === "hidden") return false;
      if (el.type === "checkbox" || el.type === "radio") return el.checked;
      return el.value.trim() !== (el.getAttribute("data-fold-default") || "");
    });
  }
  ["input", "change"].forEach(function (name) {
    document.addEventListener(name, function (e) {
      if (e.target.closest) tellFilled(e.target.closest("details.fold-item"));
    });
  });
  window.addEventListener("pageshow", function () {
    document.querySelectorAll("details.fold-item").forEach(tellFilled);
  });

  // ---- What is ticked now: <section data-ticks> ------------------------------------------
  // data-ticks-count="name": how many boxes of that name are ticked in the section;
  // data-ticks-names="name name": their data-name, or data-none. Counted from the boxes
  // themselves, also when the browser's Back brings them back ticked ("pageshow").
  // data-ticks-need="name": a button that waits until a box of that name is ticked;
  // data-ticks-all="name": the box that ticks them all is ticked while all of them are;
  // data-ticks-shown / data-ticks-hidden: words that are true only with / without scripts.
  function ticked(root, names) {
    return Array.prototype.filter.call(root.querySelectorAll("input[type=checkbox]:checked"), function (box) {
      return names.split(" ").indexOf(box.name) >= 0;
    });
  }
  function tellTicks() {
    document.querySelectorAll("[data-ticks]").forEach(function (root) {
      root.querySelectorAll("[data-ticks-count]").forEach(function (el) {
        if (el.closest("[data-ticks]") !== root) return;
        el.textContent = ticked(root, el.getAttribute("data-ticks-count")).length;
      });
      root.querySelectorAll("[data-ticks-names]").forEach(function (el) {
        if (el.closest("[data-ticks]") !== root) return;
        el.textContent = ticked(root, el.getAttribute("data-ticks-names")).map(function (box) {
          return box.getAttribute("data-name");
        }).join(", ") || el.getAttribute("data-none");
      });
      root.querySelectorAll("[data-ticks-need]").forEach(function (el) {
        if (el.closest("[data-ticks]") !== root) return;
        el.disabled = !ticked(root, el.getAttribute("data-ticks-need")).length;
      });
      root.querySelectorAll("[data-ticks-all]").forEach(function (el) {
        if (el.closest("[data-ticks]") !== root) return;
        var name = el.getAttribute("data-ticks-all");
        el.checked = !root.querySelector('input[name="' + name + '"]:not(:checked):not(:disabled)');
      });
      root.querySelectorAll("[data-ticks-shown]").forEach(function (el) { el.hidden = false; });
      root.querySelectorAll("[data-ticks-hidden]").forEach(function (el) { el.hidden = true; });
    });
  }
  document.addEventListener("DOMContentLoaded", tellTicks);
  document.addEventListener("change", function (e) {
    if (e.target.closest && e.target.closest("[data-ticks]")) tellTicks();
  });
  window.addEventListener("pageshow", tellTicks);
  document.addEventListener("htmx:afterSettle", tellTicks); // another list of boxes came

  // ---- Print: <button data-print> (the theme toggle lives in static/js/theme.js) -------
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-print]")) window.print();
  });

  // ---- Copy to clipboard: <button data-copy="text"> -----------------------------------
  // Plain HTTP on a local network (http://server:8000): the clipboard API is not there,
  // so a hidden text area and the old "copy" command do the work.
  function copyByCommand(text) {
    return new Promise(function (resolve, reject) {
      var active = document.activeElement;
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.top = "0";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
      document.body.removeChild(area);
      if (active && active.focus) active.focus({ preventScroll: true });
      if (ok) resolve(); else reject(new Error("copy"));
    });
  }
  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext) {
      return navigator.clipboard.writeText(text).catch(function () { return copyByCommand(text); });
    }
    return copyByCommand(text);
  }
  window.appCopy = copyText;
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
  // A read-only field with a link or a code: a click or Tab selects the whole value.
  function selectField(e) {
    var field = e.target.closest && e.target.closest("[data-select-all]");
    if (field && typeof field.select === "function") field.select();
  }
  document.addEventListener("focusin", selectField);
  document.addEventListener("click", selectField);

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

  // ---- Loading bar (ST-2): <div data-page-progress> of core/base.html ------------------
  // Shown only when something takes longer than PROGRESS_DELAY_MS, so quick answers do not
  // flash it. Counted: several requests at once keep it on until the last one ends.
  var PROGRESS_DELAY_MS = 300;
  var progressCount = 0;
  var progressTimer = null;
  function progressBar() { return document.querySelector("[data-page-progress]"); }
  function progressStart() {
    progressCount += 1;
    if (progressCount !== 1) return;
    clearTimeout(progressTimer);
    progressTimer = setTimeout(function () {
      var bar = progressBar();
      if (bar && progressCount > 0) bar.classList.add("page-progress-on");
    }, PROGRESS_DELAY_MS);
  }
  function progressStop(all) {
    progressCount = all ? 0 : Math.max(0, progressCount - 1);
    if (progressCount) return;
    clearTimeout(progressTimer);
    var bar = progressBar();
    if (bar) bar.classList.remove("page-progress-on");
  }

  // ---- No second submit while the first is on its way (ST-1) -------------------------
  // A POST form (ordinary or HTMX) disables its submit buttons, with aria-busy="true", until
  // the answer comes. GET forms (filters, search) are never blocked. Opt out with
  // data-allow-resubmit on the form, the button or a parent of them.
  // An ordinary form is unblocked by the next page; when the browser stays on this page
  // (a file download, the page restored from the back-forward cache) by "pageshow" or,
  // at the latest, after RESUBMIT_FALLBACK_MS.
  var RESUBMIT_FALLBACK_MS = 15000;
  function allowsResubmit(el) { return !!(el && el.closest && el.closest("[data-allow-resubmit]")); }
  function isSubmitButton(el) {
    if (!el || !el.tagName) return false;
    var type = (el.getAttribute("type") || "").toLowerCase();
    if (el.tagName === "BUTTON") return type === "" || type === "submit";
    return el.tagName === "INPUT" && (type === "submit" || type === "image");
  }
  function submitButtonsOf(form) {
    return Array.prototype.filter.call(form.elements, isSubmitButton);
  }
  function lockButtons(buttons) {
    var locked = [];
    buttons.forEach(function (b) {
      if (!b || b.disabled) return;  // disabled by the page itself: not ours to enable later
      b.disabled = true;
      b.setAttribute("aria-busy", "true");
      b.setAttribute("data-busy-lock", "");
      locked.push(b);
    });
    return locked;
  }
  function unlockButtons(buttons) {
    buttons.forEach(function (b) {
      if (!b.hasAttribute("data-busy-lock")) return;
      b.disabled = false;
      b.removeAttribute("aria-busy");
      b.removeAttribute("data-busy-lock");
    });
  }
  function releaseForm(form) {
    if (!form || !form.hasAttribute("data-busy")) return;
    form.removeAttribute("data-busy");
    unlockButtons(submitButtonsOf(form));
  }
  function attrOf(form, submitter, name) {
    var value = submitter && submitter.hasAttribute("form" + name) ? submitter.getAttribute("form" + name) : form.getAttribute(name);
    return (value || "").toLowerCase();
  }

  // The second submit of a busy form goes nowhere: neither to the confirm dialog nor to
  // HTMX nor to the server (it covers Enter in a field and the moment before the buttons
  // are disabled).
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (form && form.hasAttribute && form.hasAttribute("data-busy")) {
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  }, true);

  // An ordinary POST form on its way (HTMX forms have their default prevented by HTMX and
  // are handled by the HTMX events below; a cancelled confirm prevents it too).
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (e.defaultPrevented || !(form instanceof HTMLFormElement)) return;
    var submitter = e.submitter || null;
    var method = attrOf(form, submitter, "method") || "get";
    if (method === "get" || method === "dialog") return;
    var target = attrOf(form, submitter, "target");
    if (target && target !== "_self") return;  // the answer opens elsewhere: this page stays usable
    if (allowsResubmit(form) || allowsResubmit(submitter)) return;
    form.setAttribute("data-busy", "");
    progressStart();
    // Disabled a moment later: the browser collects the form's data right after this
    // event, and a disabled submitter would not send its name and value.
    var buttons = submitButtonsOf(form);
    setTimeout(function () { if (form.hasAttribute("data-busy")) lockButtons(buttons); }, 0);
    setTimeout(function () { releaseForm(form); progressStop(); }, RESUBMIT_FALLBACK_MS);
  });

  // Back to a page kept by the browser (the back button): nothing is on its way any more.
  window.addEventListener("pageshow", function () {
    document.querySelectorAll("form[data-busy]").forEach(releaseForm);
    unlockButtons(Array.prototype.slice.call(document.querySelectorAll("[data-busy-lock]")));
    document.querySelectorAll("[data-busy-target]").forEach(function (el) {
      el.removeAttribute("aria-busy");
      el.removeAttribute("data-busy-target");
    });
    progressStop(true);
  });

  // HTMX: a request started by a submit (or by an hx-post button) locks its buttons; any
  // request marks its target aria-busy and feeds the loading bar. Everything is undone
  // when the request ends in any way ("loadend": answer, error, abort, timeout), also when
  // the element that started it has been replaced by the answer.
  function htmxLockable(detail) {
    var cfg = detail.requestConfig || {};
    var elt = detail.elt;
    if ((cfg.verb || "get").toLowerCase() === "get") return null;
    var ev = cfg.triggeringEvent;
    var submitter = ev && ev.submitter ? ev.submitter : null;
    if (allowsResubmit(elt) || allowsResubmit(submitter)) return null;
    if (elt && elt.tagName === "FORM" && ev && ev.type === "submit") return elt;
    if (isSubmitButton(elt)) return elt;
    return null;
  }
  document.addEventListener("htmx:beforeRequest", function (e) {
    var host = htmxLockable(e.detail);
    if (host && host.hasAttribute("data-busy")) e.preventDefault();
  });
  document.addEventListener("htmx:beforeSend", function (e) {
    var detail = e.detail;
    var xhr = detail.xhr;
    var host = htmxLockable(detail);
    var locked = [];
    if (host) {
      host.setAttribute("data-busy", "");
      locked = lockButtons(host.tagName === "FORM" ? submitButtonsOf(host) : [host]);
    }
    var target = detail.target;
    var marked = false;
    if (target && target.getAttribute && target.getAttribute("aria-busy") !== "true") {
      target.setAttribute("aria-busy", "true");
      target.setAttribute("data-busy-target", "");
      marked = true;
    }
    progressStart();
    if (!xhr || !xhr.addEventListener) return;
    xhr.addEventListener("loadend", function () {
      if (host) host.removeAttribute("data-busy");
      unlockButtons(locked);
      if (marked) {
        target.removeAttribute("aria-busy");
        target.removeAttribute("data-busy-target");
      }
      progressStop();
    }, { once: true });
  });

  // ---- Confirm dialogs (A14) ---------------------------------------------------------
  // The trigger may name the dialog's title and its button: data-confirm-title,
  // data-confirm-label (on the form, the button or the hx-confirm element). Without them
  // the texts of core/base.html stay. The focus starts on «Скасувати», so Enter never
  // confirms by itself.
  function confirmTexts(els) {
    var texts = { title: "", label: "" };
    els.forEach(function (el) {
      if (!el || !el.closest) return;
      var t = el.closest("[data-confirm-title]");
      var l = el.closest("[data-confirm-label]");
      if (!texts.title && t) texts.title = t.getAttribute("data-confirm-title");
      if (!texts.label && l) texts.label = l.getAttribute("data-confirm-label");
    });
    return texts;
  }
  function setText(el, text) {
    if (!el) return;
    if (el.dataset.defaultText === undefined) el.dataset.defaultText = el.textContent.trim();
    el.textContent = text || el.dataset.defaultText;
  }
  function confirmDialog(message, texts) {
    var dlg = document.getElementById("confirm-dialog");
    if (!dlg || typeof dlg.showModal !== "function") return Promise.resolve(window.confirm(message));
    texts = texts || {};
    dlg.querySelector("[data-confirm-message]").textContent = message;
    setText(dlg.querySelector("[data-confirm-dialog-title]"), texts.title);
    setText(dlg.querySelector("[data-confirm-dialog-ok]"), texts.label);
    dlg.returnValue = "";
    dlg.showModal();
    var cancel = dlg.querySelector("[data-confirm-dialog-cancel]");
    if (cancel) cancel.focus();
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
    confirmDialog(form.dataset.confirm, confirmTexts([submitter, form])).then(function (ok) {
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
    var ev = e.detail.triggeringEvent;
    var texts = confirmTexts([ev && ev.submitter, e.detail.elt]);
    confirmDialog(e.detail.question, texts).then(function (ok) { if (ok) e.detail.issueRequest(true); });
  });

  // ---- Form errors (ST-3) ------------------------------------------------------------
  // A page (or an HTMX answer) with errors puts the focus on the error summary
  // (core/partials/_error_summary.html), or else on the first field with
  // aria-invalid="true", opening its tab first. A link of the summary focuses its field.
  function revealInTabs(el) {
    var panel = el.closest && el.closest("[data-tab-panel]");
    var bar = document.querySelector("[data-tabs]");
    if (panel && bar && panel.classList.contains("tab-panel-off")) showTab(bar, panel.dataset.tabPanel, false);
  }
  // Centre the element before focusing it: the browser's own scroll on focus stops at
  // the screen edge, where a phone keeps it behind the sticky .save-bar or the bottom nav.
  function focusInView(el) {
    if (el.scrollIntoView) el.scrollIntoView({ block: "center" });
    el.focus({ preventScroll: true });
  }
  function focusErrors(root) {
    if (!root || !root.querySelector) return;
    var el = root.querySelector("[data-error-summary]") || root.querySelector('[aria-invalid="true"]');
    if (!el && root.matches && root.matches("[data-error-summary], [aria-invalid='true']")) el = root;
    if (!el) return;
    revealInTabs(el);
    focusInView(el);
  }
  document.addEventListener("DOMContentLoaded", function () { focusErrors(document); });
  document.addEventListener("htmx:afterSettle", function (e) {
    // Only what an answer brought in (the event comes from each new element); the first
    // load of the page is handled above.
    if (e.detail && e.detail.xhr && e.target.isConnected) focusErrors(e.target);
  });
  document.addEventListener("click", function (e) {
    var link = e.target.closest && e.target.closest("[data-error-summary] a[href^='#']");
    if (!link) return;
    var field = document.getElementById(decodeURIComponent(link.getAttribute("href").slice(1)));
    if (!field) return;
    e.preventDefault();
    revealInTabs(field);
    openAround(field); // its section may have been closed since
    focusInView(field);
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
    if (bar.getAttribute("role") === "tablist") roveTabs(bar);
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

  // Every role="tablist" by keyboard (A16, the WAI-ARIA tabs pattern): only the selected
  // tab is a Tab stop (roving tabindex); Left / Right (Up / Down when the list has
  // aria-orientation="vertical"), Home and End move between the tabs and select them.
  function tabsOf(list) {
    return Array.prototype.filter.call(list.querySelectorAll('[role="tab"]'), function (t) {
      return t.closest('[role="tablist"]') === list && !t.disabled;
    });
  }
  function roveTabs(list) {
    var tabs = tabsOf(list);
    var current = tabs.filter(function (t) { return t.getAttribute("aria-selected") === "true"; })[0] || tabs[0];
    tabs.forEach(function (t) { t.setAttribute("tabindex", t === current ? "0" : "-1"); });
  }
  function roveAll(root) {
    if (!root || !root.querySelectorAll) return;
    if (root.matches && root.matches('[role="tablist"]')) roveTabs(root);
    root.querySelectorAll('[role="tablist"]').forEach(roveTabs);
  }
  document.addEventListener("DOMContentLoaded", function () { roveAll(document); });
  document.addEventListener("htmx:load", function (e) { roveAll(e.detail && e.detail.elt); });
  document.addEventListener("keydown", function (e) {
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    var tab = e.target.closest && e.target.closest('[role="tab"]');
    var list = tab && tab.closest('[role="tablist"]');
    if (!list) return;
    var vertical = list.getAttribute("aria-orientation") === "vertical";
    var tabs = tabsOf(list);
    var i = tabs.indexOf(tab);
    var n = tabs.length;
    var next = null;
    if (e.key === (vertical ? "ArrowDown" : "ArrowRight")) next = tabs[(i + 1) % n];
    else if (e.key === (vertical ? "ArrowUp" : "ArrowLeft")) next = tabs[(i - 1 + n) % n];
    else if (e.key === "Home") next = tabs[0];
    else if (e.key === "End") next = tabs[n - 1];
    if (!next) return;
    e.preventDefault();
    var bar = next.closest("[data-tabs]");
    if (next.dataset.tab !== undefined && bar) {
      showTab(bar, next.dataset.tab, true);
    } else {
      tabs.forEach(function (t) { t.setAttribute("tabindex", t === next ? "0" : "-1"); });
    }
    next.focus();
  });

  // (The quick search of the top bar lives in static/js/search.js.)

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
  // The "previous value" is the default state of the control (defaultSelected,
  // defaultChecked): the page renders it, and every successful request makes the values
  // it carried the new defaults.
  function choiceControls(el) {
    if (!el || !el.tagName) return [];
    if (el.tagName === "FORM") return Array.prototype.slice.call(el.elements);
    return el.tagName === "SELECT" || el.tagName === "INPUT" ? [el] : [];
  }
  function isChoice(c) { return c.tagName === "SELECT" || c.type === "checkbox" || c.type === "radio"; }
  function restoreChoice(c) {
    if (c.tagName === "SELECT") {
      for (var i = 0; i < c.options.length; i++) c.options[i].selected = c.options[i].defaultSelected;
    } else if (c.type === "checkbox" || c.type === "radio") {
      c.checked = c.defaultChecked;
    }
  }
  function commitChoice(c) {
    if (c.tagName === "SELECT") {
      for (var i = 0; i < c.options.length; i++) c.options[i].defaultSelected = c.options[i].selected;
    } else if (c.type === "checkbox" || c.type === "radio") {
      c.defaultChecked = c.checked;
    }
  }
  document.addEventListener("htmx:afterRequest", function (e) {
    var el = e.detail.elt;
    var status = e.detail.xhr ? e.detail.xhr.status : 0;
    // Not e.detail.successful: a 400/422 with a form is swapped in as a success (above).
    if (!(status >= 200 && status < 400) || !el || !el.isConnected) return;
    choiceControls(el).filter(isChoice).forEach(commitChoice);
  });
  document.addEventListener("htmx:responseError", function (e) {
    var el = e.detail.elt;
    if (el && el.tagName === "SELECT") restoreChoice(el);
    if (el && el.tagName === "FORM") {
      el.querySelectorAll("input[type=checkbox]").forEach(restoreChoice);
    }
  });
  // No connection (ST-4): the controls whose change started the request go back to their
  // previous values. A form sent with its button keeps what was typed, to send it again.
  document.addEventListener("htmx:sendError", function (e) {
    var el = e.detail.elt;
    var ev = e.detail.requestConfig && e.detail.requestConfig.triggeringEvent;
    if (el && !(ev && ev.type === "submit")) {
      var controls = choiceControls(el);
      if (ev && ev.target && controls.indexOf(ev.target) < 0) controls = controls.concat(choiceControls(ev.target));
      controls.filter(isChoice).forEach(restoreChoice);
    }
    window.dispatchEvent(new CustomEvent("app:toast", {
      detail: { level: "error", message: document.documentElement.dataset.offlineMessage || "Network error" },
    }));
  });

  // ---- The list a page was opened from: its back link leads to it as it was filtered.
  // Kept for this tab of the browser only, by the address of the list, and let go at the
  // sign-in page: the next person starts with whole lists.
  var LISTS_KEY = "scm-lists";
  function keptLists() {
    try { return JSON.parse(sessionStorage.getItem(LISTS_KEY)) || {}; } catch (err) { return {}; }
  }
  if (window.location.pathname === "/login") {
    try { sessionStorage.removeItem(LISTS_KEY); } catch (err) { /* ignore */ }
  }
  window.addEventListener("pagehide", function () {
    var form = document.querySelector("[data-filter-form]");
    if (!form || form.getAttribute("action") !== window.location.pathname) return;
    var lists = keptLists();
    lists[window.location.pathname] = window.location.search;
    try { sessionStorage.setItem(LISTS_KEY, JSON.stringify(lists)); } catch (err) { /* ignore */ }
  });
  function leadBack() {
    var lists = keptLists();
    document.querySelectorAll("a.breadcrumb[href], a[data-back-list]").forEach(function (a) {
      var path = a.getAttribute("href").split("?")[0];
      if (lists[path]) a.setAttribute("href", path + lists[path]);
    });
  }
  leadBack();
  window.addEventListener("pageshow", function (e) { if (e.persisted) leadBack(); });
})();
