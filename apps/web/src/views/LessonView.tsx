import {
  assessQuality,
  type Lesson,
  qualityWarnings,
  type Transcript as TranscriptDoc,
  validateTranscript,
} from "@dls/shared";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Icon } from "../components/Icon.tsx";
import { PlayerBar } from "../components/PlayerBar.tsx";
import { type SavedWord, SaveWordDialog } from "../components/SaveWordDialog.tsx";
import { Transcript } from "../components/Transcript.tsx";
import { TranscriptEditor } from "../components/TranscriptEditor.tsx";
import { ApiError, NetworkError } from "../lib/api.ts";
import { formatBytes } from "../lib/format.ts";
import { etagSha256 } from "../lib/offline.ts";
import { PlayerController } from "../lib/player.ts";
import { setPreferences, usePreferences } from "../lib/prefs.ts";
import {
  buildTimeline,
  nextSegmentStart,
  previousSegmentStart,
  segmentForRepeat,
  type Timeline,
} from "../lib/timeline.ts";
import { useOnline, useSession } from "../session.tsx";

/** Progress is saved locally at most this often while playing (and on pause or exit). */
const SAVE_INTERVAL_MS = 10_000;
/** Resuming starts slightly earlier, to re-enter the sentence. */
const RESUME_REWIND_MS = 2_000;
const COMPLETE_TAIL_MS = 3_000;
const REPEAT_TAIL_MS = 150;

type Loaded = {
  lesson: Lesson;
  transcript: TranscriptDoc;
  /** The transcript version shown (its SHA-256, the server ETag). */
  transcriptSha: string;
  timeline: Timeline;
  audioSrc: string;
  objectUrl: boolean;
  startMs: number;
  downloaded: boolean;
};

type LoadState =
  | { status: "loading" }
  | { status: "ready"; data: Loaded }
  | { status: "error"; message: string; offline: boolean };

function useLessonData(
  id: string,
  requestedStart: number | null,
): LoadState & {
  replace: (lesson: Lesson, transcript: TranscriptDoc, sha256: string) => void;
  reload: () => void;
} {
  const { db, api, offline } = useSession();
  const [state, setState] = useState<LoadState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  // biome-ignore lint/correctness/useExhaustiveDependencies: attempt triggers a manual reload
  useEffect(() => {
    let cancelled = false;
    let objectUrl: string | null = null;
    const load = async (): Promise<Loaded> => {
      const downloaded = await offline.isDownloaded(id);
      const cached = await db.get("lessons", id);
      let lesson = cached;
      let fresh = false;
      try {
        lesson = await api.lesson(id);
        fresh = true;
      } catch (error) {
        // A download plays without the server (offline or signed out); otherwise only offline
        // with cached metadata, as before.
        if (lesson === undefined || (!downloaded && !(error instanceof NetworkError))) throw error;
      }
      const held = cached?.transcript.sha256 ?? null;
      if (downloaded && fresh) {
        // Corrected or restored since it was downloaded: update the downloaded copy first.
        try {
          await offline.refreshTranscript(lesson, held);
        } catch {
          // Keep the downloaded version; the next load retries.
        }
      }
      let transcript = downloaded ? await offline.transcript(id) : null;
      let transcriptSha = downloaded ? await offline.transcriptVersion(id, held) : null;
      if (transcript === null || transcriptSha === null) {
        const response = await api.transcriptResponse(id);
        const result = validateTranscript(await response.json());
        if (!result.ok) throw new Error("The transcript is invalid.");
        transcript = result.value;
        transcriptSha = etagSha256(response) ?? lesson.transcript.sha256;
      }
      objectUrl = downloaded ? await offline.audioUrl(id) : null;
      const local = await db.get("progress", id);
      const server = lesson.progress;
      const progress =
        local !== undefined &&
        (server === null || local.client_updated_at >= server.client_updated_at)
          ? local
          : server;
      const resume =
        progress !== null && !progress.completed && progress.position_ms > 5_000
          ? Math.max(0, progress.position_ms - RESUME_REWIND_MS)
          : 0;
      return {
        lesson,
        transcript,
        transcriptSha,
        timeline: buildTimeline(transcript),
        audioSrc: objectUrl ?? api.audioUrl(id),
        objectUrl: objectUrl !== null,
        startMs: requestedStart ?? resume,
        downloaded: objectUrl !== null,
      };
    };
    setState({ status: "loading" });
    load().then(
      (data) => {
        if (cancelled) {
          if (data.objectUrl) URL.revokeObjectURL(data.audioSrc);
          return;
        }
        setState({ status: "ready", data });
      },
      (error: unknown) => {
        if (cancelled) return;
        const isOffline = error instanceof NetworkError;
        setState({
          status: "error",
          offline: isOffline,
          message: isOffline
            ? "This lesson is not downloaded, and you are offline."
            : error instanceof ApiError && error.status === 404
              ? "This lesson does not exist or was deleted."
              : error instanceof Error
                ? error.message
                : "The lesson could not be loaded.",
        });
      },
    );
    return () => {
      cancelled = true;
      if (objectUrl !== null) URL.revokeObjectURL(objectUrl);
    };
  }, [id, requestedStart, db, api, offline, attempt]);

  const replace = useCallback(
    (lesson: Lesson, transcript: TranscriptDoc, sha256: string) => {
      setState((current) =>
        current.status === "ready"
          ? {
              status: "ready",
              data: {
                ...current.data,
                lesson,
                transcript,
                transcriptSha: sha256,
                timeline: buildTimeline(transcript),
              },
            }
          : current,
      );
      // Keep this device's download and cached metadata on the new version.
      void offline.storeTranscript(lesson.id, transcript, sha256);
      void db.put("lessons", lesson);
    },
    [db, offline],
  );
  const reload = useCallback(() => setAttempt((a) => a + 1), []);

  return { ...state, replace, reload };
}

