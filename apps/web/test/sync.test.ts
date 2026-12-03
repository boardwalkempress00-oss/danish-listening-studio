import type { Progress, ProgressUpdate, VocabularyEntry, VocabularyUpdate } from "@dls/shared";
import { beforeEach, describe, expect, it } from "vitest";
import { type Api, ApiError, NetworkError, SessionExpiredError } from "../src/lib/api.ts";
import { LocalDb } from "../src/lib/db.ts";
import { clientStamp, SyncEngine } from "../src/lib/sync.ts";
import { LESSON_ID, vocabularyEntry } from "./fixtures.ts";

/** In-memory server following the API's last-write-wins rules. */
class FakeServer {
  progress = new Map<string, Progress>();
  vocabulary = new Map<string, VocabularyEntry>();
  /** Server-side tombstones: deleted IDs are never recreated (410 gone). */
  deleted = new Set<string>();
  failure: Error | null = null;
  missingLessons = new Set<string>();
  calls: string[] = [];

  private check(call: string) {
    this.calls.push(call);
    if (this.failure !== null) throw this.failure;
  }

  api(): Api {
    return {
      progress: async () => {
        this.check("GET progress");
        return [...this.progress.values()];
      },
      putProgress: async (id: string, update: ProgressUpdate) => {
        this.check(`PUT progress ${id}`);
        if (this.missingLessons.has(id)) throw new ApiError(404, "not_found", "Not found");
        const existing = this.progress.get(id);
        const applied =
          existing === undefined || update.client_updated_at > existing.client_updated_at;
        if (applied) {
          this.progress.set(id, { lesson_id: id, ...update, updated_at: "now" });
        }
        return { applied, progress: this.progress.get(id) as Progress };
      },
      vocabulary: async () => {
        this.check("GET vocabulary");
        return [...this.vocabulary.values()];
      },
      putVocabulary: async (id: string, update: VocabularyUpdate) => {
        this.check(`PUT vocabulary ${id}`);
        if (this.deleted.has(id)) throw new ApiError(410, "gone", "Deleted");
        const existing = this.vocabulary.get(id);
        const applied =
          existing === undefined || update.client_updated_at > existing.client_updated_at;
        if (applied) {
          this.vocabulary.set(id, {
            id,
            ...update,
            context_da: update.context_da ?? null,
            context_en: update.context_en ?? null,
            created_at: existing?.created_at ?? "t0",
            updated_at: "t1",
          });
        }
        return { applied, entry: this.vocabulary.get(id) as VocabularyEntry };
      },
      deleteVocabulary: async (id: string) => {
        this.check(`DELETE vocabulary ${id}`);
        this.vocabulary.delete(id);
        this.deleted.add(id);
      },
    } as unknown as Api;
  }
}

let db: LocalDb;
let server: FakeServer;
let engine: SyncEngine;
let counter = 0;

beforeEach(async () => {
  counter += 1;
  db = await LocalDb.open(counter.toString(16).padStart(16, "0"));
  server = new FakeServer();
  engine = new SyncEngine(db, server.api());
});

describe("clientStamp", () => {
  it("is strictly increasing even if the clock goes backwards", () => {
    const a = clientStamp(5_000_000_000_000);
    const b = clientStamp(4_000_000_000_000);
    expect(b).toBeGreaterThan(a);
  });
});

describe("progress sync", () => {
  it("queues progress offline and uploads it when back online", async () => {
    server.failure = new NetworkError();
    await engine.recordProgress(LESSON_ID, 42_000, false);
    await engine.sync();
    expect(engine.getStatus()).toMatchObject({ state: "offline", pending: 1 });
    expect(server.progress.size).toBe(0);

    server.failure = null;
    await engine.sync();
    expect(engine.getStatus()).toMatchObject({ state: "idle", pending: 0 });
    expect(server.progress.get(LESSON_ID)?.position_ms).toBe(42_000);
    expect((await db.get("progress", LESSON_ID))?.dirty).toBe(false);
  });

  it("keeps the newer server state when a stale offline write arrives", async () => {
    await engine.recordProgress(LESSON_ID, 10_000, false);
    const local = await db.get("progress", LESSON_ID);
    server.progress.set(LESSON_ID, {
      lesson_id: LESSON_ID,
      position_ms: 90_000,
      completed: false,
      client_updated_at: (local?.client_updated_at ?? 0) + 1_000,
      updated_at: "now",
    });
    await engine.sync();
    expect(server.progress.get(LESSON_ID)?.position_ms).toBe(90_000);
    expect(await db.get("progress", LESSON_ID)).toMatchObject({
      position_ms: 90_000,
      dirty: false,
    });
  });

  it("pulls progress made on another device", async () => {
    server.progress.set("f".repeat(32), {
      lesson_id: "f".repeat(32),
      position_ms: 5_000,
      completed: true,
      client_updated_at: Date.now() + 10_000_000,
      updated_at: "now",
    });
    await engine.sync();
    expect(await db.get("progress", "f".repeat(32))).toMatchObject({ completed: true });
  });

  it("drops progress for lessons deleted on the server", async () => {
    server.missingLessons.add(LESSON_ID);
    await engine.recordProgress(LESSON_ID, 1_000, false);
    await engine.sync();
    expect(await db.get("progress", LESSON_ID)).toBeUndefined();
    expect(engine.getStatus().state).toBe("idle");
  });

  it("reports an expired session and other errors without losing changes", async () => {
    await engine.recordProgress(LESSON_ID, 1_000, false);
    server.failure = new SessionExpiredError();
    await engine.sync();
    expect(engine.getStatus()).toMatchObject({ state: "signed-out", pending: 1 });
    server.failure = new ApiError(500, "internal_error", "Boom");
    await engine.sync();
    expect(engine.getStatus()).toMatchObject({ state: "error", message: "Boom", pending: 1 });
  });

  it("coalesces concurrent sync requests", async () => {
    await Promise.all([engine.sync(), engine.sync(), engine.sync()]);
    expect(server.calls.filter((c) => c === "GET progress").length).toBeLessThanOrEqual(2);
  });
});

