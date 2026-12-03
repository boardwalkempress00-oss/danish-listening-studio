/**
 * Bilingual transcript with word highlighting.
 *
 * Performance: the component subscribes to the player through a selector that returns the
 * active position as a short string ("segment:word"), so React re-renders only when the
 * highlighted word changes, and only the (memoized) segments whose state changed.
 */
import type { SparseSegment, TranscriptSegment } from "@dls/shared";
import { Fragment, memo, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { formatTime } from "../lib/format.ts";
import type { PlayerController } from "../lib/player.ts";
import { type Position, positionAt, type Timeline } from "../lib/timeline.ts";
import { Icon } from "./Icon.tsx";

/** Pauses at least this long are shown between segments. */
export const VISIBLE_GAP_MS = 4_000;
const LONG_GAP_MS = 10_000;

function encode(position: Position): string {
  return `${position.segment}:${position.word}`;
}

function decode(key: string): Position {
  const [segment, word] = key.split(":").map(Number);
  return { segment: segment ?? -1, word: word ?? -1 };
}

export function useActivePosition(player: PlayerController, timeline: Timeline): Position {
  const key = useSyncExternalStore(player.subscribe, () =>
    encode(positionAt(timeline, player.getSnapshot().currentMs)),
  );
  return decode(key);
}

interface SegmentProps {
  segment: TranscriptSegment;
  index: number;
  active: boolean;
  activeWord: number;
  repeating: boolean;
  showEnglish: boolean;
  sparse: SparseSegment | undefined;
  onSeek: (ms: number) => void;
  onSave: (index: number) => void;
}

const Segment = memo(function Segment({
  segment,
  index,
  active,
  activeWord,
  repeating,
  showEnglish,
  sparse,
  onSeek,
  onSave,
}: SegmentProps) {
  const english = segment.translations.en?.text;
  return (
    <article
      className={`segment${active ? " active" : ""}${repeating ? " repeating" : ""}`}
      data-segment={index}
      aria-current={active ? "true" : undefined}
    >
      <div className="segment-side">
        <button
          type="button"
          className="timestamp"
          onClick={() => onSeek(segment.start_ms)}
          aria-label={`Play from ${formatTime(segment.start_ms)}`}
        >
          {formatTime(segment.start_ms)}
        </button>
        <button
          type="button"
          className="icon-button small save-word"
          onClick={() => onSave(index)}
          aria-label="Save a word from this sentence"
          title="Save a word"
        >
          <Icon name="bookmark" size={18} />
        </button>
      </div>
      <div className="segment-body">
        <p className="danish" lang="da">
          {segment.words.length === 0
            ? segment.text
            : segment.words.map((word, w) => (
                // biome-ignore lint/suspicious/noArrayIndexKey: words never reorder
                <Fragment key={w}>
                  {w > 0 && " "}
                  {/* biome-ignore lint/a11y/useKeyWithClickEvents: words are a pointer shortcut; the timestamp button is the keyboard equivalent */}
                  {/* biome-ignore lint/a11y/noStaticElementInteractions: see above */}
                  <span
                    className={`word${active && w === activeWord ? " current" : ""}${
                      word.start_ms === word.end_ms ? " instant" : ""
                    }`}
                    onClick={() => onSeek(word.start_ms)}
                  >
                    {word.text.trim()}
                  </span>
                </Fragment>
              ))}
        </p>
        {showEnglish && english !== undefined && (
          <p className="english" lang="en">
            {english}
          </p>
        )}
        {sparse !== undefined && (
          <p className="segment-warning">
            <Icon name="warning" size={14} /> Few words for {Math.round(sparse.duration_ms / 1000)}{" "}
            s of audio: part of the speech may be missing.
          </p>
        )}
      </div>
    </article>
  );
});

function Gap({ ms }: { ms: number }) {
  const long = ms >= LONG_GAP_MS;
  return (
    <div className={`gap${long ? " long" : ""}`} role="note">
      {long
        ? `${Math.round(ms / 1000)} s without transcript (music, silence or missed speech)`
        : `${Math.round(ms / 1000)} s pause`}
    </div>
  );
}

interface Props {
  player: PlayerController;
  timeline: Timeline;
  showEnglish: boolean;
  autoScroll: boolean;
  repeatSegment: number | null;
  sparse: readonly SparseSegment[];
  onSeek: (ms: number) => void;
  onSave: (index: number) => void;
}

export function Transcript({
  player,
  timeline,
  showEnglish,
  autoScroll,
  repeatSegment,
  sparse,
  onSeek,
  onSave,
}: Props) {
  const position = useActivePosition(player, timeline);
  const container = useRef<HTMLDivElement>(null);
  const [following, setFollowing] = useState(true);
  const sparseBySegment = new Map(sparse.map((s) => [s.segment, s]));

  // Manual scrolling (wheel, touch, keys) suspends following until the user resumes.
  useEffect(() => {
    if (!autoScroll) return;
    const stop = () => setFollowing(false);
    const keys = (event: KeyboardEvent) => {
      if (["PageUp", "PageDown", "Home", "End"].includes(event.key)) stop();
    };
    window.addEventListener("wheel", stop, { passive: true });
    window.addEventListener("touchmove", stop, { passive: true });
    window.addEventListener("keydown", keys);
    return () => {
      window.removeEventListener("wheel", stop);
      window.removeEventListener("touchmove", stop);
      window.removeEventListener("keydown", keys);
    };
  }, [autoScroll]);

  const target = position.segment;
  useEffect(() => {
    if (!autoScroll || !following || target < 0) return;
    const element = container.current?.querySelector<HTMLElement>(`[data-segment="${target}"]`);
    if (element === null || element === undefined) return;
    const rect = element.getBoundingClientRect();
    const viewport = window.innerHeight;
    // Scroll only when the segment leaves the comfortable reading band.
    if (rect.top < viewport * 0.18 || rect.bottom > viewport * 0.62) {
      const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches === true;
      element.scrollIntoView({ block: "center", behavior: reduce ? "auto" : "smooth" });
    }
  }, [target, autoScroll, following]);

  const segments = timeline.segments;
  return (
    <div className="transcript" ref={container}>
      {segments.length > 0 &&
        segments[0] !== undefined &&
        segments[0].start_ms >= VISIBLE_GAP_MS && <Gap ms={segments[0].start_ms} />}
      {segments.map((segment, index) => {
        const next = segments[index + 1];
        const gap =
          next === undefined
            ? timeline.durationMs - segment.end_ms
            : next.start_ms - segment.end_ms;
        return (
          <div key={segment.id} className="segment-row">
            <Segment
              segment={segment}
              index={index}
              active={index === position.segment}
              activeWord={index === position.segment ? position.word : -1}
              repeating={index === repeatSegment}
              showEnglish={showEnglish}
              sparse={sparseBySegment.get(segment.id)}
              onSeek={onSeek}
              onSave={onSave}
            />
            {gap >= VISIBLE_GAP_MS && <Gap ms={gap} />}
          </div>
        );
      })}
      {autoScroll && !following && (
        <button type="button" className="button follow-button" onClick={() => setFollowing(true)}>
          <Icon name="scroll" size={18} /> Follow audio
        </button>
      )}
    </div>
  );
}
