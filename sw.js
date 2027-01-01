// Only here so Android can show the app's alerts. It does not cache anything.
self.addEventListener("notificationclick", event => {
  event.notification.close();
  event.waitUntil(clients.matchAll({ type: "window" }).then(open => open[0] ? open[0].focus() : clients.openWindow("./")));
});