describe("vocabulary sync", () => {
  it("uploads new entries with their sentence context", async () => {
    const saved = await engine.saveVocabulary({
      id: "11111111-2222-4333-8444-555555555555",
      danish: "spiser",
      english: null,
      note: "verb",
      lesson_id: LESSON_ID,
      segment_id: 0,
      context_da: "Jeg spiser i dag.",
      context_en: "I am eating today.",
    });
    expect(saved.dirty).toBe(true);
    await engine.sync();
    expect(server.vocabulary.get(saved.id)).toMatchObject({
      danish: "spiser",
      context_da: "Jeg spiser i dag.",
      context_en: "I am eating today.",
    });
    expect((await db.get("vocabulary", saved.id))?.dirty).toBe(false);
  });

  it("deletes on the server, keeping a tombstone until confirmed", async () => {
    const entry = vocabularyEntry();
    server.vocabulary.set(entry.id, entry);
    await engine.sync();
    expect(await db.get("vocabulary", entry.id)).toBeDefined();

    server.failure = new NetworkError();
    await engine.deleteVocabulary(entry.id);
    await engine.sync();
    expect(await db.get("vocabulary", entry.id)).toMatchObject({ deleted: true });
    expect(server.vocabulary.has(entry.id)).toBe(true);

    server.failure = null;
    await engine.sync();
    expect(server.vocabulary.has(entry.id)).toBe(false);
    expect(await db.get("vocabulary", entry.id)).toBeUndefined();
  });

  it("removes entries deleted on another device and applies newer remote edits", async () => {
    const kept = vocabularyEntry();
    const gone = vocabularyEntry({ id: "99999999-8888-4777-8666-555555555555", danish: "væk" });
    server.vocabulary.set(kept.id, kept);
    server.vocabulary.set(gone.id, gone);
    await engine.sync();
    server.vocabulary.delete(gone.id);
    server.vocabulary.set(kept.id, { ...kept, english: "eats (edited)", client_updated_at: 9e15 });
    await engine.sync();
    expect(await db.get("vocabulary", gone.id)).toBeUndefined();
    expect((await db.get("vocabulary", kept.id))?.english).toBe("eats (edited)");
  });

  it("keeps local unsynced edits that are newer than the server copy", async () => {
    const entry = vocabularyEntry();
    server.vocabulary.set(entry.id, entry);
    await engine.sync();
    await engine.saveVocabulary({ ...entry, english: "is eating" });
    server.failure = new NetworkError();
    await engine.sync();
    expect((await db.get("vocabulary", entry.id))?.english).toBe("is eating");
    server.failure = null;
    await engine.sync();
    expect(server.vocabulary.get(entry.id)?.english).toBe("is eating");
  });

  it("drops an offline edit of an entry deleted on another device", async () => {
    const entry = vocabularyEntry();
    server.vocabulary.set(entry.id, entry);
    await engine.sync();
    // This device edits offline...
    server.failure = new NetworkError();
    await engine.saveVocabulary({ ...entry, english: "edited offline" });
    await engine.sync();
    // ...while another device deletes the entry.
    server.vocabulary.delete(entry.id);
    server.deleted.add(entry.id);
    server.failure = null;
    await engine.sync();
    expect(server.vocabulary.has(entry.id)).toBe(false);
    expect(await db.get("vocabulary", entry.id)).toBeUndefined();
    expect(engine.getStatus()).toMatchObject({ state: "idle", pending: 0 });
  });
});
