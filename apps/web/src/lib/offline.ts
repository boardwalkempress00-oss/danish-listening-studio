/**
 * Explicit lesson downloads for offline listening.
 *
 * Audio goes into the per-user Cache Storage bucket, the transcript and lesson metadata into
 * the per-user IndexedDB. A download is recorded only after the audio's SHA-256 matches the
 * lesson and the transcript passes the contract, so a partial or corrupted download is never
 * offered as playable. Offline playback uses an object URL of the cached audio, which supports
 * seeking in every browser without relying on the service worker.
 */
import { type Lesson, type Transcript, validateTranscript } from "@dls/shared";
import { type Api, ApiError, api as defaultApi } from "./api.ts";
import { type Download, type LocalDb, mediaCacheName } from "./db.ts";

export interface DownloadProgress {
  lessonId: string;
  receivedBytes: number;
  totalBytes: number;
}

export class DownloadError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "DownloadError";
  }
}

/** The SHA-256 in a transcript response's ETag, or null. */
export function etagSha256(response: Response): string | null {
  return /^"([0-9a-f]{64})"$/.exec(response.headers.get("ETag") ?? "")?.[1] ?? null;
}

function audioKey(lessonId: string): string {
  return `/offline/${lessonId}/audio`;
}

async function hex(buffer: ArrayBuffer): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", buffer);
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function readAll(
  response: Response,
  total: number,
  onProgress: (received: number) => void,
): Promise<ArrayBuffer> {
  if (response.body === null) {
    return response.arrayBuffer();
  }
  const reader = response.body.getReader();
  const buffer = new Uint8Array(total);
  let received = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) {
      break;
    }
    if (received + value.length > total) {
      await reader.cancel();
      throw new DownloadError("The audio is larger than expected.");
    }
    buffer.set(value, received);
    received += value.length;
    onProgress(received);
  }
  if (received !== total) {
    throw new DownloadError("The audio download was incomplete.");
  }
  return buffer.buffer;
}

export class OfflineLibrary {
  constructor(
    private readonly db: LocalDb,
    private readonly client: Api = defaultApi,
  ) {}

  private cache(): Promise<Cache> {
    return caches.open(mediaCacheName(this.db.userKey));
  }

  static supported(): boolean {
    return typeof caches !== "undefined" && typeof indexedDB !== "undefined";
  }

  async downloads(): Promise<Download[]> {
    return this.db.all("downloads");
  }

  async isDownloaded(lessonId: string): Promise<boolean> {
    return (await this.db.get("downloads", lessonId)) !== undefined;
  }

  async download(
    lesson: Lesson,
    onProgress: (progress: DownloadProgress) => void = () => undefined,
    signal?: AbortSignal,
  ): Promise<void> {
    const transcriptResponse = await this.client.transcriptResponse(lesson.id, signal);
    const transcriptSha = etagSha256(transcriptResponse) ?? lesson.transcript.sha256;
    const result = validateTranscript(await transcriptResponse.json());
    if (!result.ok) {
      throw new DownloadError("The transcript failed validation.");
    }
    const total = lesson.audio.size_bytes;
    const response = await this.client.audioResponse(lesson.id, signal);
    const audio = await readAll(response, total, (receivedBytes) =>
      onProgress({ lessonId: lesson.id, receivedBytes, totalBytes: total }),
    );
    if ((await hex(audio)) !== lesson.audio.sha256) {
      throw new DownloadError("The downloaded audio does not match its checksum.");
    }
    const cache = await this.cache();
    await cache.put(
      audioKey(lesson.id),
      new Response(audio, {
        headers: {
          "Content-Type": lesson.audio.content_type,
          "Content-Length": String(total),
        },
      }),
    );
    await this.db.put("transcripts", {
      lesson_id: lesson.id,
      transcript: result.value,
      sha256: transcriptSha,
    });
    await this.db.put("lessons", lesson);
    // Recorded last: only a complete, verified download counts.
    await this.db.put("downloads", {
      lesson_id: lesson.id,
      bytes: total,
      downloaded_at: Date.now(),
      audio_sha256: lesson.audio.sha256,
    });
  }

  async transcript(lessonId: string): Promise<Transcript | null> {
    return (await this.db.get("transcripts", lessonId))?.transcript ?? null;
  }

  /**
   * The transcript version a download holds. Downloads from before transcript editing have no
   * recorded version: they hold the uploaded transcript, `fallback`.
   */
  async transcriptVersion(lessonId: string, fallback: string | null): Promise<string | null> {
    const stored = await this.db.get("transcripts", lessonId);
    return stored === undefined ? null : (stored.sha256 ?? fallback);
  }

