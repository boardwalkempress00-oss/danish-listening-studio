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

function subscribe(listener: () => void): () => void {
  window.addEventListener("hashchange", listener);
  return () => window.removeEventListener("hashchange", listener);
}

export function useRoute(): Route {
  const hash = useSyncExternalStore(subscribe, () => window.location.hash);
  return parseRoute(hash);
}
