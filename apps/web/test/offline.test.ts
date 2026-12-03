import { createHash } from "node:crypto";
import { beforeEach, describe, expect, it } from "vitest";
import type { Api } from "../src/lib/api.ts";
import {
  claimDevice,
  databaseName,
  LocalDb,
  lastUser,
  mediaCacheName,
  removeLocalData,
} from "../src/lib/db.ts";
import { DownloadError, OfflineLibrary } from "../src/lib/offline.ts";
import { LESSON_ID, lesson, transcript } from "./fixtures.ts";
import type { MemoryCacheStorage } from "./setup.ts";

const AUDIO = new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8]);
const SHA = createHash("sha256").update(AUDIO).digest("hex");

function fakeApi(audio: Uint8Array = AUDIO, doc: unknown = transcript()): Api {
  return {
    transcriptResponse: async () => Response.json(doc),
    audioResponse: async () => new Response(audio.slice()),
  } as unknown as Api;
}

let db: LocalDb;
let keyCounter = 100;

beforeEach(async () => {
  keyCounter += 1;
  db = await LocalDb.open(keyCounter.toString(16).padStart(16, "0"));
});

const theLesson = () =>
  lesson({
    audio: { sha256: SHA, size_bytes: AUDIO.length, content_type: "audio/wav", uploaded: true },
  });

describe("OfflineLibrary", () => {
  it("downloads verified audio and transcript and plays them from the device", async () => {
    const offline = new OfflineLibrary(db, fakeApi());
    const progress: number[] = [];
    await offline.download(theLesson(), (p) => progress.push(p.receivedBytes));
    expect(progress.at(-1)).toBe(AUDIO.length);
    expect(await offline.isDownloaded(LESSON_ID)).toBe(true);
    expect((await offline.transcript(LESSON_ID))?.segments).toHaveLength(3);
    expect(await offline.audioUrl(LESSON_ID)).toMatch(/^blob:/);
    expect((await db.get("lessons", LESSON_ID))?.title).toBe("Morgenmad");
    const cache = await caches.open(mediaCacheName(db.userKey));
    const stored = await cache.match(`/offline/${LESSON_ID}/audio`);
    expect(new Uint8Array(await (stored as Response).arrayBuffer())).toEqual(AUDIO);
  });

  it("rejects corrupted or truncated audio and records nothing", async () => {
    const corrupted = new OfflineLibrary(db, fakeApi(new Uint8Array([9, 9, 9, 9, 9, 9, 9, 9])));
    await expect(corrupted.download(theLesson())).rejects.toThrow(/checksum/);
    const truncated = new OfflineLibrary(db, fakeApi(AUDIO.slice(0, 4)));
    await expect(truncated.download(theLesson())).rejects.toThrow(/incomplete/);
    const oversized = new OfflineLibrary(db, fakeApi(new Uint8Array(20)));
    await expect(oversized.download(theLesson())).rejects.toBeInstanceOf(DownloadError);
    expect(await corrupted.isDownloaded(LESSON_ID)).toBe(false);
    expect(await corrupted.transcript(LESSON_ID)).toBeNull();
  });

  it("rejects an invalid transcript", async () => {
    const offline = new OfflineLibrary(db, fakeApi(AUDIO, { schema_version: "9" }));
    await expect(offline.download(theLesson())).rejects.toThrow(/validation/);
  });

  it("removes downloads safely and forgets evicted audio", async () => {
    const offline = new OfflineLibrary(db, fakeApi());
    await offline.download(theLesson());
    await offline.remove(LESSON_ID);
    expect(await offline.isDownloaded(LESSON_ID)).toBe(false);
    expect(await offline.audioUrl(LESSON_ID)).toBeNull();

    await offline.download(theLesson());
    await caches.delete(mediaCacheName(db.userKey)); // the browser evicted the cache
    expect(await offline.verify()).toEqual([LESSON_ID]);
    expect(await offline.downloads()).toEqual([]);

    await offline.download(theLesson());
    await offline.removeAll();
    expect(await offline.downloads()).toEqual([]);
  });
});

describe("per-user isolation", () => {
  it("deletes another user's local data when a different user signs in", async () => {
    const alice = "aaaaaaaaaaaaaaaa";
    const bob = "bbbbbbbbbbbbbbbb";
    await claimDevice(alice);
    const aliceDb = await LocalDb.open(alice);
    await new OfflineLibrary(aliceDb, fakeApi()).download(theLesson());
    aliceDb.close();
    expect(lastUser()).toBe(alice);

    await claimDevice(bob);
    expect(lastUser()).toBe(bob);
    const names = (await indexedDB.databases()).map((d) => d.name);
    expect(names).not.toContain(databaseName(alice));
    expect(
      await (globalThis.caches as unknown as MemoryCacheStorage).has(mediaCacheName(alice)),
    ).toBe(false);
    const reopened = await LocalDb.open(alice);
    expect(await reopened.all("downloads")).toEqual([]);
    reopened.close();
  });

  it("keeps the same user's data and can wipe everything", async () => {
    const carol = "cccccccccccccccc";
    await claimDevice(carol);
    const carolDb = await LocalDb.open(carol);
    await carolDb.put("progress", {
      lesson_id: LESSON_ID,
      position_ms: 1,
      completed: false,
      client_updated_at: 1,
      dirty: false,
    });
    await claimDevice(carol);
    expect(await carolDb.get("progress", LESSON_ID)).toBeDefined();
    carolDb.close();
    await removeLocalData(null);
    const reopened = await LocalDb.open(carol);
    expect(await reopened.all("progress")).toEqual([]);
    reopened.close();
  });

  it("rejects malformed user keys", async () => {
    await expect(LocalDb.open("../etc")).rejects.toThrow(/user key/);
  });
});
