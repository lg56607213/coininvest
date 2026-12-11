// 서비스 워커: 휴대폰·브라우저 푸시 알림을 받아 띄우고, 누르면 그 코인 화면을 연다.
// 화면 파일은 저장해 두지 않는다(항상 서버의 최신 화면을 쓴다).
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});   // 설치 조건용. 요청은 그대로 서버로 간다.

self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (err) { d = { body: e.data ? e.data.text() : "" }; }
  e.waitUntil(self.registration.showNotification(d.title || "Coin Radar", {
    body: d.body || "", tag: d.tag || undefined, renotify: Boolean(d.tag),
    icon: "/static/icons/icon-192.png", badge: "/static/icons/badge-96.png", data: { url: d.url || "/" },
  }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = new URL((e.notification.data && e.notification.data.url) || "/", self.location.origin).href;
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((list) => {
    for (const c of list) { if ("focus" in c) { c.navigate(url).catch(() => {}); return c.focus(); } }
    return self.clients.openWindow(url);
  }));
});
