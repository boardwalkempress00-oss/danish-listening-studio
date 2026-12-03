/**
 * Progress and vocabulary synchronization.
 *
 * Every change is written to the local database first (marked dirty), so it survives going
 * offline or closing the app. `sync()` then pushes dirty records and pulls the server state.
 * Conflicts follow the API contract: each record carries the client's `client_updated_at`
 * and the newer one wins on both sides. Vocabulary deletions are kept locally as
 * tombstones until the server confirms them; the server keeps its own tombstones, so an entry
 * edited offline after being deleted on another device is dropped instead of recreated.
 */
import type { Progress, VocabularyEntry, VocabularyUpdate } from "@dls/shared";
import { type Api, ApiError, NetworkError, SessionExpiredError } from "./api.ts";
import type { LocalDb, LocalProgress, LocalVocabulary } from "./db.ts";

export type SyncState = "idle" | "syncing" | "offline" | "signed-out" | "error";

export interface SyncStatus {
  state: SyncState;
  pending: number;
  lastSyncedAt: number | null;
  message: string | null;
}

/** Monotonic client clock: never returns the same or an earlier value twice. */
let lastStamp = 0;
export function clientStamp(now = Date.now()): number {
  lastStamp = Math.max(now, lastStamp + 1);
  return lastStamp;
}

function fromServer(progress: Progress): LocalProgress {
  return {
    lesson_id: progress.lesson_id,
    position_ms: progress.position_ms,
    completed: progress.completed,
    client_updated_at: progress.client_updated_at,
    dirty: false,
  };
}

function vocabularyUpdate(entry: LocalVocabulary): VocabularyUpdate {
  return {
    danish: entry.danish,
    english: entry.english,
    note: entry.note,
    lesson_id: entry.lesson_id,
    segment_id: entry.segment_id,
    context_da: entry.context_da,
    context_en: entry.context_en,
    client_updated_at: entry.client_updated_at,
  };
}

export class SyncEngine {
  private status: SyncStatus = { state: "idle", pending: 0, lastSyncedAt: null, message: null };
  private readonly listeners = new Set<() => void>();
  private running: Promise<void> | null = null;
  private again = false;
  private timer: ReturnType<typeof setTimeout> | null = null;

  constructor(
    private readonly db: LocalDb,
    private readonly client: Api,
    private readonly onChange: () => void = () => undefined,
  ) {}

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  readonly getStatus = (): SyncStatus => this.status;

  private setStatus(patch: Partial<SyncStatus>): void {
    this.status = { ...this.status, ...patch };
    for (const listener of this.listeners) {
      listener();
    }
  }

  async pendingCount(): Promise<number> {
    const progress = await this.db.all("progress");
    const vocabulary = await this.db.all("vocabulary");
    return (
      progress.filter((p) => p.dirty).length + vocabulary.filter((v) => v.dirty || v.deleted).length
    );
  }

  // --- local writes ---

  async recordProgress(lessonId: string, positionMs: number, completed: boolean): Promise<void> {
    await this.db.put("progress", {
      lesson_id: lessonId,
      position_ms: Math.max(0, Math.round(positionMs)),
      completed,
      client_updated_at: clientStamp(),
      dirty: true,
    });
    this.schedule();
  }

  async saveVocabulary(
    entry: Omit<VocabularyEntry, "client_updated_at" | "created_at" | "updated_at"> &
      Partial<Pick<VocabularyEntry, "created_at">>,
  ): Promise<LocalVocabulary> {
    const existing = await this.db.get("vocabulary", entry.id);
    const timestamp = new Date().toISOString();
    const record: LocalVocabulary = {
      ...entry,
      created_at: existing?.created_at ?? entry.created_at ?? timestamp,
      updated_at: timestamp,
      client_updated_at: clientStamp(),
      dirty: true,
      deleted: false,
    };
    await this.db.put("vocabulary", record);
    this.schedule();
    return record;
  }

  async deleteVocabulary(id: string): Promise<void> {
    const existing = await this.db.get("vocabulary", id);
    if (existing === undefined) {
      return;
    }
    await this.db.put("vocabulary", {
      ...existing,
      deleted: true,
      dirty: false,
      client_updated_at: clientStamp(),
    });
    this.schedule();
  }

  /** Debounced sync after local changes. */
  schedule(delayMs = 1_500): void {
    void this.pendingCount().then((pending) => this.setStatus({ pending }));
    if (this.timer !== null) {
      clearTimeout(this.timer);
    }
    this.timer = setTimeout(() => {
      this.timer = null;
      void this.sync();
    }, delayMs);
  }

