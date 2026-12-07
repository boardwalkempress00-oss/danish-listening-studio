/** Minimal hash router: #/, #/lesson/<id>?t=<ms>, #/vocabulary, #/offline. */
import { useSyncExternalStore } from "react";

export type Route =
  | { name: "library" }
  | { name: "lesson"; id: string; startMs: number | null }
  | { name: "vocabulary" }
  | { name: "offline" }
  | { name: "not-found" };

const LESSON = /^#\/lesson\/([0-9a-f]{32})(?:\?t=(\d{1,9}))?$/;

export function parseRoute(hash: string): Route {
  if (hash === "" || hash === "#" || hash === "#/") return { name: "library" };
  if (hash === "#/vocabulary") return { name: "vocabulary" };
  if (hash === "#/offline") return { name: "offline" };
  const lesson = LESSON.exec(hash);
  if (lesson !== null) {
    return {
      name: "lesson",
      id: lesson[1] as string,
      startMs: lesson[2] === undefined ? null : Number(lesson[2]),
    };
  }
  return { name: "not-found" };
}

export function lessonHref(id: string, startMs?: number): string {
  return startMs === undefined ? `#/lesson/${id}` : `#/lesson/${id}?t=${Math.round(startMs)}`;
}

/**
 * A guard that may cancel leaving the current page (for example with unsaved transcript
 * corrections). It runs for in-app links and the browser's back and forward buttons; closing or
 * reloading the page is covered separately by `beforeunload`.
 */
type LeaveGuard = () => boolean;
let leaveGuard: LeaveGuard | null = null;
let currentHash = typeof window === "undefined" ? "" : window.location.hash;
const listeners = new Set<() => void>();

/** Installs `guard` (it returns true to allow leaving) and returns a function removing it. */
export function setLeaveGuard(guard: LeaveGuard): () => void {
  leaveGuard = guard;
  return () => {
    if (leaveGuard === guard) leaveGuard = null;
  };
}

function onHashChange(): void {
  const next = window.location.hash;
  if (next === currentHash) return;
  if (leaveGuard !== null && !leaveGuard()) {
    // Put the page back without a route change (pushState fires no hashchange).
    window.history.pushState(null, "", currentHash === "" ? window.location.pathname : currentHash);
    return;
  }
  currentHash = next;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  if (listeners.size === 0) {
    currentHash = window.location.hash;
    window.addEventListener("hashchange", onHashChange);
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) window.removeEventListener("hashchange", onHashChange);
  };
}

export function useRoute(): Route {
  const hash = useSyncExternalStore(subscribe, () => {
    // Before the first subscription (and in tests that set the hash directly), read it.
    if (listeners.size === 0) currentHash = window.location.hash;
    return currentHash;
  });
  return parseRoute(hash);
}
