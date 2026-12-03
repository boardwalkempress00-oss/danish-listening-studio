/** Registers the service worker in production builds (not in the Vite dev server). */
export function registerServiceWorker(): void {
  if (!import.meta.env.PROD || !("serviceWorker" in navigator)) {
    return;
  }
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {
      // Offline shell unavailable (for example in private browsing); the app still works.
    });
  });
}
