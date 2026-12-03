import { describe, expect, it } from "vitest";
import { assessQuality, qualityWarnings, type Transcript, transcriptGaps } from "../src/index.ts";

function doc(
  segments: Array<{ start: number; end: number; words: number[][]; da?: string; en?: string }>,
  duration = 60_000,
): Transcript {
  return {
    schema_version: "1.0.0",
    transcript_id: "00000000-0000-5000-8000-000000000000",
    language: "da",
    duration_ms: duration,
    transcription: { backend: "test", model: "test", model_revision: null },
    segments: segments.map((s, id) => ({
      id,
      start_ms: s.start,
      end_ms: s.end,
      text: s.da ?? "hej",
      words: s.words.map(([start, end]) => ({
        text: "hej",
        start_ms: start ?? 0,
        end_ms: end ?? 0,
        probability: null,
      })),
      translations: { en: { text: s.en ?? "hello" } },
    })),
  };
}

describe("assessQuality", () => {
  it("reports nothing for a dense transcript", () => {
    const report = assessQuality(doc([{ start: 0, end: 2_000, words: [[0, 500]] }], 2_000));
    expect(qualityWarnings(report)).toEqual([]);
    expect(report).toMatchObject({ segments: 1, words: 1, zero_duration_words: 0 });
  });

  it("finds long gaps at the start, between segments and at the end", () => {
    const transcript = doc(
      [
        { start: 10_000, end: 11_000, words: [[10_000, 10_500]] },
        { start: 25_000, end: 26_000, words: [[25_000, 25_500]] },
      ],
      40_000,
    );
    expect(transcriptGaps(transcript, 10_000)).toEqual([
      { after_segment: null, start_ms: 0, gap_ms: 10_000 },
      { after_segment: 0, start_ms: 11_000, gap_ms: 14_000 },
      { after_segment: 1, start_ms: 26_000, gap_ms: 14_000 },
    ]);
    expect(qualityWarnings(assessQuality(transcript))[0]).toMatch(/^3 stretch/);
  });

  it("flags sparse long segments, zero-duration words and copied translations", () => {
    const report = assessQuality(
      doc(
        [
          {
            start: 0,
            end: 10_000,
            words: [
              [0, 0],
              [100, 400],
            ],
          },
          { start: 10_000, end: 11_000, words: [[10_000, 10_500]], da: "Okay!", en: "okay" },
        ],
        11_000,
      ),
    );
    expect(report.zero_duration_words).toBe(1);
    expect(report.sparse_segments).toEqual([{ segment: 0, duration_ms: 10_000, words: 2 }]);
    expect(report.copied_translations).toBe(1);
    expect(qualityWarnings(report)).toHaveLength(2);
  });
});
