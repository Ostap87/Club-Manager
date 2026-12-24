// The scanner of the athletes' QR codes: the entrance device without an account
// (attendance/device.html), one training on the coach's phone (today/scan.html) and the page
// «Сканер» of whoever may scan the visitors (attendance/scan.html).
//
// Three ways to read a code:
//   1. a USB or Bluetooth scanner, which types the code as keystrokes and presses Enter;
//   2. the camera: by the browser's BarcodeDetector where it reads QR codes (Chrome on
//      Android), by static/js/qr-read.js everywhere else (an iPhone). The page needs HTTPS.
//      With data-scan-auto it starts by itself;
//   3. a photo of the code (data-scan-photo), when the page may not use the camera.
// Nothing is loaded from another site.
//
// A scan is sent to the server as JSON; the answer says what to show: a tone, a first
// name with the first letter of the surname, a message and the training. All the words
// come from the server.
(function () {
  "use strict";

  var root = document.querySelector("[data-scan]");
  if (!root) return;

  var form = root.querySelector("[data-scan-form]");
  var input = root.querySelector("[data-scan-input]");
  var result = root.querySelector("[data-scan-result]");
  var parts = {
    name: root.querySelector("[data-scan-name]"),
    message: root.querySelector("[data-scan-message]"),
    training: root.querySelector("[data-scan-training]"),
    notice: root.querySelector("[data-scan-notice]"),
  };
  var TONES = ["success", "info", "warning", "error"];
  var SHOW_MS = 7000; // how long an answer stays on the screen
  var SAME_CODE_MS = 5000; // the camera sees a card many times while it is held up
  var CODE_MAX = 200; // ours has 40 digits: the start of a long foreign code is enough
  var ANSWER_MS = 12000; // no answer by then: say so, and let the card be read again
  var LOOK_MS = 250; // between two looks at the camera picture, at least
  var RETRY_MS = 2500; // ... and after no answer it is tried again
  var QUEUE_MAX = 10; // codes read while the last one is still on its way
  var NEXT_MS = 1500; // a queued answer waits this long, so the one before it is seen
  // The coach's phone (app/modules/today/templates/today/scan.html) scans for one training
  // with the coach's own session: it sends the CSRF token and which training it is.
  var headers = { "Content-Type": "application/json", Accept: "application/json" };
  if (root.dataset.scanCsrf) headers["X-CSRF-Token"] = root.dataset.scanCsrf;
  var extra = JSON.parse(root.dataset.scanBody || "{}");
  var clubs = root.querySelector("[data-scan-club]");
  var CLUB_KEY = "scm_scan_club"; // the member club chosen last on this phone
  var RECENT_MAX = 5;
  var hideTimer = null;
  var lastCode = ""; // what the camera has read, and when it saw it last
  var lastAt = 0;
  var busy = false;
  var queue = [];

  function setText(el, text) {
    el.textContent = text || "";
    el.hidden = !text;
  }

  // A code typed below the picture: the answer is above the screen, so the page goes to it.
  // The focus stays in the field for the next code.
  function bringIntoView() {
    var box = result.getBoundingClientRect();
    var bar = document.querySelector("[data-topbar-row]");
    var hidden = bar ? Math.max(0, bar.getBoundingClientRect().bottom) : 0;
    if (box.top < hidden || box.bottom > window.innerHeight) result.scrollIntoView({ block: "center" });
  }

  function show(answer) {
    var tone = TONES.indexOf(answer.tone) >= 0 ? answer.tone : "error";
    TONES.forEach(function (t) { result.classList.remove("alert-" + t); });
    result.classList.add("alert-" + tone);
    result.dataset.result = answer.result || "";
    setText(parts.name, answer.name);
    setText(parts.message, answer.message);
    setText(parts.training, answer.training);
    setText(parts.notice, answer.notice);
    result.hidden = false;
    clearTimeout(hideTimer);
    hideTimer = setTimeout(function () { result.hidden = true; }, SHOW_MS);
    // Felt in the hand: one short buzz for "all right", three for "look at the screen".
    if (navigator.vibrate) navigator.vibrate(tone === "success" || tone === "info" ? 80 : [80, 60, 80, 60, 80]);
  }

  // The last few scans, on this page only: nothing is kept once it is closed.
  function remember(answer) {
    var box = root.querySelector("[data-scan-recent]");
    if (!box || !answer.result || answer.result === "rate_limited") return;
    var list = box.querySelector("[data-scan-recent-list]");
    var row = box.querySelector("[data-scan-recent-row]").content.firstElementChild.cloneNode(true);
    var said = [answer.message, answer.training, answer.notice].filter(Boolean);
    row.dataset.result = answer.result;
    row.querySelector("[data-dot]").dataset.tone = answer.tone;
    row.querySelector("[data-name]").textContent = answer.name || said.shift();
    row.querySelector("[data-text]").textContent = said.join(" · ");
    var now = new Date();
    row.querySelector("[data-time]").textContent =
      String(now.getHours()).padStart(2, "0") + ":" + String(now.getMinutes()).padStart(2, "0");
    list.prepend(row);
    while (list.children.length > RECENT_MAX) list.lastElementChild.remove();
    box.hidden = false;
  }

  if (clubs) {
    try {
      var kept = localStorage.getItem(CLUB_KEY);
      if (Array.from(clubs.options).some(function (o) { return o.value === kept; })) clubs.value = kept;
    } catch (e) { /* no storage: the first club */ }
    clubs.addEventListener("change", function () {
      lastCode = ""; // the same card may be tried again at the other club
      try { localStorage.setItem(CLUB_KEY, clubs.value); } catch (e) { /* as above */ }
    });
  }

  // A queue at the door scans fast: a code read while the one before it is still on its
  // way waits its turn and is never dropped without a word. Only when the queue is full
  // the person is asked to scan again.
  function send(code, typed) {
    code = String(code || "").replace(/\s+/g, "").slice(0, CODE_MAX);
    if (!code) return;
    if (busy) {
      if (queue.length < QUEUE_MAX) queue.push([code, typed]);
      else show({ tone: "warning", message: root.dataset.scanRetry });
      return;
    }
    busy = true;
    var stop = window.AbortController ? new AbortController() : null;
    var late = setTimeout(function () { if (stop) stop.abort(); }, ANSWER_MS);
    fetch(root.dataset.scanUrl, {
      method: "POST",
      headers: headers,
      body: JSON.stringify(Object.assign({}, extra, clubs ? { member_club_id: clubs.value } : {}, { code: code })),
      credentials: root.dataset.scanCsrf ? "same-origin" : "omit",
      cache: "no-store",
      signal: stop ? stop.signal : undefined,
    })
      .then(function (response) {
        if (response.status === 404) return { tone: "error", message: root.dataset.scanGone };
        if (root.dataset.scanDenied && [401, 403, 422].indexOf(response.status) >= 0) {
          return { tone: "error", message: root.dataset.scanDenied };
        }
        return response.json().then(function (data) {
          return data && data.message ? data : { tone: "error", message: root.dataset.scanError };
        });
      })
      .catch(function () {
        return { tone: "error", message: root.dataset.scanError };
      })
      .then(function (answer) {
        clearTimeout(late);
        // The camera did not look while the answer was on its way: the card may be the
        // same one, still held up.
        lastAt = Date.now();
        if (!answer.result || answer.result === "rate_limited") {
          // Not decided: the same card may be read again in a moment.
          setTimeout(function () { lastCode = ""; }, RETRY_MS);
        }
        show(answer);
        remember(answer);
        // A code that leads to a question (app/modules/family/templates/family/scan.html).
        if (answer.href && /^\/[a-z]/.test(answer.href)) {
          window.location.assign(answer.href);
          return; // nothing more is read while the page goes there
        }
        focusInput();
        if (typed) bringIntoView();
        if (!queue.length) {
          busy = false;
          return;
        }
        setTimeout(function () {
          busy = false;
          var next = queue.shift();
          send(next[0], next[1]);
        }, NEXT_MS);
      });
  }

  // ---- 1. the scanner that types ---------------------------------------------------------

  // The field keeps the focus, so that nobody has to click anything; a person who types
  // somewhere else (the search, the club) or went to a button is left alone.
  function focusInput() {
    var at = document.activeElement;
    if (!at || at === document.body || at === document.documentElement) input.focus({ preventScroll: true });
  }
  function typesElsewhere(el) {
    return el !== input && el.closest && el.closest("input, textarea, select, dialog, [role=dialog], [contenteditable]");
  }

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var code = input.value;
    input.value = "";
    send(code, true);
  });
  // The field takes the focus back: after a tap on the page, after the window was left.
  input.addEventListener("blur", function () { setTimeout(focusInput, 150); });
  document.addEventListener("click", function (e) {
    if (!e.target.closest("button, a, label, summary, dialog")) focusInput();
  });
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) focusInput();
  });
  // A key pressed while the focus is elsewhere (on a button) still belongs to the code.
  document.addEventListener("keydown", function (e) {
    if (e.target === input || e.ctrlKey || e.metaKey || e.altKey || typesElsewhere(e.target)) return;
    if (/^[0-9]$/.test(e.key)) input.focus({ preventScroll: true });
  });
  focusInput();

  // ---- 2. the camera -----------------------------------------------------------------------

  var cameraBox = root.querySelector("[data-scan-camera]");
  var cameraOn = root.querySelector("[data-scan-camera-on]");
  var cameraOff = root.querySelector("[data-scan-camera-off]");
  var video = root.querySelector("[data-scan-video]");
  var idle = root.querySelector("[data-scan-idle]");
  var idleText = root.querySelector("[data-scan-idle-text]");
  var help = root.querySelector("[data-scan-help]");
  var auto = root.dataset.scanAuto !== undefined;
  var stream = null;
  var starting = false;
  var wanted = false; // the person wants the camera on: it comes back with the page
  var read = null; // (video or picture) -> a promise of the code or null
  var loop = null;
  var looking = false;
  var lock = null;

  // Our own reader (static/js/qr-read.js) for a browser that has none: the picture no
  // larger than it needs, so that a phone keeps up.
  var PICTURE = 720;
  var canvas = document.createElement("canvas");

  function readPicture(source, width, height, side) {
    if (!width || !height || !window.ScmQr) return null;
    var k = Math.min(1, side / Math.max(width, height));
    canvas.width = Math.round(width * k);
    canvas.height = Math.round(height * k);
    var ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(source, 0, 0, canvas.width, canvas.height);
    return window.ScmQr.read(ctx.getImageData(0, 0, canvas.width, canvas.height));
  }

  function ownReader() {
    return Promise.resolve(readPicture(video, video.videoWidth, video.videoHeight, PICTURE));
  }

  function pickReader() {
    if (!("BarcodeDetector" in window)) return Promise.resolve(ownReader);
    return window.BarcodeDetector.getSupportedFormats().then(function (formats) {
      if (formats.indexOf("qr_code") < 0) return ownReader;
      var detector = new window.BarcodeDetector({ formats: ["qr_code"] });
      return function () {
        return detector.detect(video).then(function (codes) { return codes.length ? codes[0].rawValue : null; });
      };
    }).catch(function () { return ownReader; });
  }

  // A phone that lies on the desk between two visitors must not go dark.
  function stayAwake() {
    if (!auto || !navigator.wakeLock || document.hidden) return;
    navigator.wakeLock.request("screen").then(function (l) {
      if (stream) lock = l; else l.release();
    }).catch(function () {});
  }

  function stopCamera() {
    clearTimeout(loop);
    loop = null;
    if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
    stream = null;
    if (lock) { lock.release().catch(function () {}); lock = null; }
    video.srcObject = null;
    video.hidden = true;
    if (cameraOff) cameraOff.hidden = true;
    cameraOn.hidden = false;
    if (idle) idle.hidden = false;
  }

  function cameraLost() {
    stopCamera();
    if (idleText) idleText.textContent = root.dataset.scanCameraLost;
  }

  // One look after another, never two at once: a slow phone gets as much rest between them
  // as twice the time a look takes, so the page still answers to a finger.
  function lookAgain(took) {
    clearTimeout(loop);
    if (stream) loop = setTimeout(look, Math.max(LOOK_MS, 2 * took));
  }

  function look() {
    if (!stream || looking) return;
    if (busy || document.hidden || video.readyState < 2) {
      lookAgain(0);
      return;
    }
    looking = true;
    var began = performance.now();
    read().then(function (code) {
      if (!code) return;
      var now = Date.now();
      // A card held before the camera is read once, however long it is held.
      var again = code === lastCode && now - lastAt < SAME_CODE_MS;
      lastAt = now;
      if (again) return;
      lastCode = code;
      send(code);
    }).catch(function () { /* a frame that could not be read: the next one will be */ })
      .then(function () {
        looking = false;
        lookAgain(performance.now() - began);
      });
  }

  function startCamera() {
    if (stream || starting) return;
    wanted = starting = true;
    navigator.mediaDevices
      .getUserMedia({
        video: { facingMode: { ideal: root.dataset.scanFacing || "user" }, width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      })
      .then(function (media) {
        starting = false;
        if (!wanted || document.hidden) { // left while the browser was asking
          media.getTracks().forEach(function (track) { track.stop(); });
          return;
        }
        stream = media;
        // The browser may take the camera away (a call, another application).
        media.getTracks().forEach(function (track) { track.addEventListener("ended", cameraLost); });
        video.srcObject = media;
        video.hidden = false;
        cameraOn.hidden = true;
        if (cameraOff) cameraOff.hidden = false;
        if (idle) idle.hidden = true;
        var playing = video.play();
        if (playing) playing.catch(function () {});
        lookAgain(0);
        stayAwake();
      })
      .catch(function () {
        starting = wanted = false;
        stopCamera();
        refused();
      });
  }

  // The camera did not start: what to do instead is said where the picture would be, or in
  // the place of an answer.
  function refused() {
    if (!idleText) {
      show({ tone: "warning", message: root.dataset.scanCameraError });
      return;
    }
    idleText.textContent = root.dataset.scanCameraError;
    if (help) help.open = true;
  }

  // No camera at all for this page: an old browser, or an address without HTTPS.
  function noCamera() {
    var note = root.querySelector("[data-scan-no-camera]");
    if (note) note.hidden = false;
    if (idleText) refused();
  }

  function offerCamera() {
    cameraBox.hidden = false;
    cameraOn.addEventListener("click", startCamera);
    if (cameraOff) cameraOff.addEventListener("click", function () { wanted = false; stopCamera(); });
    window.addEventListener("pagehide", stopCamera);
    window.addEventListener("pageshow", function (e) {
      if (!e.persisted) return;
      busy = false; // the page went away with an answer that led to another page
      queue = [];
      if (wanted) startCamera();
    });
    // A phone that was put away gives the camera back; it starts again with the page.
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) stopCamera();
      else if (wanted) startCamera();
    });
    if (auto) startCamera();
  }

  if (video && navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
    pickReader().then(function (reader) {
      read = reader;
      offerCamera();
    });
  } else {
    noCamera();
  }

  // ---- 3. a photo of the code --------------------------------------------------------------
  //
  // The phone's own camera application: it works when the page may not use the camera.

  var photo = root.querySelector("[data-scan-photo]");

  function readPhoto(file) {
    var url = URL.createObjectURL(file);
    var picture = new Image();
    picture.onload = function () {
      var code = null;
      [1000, 1800, 500].some(function (side) {
        code = readPicture(picture, picture.naturalWidth, picture.naturalHeight, side);
        return code;
      });
      URL.revokeObjectURL(url);
      if (code) send(code);
      else show({ tone: "warning", message: root.dataset.scanPhotoError });
    };
    picture.onerror = function () {
      URL.revokeObjectURL(url);
      show({ tone: "warning", message: root.dataset.scanPhotoError });
    };
    picture.src = url;
  }

  if (photo) {
    photo.addEventListener("change", function () {
      if (photo.files.length) readPhoto(photo.files[0]);
      photo.value = "";
      root.scrollIntoView({ block: "start" }); // the answer is at the top of the page
    });
  }
})();
