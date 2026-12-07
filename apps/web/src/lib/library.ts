/** Library data: server lessons (cached locally) merged with local progress and downloads. */
import type { Lesson } from "@dls/shared";
import { useCallback, useEffect, useState } from "react";
import { useSession } from "../session.tsx";
import { NetworkError } from "./api.ts";
import type { LocalDb } from "./db.ts";
import type { OfflineLibrary } from "./offline.ts";

export interface LibraryItem {
  lesson: Lesson;
  positionMs: number;
  completed: boolean;
  /** Last listened (client clock), for "continue listening". */
  listenedAt: number | null;
  downloaded: boolean;
}

export type LibraryState =
  | { status: "loading"; items: LibraryItem[] }
  | { status: "ready"; items: LibraryItem[]; source: "server" | "device" }
  | { status: "error"; items: LibraryItem[]; message: string };

/** Fraction listened, 0..1. */
export function fraction(item: LibraryItem): number {
  if (item.completed) return 1;
  return item.lesson.duration_ms > 0 ? Math.min(1, item.positionMs / item.lesson.duration_ms) : 0;
}

/** Started, not finished, and more than a few seconds in. */
export function isInProgress(item: LibraryItem): boolean {
  return !item.completed && item.positionMs >= 5_000;
}

export async function mergeLibrary(db: LocalDb, lessons: Lesson[]): Promise<LibraryItem[]> {
  const progress = new Map((await db.all("progress")).map((p) => [p.lesson_id, p]));
  const downloads = new Set((await db.all("downloads")).map((d) => d.lesson_id));
  return lessons.map((lesson) => {
    const local = progress.get(lesson.id);
    const server = lesson.progress;
    const useLocal =
      local !== undefined &&
      (server === null || local.client_updated_at >= server.client_updated_at);
    const chosen = useLocal ? local : server;
    return {
      lesson,
      positionMs: chosen?.position_ms ?? 0,
      completed: chosen?.completed ?? false,
      listenedAt: chosen?.client_updated_at ?? null,
      downloaded: downloads.has(lesson.id),
    };
  });
}

/**
 * Saves the server's lesson list and refreshes downloaded transcripts that changed on the
 * server. A downloaded lesson the list no longer shows is kept, unless
 * the server confirms it was deleted (for example on another device): then its download and
 * progress are removed from this device too.
 */
export async function cacheLessons(
  db: LocalDb,
  offline: OfflineLibrary,
  lessons: Lesson[],
): Promise<void> {
  const listed = new Set(lessons.map((lesson) => lesson.id));
  const downloads = new Set((await db.all("downloads")).map((d) => d.lesson_id));
  const previous = new Map((await db.all("lessons")).map((lesson) => [lesson.id, lesson]));
  // Downloaded transcripts that were corrected or restored since: fetch the new version now,
  // while online. A failure keeps the old version and is retried on the next library load.
  for (const lesson of lessons) {
    if (!downloads.has(lesson.id)) continue;
    try {
      await offline.refreshTranscript(lesson, previous.get(lesson.id)?.transcript.sha256 ?? null);
    } catch {
      // Offline again or a transient error: keep the downloaded version.
    }
  }
  const kept: Lesson[] = [];
  for (const lesson of await db.all("lessons")) {
    if (listed.has(lesson.id) || !downloads.has(lesson.id)) continue;
    if (await offline.deletedOnServer(lesson.id)) {
      await offline.forget(lesson.id);
    } else {
      kept.push(lesson);
    }
  }
  await db.replace("lessons", [...lessons, ...kept]);
}

export function useLibrary(): LibraryState & { reload: () => void } {
  const { db, api, offline, revision } = useSession();
  const [state, setState] = useState<LibraryState>({ status: "loading", items: [] });
  const [attempt, setAttempt] = useState(0);
  const reload = useCallback(() => setAttempt((a) => a + 1), []);

  // Fetch from the server on mount and on retry.
  // biome-ignore lint/correctness/useExhaustiveDependencies: attempt triggers a manual retry
  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      // Show the device copy immediately, then refresh from the server.
      const cached = await mergeLibrary(db, await db.all("lessons"));
      if (cancelled) return;
      if (cached.length > 0) {
        setState((s) => (s.status === "loading" ? { status: "loading", items: cached } : s));
      }
      try {
        const lessons = await api.lessons();
        await cacheLessons(db, offline, lessons);
        const items = await mergeLibrary(db, await db.all("lessons"));
        if (!cancelled) setState({ status: "ready", items, source: "server" });
      } catch (error) {
        if (cancelled) return;
        if (error instanceof NetworkError) {
          setState({ status: "ready", items: cached, source: "device" });
        } else {
          setState({
            status: "error",
            items: cached,
            message: error instanceof Error ? error.message : "The library could not be loaded.",
          });
        }
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [db, api, offline, attempt]);

  // Re-merge local progress and downloads after a sync, without refetching.
  useEffect(() => {
    if (revision === 0) return;
    let cancelled = false;
    void db.all("lessons").then(async (lessons) => {
      const items = await mergeLibrary(db, lessons);
      if (!cancelled) setState((s) => ({ ...s, items }));
    });
    return () => {
      cancelled = true;
    };
  }, [db, revision]);

  return { ...state, reload };
}
