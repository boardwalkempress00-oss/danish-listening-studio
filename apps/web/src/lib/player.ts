/**
 * Playback controller around one HTMLAudioElement.
 *
 * The element is the clock: `currentMs` is always read from `audio.currentTime`. While
 * playing, a requestAnimationFrame loop samples it so highlighting is smooth (the
 * `timeupdate` event fires only about 4 times per second); while paused nothing runs.
 * Subscribers receive a snapshot object that changes identity only when a value changes, so
 * `useSyncExternalStore` selectors re-render only what depends on the changed value.
 */

export type PlayerStatus = "idle" | "loading" | "ready" | "playing" | "paused" | "error";

export interface PlayerSnapshot {
  status: PlayerStatus;
  currentMs: number;
  durationMs: number;
  rate: number;
  /** Segment repeated in a loop, or null when repeat is off. */
  repeat: { startMs: number; endMs: number; segment: number } | null;
  error: string | null;
}

/** The subset of HTMLAudioElement the controller uses (a fake implements it in tests). */
export interface AudioLike extends EventTarget {
  src: string;
  currentTime: number;
  duration: number;
  playbackRate: number;
  defaultPlaybackRate: number;
  preservesPitch?: boolean;
  paused: boolean;
  preload: string;
  play(): Promise<void>;
  pause(): void;
  load(): void;
  removeAttribute(name: string): void;
}

export interface FrameScheduler {
  request(callback: () => void): number;
  cancel(handle: number): void;
}

const browserFrames: FrameScheduler = {
  request: (callback) => requestAnimationFrame(callback),
  cancel: (handle) => cancelAnimationFrame(handle),
};

export const PLAYBACK_RATES = [0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 1, 1.1, 1.25, 1.5] as const;
export const SKIP_BACK_MS = 5_000;
export const SKIP_FORWARD_MS = 10_000;
/** Tolerance before the segment end at which the repeat loop jumps back. */
const REPEAT_EPSILON_MS = 30;

function clampRate(rate: number): number {
  return Number.isFinite(rate) ? Math.min(2, Math.max(0.5, rate)) : 1;
}

export class PlayerController {
  private snapshot: PlayerSnapshot;
  private readonly listeners = new Set<() => void>();
  private frame: number | null = null;
  private readonly detach: Array<() => void> = [];
  private readonly frames: FrameScheduler;

  constructor(
    private readonly audio: AudioLike,
    options: { rate?: number; frames?: FrameScheduler } = {},
  ) {
    this.frames = options.frames ?? browserFrames;
    const rate = clampRate(options.rate ?? 1);
    audio.preload = "metadata";
    audio.defaultPlaybackRate = rate;
    audio.playbackRate = rate;
    if ("preservesPitch" in audio) {
      audio.preservesPitch = true;
    }
    this.snapshot = {
      status: "idle",
      currentMs: 0,
      durationMs: 0,
      rate,
      repeat: null,
      error: null,
    };
    const on = (type: string, handler: () => void) => {
      audio.addEventListener(type, handler);
      this.detach.push(() => audio.removeEventListener(type, handler));
    };
    on("loadedmetadata", () => this.update({ durationMs: this.durationOf(), status: "ready" }));
    on("durationchange", () => this.update({ durationMs: this.durationOf() }));
    on("play", () => {
      this.update({ status: "playing", error: null });
      this.startLoop();
    });
    on("pause", () => {
      this.stopLoop();
      this.sample();
      this.update({ status: "paused" });
    });
    on("seeked", () => this.sample());
    on("timeupdate", () => this.sample());
    on("ratechange", () => this.update({ rate: audio.playbackRate }));
    on("ended", () => this.onEnded());
    on("error", () => {
      this.stopLoop();
      this.update({ status: "error", error: "The audio could not be loaded." });
    });
  }

  // --- store protocol (useSyncExternalStore) ---
  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  readonly getSnapshot = (): PlayerSnapshot => this.snapshot;

