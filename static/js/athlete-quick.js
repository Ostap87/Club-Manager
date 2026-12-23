// The window of an athlete from a list: the card and the phones to call
// (athletes/_quick_shell.html). A link with data-athlete-quick="<address>" opens it; with a
// modifier key, or when the window cannot be loaded, the link leads to the card as written.
(function () {
  "use strict";

  var dlg = document.getElementById("athlete-quick");
  if (!dlg || typeof dlg.showModal !== "function") return;
  var body = dlg.querySelector("[data-athlete-quick-body]");
  var asked = 0;

  document.addEventListener("click", function (e) {
    var link = e.target.closest("[data-athlete-quick]");
    if (link) {
      if (e.ctrlKey || e.metaKey || e.shiftKey || e.button) return;
      e.preventDefault();
      var mine = ++asked;
      fetch(link.dataset.athleteQuick, { headers: { "HX-Request": "true" }, credentials: "same-origin" })
        .then(function (r) {
          if (!r.ok || r.redirected) throw new Error(String(r.status));
          return r.text();
        })
        .then(function (html) {
          if (mine !== asked) return;  // another name was tapped meanwhile
          body.innerHTML = html;
          if (!dlg.open) dlg.showModal();
        })
        .catch(function () { if (mine === asked) window.location.href = link.href; });
      return;
    }
    if (!dlg.open || e.target !== dlg) return;
    var box = dlg.getBoundingClientRect();  // a click on the backdrop targets the dialog too
    if (e.clientX < box.left || e.clientX > box.right || e.clientY < box.top || e.clientY > box.bottom) dlg.close();
  });
  // Nobody's phones stay in the page once the window is closed.
  dlg.addEventListener("close", function () { body.innerHTML = ""; });
})();
