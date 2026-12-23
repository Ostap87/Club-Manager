// The question «how is it convenient to reach you?» (core/partials/_contact_ways.html): the
// three selects become buttons. A tap gives the next number, a second tap takes the way off
// and the rest move up. The selects stay the fields that are sent. A way that needs a number
// or an address is offered once the field of the form has it; a messenger, for a mobile number
// (phone-kinds.js, loaded before: the rule of the server).
(function () {
  "use strict";

  function setUp(box) {
    var selects = Array.prototype.slice.call(box.querySelectorAll("select"));
    var buttons = Array.prototype.slice.call(box.querySelectorAll("[data-way-pick]"));
    var live = box.querySelector("[data-ways-live]");
    var chosen = [];
    selects.forEach(function (s) {
      if (s.value && chosen.indexOf(s.value) < 0) chosen.push(s.value);
    });

    function filled(id) {
      if (!id) return "";
      var field = document.getElementById(id);
      return field ? field.value.trim() : "";
    }

    function offered(way) {
      var phone = filled(box.dataset.phone);
      if (way === "phone") return phone !== "";
      if (way === "viber" || way === "whatsapp") return window.scmMayBeMobile(phone);
      if (way === "telegram") {
        return window.scmMayBeMobile(phone) || filled(box.dataset.telegram) !== "";
      }
      if (way === "email") return filled(box.dataset.email) !== "";
      return true;
    }

    // The ways of filled fields only. The rest keep their place in `chosen` while the
    // person is still typing: a number being corrected does not lose the choice.
    function usable() {
      return chosen.filter(offered);
    }

    // A whole number that is not a mobile one: said why the messengers are not offered.
    function landline() {
      var phone = filled(box.dataset.phone);
      return phone.replace(/\D/g, "").length >= 9 && !window.scmMayBeMobile(phone);
    }

    function say(text, name, n) {
      live.textContent = text.replace("%name%", name).replace("%n%", n || "");
    }

    function draw() {
      var ways = usable();
      selects.forEach(function (s, i) {
        s.value = ways[i] || "";
      });
      var note = box.querySelector("[data-ways-mobile]");
      if (note.hidden === landline()) note.hidden = !note.hidden;
      buttons.forEach(function (b) {
        var at = ways.indexOf(b.dataset.wayPick);
        var number = b.querySelector("[data-way-n]");
        b.hidden = !offered(b.dataset.wayPick);
        b.setAttribute("aria-pressed", at < 0 ? "false" : "true");
        b.classList.toggle("way-first", at === 0);
        number.textContent = at < 0 ? "" : String(at + 1);
        b.querySelector("[data-way-place]").textContent = at < 0 ? "" : ", " + (at + 1);
      });
    }

    buttons.forEach(function (b) {
      b.addEventListener("click", function () {
        var way = b.dataset.wayPick;
        var ways = usable();
        var at = ways.indexOf(way);
        if (at >= 0) {
          ways.splice(at, 1);
          say(box.dataset.tOff, b.dataset.name);
        } else if (ways.length >= selects.length) {
          say(box.dataset.tFull, b.dataset.name);
          return;
        } else {
          ways.push(way);
          say(box.dataset.tChosen, b.dataset.name, ways.length);
        }
        chosen = ways;
        draw();
      });
    });
    ["phone", "email", "telegram"].forEach(function (key) {
      var field = box.dataset[key] && document.getElementById(box.dataset[key]);
      if (field) field.addEventListener("input", draw);
    });

    box.querySelector("[data-ways-selects]").hidden = true;
    box.querySelector("[data-ways-plain]").hidden = true;
    box.querySelector("[data-ways-tap]").hidden = false;
    box.querySelector("[data-ways-buttons]").hidden = false;
    draw();
  }

  document.querySelectorAll("[data-ways-field]").forEach(setUp);
})();