  private update(patch: Partial<PlayerSnapshot>): void {
    let changed = false;
    for (const [key, value] of Object.entries(patch) as Array<
      [keyof PlayerSnapshot, PlayerSnapshot[keyof PlayerSnapshot]]
    >) {
      if (this.snapshot[key] !== value) {
        changed = true;
      }
    }
    if (!changed) {
      return;
    }
    this.snapshot = { ...this.snapshot, ...patch };
    for (const listener of this.listeners) {
      listener();
    }
  }

  private durationOf(): number {
    const seconds = this.audio.duration;
    return Number.isFinite(seconds) && seconds > 0 ? Math.round(seconds * 1000) : 0;
  }

  /** Reads the audio clock, applies the repeat loop and publishes the time. */
  sample(): void {
    const now = Math.round(this.audio.currentTime * 1000);
    const repeat = this.snapshot.repeat;
    if (
      repeat !== null &&
      !this.audio.paused &&
      (now >= repeat.endMs - REPEAT_EPSILON_MS || now < repeat.startMs - 250)
    ) {
      this.audio.currentTime = repeat.startMs / 1000;
      this.update({ currentMs: repeat.startMs });
      return;
    }
    this.update({ currentMs: now });
  }

  private startLoop(): void {
    if (this.frame !== null) {
      return;
    }
    const tick = () => {
      this.sample();
      this.frame = this.frames.request(tick);
    };
    this.frame = this.frames.request(tick);
  }

  private stopLoop(): void {
    if (this.frame !== null) {
      this.frames.cancel(this.frame);
      this.frame = null;
    }
  }

  private onEnded(): void {
    const repeat = this.snapshot.repeat;
    if (repeat !== null) {
      this.audio.currentTime = repeat.startMs / 1000;
      void this.play();
      return;
    }
    this.stopLoop();
    this.update({ status: "paused", currentMs: this.durationOf() || this.snapshot.currentMs });
  }

  // --- commands ---
  load(src: string, startMs = 0): void {
    this.stopLoop();
    this.update({ status: "loading", currentMs: startMs, durationMs: 0, error: null });
    this.audio.src = src;
    this.audio.load();
    if (startMs > 0) {
      const seekWhenReady = () => {
        this.audio.currentTime = startMs / 1000;
        this.audio.removeEventListener("loadedmetadata", seekWhenReady);
      };
      this.audio.addEventListener("loadedmetadata", seekWhenReady);
    }
    // The element keeps its rate across sources only via defaultPlaybackRate.
    this.audio.playbackRate = this.snapshot.rate;
  }

  async play(): Promise<void> {
    try {
      await this.audio.play();
    } catch (error) {
      // Autoplay refusal or an interrupted load: stay paused, the user can press play.
      const name = typeof error === "object" && error !== null && "name" in error ? error.name : "";
      if (name !== "AbortError") {
        this.update({ status: "paused" });
      }
    }
  }

  pause(): void {
    this.audio.pause();
  }

  toggle(): void {
    if (this.audio.paused) {
      void this.play();
    } else {
      this.pause();
    }
  }

  seek(ms: number): void {
    const duration = this.durationOf() || this.snapshot.durationMs;
    const target = Math.max(0, duration > 0 ? Math.min(ms, duration) : ms);
    this.audio.currentTime = target / 1000;
    this.update({ currentMs: Math.round(target) });
  }

  skip(deltaMs: number): void {
    this.seek(Math.round(this.audio.currentTime * 1000) + deltaMs);
  }

  setRate(rate: number): void {
    const value = clampRate(rate);
    this.audio.defaultPlaybackRate = value;
    this.audio.playbackRate = value;
    this.update({ rate: value });
  }

  /** Loops [startMs, endMs) until `setRepeat(null)`. Speed is not changed. */
  setRepeat(range: PlayerSnapshot["repeat"]): void {
    this.update({ repeat: range });
    if (range !== null) {
      const now = this.audio.currentTime * 1000;
      if (now < range.startMs || now >= range.endMs) {
        this.seek(range.startMs);
      }
    }
  }

  get currentMs(): number {
    return Math.round(this.audio.currentTime * 1000);
  }

  destroy(): void {
    this.stopLoop();
    for (const detach of this.detach) {
      detach();
    }
    this.audio.pause();
    this.audio.removeAttribute("src");
    this.audio.load();
    this.listeners.clear();
  }
}
