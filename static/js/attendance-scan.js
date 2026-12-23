// The entrance device (app/modules/attendance/templates/attendance/device.html).
//
// Two ways to read an athlete's QR code:
//   1. a USB or Bluetooth scanner, which types the code as keystrokes and presses Enter:
//      always on; the field keeps the focus so that nobody has to click anything;
//   2. the camera of the tablet or laptop, where the browser has BarcodeDetector with QR
//      codes (Chrome and Edge on Android, ChromeOS, macOS and Windows; not Firefox, and
//      Safari only behind a setting). Where it is missing the camera button is not shown
//      and the scanner still works. Nothing is loaded from another site.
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
  var QUEUE_MAX = 10; // codes read while the last one is still on its way
  var NEXT_MS = 1500; // a queued answer waits this long, so the one before it is seen
  // The coach's phone (app/modules/today/templates/today/scan.html) scans for one training
  // with the coach's own session: it sends the CSRF token and which training it is.
  var headers = { "Content-Type": "application/json", Accept: "application/json" };
  if (root.dataset.scanCsrf) headers["X-CSRF-Token"] = root.dataset.scanCsrf;
  var extra = JSON.parse(root.dataset.scanBody || "{}");
  var hideTimer = null;
  var busy = false;
  var queue = [];

  function setText(el, text) {
    el.textContent = text || "";
    el.hidden = !text;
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
  }

  // A queue at the door scans fast: a code read while the one before it is still on its
  // way waits its turn and is never dropped without a word. Only when the queue is full
  // the person is asked to scan again.
  function send(code) {
    code = String(code || "").replace(/\s+/g, "");
    if (!code) return;
    if (busy) {
      if (queue.length < QUEUE_MAX) queue.push(code);
      else show({ tone: "warning", message: root.dataset.scanRetry });
      return;
    }
    busy = true;
    fetch(root.dataset.scanUrl, {
      method: "POST",
      headers: headers,
      body: JSON.stringify(Object.assign({}, extra, { code: code })),
      credentials: root.dataset.scanCsrf ? "same-origin" : "omit",
      cache: "no-store",
    })
      .then(function (response) {
        if (response.status === 404) return { tone: "error", message: root.dataset.scanGone };
        return response.json().then(function (data) {
          return data && data.message ? data : { tone: "error", message: root.dataset.scanError };
        });
      })
      .catch(function () {
        return { tone: "error", message: root.dataset.scanError };
      })
      .then(function (answer) {
        show(answer);
        focusInput();
        if (!queue.length) {
          busy = false;
          return;
        }
        setTimeout(function () {
          busy = false;
          send(queue.shift());
        }, NEXT_MS);
      });
  }

  // ---- 1. the scanner that types ---------------------------------------------------------

  function focusInput() {
    if (document.activeElement !== input) input.focus({ preventScroll: true });
  }

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var code = input.value;
    input.value = "";
    send(code);
  });
  // The field takes the focus back: after a tap on the page, after the window was left.
  input.addEventListener("blur", function () { setTimeout(focusInput, 150); });
  document.addEventListener("click", function (e) {
    if (!e.target.closest("button")) focusInput();
  });
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) focusInput();
  });
  // A key pressed while the focus is elsewhere (on a button) still belongs to the code.
  document.addEventListener("keydown", function (e) {
    if (e.target === input || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key.length === 1 || e.key === "Enter") focusInput();
  });
  focusInput();

  // ---- 2. the camera -----------------------------------------------------------------------

  var cameraBox = root.querySelector("[data-scan-camera]");
  var cameraOn = root.querySelector("[data-scan-camera-on]");
  var cameraOff = root.querySelector("[data-scan-camera-off]");
  var video = root.querySelector("[data-scan-video]");
  var stream = null;
  var detector = null;
  var loop = null;
  var lastCode = "";
  var lastAt = 0;

  function stopCamera() {
    clearInterval(loop);
    loop = null;
    if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
    stream = null;
    video.srcObject = null;
    video.hidden = true;
    cameraOff.hidden = true;
    cameraOn.hidden = false;
  }

  function look() {
    if (!stream || busy || video.readyState < 2) return;
    detector.detect(video).then(function (codes) {
      if (!codes.length) return;
      var code = codes[0].rawValue;
      var now = Date.now();
      if (code === lastCode && now - lastAt < SAME_CODE_MS) return;
      lastCode = code;
      lastAt = now;
      send(code);
    }, function () { /* a frame that could not be read: the next one will be */ });
  }

  function startCamera() {
    navigator.mediaDevices
      .getUserMedia({ video: { facingMode: { ideal: root.dataset.scanFacing || "user" } }, audio: false })
      .then(function (media) {
        stream = media;
        video.srcObject = media;
        video.hidden = false;
        cameraOn.hidden = true;
        cameraOff.hidden = false;
        video.play();
        loop = setInterval(look, 300);
      })
      .catch(function () {
        stopCamera();
        show({ tone: "warning", message: root.dataset.scanCameraError });
      });
  }

  // No reader of QR codes in this browser: the scanner is enough at the entrance; the
  // coach's page says what to do instead.
  function noCamera() {
    var note = root.querySelector("[data-scan-no-camera]");
    if (note) note.hidden = false;
  }

  function offerCamera() {
    cameraBox.hidden = false;
    cameraOn.addEventListener("click", startCamera);
    cameraOff.addEventListener("click", stopCamera);
    window.addEventListener("pagehide", stopCamera);
  }

  if ("BarcodeDetector" in window && navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
    window.BarcodeDetector.getSupportedFormats().then(function (formats) {
      if (formats.indexOf("qr_code") < 0) return noCamera();
      detector = new window.BarcodeDetector({ formats: ["qr_code"] });
      offerCamera();
    }, noCamera);
  } else {
    noCamera();
  }
})();
