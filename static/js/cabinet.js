// The first page of the personal cabinet. Notices sent before the cabinet had pages lead to
// "/my?a=...#change-<id>": the changed training is on the page of the trainings now, and the
// server never sees what follows "#".
(function () {
  "use strict";
  if (/^#change-/.test(location.hash)) {
    location.replace("/my/training" + location.search + location.hash);
  }
})();
