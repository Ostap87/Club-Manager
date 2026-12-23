// «Підтвердьте, що це ви» (app/core/auth/confirm.py): the password or a code once more
// before rights, bulk personal data and backups. Asked before anything is sent, so what was
// typed stays on the page.
//   <form data-confirm-again>, <a data-confirm-again href="...">: asked when the server says
//     the session is not confirmed now. data-confirm-again-unless="role:parent,athlete":
//     not asked while the field has one of these values.
//   HTMX requests need no mark: the refusal has the header X-Confirm-Again, and the same
//     request is sent once more after the answer.
// Without this file the server asks on a page of its own.
(function () {
  "use strict";
  var API = "/api/v1/auth/confirm";
  var HEADER = "X-Confirm-Again";

  // The dialog waits in a <template>: a form nobody sees is not among the forms of the page.
  function dialog() {
    var dlg = document.getElementById("confirm-again");
    var box = document.getElementById("confirm-again-template");
    if (!dlg && box) {
      document.body.appendChild(box.content.cloneNode(true));
      dlg = document.getElementById("confirm-again");
      if (window.htmx) window.htmx.trigger(dlg, "htmx:load", { elt: dlg }); // the eye of the password
    }
    return dlg;
  }
  function csrf() {
    try { return JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-CSRF-Token"] || ""; } catch (err) { return ""; }
  }
  function offline() {
    window.dispatchEvent(new CustomEvent("app:toast", {
      detail: { level: "error", message: document.documentElement.dataset.offlineMessage || "Network error" },
    }));
  }

  // Resolves true when confirmed, false when the person cancelled.
  function ask() {
    var dlg = dialog();
    var form = dlg.querySelector("[data-confirm-again-form]");
    var input = dlg.querySelector("#confirm-again-secret");
    var error = dlg.querySelector("[data-confirm-again-error]");
    var cancel = dlg.querySelector("[data-confirm-again-cancel]");
    function say(text) {
      error.textContent = text || "";
      error.hidden = !text;
      if (text) {
        input.setAttribute("aria-invalid", "true");
        input.setAttribute("aria-describedby", "confirm-again-error");
      } else {
        input.removeAttribute("aria-invalid");
        input.removeAttribute("aria-describedby");
      }
    }
    say("");
    input.value = "";
    dlg.showModal();
    input.focus();
    return new Promise(function (resolve) {
      var ok = false;
      var busy = false;
      function submit(e) {
        e.preventDefault();
        if (busy || !input.value) return;
        busy = true;
        fetch(API, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() },
          body: JSON.stringify({ secret: input.value }),
        }).then(function (r) {
          if (r.status === 401) { window.location.reload(); return null; }
          return r.json().then(function (data) {
            if (r.ok) { ok = true; dlg.close(); return; }
            say(typeof data.detail === "string" ? data.detail : "");
            input.select();
          });
        }).catch(offline).then(function () { busy = false; });
      }
      function stop() { dlg.close(); }
      form.addEventListener("submit", submit);
      cancel.addEventListener("click", stop);
      dlg.addEventListener("close", function () {
        form.removeEventListener("submit", submit);
        cancel.removeEventListener("click", stop);
        input.value = "";
        resolve(ok);
      }, { once: true });
    });
  }

  // True at once when the session is confirmed now (or it cannot be found out: then the
  // server decides), otherwise what the person answers.
  function ensure() {
    var dlg = dialog();
    if (!dlg || typeof dlg.showModal !== "function") return Promise.resolve(true);
    return fetch(API, { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : { confirmed: true }; })
      .catch(function () { return { confirmed: true }; })
      .then(function (state) { return state.confirmed ? true : ask(); });
  }

  function spared(form) {
    var rule = (form.getAttribute("data-confirm-again-unless") || "").split(":");
    var field = rule[1] && form.elements[rule[0]];
    return !!field && rule[1].split(",").indexOf(field.value) >= 0;
  }

  // After the question of data-confirm (static/js/app.js), which stops the first submit.
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (e.defaultPrevented || !form.hasAttribute || !form.hasAttribute("data-confirm-again")) return;
    if (form.dataset.confirmedAgain === "1" || spared(form)) return;
    e.preventDefault();
    e.stopPropagation();
    if (form.dataset.confirmAgainBusy === "1") return;
    form.dataset.confirmAgainBusy = "1";
    var submitter = e.submitter;
    ensure().then(function (ok) {
      form.dataset.confirmAgainBusy = "";
      if (!ok) { if (submitter) submitter.focus(); return; }
      form.dataset.confirmedAgain = "1";
      form.dataset.confirmed = "1";
      if (form.requestSubmit) form.requestSubmit(submitter || undefined); else form.submit();
      form.dataset.confirmed = "";
      form.dataset.confirmedAgain = "";
    });
  }, true);

  document.addEventListener("click", function (e) {
    var link = e.target.closest && e.target.closest("a[data-confirm-again]");
    if (!link || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    ensure().then(function (ok) { if (ok) window.location.href = link.href; });
  });

  // ---- HTMX ----
  var replaying = false;
  document.addEventListener("htmx:beforeOnLoad", function (e) {
    var d = e.detail;
    if (!d.xhr || d.xhr.status !== 403 || !d.xhr.getResponseHeader(HEADER)) return;
    e.preventDefault();
    var cfg = d.requestConfig;
    var values = cfg.formData || cfg.parameters;
    ask().then(function (ok) {
      if (!d.elt.isConnected) return;
      if (!ok) {
        // The controls go back to what is saved, as after any refusal (static/js/app.js).
        window.htmx.trigger(d.elt, "htmx:responseError", d);
        return;
      }
      var again = { source: d.elt, values: values, target: d.target };
      var swap = d.elt.closest("[hx-swap]");
      if (swap) again.swap = swap.getAttribute("hx-swap");
      replaying = true;
      try { window.htmx.ajax(cfg.verb.toUpperCase(), cfg.path, again); } finally { replaying = false; }
    });
  });
  // The same request once more: what hx-confirm asks has been answered already.
  document.addEventListener("htmx:confirm", function (e) {
    if (!replaying || !e.detail.question) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    e.detail.issueRequest(true);
  }, true);
})();
