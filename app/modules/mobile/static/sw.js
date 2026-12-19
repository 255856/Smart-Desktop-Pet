"use strict";
const cacheName = "pet-shell-v3";
const files = ["/","/mobile.js","/mobile.css","/manifest.webmanifest","/icon-192.png","/icon-512.png"];
self.addEventListener("install", e => e.waitUntil(caches.open(cacheName).then(c=>c.addAll(files)).then(()=>self.skipWaiting())));
self.addEventListener("activate", e => e.waitUntil(caches.keys().then(keys=>Promise.all(
  keys.filter(k=>k.startsWith("pet-shell-")&&k!==cacheName).map(k=>caches.delete(k)))).then(()=>clients.claim())));
self.addEventListener("fetch", e=>{
  const url = new URL(e.request.url);
  if (e.request.method!=="GET" || url.origin!==location.origin || url.search || !files.includes(url.pathname)) return;
  e.respondWith(fetch(e.request).catch(()=>caches.match(url.pathname)));
});
self.addEventListener("notificationclick", e=>{
  e.notification.close();
  e.waitUntil(clients.matchAll({type:"window"}).then(tabs=>tabs.length?tabs[0].focus():clients.openWindow("/")));
});
