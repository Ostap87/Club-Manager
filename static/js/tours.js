// Guided tours and the help dialog (core/partials/_help.html).
// The server renders the steps of the tours of this page into #tour; here they are shown
// one by one: a ring around the element a step is about and a small card with the text.
(function () {
  "use strict";

  var MARGIN = 12;
  var state = null; // { steps: [...], index: 0, opener: element focused before the tour }

  function el(id) { return document.getElementById(id); }

  // The first visible element named data-guide="name" (the top bar exists twice: wide
  // and narrow; on a narrow screen the menu button stands for the menu).
  function visible(name) {
    var found = document.querySelectorAll('[data-guide="' + name + '"]');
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
      var target = li.dataset.target;
      // A step about something this user does not have on the page is left out.
      if (target && !visible(target)) return;
      steps.push({ target: target, title: li.dataset.title, text: li.dataset.text });
    });
    return steps;
  }

  function clamp(value, low, high) { return Math.max(low, Math.min(value, Math.max(low, high))); }

  function place() {
    if (!state) return;
    var step = state.steps[state.index];
    var ring = el("tour-ring"), pop = el("tour-pop");
    var target = step.target ? visible(step.target) : null;
    var pw = pop.offsetWidth, ph = pop.offsetHeight;
    var vw = window.innerWidth, vh = window.innerHeight;
    var r = target ? target.getBoundingClientRect() : null;
    // No element, or it was scrolled out of the window: the card goes to the middle.
    if (!r || r.bottom <= 0 || r.top >= vh) {
      ring.hidden = true;
      pop.style.left = clamp((vw - pw) / 2, MARGIN, vw - pw - MARGIN) + "px";
      pop.style.top = clamp((vh - ph) / 3, MARGIN, vh - ph - MARGIN) + "px";
      return;
    }
    ring.hidden = false;
    ring.style.left = (r.left - 6) + "px";
    ring.style.top = (r.top - 6) + "px";
    ring.style.width = (r.width + 12) + "px";
    ring.style.height = (r.height + 12) + "px";
    // Below the element when there is room, else above, else beside it, else over it.
    var left = r.left, top;
    if (r.bottom + MARGIN + ph <= vh) top = r.bottom + MARGIN;
    else if (r.top - MARGIN - ph >= 0) top = r.top - MARGIN - ph;
    else {
      top = r.top;
      if (r.right + MARGIN + pw <= vw) left = r.right + MARGIN;
      else if (r.left - MARGIN - pw >= 0) left = r.left - MARGIN - pw;
      else top = (vh - ph) / 2;
    }
    // The card never leaves the window, wherever the page was scrolled to.
    pop.style.left = clamp(left, MARGIN, vw - pw - MARGIN) + "px";
    pop.style.top = clamp(top, MARGIN, vh - ph - MARGIN) + "px";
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
    var target = step.target ? visible(step.target) : null;
    if (target) target.scrollIntoView({ block: "center", inline: "nearest" });
    place();
    next.focus({ preventScroll: true });
  }

  function move(by) {
    var index = state.index + by;
    if (index < 0) return;
    if (index >= state.steps.length) { stop(); return; }
    state.index = index;
    show();
  }

  function start(key, auto) {
    if (state) return;
    var steps = stepsOf(key);
    if (!steps.length) return;
    var help = el("help-dialog");
    if (help && help.open) help.close();
    state = { steps: steps, index: 0, opener: document.activeElement };
    el("tour-backdrop").hidden = false;
    el("tour-pop").hidden = false;
    show();
    if (auto) remember(key);
  }

  function stop() {
    var opener = state && state.opener;
    state = null;
    ["tour-backdrop", "tour-ring", "tour-pop"].forEach(function (id) { el(id).hidden = true; });
    if (opener && document.contains(opener) && opener.focus) opener.focus({ preventScroll: true });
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
    if (open && !state) {
      var dlg = el("help-dialog");
      if (dlg && !dlg.open) dlg.showModal();
      return;
    }
    var starter = e.target.closest("[data-tour-start]");
    if (starter) { start(starter.dataset.tourStart, false); return; }
    if (!state) return;
    if (e.target.closest("[data-tour-skip]")) stop();
    else if (e.target.closest("[data-tour-back]")) move(-1);
    else if (e.target.closest("[data-tour-next]")) move(1);
  });

  document.addEventListener("keydown", function (e) {
    if (!state) return;
    // A dialog on top of the tour (the quick search) handles its own keys.
    if (document.querySelector("dialog[open]")) return;
    if (e.key === "Tab") {
      // Keep the keyboard inside the card: the page under it is not available now.
      var items = Array.prototype.filter.call(
        el("tour-pop").querySelectorAll("button"), function (b) { return !b.hidden; });
      var at = items.indexOf(document.activeElement);
      var to = e.shiftKey ? (at <= 0 ? items.length - 1 : at - 1)
                          : (at === items.length - 1 || at < 0 ? 0 : at + 1);
      e.preventDefault();
      items[to].focus({ preventScroll: true });
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "Escape") { e.preventDefault(); stop(); }
    else if (e.key === "ArrowRight") move(1);
    else if (e.key === "ArrowLeft") move(-1);
  });
  window.addEventListener("resize", place);
  window.addEventListener("scroll", place, true);

  document.addEventListener("DOMContentLoaded", function () {
    var box = el("tour");
    if (!box) return;
    var params = new URLSearchParams(window.location.search);
    var first = box.querySelector("[data-tour]");
    if (params.has("tour") && first) {
      // "?tour=1" asks for the tour of the page once: a reload does not start it again.
      params.delete("tour");
      var query = params.toString();
      history.replaceState(null, "", window.location.pathname + (query ? "?" + query : ""));
      start(first.dataset.tour, first.dataset.tour === box.dataset.tourAuto);
    } else if (box.dataset.tourAuto) start(box.dataset.tourAuto, true);
  });
})();