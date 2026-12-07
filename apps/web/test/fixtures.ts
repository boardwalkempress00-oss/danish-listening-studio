/** Synthetic bilingual fixtures (invented sentences; no real recordings). */
import type { Lesson, Transcript, VocabularyEntry } from "@dls/shared";
import type { AudioLike, FrameScheduler } from "../src/lib/player.ts";

type Word = [text: string, start: number, end: number];

function segment(id: number, words: Word[], english: string) {
  const first = words[0] as Word;
  const last = words[words.length - 1] as Word;
  return {
    id,
    start_ms: first[1],
    end_ms: last[2],
    text: ` ${words.map((w) => w[0]).join(" ")}`,
    words: words.map(([text, start_ms, end_ms]) => ({ text, start_ms, end_ms, probability: 0.9 })),
    translations: { en: { text: english } },
  };
}

/**
 * Segment 0: 0–1 900 ms (word "i" has zero duration at 1 200 ms).
 * Segment 1: 1 880–3 500 ms (overlaps segment 0 by 20 ms).
 * Gap of 6.5 s, then segment 2: 10 000–12 000 ms.
 */
export function transcript(): Transcript {
  return {
    schema_version: "1.0.0",
    transcript_id: "6f1f5a3e-8a8e-5d0b-9c9e-2f8c1a4b7d10",
    language: "da",
    duration_ms: 14_000,
    transcription: { backend: "synthetic", model: "synthetic", model_revision: null },
    segments: [
      segment(
        0,
        [
          ["Jeg", 0, 300],
          ["spiser", 350, 900],
          ["i", 1_200, 1_200],
          ["dag.", 1_300, 1_900],
        ],
        "I am eating today.",
      ),
      segment(
        1,
        [
          ["Det", 1_880, 2_100],
          ["er", 2_150, 2_400],
          ["godt.", 2_500, 3_500],
        ],
        "It is good.",
      ),
      segment(
        2,
        [
          ["Hej", 10_000, 10_600],
          ["igen.", 10_700, 12_000],
        ],
        "Hello again.",
      ),
    ],
  };
}

export const LESSON_ID = "0123456789abcdef0123456789abcdef";

export function lesson(overrides: Partial<Lesson> = {}): Lesson {
  return {
    id: LESSON_ID,
    transcript_id: "6f1f5a3e-8a8e-5d0b-9c9e-2f8c1a4b7d10",
    title: "Morgenmad",
    podcast: "Synthetic Danish",
    episode: "1",
    status: "ready",
    duration_ms: 14_000,
    segment_count: 3,
    profile_fingerprint: "0123456789abcdef",
    audio: { sha256: "a".repeat(64), size_bytes: 4, content_type: "audio/wav", uploaded: true },
    transcript: {
      sha256: "b".repeat(64),
      size_bytes: 100,
      uploaded: true,
      edited: false,
      edited_at: null,
    },
    created_at: "2026-12-01T10:00:00.000Z",
    updated_at: "2026-12-01T10:00:00.000Z",
    progress: null,
    ...overrides,
  };
}

export function vocabularyEntry(overrides: Partial<VocabularyEntry> = {}): VocabularyEntry {
  return {
    id: "3f2c1d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f",
    danish: "spiser",
    english: "eats",
    note: null,
    lesson_id: LESSON_ID,
    segment_id: 0,
    context_da: "Jeg spiser i dag.",
    context_en: "I am eating today.",
    client_updated_at: 1_000,
    created_at: "2026-12-01T10:00:00.000Z",
    updated_at: "2026-12-01T10:00:00.000Z",
    ...overrides,
  };
}

/** A controllable audio element: time only moves when the test says so. */
export class FakeAudio extends EventTarget implements AudioLike {
  src = "";
  currentTime = 0;
  duration = Number.NaN;
  playbackRate = 1;
  defaultPlaybackRate = 1;
  preservesPitch = false;
  paused = true;
  preload = "";
  readonly seeks: number[] = [];

  async play(): Promise<void> {
    this.paused = false;
    this.dispatchEvent(new Event("play"));
  }

  pause(): void {
    this.paused = true;
    this.dispatchEvent(new Event("pause"));
  }

  load(): void {}

  removeAttribute(): void {
    this.src = "";
  }

  /** Simulates metadata loading. */
  loaded(durationMs: number): void {
    this.duration = durationMs / 1000;
    this.dispatchEvent(new Event("loadedmetadata"));
  }

  /** Advances the playback clock (as the browser would) and fires timeupdate. */
  advanceTo(ms: number): void {
    this.currentTime = ms / 1000;
    this.dispatchEvent(new Event("timeupdate"));
  }
}

/** Frame scheduler driven manually by tests. */
export class ManualFrames implements FrameScheduler {
  private callbacks = new Map<number, () => void>();
  private next = 1;

  request(callback: () => void): number {
    const handle = this.next++;
    this.callbacks.set(handle, callback);
    return handle;
  }

  cancel(handle: number): void {
    this.callbacks.delete(handle);
  }

  get pending(): number {
    return this.callbacks.size;
  }

  flush(): void {
    const callbacks = [...this.callbacks.values()];
    this.callbacks.clear();
    for (const callback of callbacks) callback();
  }
}
