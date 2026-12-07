/**
 * Owner-only transcript correction: the Danish words and sentences and the English translations.
 *
 * Sentence times never change. A corrected sentence's words are re-timed against the saved
 * version by `withDanishText` (shared with the API): unchanged words keep their timestamps,
 * corrected words keep the time of the words they replace, and inserted words take the pause
 * they were typed into. Words with estimated timing are underlined with dots. The editor keeps a
 * draft until Save; leaving with unsaved changes asks first.
 */
import {
  editProblems,
  type Lesson,
  planRetranslation,
  segmentChanged,
  type Transcript,
  type TranscriptSegment,
  tokenize,
  validateTranscript,
  withDanishText,
  withEnglishText,
} from "@dls/shared";
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { type Api, ApiError, NetworkError } from "../lib/api.ts";
import { formatTime } from "../lib/format.ts";
import type { PlayerController } from "../lib/player.ts";
import type { Timeline } from "../lib/timeline.ts";
import { setLeaveGuard } from "../router.ts";
import { Icon } from "./Icon.tsx";
import { useActivePosition } from "./Transcript.tsx";

export const LEAVE_QUESTION = "Leave without saving your transcript corrections?";

/** The Danish text after typing `input`; unchanged text keeps the saved sentence exactly. */
function applyDanish(
  saved: TranscriptSegment,
  current: TranscriptSegment,
  input: string,
): TranscriptSegment {
  const sameAsSaved = tokenize(input).join(" ") === tokenize(saved.text).join(" ");
  const danish = sameAsSaved
    ? { text: saved.text, words: saved.words }
    : withDanishText(saved, input);
  return { ...current, text: danish.text, words: danish.words };
}

function applyEnglish(
  saved: TranscriptSegment,
  current: TranscriptSegment,
  input: string,
): TranscriptSegment {
  const before = saved.translations.en?.text;
  if (before !== undefined && input === before) {
    return { ...current, translations: saved.translations };
  }
  return withEnglishText(current, input);
}

interface Props {
  lesson: Lesson;
  transcript: Transcript;
  /** The version (SHA-256) the editor starts from, sent as If-Match. */
  baseSha: string;
  api: Pick<Api, "saveTranscript" | "restoreTranscript" | "transcriptResponse">;
  player: PlayerController;
  timeline: Timeline;
  online: boolean;
  repeatSegment: number | null;
  onRepeat: (index: number | null) => void;
  onPlay: (index: number) => void;
  /** A new version is saved (or the original restored): show it. */
  onSaved: (lesson: Lesson, transcript: Transcript, sha256: string, message: string) => void;
  /** Leave the editor without saving. */
  onClose: () => void;
  /** Discard the draft and load the latest version from the server. */
  onReload: () => void;
}

type Status =
  | { kind: "idle" }
  | { kind: "saving" }
  | { kind: "error"; message: string }
  | { kind: "conflict" };