function DownloadButton({ lesson, downloaded }: { lesson: Lesson; downloaded: boolean }) {
  const { offline } = useSession();
  const online = useOnline();
  const [state, setState] = useState<"idle" | "busy" | "done" | "error">(
    downloaded ? "done" : "idle",
  );
  const [percent, setPercent] = useState(0);
  if (state === "done") {
    return (
      <span className="badge success" title="Available offline">
        <Icon name="check" size={16} /> Offline
      </span>
    );
  }
  return (
    <button
      type="button"
      className="button small"
      disabled={state === "busy" || !online}
      onClick={async () => {
        setState("busy");
        try {
          await offline.download(lesson, (p) =>
            setPercent(Math.round((p.receivedBytes / p.totalBytes) * 100)),
          );
          setState("done");
        } catch {
          setState("error");
        }
      }}
      title={`Download for offline listening (${formatBytes(lesson.audio.size_bytes)})`}
    >
      <Icon name="download" size={16} />
      {state === "busy"
        ? `${percent}%`
        : state === "error"
          ? "Retry download"
          : `Download · ${formatBytes(lesson.audio.size_bytes)}`}
    </button>
  );
}

/**
 * Owner-only, explicit deletion: removes the lesson's audio, transcript and progress on the
 * server (freeing its storage quota) and its download on this device. Other devices drop their
 * download the next time their library loads online. Saved words are kept.
 */
function DeleteLessonConfirm({ lesson, onCancel }: { lesson: Lesson; onCancel: () => void }) {
  const { offline } = useSession();
  const online = useOnline();
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const remove = async () => {
    setWorking(true);
    setError(null);
    try {
      await offline.deleteLesson(lesson.id);
      window.location.hash = "#/";
    } catch (cause) {
      setError(
        cause instanceof NetworkError
          ? "You are offline. Deleting a lesson needs a connection."
          : cause instanceof Error
            ? cause.message
            : "The lesson could not be deleted.",
      );
      setWorking(false);
    }
  };
  return (
    <div className="confirm notice" role="alertdialog" aria-labelledby="delete-question">
      <p id="delete-question">
        Delete <strong>{lesson.title}</strong> permanently? Its audio, transcript and listening
        progress are removed from the server and from your devices, and its storage is freed. Saved
        words are kept. To listen again you must upload the recording again.
      </p>
      {error !== null && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
      <button
        type="button"
        className="button small danger"
        disabled={working || !online}
        onClick={() => void remove()}
      >
        <Icon name="trash" size={16} /> {working ? "Deleting…" : "Delete lesson"}
      </button>
      <button type="button" className="button small" disabled={working} onClick={onCancel}>
        Cancel
      </button>
      {!online && <p className="muted small">Connect to the internet to delete.</p>}
    </div>
  );
}

function isTyping(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement &&
    (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName))
  );
}

interface PlayerProps {
  data: Loaded;
  onTranscriptChange: (lesson: Lesson, transcript: TranscriptDoc, sha256: string) => void;
  onReload: () => void;
}

/** How long the "saved" confirmation stays visible. */
const NOTICE_MS = 4_000;

