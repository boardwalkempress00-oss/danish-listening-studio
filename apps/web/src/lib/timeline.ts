/**
 * Maps the audio clock to the transcript: which segment and which word are active.
 *
 * The audio element's currentTime is the only clock. Lookups are binary searches over
 * precomputed, non-decreasing start times (guaranteed by the transcript contract), so they
 * cost O(log n) per frame regardless of lesson length.
 *
 * Display rules:
 * - A segment is active from its start until the next segment starts, so the reader's place
 *   is kept through short pauses. During a long gap (`GAP_RELEASE_MS` after the segment's
 *   end) nothing is highlighted, to show that the recording is not transcribed there.
 * - With overlapping segments or words (allowed up to 50 ms by the contract) the one that
 *   started last wins.
 * - A word is highlighted for at least `MIN_WORD_MS`, so zero-duration and very short
 *   words remain visible, and short pauses between words are bridged so the highlight
 *   does not flicker. It never extends past the start of the next word.
 */
import type { Transcript, TranscriptSegment } from "@dls/shared";

export const MIN_WORD_MS = 180;
export const BRIDGE_WORD_GAP_MS = 300;
export const GAP_RELEASE_MS = 1_500;

export interface TimelineWord {
  segment: number;
  /** Index within the segment's words. */
  index: number;
  start: number;
  /** End of the visible highlight (see module rules). */
  visibleEnd: number;
}

export interface Timeline {
  segments: readonly TranscriptSegment[];
  segmentStarts: readonly number[];
  words: readonly TimelineWord[];
  wordStarts: readonly number[];
  durationMs: number;
}

export interface Position {
  /** Active segment, or -1 (before the first segment or in a long gap). */
  segment: number;
  /** Active word as an index within the active segment, or -1. */
  word: number;
}

export const NO_POSITION: Position = { segment: -1, word: -1 };

/** Index of the last element of `starts` that is <= `t`, or -1. */
export function lastStartedAt(starts: readonly number[], t: number): number {
  let low = 0;
  let high = starts.length - 1;
  let found = -1;
  while (low <= high) {
    const middle = (low + high) >>> 1;
    if ((starts[middle] as number) <= t) {
      found = middle;
      low = middle + 1;
    } else {
      high = middle - 1;
    }
  }
  return found;
}

export function buildTimeline(transcript: Transcript): Timeline {
  const segments = transcript.segments;
  const flat: Array<{ segment: number; index: number; start: number; end: number }> = [];
  segments.forEach((segment, s) => {
    segment.words.forEach((word, index) => {
      flat.push({ segment: s, index, start: word.start_ms, end: word.end_ms });
    });
  });
  const words = flat.map((word, i): TimelineWord => {
    const next = flat[i + 1];
    let visibleEnd = Math.max(word.end, word.start + MIN_WORD_MS);
    if (next !== undefined && next.segment === word.segment) {
      if (next.start - visibleEnd <= BRIDGE_WORD_GAP_MS) {
        visibleEnd = next.start;
      }
      visibleEnd = Math.min(visibleEnd, Math.max(next.start, word.start));
    }
    return { segment: word.segment, index: word.index, start: word.start, visibleEnd };
  });
  return {
    segments,
    segmentStarts: segments.map((segment) => segment.start_ms),
    words,
    wordStarts: words.map((word) => word.start),
    durationMs: transcript.duration_ms,
  };
}

export function positionAt(timeline: Timeline, t: number): Position {
  const s = lastStartedAt(timeline.segmentStarts, t);
  if (s < 0) {
    return NO_POSITION;
  }
  const segment = timeline.segments[s] as TranscriptSegment;
  const nextStart = timeline.segmentStarts[s + 1] ?? Number.POSITIVE_INFINITY;
  if (t >= segment.end_ms + GAP_RELEASE_MS && t < nextStart) {
    return NO_POSITION;
  }
  const w = lastStartedAt(timeline.wordStarts, t);
  const word = timeline.words[w];
  if (word === undefined || word.segment !== s || t >= word.visibleEnd) {
    // A zero-length visible window (a word overlapped by its successor) is skipped.
    return { segment: s, word: -1 };
  }
  return { segment: s, word: word.index };
}

/** Segment to restart for "previous": the current one if well into it, else the one before. */
export function previousSegmentStart(timeline: Timeline, t: number, threshold = 1_500): number {
  const s = lastStartedAt(timeline.segmentStarts, t);
  if (s < 0) {
    return 0;
  }
  const start = timeline.segmentStarts[s] as number;
  if (t - start > threshold || s === 0) {
    return start;
  }
  return timeline.segmentStarts[s - 1] as number;
}

export function nextSegmentStart(timeline: Timeline, t: number): number | null {
  const s = lastStartedAt(timeline.segmentStarts, t);
  return timeline.segmentStarts[s + 1] ?? null;
}

/** The segment the repeat loop targets at time `t` (the last started one, or the first). */
export function segmentForRepeat(timeline: Timeline, t: number): number {
  return Math.max(0, lastStartedAt(timeline.segmentStarts, t));
}