export function TranscriptEditor({
  lesson,
  transcript,
  baseSha,
  api,
  player,
  timeline,
  online,
  repeatSegment,
  onRepeat,
  onPlay,
  onSaved,
  onClose,
  onReload,
}: Props) {
  const saved = transcript.segments;
  const [draft, setDraft] = useState<TranscriptSegment[]>(saved);
  const [selected, setSelected] = useState<number | null>(null);
  const [status, setStatus] = useState<Status>({ kind: "idle" });
  const [confirmingRestore, setConfirmingRestore] = useState(false);
  const position = useActivePosition(player, timeline);

  const changed = useMemo(
    () =>
      draft.flatMap((segment, index) =>
        segment !== saved[index] && segmentChanged(saved[index] as TranscriptSegment, segment)
          ? [index]
          : [],
      ),
    [draft, saved],
  );
  const dirty = changed.length > 0;
  const edited = useMemo<Transcript>(
    () => ({ ...transcript, segments: draft }),
    [transcript, draft],
  );
  // Sentences that will get machine-translated English when saved.
  const plan = useMemo(
    () => planRetranslation(transcript, transcript, edited),
    [transcript, edited],
  );
  const pending = useMemo(() => new Set(plan.sentences), [plan]);
  const problems = useMemo(() => {
    if (!dirty) return [];
    const result = validateTranscript(plan.document);
    return result.ok ? editProblems(transcript, plan.document, pending) : result.errors;
  }, [dirty, plan, pending, transcript]);

  // Unsaved changes: ask before closing the page or navigating away.
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  useEffect(() => {
    const beforeUnload = (event: BeforeUnloadEvent) => {
      if (!dirtyRef.current) return;
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", beforeUnload);
    const removeGuard = setLeaveGuard(() => !dirtyRef.current || window.confirm(LEAVE_QUESTION));
    return () => {
      window.removeEventListener("beforeunload", beforeUnload);
      removeGuard();
    };
  }, []);

  const update = useCallback(
    (index: number, change: (current: TranscriptSegment) => TranscriptSegment) => {
      setDraft((segments) =>
        segments.map((segment, i) => (i === index ? change(segment) : segment)),
      );
      setStatus((s) => (s.kind === "error" ? { kind: "idle" } : s));
    },
    [],
  );

  const save = async () => {
    if (!dirty || problems.length > 0) return;
    setStatus({ kind: "saving" });
    try {
      const result = await api.saveTranscript(lesson.id, edited, baseSha);
      dirtyRef.current = false;
      const n = result.translated;
      onSaved(
        result.lesson,
        result.transcript,
        result.lesson.transcript.sha256,
        n === 0
          ? "Transcript saved."
          : `Transcript saved. English translated for ${n} sentence${n === 1 ? "" : "s"}.`,
      );
    } catch (error) {
      if (error instanceof ApiError && error.status === 412) {
        setStatus({ kind: "conflict" });
      } else {
        setStatus({
          kind: "error",
          message:
            error instanceof NetworkError
              ? "You are offline. Your corrections are kept here: save again when you are online."
              : error instanceof Error
                ? error.message
                : "The transcript could not be saved.",
        });
      }
    }
  };

  const restore = async () => {
    setStatus({ kind: "saving" });
    try {
      const updated = await api.restoreTranscript(lesson.id, baseSha);
      const result = validateTranscript(await (await api.transcriptResponse(lesson.id)).json());
      if (!result.ok) throw new Error("The original transcript could not be loaded.");
      dirtyRef.current = false;
      onSaved(updated, result.value, updated.transcript.sha256, "Original transcript restored.");
    } catch (error) {
      setConfirmingRestore(false);
      if (error instanceof ApiError && error.status === 412) {
        setStatus({ kind: "conflict" });
      } else {
        setStatus({
          kind: "error",
          message:
            error instanceof NetworkError
              ? "You are offline. Restoring needs a connection."
              : error instanceof Error
                ? error.message
                : "The original transcript could not be restored.",
        });
      }
    }
  };

  const cancel = () => {
    if (!dirty || window.confirm("Discard your unsaved transcript corrections?")) {
      dirtyRef.current = false;
      onRepeat(null);
      onClose();
    }
  };

  const saving = status.kind === "saving";
  return (
    <section className="editor" aria-label="Edit transcript">
      <div className="editor-bar">
        <p className="editor-state" role="status">
          {saving
            ? pending.size > 0
              ? "Translating and saving…"
              : "Saving…"
            : dirty
              ? `${changed.length} sentence${changed.length === 1 ? "" : "s"} changed`
              : "No changes"}
          {lesson.transcript.edited && !dirty && <span className="badge">Corrected</span>}
        </p>
        <div className="editor-actions">
          <button type="button" className="button small" onClick={cancel} disabled={saving}>
            Cancel
          </button>
          <button
            type="button"
            className="button small primary"
            onClick={() => void save()}
            disabled={!dirty || problems.length > 0 || saving || !online}
          >
            <Icon name="check" size={16} /> {saving ? "Saving…" : "Save"}
          </button>
        </div>
      </div>
      {!online && (
        <p className="banner">You are offline. Corrections can be saved once you are online.</p>
      )}
      {status.kind === "error" && (
        <p className="form-error" role="alert">
          {status.message}
        </p>
      )}
      {status.kind === "conflict" && (
        <div className="confirm notice" role="alert">
          <p>
            This transcript was changed on another device or tab since you opened it, so it was not
            saved. Load the latest version to edit it (your unsaved changes here are discarded).
          </p>
          <button type="button" className="button small" onClick={onReload}>
            Load the latest version
          </button>
        </div>
      )}
      {dirty && problems.length > 0 && (
        <div className="form-error" role="alert">
          <p>Fix these before saving:</p>
          <ul>
            {problems.slice(0, 5).map((problem) => (
              <li key={problem}>{problem}</li>
            ))}
          </ul>
        </div>
      )}
      <p className="muted small editor-help">
        Tap a sentence to correct it. Tap a word to fix just that word: type a space to split it, or
        clear it to remove it. Sentence times stay as they are; words with estimated timing are
        underlined with dots. When you correct the Danish, its English is translated again on Save,
        unless you write the English yourself.
      </p>
      <ol className="editor-list">
        {draft.map((segment, index) => (
          <EditorSegment
            // biome-ignore lint/suspicious/noArrayIndexKey: sentences never reorder
            key={index}
            index={index}
            segment={segment}
            saved={saved[index] as TranscriptSegment}
            selected={selected === index}
            changed={segment !== saved[index] && changed.includes(index)}
            retranslate={pending.has(index)}
            active={position.segment === index}
            repeating={repeatSegment === index}
            onSelect={setSelected}
            onUpdate={update}
            onRepeat={onRepeat}
            onPlay={onPlay}
          />
        ))}
      </ol>
      {lesson.transcript.edited && (
        <div className="editor-restore">
          {confirmingRestore ? (
            <div className="confirm notice" role="alertdialog" aria-labelledby="restore-question">
              <p id="restore-question">
                Restore the original AI-generated transcript? All corrections to this lesson are
                discarded{dirty ? ", including your unsaved changes" : ""}.
              </p>
              <button
                type="button"
                className="button small danger"
                disabled={saving || !online}
                onClick={() => void restore()}
              >
                Restore original
              </button>
              <button
                type="button"
                className="button small"
                disabled={saving}
                onClick={() => setConfirmingRestore(false)}
              >
                Keep corrections
              </button>
            </div>
          ) : (
            <button
              type="button"
              className="button small"
              onClick={() => setConfirmingRestore(true)}
              disabled={!online}
            >
              Restore original transcript…
            </button>
          )}
        </div>
      )}
    </section>
  );
}

interface SegmentProps {
  index: number;
  segment: TranscriptSegment;
  saved: TranscriptSegment;
  selected: boolean;
  changed: boolean;
  /** Its English will be machine-translated from the corrected Danish on Save. */
  retranslate: boolean;
  active: boolean;
  repeating: boolean;
  onSelect: (index: number | null) => void;
  onUpdate: (index: number, change: (current: TranscriptSegment) => TranscriptSegment) => void;
  onRepeat: (index: number | null) => void;
  onPlay: (index: number) => void;
}

const EditorSegment = memo(function EditorSegment({
  index,
  segment,
  saved,
  selected,
  changed,
  retranslate,
  active,
  repeating,
  onSelect,
  onUpdate,
  onRepeat,
  onPlay,
}: SegmentProps) {
  const english = segment.translations.en?.text ?? "";
  const className = `editor-segment${selected ? " selected" : ""}${active ? " active" : ""}${changed ? " changed" : ""}`;
  if (!selected) {
    return (
      <li className={className}>
        <button
          type="button"
          className="editor-summary"
          onClick={() => onSelect(index)}
          aria-label={`Edit sentence ${index + 1}`}
        >
          <span className="timestamp">{formatTime(segment.start_ms)}</span>
          <span className="editor-texts">
            <span lang="da">{segment.text.trim() || "(no text)"}</span>
            {retranslate ? (
              <span className="english pending">English will be translated on Save</span>
            ) : (
              english !== "" && (
                <span className="english" lang="en">
                  {english}
                </span>
              )
            )}
          </span>
          {changed && <span className="badge">Changed</span>}
        </button>
      </li>
    );
  }
  return (
    <li className={className}>
      <SentenceForm
        index={index}
        segment={segment}
        saved={saved}
        changed={changed}
        retranslate={retranslate}
        repeating={repeating}
        onClose={() => onSelect(null)}
        onUpdate={onUpdate}
        onRepeat={onRepeat}
        onPlay={onPlay}
      />
    </li>
  );
});

function SentenceForm({
  index,
  segment,
  saved,
  changed,
  retranslate,
  repeating,
  onClose,
  onUpdate,
  onRepeat,
  onPlay,
}: Omit<SegmentProps, "selected" | "active" | "onSelect"> & { onClose: () => void }) {
  const [danish, setDanish] = useState(segment.text.trim());
  const [english, setEnglish] = useState(segment.translations.en?.text ?? "");
  const [word, setWord] = useState<{ index: number; text: string } | null>(null);
  const danishId = `danish-${index}`;
  const englishId = `english-${index}`;
  const englishNote = `english-note-${index}`;

  const changeDanish = (value: string) => {
    setDanish(value);
    onUpdate(index, (current) => applyDanish(saved, current, value));
  };
  const changeEnglish = (value: string) => {
    setEnglish(value);
    onUpdate(index, (current) => applyEnglish(saved, current, value));
  };
  const commitWord = () => {
    if (word === null) return;
    const texts = segment.words.map((w) => w.text);
    texts[word.index] = word.text.trim();
    setWord(null);
    changeDanish(texts.filter((text) => text !== "").join(" "));
  };
  const revert = () => {
    setDanish(saved.text.trim());
    setEnglish(saved.translations.en?.text ?? "");
    setWord(null);
    onUpdate(index, () => saved);
  };

  return (
    <div className="sentence-form">
      <div className="sentence-tools">
        <span className="timestamp">
          {formatTime(segment.start_ms)}–{formatTime(segment.end_ms)}
        </span>
        <button type="button" className="button small" onClick={() => onPlay(index)}>
          <Icon name="play" size={16} /> Play
        </button>
        <button
          type="button"
          className={`button small toggle${repeating ? " on" : ""}`}
          aria-pressed={repeating}
          onClick={() => onRepeat(repeating ? null : index)}
        >
          <Icon name="repeat" size={16} /> Repeat
        </button>
        {changed && (
          <button type="button" className="button small" onClick={revert}>
            Undo changes
          </button>
        )}
        <button type="button" className="button small" onClick={onClose}>
          Done
        </button>
      </div>
      {segment.words.length > 0 && (
        <fieldset className="word-chips">
          <legend className="visually-hidden">Words</legend>
          {segment.words.map((w, k) =>
            word?.index === k ? (
              <input
                // biome-ignore lint/suspicious/noArrayIndexKey: positions identify words here
                key={k}
                className="word-input"
                lang="da"
                aria-label={`Word ${k + 1}`}
                // biome-ignore lint/a11y/noAutofocus: opened by tapping this word
                autoFocus
                value={word.text}
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                onChange={(event) => setWord({ index: k, text: event.target.value })}
                onBlur={commitWord}
                onKeyDown={(event) => {
                  if (event.key === "Enter") {
                    event.preventDefault();
                    commitWord();
                  } else if (event.key === "Escape") {
                    setWord(null);
                  }
                }}
              />
            ) : (
              <button
                // biome-ignore lint/suspicious/noArrayIndexKey: positions identify words here
                key={k}
                type="button"
                className={`chip word-chip${w.probability === null ? " estimated" : ""}`}
                title={w.probability === null ? "Estimated timing" : `${formatTime(w.start_ms)}`}
                onClick={() => setWord({ index: k, text: w.text })}
              >
                {w.text}
              </button>
            ),
          )}
        </fieldset>
      )}
      <label className="field" htmlFor={danishId}>
        <span>Danish sentence</span>
        <textarea
          id={danishId}
          lang="da"
          rows={2}
          value={danish}
          autoCapitalize="sentences"
          spellCheck={false}
          onChange={(event) => changeDanish(event.target.value)}
        />
      </label>
      <label className="field" htmlFor={englishId}>
        <span>English translation</span>
        <textarea
          id={englishId}
          lang="en"
          rows={2}
          value={english}
          className={retranslate ? "stale" : undefined}
          aria-describedby={retranslate ? englishNote : undefined}
          onChange={(event) => changeEnglish(event.target.value)}
        />
      </label>
      {retranslate && (
        <p id={englishNote} className="muted small">
          This English is for the previous Danish. It will be translated again from your corrected
          Danish when you save. Edit it here to keep your own English instead.
        </p>
      )}
    </div>
  );
}