function LessonPlayer({ data, onTranscriptChange, onReload }: PlayerProps) {
  const { sync, me, api } = useSession();
  const online = useOnline();
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [editing, setEditing] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const prefs = usePreferences();
  const { lesson, transcript, timeline } = data;
  const audioRef = useRef<HTMLAudioElement>(null);
  const [player, setPlayer] = useState<PlayerController | null>(null);
  const [repeatSegment, setRepeatSegment] = useState<number | null>(null);
  const [saving, setSaving] = useState<number | null>(null);
  const quality = useMemo(() => assessQuality(transcript), [transcript]);
  const warnings = useMemo(() => qualityWarnings(quality), [quality]);

  // Create the controller once per lesson.
  // biome-ignore lint/correctness/useExhaustiveDependencies: the rate preference is read at creation only
  useEffect(() => {
    const audio = audioRef.current;
    if (audio === null) return;
    const controller = new PlayerController(audio, { rate: prefs.rate });
    controller.load(data.audioSrc, data.startMs);
    setPlayer(controller);
    return () => {
      controller.destroy();
      setPlayer(null);
    };
  }, [data.audioSrc, data.startMs]);

  // Progress: saved locally (and queued for sync) while playing, on pause and on exit.
  useEffect(() => {
    if (player === null) return;
    let lastSaved = player.currentMs;
    let lastStatus = player.getSnapshot().status;
    const save = () => {
      const position = player.currentMs;
      const duration = player.getSnapshot().durationMs || lesson.duration_ms;
      const completed = duration > 0 && position >= duration - COMPLETE_TAIL_MS;
      lastSaved = position;
      void sync.recordProgress(lesson.id, completed ? duration : position, completed);
    };
    const unsubscribe = player.subscribe(() => {
      const { status, currentMs } = player.getSnapshot();
      if (status !== lastStatus) {
        if (lastStatus === "playing" && status === "paused") save();
        lastStatus = status;
      } else if (status === "playing" && Math.abs(currentMs - lastSaved) >= SAVE_INTERVAL_MS) {
        save();
      }
    });
    const hidden = () => {
      if (document.visibilityState === "hidden" && player.currentMs > 0) save();
    };
    document.addEventListener("visibilitychange", hidden);
    window.addEventListener("pagehide", save);
    return () => {
      unsubscribe();
      document.removeEventListener("visibilitychange", hidden);
      window.removeEventListener("pagehide", save);
      if (player.currentMs > 0) save();
    };
  }, [player, sync, lesson.id, lesson.duration_ms]);

  const repeatRange = useCallback(
    (index: number) => {
      const segment = timeline.segments[index];
      if (segment === undefined) return null;
      return {
        segment: index,
        startMs: segment.start_ms,
        endMs: Math.max(segment.end_ms + REPEAT_TAIL_MS, segment.start_ms + 500),
      };
    },
    [timeline],
  );

  const seekTo = useCallback(
    (ms: number) => {
      if (player === null) return;
      if (repeatSegment !== null) {
        const index = segmentForRepeat(timeline, ms);
        if (index !== repeatSegment) {
          setRepeatSegment(index);
          player.setRepeat(repeatRange(index));
        }
      }
      player.seek(ms);
      void player.play();
    },
    [player, repeatSegment, timeline, repeatRange],
  );

  const toggleRepeat = useCallback(() => {
    if (player === null) return;
    if (repeatSegment !== null) {
      setRepeatSegment(null);
      player.setRepeat(null);
      return;
    }
    const index = segmentForRepeat(timeline, player.currentMs);
    setRepeatSegment(index);
    player.setRepeat(repeatRange(index));
  }, [player, repeatSegment, timeline, repeatRange]);

  /** Repeat a given sentence (or stop repeating), from the editor. */
  const repeatSentence = useCallback(
    (index: number | null) => {
      if (player === null) return;
      setRepeatSegment(index);
      player.setRepeat(index === null ? null : repeatRange(index));
      if (index !== null) void player.play();
    },
    [player, repeatRange],
  );

  /** Play a sentence once from its start, from the editor. */
  const playSentence = useCallback(
    (index: number) => {
      const segment = timeline.segments[index];
      if (player === null || segment === undefined) return;
      setRepeatSegment(null);
      player.setRepeat(null);
      player.seek(segment.start_ms);
      void player.play();
    },
    [player, timeline],
  );

  useEffect(() => {
    if (notice === null) return;
    const timer = window.setTimeout(() => setNotice(null), NOTICE_MS);
    return () => window.clearTimeout(timer);
  }, [notice]);

  const previous = useCallback(() => {
    if (player === null) return;
    const target = previousSegmentStart(timeline, player.currentMs);
    if (repeatSegment !== null) {
      const index = Math.max(0, repeatSegment - 1);
      setRepeatSegment(index);
      player.setRepeat(repeatRange(index));
      return;
    }
    player.seek(target);
  }, [player, timeline, repeatSegment, repeatRange]);

  const next = useCallback(() => {
    if (player === null) return;
    if (repeatSegment !== null) {
      const index = Math.min(timeline.segments.length - 1, repeatSegment + 1);
      setRepeatSegment(index);
      player.setRepeat(repeatRange(index));
      return;
    }
    const target = nextSegmentStart(timeline, player.currentMs);
    if (target !== null) player.seek(target);
  }, [player, timeline, repeatSegment, repeatRange]);

  const setRate = useCallback(
    (rate: number) => {
      player?.setRate(rate);
      setPreferences({ rate });
    },
    [player],
  );

  // Lock screen and headset controls, where the browser supports the Media Session API.
  useEffect(() => {
    if (player === null || !("mediaSession" in navigator)) return;
    const session = navigator.mediaSession;
    session.metadata = new MediaMetadata({
      title: lesson.title,
      artist: lesson.podcast ?? "Danish Listening Studio",
      album: lesson.episode ?? "",
      artwork: [{ src: "/icons/icon-512.png", sizes: "512x512", type: "image/png" }],
    });
    const handlers: Array<[MediaSessionAction, MediaSessionActionHandler]> = [
      ["play", () => void player.play()],
      ["pause", () => player.pause()],
      ["seekbackward", (d) => player.skip(-(d.seekOffset ?? 5) * 1000)],
      ["seekforward", (d) => player.skip((d.seekOffset ?? 10) * 1000)],
      ["seekto", (d) => d.seekTime !== undefined && player.seek(d.seekTime * 1000)],
      ["previoustrack", previous],
      ["nexttrack", next],
    ];
    for (const [action, handler] of handlers) {
      try {
        session.setActionHandler(action, handler);
      } catch {
        // Unsupported action in this browser.
      }
    }
    const unsubscribe = player.subscribe(() => {
      const { status, durationMs, currentMs, rate } = player.getSnapshot();
      session.playbackState = status === "playing" ? "playing" : "paused";
      if (durationMs > 0 && typeof session.setPositionState === "function") {
        try {
          session.setPositionState({
            duration: durationMs / 1000,
            position: Math.min(currentMs, durationMs) / 1000,
            playbackRate: rate,
          });
        } catch {
          // Inconsistent values during loading.
        }
      }
    });
    return () => {
      unsubscribe();
      for (const [action] of handlers) {
        try {
          session.setActionHandler(action, null);
        } catch {
          // ignore
        }
      }
    };
  }, [player, lesson, previous, next]);

  // Keyboard shortcuts.
  useEffect(() => {
    if (player === null) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey || isTyping(event.target)) return;
      if (saving !== null) return;
      const actions: Record<string, () => void> = {
        " ": () => player.toggle(),
        ArrowLeft: () => player.skip(-5_000),
        ArrowRight: () => player.skip(10_000),
        ArrowUp: previous,
        ArrowDown: next,
        r: toggleRepeat,
        e: () => setPreferences({ showEnglish: !prefs.showEnglish }),
      };
      const action = actions[event.key];
      if (action !== undefined) {
        // Space on a focused button would also click it.
        if (event.key === " " && event.target instanceof HTMLButtonElement) return;
        event.preventDefault();
        action();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [player, previous, next, toggleRepeat, prefs.showEnglish, saving]);

  const saveWord = useCallback(
    async (index: number, word: SavedWord) => {
      const segment = timeline.segments[index];
      await sync.saveVocabulary({
        id: crypto.randomUUID(),
        danish: word.danish,
        english: word.english,
        note: word.note,
        lesson_id: lesson.id,
        segment_id: segment?.id ?? null,
        context_da: segment?.text.trim() ?? null,
        context_en: segment?.translations.en?.text ?? null,
      });
    },
    [sync, timeline, lesson.id],
  );

  const savingSegment = saving === null ? undefined : timeline.segments[saving];
  return (
    <div className="lesson">
      <header className="lesson-header">
        <a className="icon-button" href="#/" aria-label="Back to library">
          <Icon name="arrowLeft" />
        </a>
        <div className="lesson-title">
          <h1>{lesson.title}</h1>
          {(lesson.podcast !== null || lesson.episode !== null) && (
            <p className="muted">{[lesson.podcast, lesson.episode].filter(Boolean).join(" · ")}</p>
          )}
        </div>
        <DownloadButton lesson={lesson} downloaded={data.downloaded} />
      </header>
      <div className="lesson-toolbar" role="toolbar" aria-label="Transcript options">
        <button
          type="button"
          className={`button small toggle${prefs.showEnglish ? " on" : ""}`}
          aria-pressed={prefs.showEnglish}
          onClick={() => setPreferences({ showEnglish: !prefs.showEnglish })}
          title="Show or hide English (E)"
        >
          <Icon name="translate" size={16} /> English
        </button>
        <button
          type="button"
          className={`button small toggle${prefs.autoScroll ? " on" : ""}`}
          aria-pressed={prefs.autoScroll}
          onClick={() => setPreferences({ autoScroll: !prefs.autoScroll })}
        >
          <Icon name="scroll" size={16} /> Auto-scroll
        </button>
        {me?.role === "owner" && !editing && (
          <button
            type="button"
            className="button small"
            disabled={!online}
            title={online ? "Correct the Danish words and English translations" : "Connect to edit"}
            onClick={() => {
              setConfirmingDelete(false);
              setEditing(true);
            }}
          >
            <Icon name="edit" size={16} /> Edit transcript
          </button>
        )}
        {me?.role === "owner" && !editing && (
          <button
            type="button"
            className="button small"
            aria-expanded={confirmingDelete}
            onClick={() => setConfirmingDelete((open) => !open)}
          >
            <Icon name="trash" size={16} /> Delete
          </button>
        )}
      </div>
      {confirmingDelete && (
        <DeleteLessonConfirm lesson={lesson} onCancel={() => setConfirmingDelete(false)} />
      )}
      <details className="notice">
        <summary>
          <Icon name="warning" size={16} />
          {warnings.length > 0
            ? `Transcript notes (${warnings.length})`
            : "About this transcript and translation"}
        </summary>
        <ul>
          {warnings.map((warning) => (
            <li key={warning}>{warning}</li>
          ))}
          <li>
            The Danish transcript is generated by speech recognition and the English by machine
            translation, sentence by sentence. Names, places and specialist terms are often
            misspelled or translated literally; trust the audio.
          </li>
        </ul>
      </details>
      {notice !== null && (
        <p className="toast" role="status">
          <Icon name="check" size={16} /> {notice}
        </p>
      )}
      {player !== null && editing && (
        <TranscriptEditor
          lesson={lesson}
          transcript={transcript}
          baseSha={data.transcriptSha}
          api={api}
          player={player}
          timeline={timeline}
          online={online}
          repeatSegment={repeatSegment}
          onRepeat={repeatSentence}
          onPlay={playSentence}
          onSaved={(updated, doc, sha, message) => {
            onTranscriptChange(updated, doc, sha);
            setEditing(false);
            setNotice(message);
          }}
          onClose={() => setEditing(false)}
          onReload={() => {
            setEditing(false);
            onReload();
          }}
        />
      )}
      {player !== null && !editing && (
        <Transcript
          player={player}
          timeline={timeline}
          showEnglish={prefs.showEnglish}
          autoScroll={prefs.autoScroll}
          repeatSegment={repeatSegment}
          sparse={quality.sparse_segments}
          onSeek={seekTo}
          onSave={setSaving}
        />
      )}
      {/* biome-ignore lint/a11y/useMediaCaption: the transcript on this page is the caption */}
      <audio ref={audioRef} playsInline preload="metadata" data-testid="audio" />
      {player !== null && (
        <PlayerBar
          player={player}
          durationHintMs={lesson.duration_ms}
          onPrevious={previous}
          onNext={next}
          onToggleRepeat={toggleRepeat}
          onRate={setRate}
        />
      )}
      {savingSegment !== undefined && saving !== null && (
        <SaveWordDialog
          segment={savingSegment}
          onClose={() => setSaving(null)}
          onSave={(word) => saveWord(saving, word)}
        />
      )}
    </div>
  );
}

export function LessonView({ id, startMs }: { id: string; startMs: number | null }) {
  const state = useLessonData(id, startMs);
  const online = useOnline();
  if (state.status === "loading") {
    return (
      <div className="center-block" role="status">
        <div className="spinner" aria-hidden="true" />
        <p>Loading lesson…</p>
      </div>
    );
  }
  if (state.status === "error") {
    return (
      <div className="center-block">
        <h1>Lesson unavailable</h1>
        <p>{state.message}</p>
        {state.offline && !online && <p className="muted">Download lessons while online.</p>}
        <a className="button" href="#/">
          Back to library
        </a>
      </div>
    );
  }
  return (
    <LessonPlayer
      key={id}
      data={state.data}
      onTranscriptChange={state.replace}
      onReload={state.reload}
    />
  );
}