  /** Replaces a downloaded lesson's transcript with a version the app already holds. */
  async storeTranscript(lessonId: string, transcript: Transcript, sha256: string): Promise<void> {
    if (await this.isDownloaded(lessonId)) {
      await this.db.put("transcripts", { lesson_id: lessonId, transcript, sha256 });
    }
  }

  /**
   * Brings a downloaded lesson's transcript up to the version `lesson` names (after it was
   * corrected or restored, possibly on another device). The new version replaces the old one
   * only once it has downloaded and passed validation, so a failure keeps the old, playable
   * version. Returns true when the transcript changed.
   */
  async refreshTranscript(lesson: Lesson, held: string | null): Promise<boolean> {
    if (!(await this.isDownloaded(lesson.id))) return false;
    const current = await this.transcriptVersion(lesson.id, held);
    if (current === lesson.transcript.sha256) return false;
    const response = await this.client.transcriptResponse(lesson.id);
    const result = validateTranscript(await response.json());
    if (!result.ok) {
      throw new DownloadError("The updated transcript failed validation.");
    }
    await this.db.put("transcripts", {
      lesson_id: lesson.id,
      transcript: result.value,
      sha256: etagSha256(response) ?? lesson.transcript.sha256,
    });
    await this.db.put("lessons", lesson);
    return true;
  }

  /** An object URL for the downloaded audio (revoke it when done), or null. */
  async audioUrl(lessonId: string): Promise<string | null> {
    if (!(await this.isDownloaded(lessonId))) {
      return null;
    }
    const response = await (await this.cache()).match(audioKey(lessonId));
    if (response === undefined) {
      // Evicted by the browser: forget the download so the UI is honest.
      await this.db.delete("downloads", lessonId);
      return null;
    }
    return URL.createObjectURL(await response.blob());
  }

  async remove(lessonId: string): Promise<void> {
    await this.db.delete("downloads", lessonId);
    await (await this.cache()).delete(audioKey(lessonId));
    await this.db.delete("transcripts", lessonId);
  }

  /**
   * Deletes a lesson on the server (owner only), then everything this device holds for it:
   * download, transcript, cached metadata and progress. A lesson that is already gone counts as
   * deleted, so a repeated or interrupted deletion completes. Needs a connection.
   */
  async deleteLesson(lessonId: string): Promise<void> {
    try {
      await this.client.deleteLesson(lessonId);
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 404)) {
        throw error;
      }
    }
    await this.forget(lessonId);
  }

  /** Removes every local trace of a lesson that no longer exists on the server. */
  async forget(lessonId: string): Promise<void> {
    await this.remove(lessonId);
    await this.db.delete("lessons", lessonId);
    await this.db.delete("progress", lessonId);
  }

  /**
   * True when the server confirms the lesson is gone (404, or a deletion in progress). Any other
   * failure, for example being offline, keeps the lesson.
   */
  async deletedOnServer(lessonId: string): Promise<boolean> {
    try {
      return (await this.client.lesson(lessonId)).status === "deleting";
    } catch (error) {
      return error instanceof ApiError && error.status === 404;
    }
  }

  async removeAll(): Promise<void> {
    for (const download of await this.downloads()) {
      await this.remove(download.lesson_id);
    }
  }

  /** Checks that every recorded download still has its audio (browsers may evict data). */
  async verify(): Promise<string[]> {
    const cache = await this.cache();
    const missing: string[] = [];
    for (const download of await this.downloads()) {
      if ((await cache.match(audioKey(download.lesson_id))) === undefined) {
        missing.push(download.lesson_id);
        await this.db.delete("downloads", download.lesson_id);
        await this.db.delete("transcripts", download.lesson_id);
      }
    }
    return missing;
  }
}

export interface StorageInfo {
  usage: number | null;
  quota: number | null;
  persisted: boolean | null;
}

export async function storageInfo(): Promise<StorageInfo> {
  const storage = typeof navigator !== "undefined" ? navigator.storage : undefined;
  if (storage === undefined) {
    return { usage: null, quota: null, persisted: null };
  }
  const estimate = typeof storage.estimate === "function" ? await storage.estimate() : {};
  const persisted = typeof storage.persisted === "function" ? await storage.persisted() : null;
  return { usage: estimate.usage ?? null, quota: estimate.quota ?? null, persisted };
}

/** Asks the browser to keep this site's data; it may refuse, and the result is reported. */
export async function requestPersistence(): Promise<boolean | null> {
  const storage = typeof navigator !== "undefined" ? navigator.storage : undefined;
  if (storage === undefined || typeof storage.persist !== "function") {
    return null;
  }
  return storage.persist();
}