  // --- synchronization ---

  /** Runs one sync; concurrent calls coalesce into at most one follow-up run. */
  sync(): Promise<void> {
    if (this.running !== null) {
      this.again = true;
      return this.running;
    }
    this.running = (async () => {
      do {
        this.again = false;
        await this.runOnce();
      } while (this.again);
    })().finally(() => {
      this.running = null;
    });
    return this.running;
  }

  private async runOnce(): Promise<void> {
    this.setStatus({ state: "syncing", message: null });
    try {
      await this.pushProgress();
      await this.pushVocabulary();
      await this.pullProgress();
      await this.pullVocabulary();
      this.setStatus({
        state: "idle",
        pending: await this.pendingCount(),
        lastSyncedAt: Date.now(),
      });
    } catch (error) {
      const pending = await this.pendingCount();
      if (error instanceof NetworkError) {
        this.setStatus({ state: "offline", pending, message: null });
      } else if (error instanceof SessionExpiredError) {
        this.setStatus({ state: "signed-out", pending, message: error.message });
      } else {
        this.setStatus({
          state: "error",
          pending,
          message: error instanceof Error ? error.message : "Synchronization failed.",
        });
      }
    }
    this.onChange();
  }

  private async pushProgress(): Promise<void> {
    for (const local of await this.db.all("progress")) {
      if (!local.dirty) {
        continue;
      }
      try {
        const { progress } = await this.client.putProgress(local.lesson_id, {
          position_ms: local.position_ms,
          completed: local.completed,
          client_updated_at: local.client_updated_at,
        });
        await this.settleProgress(local, progress);
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) {
          // The lesson was deleted on the server: the progress has nowhere to go.
          await this.db.delete("progress", local.lesson_id);
          continue;
        }
        throw error;
      }
    }
  }

  /** Keeps whichever is newer; a record changed again meanwhile stays dirty. */
  private async settleProgress(sent: LocalProgress, server: Progress): Promise<void> {
    const current = await this.db.get("progress", sent.lesson_id);
    if (current !== undefined && current.client_updated_at > sent.client_updated_at) {
      return;
    }
    if (server.client_updated_at >= sent.client_updated_at) {
      await this.db.put("progress", fromServer(server));
    }
  }

  private async pullProgress(): Promise<void> {
    const remote = await this.client.progress();
    const updates: LocalProgress[] = [];
    for (const server of remote) {
      const local = await this.db.get("progress", server.lesson_id);
      if (local === undefined || server.client_updated_at > local.client_updated_at) {
        updates.push(fromServer(server));
      }
    }
    if (updates.length > 0) {
      await this.db.put("progress", ...updates);
    }
  }

  private async pushVocabulary(): Promise<void> {
    for (const local of await this.db.all("vocabulary")) {
      if (local.deleted) {
        await this.client.deleteVocabulary(local.id);
        await this.db.delete("vocabulary", local.id);
      } else if (local.dirty) {
        let entry: VocabularyEntry;
        try {
          ({ entry } = await this.client.putVocabulary(local.id, vocabularyUpdate(local)));
        } catch (error) {
          if (error instanceof ApiError && error.status === 410) {
            // Deleted on another device: the deletion wins over this offline edit.
            await this.db.delete("vocabulary", local.id);
            continue;
          }
          throw error;
        }
        const current = await this.db.get("vocabulary", local.id);
        if (current !== undefined && current.client_updated_at > local.client_updated_at) {
          continue;
        }
        if (entry.client_updated_at >= local.client_updated_at) {
          await this.db.put("vocabulary", { ...entry, dirty: false, deleted: false });
        }
      }
    }
  }

  private async pullVocabulary(): Promise<void> {
    const remote = await this.client.vocabulary();
    const seen = new Set<string>();
    const updates: LocalVocabulary[] = [];
    for (const server of remote) {
      seen.add(server.id);
      const local = await this.db.get("vocabulary", server.id);
      // Newer on the server (including an edit made elsewhere after a local deletion).
      if (local === undefined || server.client_updated_at > local.client_updated_at) {
        updates.push({ ...server, dirty: false, deleted: false });
      }
    }
    if (updates.length > 0) {
      await this.db.put("vocabulary", ...updates);
    }
    // Clean local entries missing on the server were deleted on another device.
    for (const local of await this.db.all("vocabulary")) {
      if (!seen.has(local.id) && !local.dirty && !local.deleted) {
        await this.db.delete("vocabulary", local.id);
      }
    }
  }
}
