// Hints: the small "i" buttons next to unclear elements (core/partials/_hint.html).
//
// The button of a [data-hint] opens its popover [data-hint-pop] on a click, a tap, Enter or
// Space (never on hover) and puts the text into it, so that a screen reader announces it.
// A second activation, Escape (the focus stays on the button), a click outside or the
// focus leaving close it; one hint is open at a time. The popover stands under the
// button, or above it when there is no room, and always at least 12 px inside the window.
(function () {
  "use strict";

  var EDGE = 12;
  var GAP = 8;
  var open = null;

  function parts(wrap) {
    return {
      wrap: wrap,
      btn: wrap.querySelector(".hint-btn"),
      pop: wrap.querySelector("[data-hint-pop]"),
    };
  }

  function place(h) {
    var pop = h.pop;
    pop.style.left = "0px";
    pop.style.top = "";
    pop.style.bottom = "";
    pop.style.marginTop = "";
    var wrapBox = h.wrap.getBoundingClientRect();
    var box = pop.getBoundingClientRect();
    var vw = document.documentElement.clientWidth || window.innerWidth;
    var vh = window.innerHeight;
    var left = 0;
    if (box.right > vw - EDGE) left -= box.right - (vw - EDGE);
    if (box.left + left < EDGE) left += EDGE - (box.left + left);
    pop.style.left = left + "px";
    var below = vh - wrapBox.bottom;
    if (box.bottom > vh - EDGE && wrapBox.top - GAP - box.height >= EDGE && wrapBox.top > below) {
      pop.style.top = "auto";
      pop.style.bottom = "100%";
      pop.style.marginTop = "0";
      pop.style.marginBottom = GAP + "px";
    } else {
      pop.style.marginBottom = "";
    }
  }

  function close(focusButton) {
    if (!open) return;
    var h = open;
    open = null;
    h.btn.setAttribute("aria-expanded", "false");
    h.pop.textContent = "";
    h.pop.hidden = true;
    var card = h.wrap.closest(".card");
    if (card) card.classList.remove("hint-raised");
    if (focusButton) h.btn.focus();
  }

  function show(wrap) {
    close(false);
    var h = parts(wrap);
    if (!h.btn || !h.pop) return;
    open = h;
    h.btn.setAttribute("aria-expanded", "true");
    var card = wrap.closest(".card");
    if (card) card.classList.add("hint-raised");
    h.pop.hidden = false;
    // The text goes in a moment after the status element appears, so that it is announced.
    var text = h.pop.getAttribute("data-text") || "";
    h.pop.textContent = text;
    place(h);
    h.pop.textContent = "";
    window.requestAnimationFrame(function () {
      if (open === h) h.pop.textContent = text;
    });
  }

  document.addEventListener("click", function (e) {
    var btn = e.target.closest && e.target.closest(".hint-btn");
    if (!btn) return;
    var wrap = btn.closest("[data-hint]");
    if (!wrap) return;
    e.preventDefault();
    if (open && open.wrap === wrap) close(false);
    else show(wrap);
  });

  document.addEventListener("pointerdown", function (e) {
    if (open && !open.wrap.contains(e.target)) close(false);
  });

  document.addEventListener("focusout", function (e) {
    if (!open || !open.wrap.contains(e.target)) return;
    var next = e.relatedTarget;
    if (next && open.wrap.contains(next)) return;
    close(false);
  });

  window.addEventListener(
    "keydown",
    function (e) {
      if (e.key !== "Escape" || !open) return;
      e.preventDefault();
      e.stopPropagation();
      close(true);
    },
    true
  );

  window.addEventListener("resize", function () {
    if (open) place(open);
  });

  // A page part swapped by htmx may take the open hint with it.
  document.addEventListener("htmx:afterSwap", function () {
    if (open && !document.contains(open.wrap)) open = null;
  });
})();
