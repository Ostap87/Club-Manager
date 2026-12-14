// Guided tours and the help dialog (core/partials/_help.html).
// The server renders the steps of the tours of this page into #tour; here they are shown
// one by one: a ring around the element a step is about and a small card with the text.
(function () {
  "use strict";

  var MARGIN = 12;
  var state = null; // { steps: [...], index: 0 }

  function el(id) { return document.getElementById(id); }

  // The first visible element for a selector (the top bar exists twice: wide and narrow).
  function visible(selector) {
    var found;
    try { found = document.querySelectorAll(selector); } catch (e) { return null; }
    for (var i = 0; i < found.length; i++) {
      var r = found[i].getBoundingClientRect();
      if (r.width > 0 && r.height > 0 && r.right > 0 && r.left < window.innerWidth) return found[i];
    }
    return null;
  }

  function stepsOf(key) {
    var list = document.querySelector('#tour [data-tour="' + key + '"]');
    if (!list) return [];
    var steps = [];
    list.querySelectorAll("li").forEach(function (li) {
      var selector = li.dataset.selector;
      // A step about something this user does not have on the page is left out.
      if (selector && !visible(selector)) return;
      steps.push({ selector: selector, title: li.dataset.title, text: li.dataset.text });
    });
    return steps;
  }

  function place() {
    if (!state) return;
    var step = state.steps[state.index];
    var ring = el("tour-ring"), pop = el("tour-pop");
    var target = step.selector ? visible(step.selector) : null;
    var pw = pop.offsetWidth, ph = pop.offsetHeight;
    var vw = window.innerWidth, vh = window.innerHeight;
    if (!target) {
      ring.hidden = true;
      pop.style.left = Math.max(MARGIN, (vw - pw) / 2) + "px";
      pop.style.top = Math.max(MARGIN, (vh - ph) / 3) + "px";
      return;
    }
    var r = target.getBoundingClientRect();
    ring.hidden = false;
    ring.style.left = (r.left - 6) + "px";
    ring.style.top = (r.top - 6) + "px";
    ring.style.width = (r.width + 12) + "px";
    ring.style.height = (r.height + 12) + "px";
    // Below the element when there is room, else above, else beside it, else in the middle.
    var left = Math.min(Math.max(MARGIN, r.left), vw - pw - MARGIN);
    var top;
    if (r.bottom + MARGIN + ph <= vh) top = r.bottom + MARGIN;
    else if (r.top - MARGIN - ph >= 0) top = r.top - MARGIN - ph;
    else {
      top = Math.max(MARGIN, Math.min(r.top, vh - ph - MARGIN));
      if (r.right + MARGIN + pw <= vw) left = r.right + MARGIN;
      else if (r.left - MARGIN - pw >= 0) left = r.left - MARGIN - pw;
      else top = Math.max(MARGIN, (vh - ph) / 2);
    }
    pop.style.left = Math.max(MARGIN, left) + "px";
    pop.style.top = top + "px";
  }

  function show() {
    var step = state.steps[state.index];
    var last = state.index === state.steps.length - 1;
    var count = el("tour-count");
    count.textContent = count.dataset.template
      .replace("{n}", state.index + 1).replace("{total}", state.steps.length);
    count.hidden = state.steps.length < 2;
    el("tour-title").textContent = step.title;
    el("tour-text").textContent = step.text;
    var next = document.querySelector("[data-tour-next]");
    next.textContent = last ? next.dataset.done : next.dataset.next;
    document.querySelector("[data-tour-back]").hidden = state.index === 0;
    var target = step.selector ? visible(step.selector) : null;
    if (target) target.scrollIntoView({ block: "center", inline: "nearest" });
    place();
    el("tour-pop").focus({ preventScroll: true });
  }

  function start(key, auto) {
    var steps = stepsOf(key);
    if (!steps.length) return;
    var help = el("help-dialog");
    if (help && help.open) help.close();
    state = { steps: steps, index: 0 };
    el("tour-backdrop").hidden = false;
    el("tour-pop").hidden = false;
    show();
    if (auto) remember(key);
  }

  function stop() {
    state = null;
    ["tour-backdrop", "tour-ring", "tour-pop"].forEach(function (id) { el(id).hidden = true; });
  }

  // A tour that started by itself does not start again for this user.
  function remember(key) {
    var token = document.querySelector('#tour [name="csrf_token"]');
    fetch("/tours/seen", {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        "X-CSRF-Token": token ? token.value : "",
      },
      body: "key=" + encodeURIComponent(key),
    }).catch(function () { /* offline: it will simply be offered again */ });
  }

  document.addEventListener("click", function (e) {
    var open = e.target.closest("[data-help-open]");
    if (open) {
      var dlg = el("help-dialog");
      if (dlg && !dlg.open) dlg.showModal();
      return;
    }
    var starter = e.target.closest("[data-tour-start]");
    if (starter) { start(starter.dataset.tourStart, false); return; }
    if (!state) return;
    if (e.target.closest("[data-tour-skip]")) { stop(); return; }
    if (e.target.closest("[data-tour-back]")) {
      if (state.index > 0) { state.index -= 1; show(); }
      return;
    }
    if (e.target.closest("[data-tour-next]")) {
      if (state.index < state.steps.length - 1) { state.index += 1; show(); } else stop();
    }
  });

  document.addEventListener("keydown", function (e) {
    if (!state) return;
    if (e.key === "Escape") { e.preventDefault(); stop(); }
    else if (e.key === "ArrowRight" && state.index < state.steps.length - 1) { state.index += 1; show(); }
    else if (e.key === "ArrowLeft" && state.index > 0) { state.index -= 1; show(); }
  });
  window.addEventListener("resize", place);
  window.addEventListener("scroll", place, true);

  document.addEventListener("DOMContentLoaded", function () {
    var box = el("tour");
    if (!box) return;
    var asked = new URLSearchParams(window.location.search).get("tour");
    var first = box.querySelector("[data-tour]");
    if (asked && first) start(first.dataset.tour, false);
    else if (box.dataset.tourAuto) start(box.dataset.tourAuto, true);
  });
})();
