// The menus of the top bar: the user menu (core/partials/_user_menu.html) and the
// club menu (core/partials/_club_menu.html); below them the side menu of a narrow
// screen (Alpine component "sideNav", core/layout.html).
//
// The menus of the top bar:
//
// A trigger ([data-user-menu-open], [data-club-menu-open]) opens and closes its panel
// and keeps aria-expanded in step. Enter, Space or ArrowDown on the trigger open it on
// the first item (the checked one in the club menu), ArrowUp on the last; inside,
// ArrowDown and ArrowUp move and wrap, Home and End jump, ArrowLeft and ArrowRight move
// between the segments of the theme, Escape closes and returns the focus to the
// trigger, Tab closes and moves on. A click outside closes it, and so does opening the
// other menu, the search (Ctrl+K), the install card or the help dialog.
(function () {
  "use strict";

  var MENUS = [
    { button: "user-menu-btn", panel: "user-menu", opener: "[data-user-menu-open]" },
    { button: "club-menu-btn", panel: "club-menu", opener: "[data-club-menu-open]", startChecked: true }
  ];

  function trigger(m) { return document.getElementById(m.button); }
  function panel(m) { return document.getElementById(m.panel); }
  function isOpen(m) { var p = panel(m); return !!p && !p.hidden; }
  function openMenu() { return MENUS.filter(isOpen)[0] || null; }

  function shown(el) { return el.getClientRects().length > 0; }

  // The items the arrows go through: the radios of one group (the segments of the theme)
  // stand as one item (the focused one, else the chosen one).
  function items(m) {
    var p = panel(m);
    if (!p) return [];
    var all = Array.prototype.slice.call(p.querySelectorAll('[role="menuitem"], [role="menuitemradio"]')).filter(shown);
    var active = document.activeElement;
    var groups = [];
    all.forEach(function (el) {
      var g = el.getAttribute("role") === "menuitemradio" && el.closest('[role="group"]');
      if (g && groups.indexOf(g) < 0) groups.push(g);
    });
    var stands = groups.map(function (g) {
      var radios = all.filter(function (el) { return el.getAttribute("role") === "menuitemradio" && g.contains(el); });
      if (radios.indexOf(active) >= 0) return active;
      return radios.filter(function (el) { return el.getAttribute("aria-checked") === "true"; })[0] || radios[0];
    });
    return all.filter(function (el) {
      var g = el.getAttribute("role") === "menuitemradio" && el.closest('[role="group"]');
      return !g || stands.indexOf(el) >= 0;
    });
  }

  function open(m, where) {
    var p = panel(m), b = trigger(m);
    if (!p || !b) return;
    MENUS.forEach(function (other) { if (other !== m) close(other, false); });
    p.hidden = false;
    b.setAttribute("aria-expanded", "true");
    var list = items(m);
    if (!list.length) return;
    var checked = m.startChecked && where === "first"
      ? list.filter(function (el) { return el.getAttribute("aria-checked") === "true"; })[0]
      : null;
    (checked || (where === "last" ? list[list.length - 1] : list[0])).focus();
  }

  function close(m, focusTrigger) {
    var p = panel(m), b = trigger(m);
    if (!p || p.hidden) return;
    p.hidden = true;
    if (b) {
      b.setAttribute("aria-expanded", "false");
      if (focusTrigger) b.focus();
    }
  }

  function move(m, step) {
    var list = items(m);
    if (!list.length) return;
    var at = list.indexOf(document.activeElement);
    var next = at < 0 ? (step > 0 ? 0 : list.length - 1) : (at + step + list.length) % list.length;
    list[next].focus();
  }

  function moveInGroup(step) {
    var active = document.activeElement;
    var group = active.closest('[role="group"]');
    if (!group) return;
    var radios = Array.prototype.slice.call(group.querySelectorAll('[role="menuitemradio"]'));
    var at = radios.indexOf(active);
    if (at >= 0) radios[(at + step + radios.length) % radios.length].focus();
  }

  document.addEventListener("click", function (e) {
    for (var i = 0; i < MENUS.length; i++) {
      var m = MENUS[i];
      if (trigger(m) && e.target.closest(m.opener)) {
        if (isOpen(m)) close(m, false);
        else open(m, "first");
        return;
      }
    }
    var current = openMenu();
    if (!current) return;
    if (!panel(current).contains(e.target)) { close(current, false); return; }
    // These open something else over the page: the menu gets out of the way.
    if (e.target.closest("[data-install-open], [data-help-open]")) close(current, false);
  });

  document.addEventListener("keydown", function (e) {
    // The search shortcut (e.code: also in a Cyrillic layout) closes the menu.
    if ((e.ctrlKey || e.metaKey) && e.code === "KeyK") {
      MENUS.forEach(function (m) { close(m, false); });
      return;
    }
    for (var i = 0; i < MENUS.length; i++) {
      var m = MENUS[i];
      var b = trigger(m);
      // Enter and Space on the trigger are its click (see above).
      if (b && e.target === b) {
        if (e.key === "ArrowDown") {
          e.preventDefault();
          open(m, "first");
        } else if (e.key === "ArrowUp") {
          e.preventDefault();
          open(m, "last");
        } else if (e.key === "Escape" && isOpen(m)) {
          e.preventDefault();
          close(m, true);
        }
        return;
      }
    }
    var cur = openMenu();
    if (!cur || !panel(cur).contains(e.target)) return;
    var grouped = e.target.getAttribute("role") === "menuitemradio" && !!e.target.closest('[role="group"]');
    switch (e.key) {
      case "ArrowDown": e.preventDefault(); move(cur, 1); break;
      case "ArrowUp": e.preventDefault(); move(cur, -1); break;
      case "Home": e.preventDefault(); var first = items(cur)[0]; if (first) first.focus(); break;
      case "End": e.preventDefault(); var list = items(cur); if (list.length) list[list.length - 1].focus(); break;
      case "ArrowRight": if (grouped) { e.preventDefault(); moveInGroup(1); } break;
      case "ArrowLeft": if (grouped) { e.preventDefault(); moveInGroup(-1); } break;
      case "Escape": e.preventDefault(); e.stopPropagation(); close(cur, true); break;
      // The focus goes back to the trigger first, so that Tab moves on from there.
      case "Tab": close(cur, true); break;
    }
  });
})();
// The side menu (core/layout.html). From 1024 px it is always on the screen. Below that it is
// a drawer: closed, it is inert and hidden (static/src/app.css .sidebar), so Tab and screen
// readers skip its links; open, the page behind it is inert. Opening moves the focus to its
// close button; closing (the button, the scrim, Escape) brings it back to the button that
// opened it. While it is open the page does not scroll under it (html.nav-open) and the skip
// link, which lies outside the component, is inert too. A resize across 1024 px keeps the
// focus on something on the screen.
(function () {
  "use strict";

  var WIDE = "(min-width: 1024px)";

  function shown(el) { return !!el && el.isConnected && el.getClientRects().length > 0; }

  document.addEventListener("alpine:init", function () {
    window.Alpine.data("sideNav", function () {
      var query = window.matchMedia(WIDE);
      return {
        navOpen: false,
        wide: query.matches,
        opener: null,
        init: function () {
          var self = this;
          // The last element that took the focus: the browser drops the focus, without an
          // event, from an element that a resize hides, before the "change" below.
          var last = null;
          document.addEventListener("focusin", function (e) { last = e.target; });
          var change = function (e) {
            var nav = self.$refs.nav;
            self.wide = e.matches;
            if (e.matches) { self.navOpen = false; self.opener = null; }
            // The close button (wide) or the whole menu (narrow) has just gone from the
            // screen with the focus: it moves to the current entry, or to the menu button.
            self.$nextTick(function () {
              var at = document.activeElement;
              if (at && at !== document.body && !(at === last && nav.contains(at) && self.navHidden)) return;
              if (!last || !nav.contains(last)) return;
              var to = e.matches
                ? nav.querySelector("a[aria-current=page]") || nav.querySelector("a[href]")
                : Array.prototype.filter.call(document.querySelectorAll("[aria-controls=sidebar]"), shown)[0];
              if (shown(to)) to.focus();
            });
          };
          if (query.addEventListener) query.addEventListener("change", change);
          else query.addListener(change);
          this.$watch("navOpen", function (open) {
            document.documentElement.classList.toggle("nav-open", open);
            // Labelled as the dialog only: closed, its <nav> carries the same name.
            var nav = self.$refs.nav;
            if (open) nav.setAttribute("aria-label", nav.dataset.label); else nav.removeAttribute("aria-label");
            // Outside this component: the skip link and the toasts (above the drawer) leave the page too.
            document.querySelectorAll(".skip-link, [data-toasts]").forEach(function (a) { a.inert = open; });
          });
          // Back to this page from the browser's cache with the menu still open (a link of it
          // was followed): it comes back closed.
          window.addEventListener("pageshow", function (e) { if (e.persisted && self.navOpen) self.closeNav(); });
        },
        // Closed on a narrow screen: nothing in the menu can take the focus.
        get navHidden() { return !this.wide && !this.navOpen; },
        openNav: function (e) {
          if (this.wide) return;
          this.opener = (e && e.currentTarget) || document.activeElement;
          this.navOpen = true;
          var self = this;
          this.$nextTick(function () {
            var close = self.$refs.nav.querySelector("[data-nav-close]");
            if (close) close.focus();
          });
        },
        closeNav: function () {
          if (!this.navOpen) return;
          this.navOpen = false;
          var back = this.opener;
          this.opener = null;
          this.$nextTick(function () { if (shown(back)) back.focus(); });
        },
      };
    });
  });
})();
