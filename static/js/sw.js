// Service worker (served as /sw.js, with a VERSION line put in front by the server).
//
// It keeps the files of the interface (styles, scripts, fonts, icons) on the device, so
// the application opens fast and looks right on a weak connection, and shows a "no
// connection" page when the server cannot be reached. Pages and data are never stored:
// they are private and always come from the server.
"use strict";

const CACHE = "scm-static-v1";
const OFFLINE = "/offline";

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.add(new Request(OFFLINE, { cache: "reload" })))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

// A file with a version in its address never changes: take it from the device. When a new
// version arrives, the older copies of the same file are dropped. Only a whole answer
// (200) is kept: a part of a file (206) or an error is passed on as it is.
async function versioned(request, url) {
  const cache = await caches.open(CACHE);
  const hit = await cache.match(request);
  if (hit) return hit;
  const response = await fetch(request);
  if (response.status === 200) {
    const copy = response.clone();
    try {
      const old = await cache.keys();
      await Promise.all(
        old.filter((r) => new URL(r.url).pathname === url.pathname).map((r) => cache.delete(r))
      );
      await cache.put(request, copy);
    } catch (err) {
      /* no room on the device: the file is simply not kept */
    }
  }
  return response;
}

// A file without a version (a font named in the style sheet): the server first, the
// device when the server does not answer.
async function fresh(request) {
  const cache = await caches.open(CACHE);
  let response;
  try {
    response = await fetch(request);
  } catch (err) {
    const hit = await cache.match(request);
    if (hit) return hit;
    throw err;
  }
  if (response.status === 200) {
    try {
      await cache.put(request, response.clone());
    } catch (err) {
      /* no room on the device: the file is simply not kept */
    }
  }
  return response;
}

async function page(request) {
  try {
    return await fetch(request);
  } catch (err) {
    const hit = await caches.match(OFFLINE);
    if (!hit) throw err;
    return new Response(hit.body, { status: 503, statusText: "Offline", headers: hit.headers });
  }
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/static/")) {
    event.respondWith(url.searchParams.has("v") ? versioned(request, url) : fresh(request));
  } else if (request.mode === "navigate") {
    event.respondWith(page(request));
  }
});
