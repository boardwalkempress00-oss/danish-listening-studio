/**
 * Transcript quality heuristics, identical to `assess_quality` in the Python processor
 * (tools/audio-processor batch.py). They flag likely silent failures; they are warnings,
 * never errors, and a flagged lesson may be perfectly fine (for example a music intro).
 */
import type { Transcript } from "./transcript.ts";

export const LONG_GAP_MS = 10_000;
export const SPARSE_SEGMENT_MIN_MS = 8_000;
export const SPARSE_WORDS_PER_SECOND = 0.5;

export interface TranscriptGap {
  /** Segment before the gap; null at the start of the recording. */
  after_segment: number | null;
  start_ms: number;
  gap_ms: number;
}

export interface SparseSegment {
  segment: number;
  duration_ms: number;
  words: number;
}

export interface QualityReport {
  segments: number;
  words: number;
  zero_duration_words: number;
  long_gaps: TranscriptGap[];
  sparse_segments: SparseSegment[];
  /** Segments whose English text equals the Danish text (the model may have copied it). */
  copied_translations: number;
}

function comparable(text: string): string {
  return text
    .toLocaleLowerCase()
    .replace(/[^\p{L}\p{N}\s]/gu, "")
    .split(/\s+/u)
    .filter((part) => part.length > 0)
    .join(" ");
}

/** Silence of at least `minimum_ms` between segments (and at the start and end). */
export function transcriptGaps(doc: Transcript, minimumMs: number): TranscriptGap[] {
  const gaps: TranscriptGap[] = [];
  let previousEnd = 0;
  let previous: number | null = null;
  for (const segment of doc.segments) {
    if (segment.start_ms - previousEnd >= minimumMs) {
      gaps.push({
        after_segment: previous,
        start_ms: previousEnd,
        gap_ms: segment.start_ms - previousEnd,
      });
    }
    previousEnd = Math.max(previousEnd, segment.end_ms);
    previous = segment.id;
  }
  if (doc.duration_ms - previousEnd >= minimumMs) {
    gaps.push({
      after_segment: previous,
      start_ms: previousEnd,
      gap_ms: doc.duration_ms - previousEnd,
    });
  }
  return gaps;
}

export function assessQuality(doc: Transcript, language = "en"): QualityReport {
  let words = 0;
  let zero = 0;
  let copied = 0;
  const sparse: SparseSegment[] = [];
  for (const segment of doc.segments) {
    words += segment.words.length;
    zero += segment.words.filter((word) => word.start_ms === word.end_ms).length;
    const duration = segment.end_ms - segment.start_ms;
    if (
      duration >= SPARSE_SEGMENT_MIN_MS &&
      segment.words.length < (SPARSE_WORDS_PER_SECOND * duration) / 1000
    ) {
      sparse.push({ segment: segment.id, duration_ms: duration, words: segment.words.length });
    }
    const english = segment.translations[language]?.text;
    if (english !== undefined && comparable(english) === comparable(segment.text)) {
      copied += 1;
    }
  }
  return {
    segments: doc.segments.length,
    words,
    zero_duration_words: zero,
    long_gaps: transcriptGaps(doc, LONG_GAP_MS),
    sparse_segments: sparse,
    copied_translations: copied,
  };
}

/** Human-readable warnings for display (empty when nothing looks suspicious). */
export function qualityWarnings(report: QualityReport): string[] {
  const result: string[] = [];
  if (report.long_gaps.length > 0) {
    result.push(
      `${report.long_gaps.length} stretch(es) of 10 s or more without transcript: music, silence or possibly missed speech`,
    );
  }
  if (report.sparse_segments.length > 0) {
    result.push(
      `${report.sparse_segments.length} long segment(s) with very few words: speech may be missing from the transcript`,
    );
  }
  if (report.copied_translations > 0) {
    result.push(
      `${report.copied_translations} segment(s) where the English repeats the Danish: the translation may be missing`,
    );
  }
  return result;
}
