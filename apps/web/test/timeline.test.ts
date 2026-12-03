import { describe, expect, it } from "vitest";
import {
  buildTimeline,
  GAP_RELEASE_MS,
  lastStartedAt,
  MIN_WORD_MS,
  nextSegmentStart,
  positionAt,
  previousSegmentStart,
  segmentForRepeat,
} from "../src/lib/timeline.ts";
import { transcript } from "./fixtures.ts";

const timeline = buildTimeline(transcript());

describe("lastStartedAt", () => {
  it("binary-searches the last start at or before t", () => {
    const starts = [0, 100, 100, 250];
    expect(lastStartedAt(starts, -1)).toBe(-1);
    expect(lastStartedAt(starts, 0)).toBe(0);
    expect(lastStartedAt(starts, 100)).toBe(2);
    expect(lastStartedAt(starts, 249)).toBe(2);
    expect(lastStartedAt(starts, 10_000)).toBe(3);
    expect(lastStartedAt([], 5)).toBe(-1);
  });
});

describe("positionAt", () => {
  it("highlights the word being spoken", () => {
    expect(positionAt(timeline, 0)).toEqual({ segment: 0, word: 0 });
    expect(positionAt(timeline, 500)).toEqual({ segment: 0, word: 1 });
    expect(positionAt(timeline, 2_200)).toEqual({ segment: 1, word: 1 });
  });

  it("bridges short pauses between words so the highlight does not flicker", () => {
    // "Jeg" ends at 300, "spiser" starts at 350.
    expect(positionAt(timeline, 320)).toEqual({ segment: 0, word: 0 });
  });

  it("shows a zero-duration word for a minimum time", () => {
    // "i" is 1200–1200; the next word starts at 1300.
    expect(positionAt(timeline, 1_200)).toEqual({ segment: 0, word: 2 });
    expect(positionAt(timeline, 1_250)).toEqual({ segment: 0, word: 2 });
    expect(MIN_WORD_MS).toBeGreaterThan(100);
  });

  it("lets the later of two overlapping segments win", () => {
    // Segment 0 ends at 1900, segment 1 starts at 1880.
    expect(positionAt(timeline, 1_890).segment).toBe(1);
  });

  it("keeps the segment during a short pause and releases it in a long gap", () => {
    expect(positionAt(timeline, 3_500 + GAP_RELEASE_MS - 1)).toEqual({ segment: 1, word: -1 });
    expect(positionAt(timeline, 3_500 + GAP_RELEASE_MS)).toEqual({ segment: -1, word: -1 });
    expect(positionAt(timeline, 9_999)).toEqual({ segment: -1, word: -1 });
    expect(positionAt(timeline, 10_000)).toEqual({ segment: 2, word: 0 });
  });

  it("is empty before the first segment and after the end", () => {
    const late = buildTimeline({
      ...transcript(),
      segments: transcript()
        .segments.slice(2)
        .map((s) => ({ ...s, id: 0 })),
    });
    expect(positionAt(late, 0)).toEqual({ segment: -1, word: -1 });
    expect(positionAt(timeline, 13_999)).toEqual({ segment: -1, word: -1 });
  });

  it("handles a transcript without segments", () => {
    const empty = buildTimeline({ ...transcript(), segments: [] });
    expect(positionAt(empty, 500)).toEqual({ segment: -1, word: -1 });
    expect(nextSegmentStart(empty, 0)).toBeNull();
    expect(previousSegmentStart(empty, 500)).toBe(0);
  });
});

describe("segment navigation", () => {
  it("goes to the next segment start", () => {
    expect(nextSegmentStart(timeline, 500)).toBe(1_880);
    expect(nextSegmentStart(timeline, 2_000)).toBe(10_000);
    expect(nextSegmentStart(timeline, 11_000)).toBeNull();
  });

  it("restarts the current segment when well into it, else goes back one", () => {
    expect(previousSegmentStart(timeline, 11_800)).toBe(10_000);
    expect(previousSegmentStart(timeline, 10_400)).toBe(1_880);
    expect(previousSegmentStart(timeline, 200)).toBe(0);
  });

  it("chooses the segment to repeat", () => {
    expect(segmentForRepeat(timeline, 0)).toBe(0);
    expect(segmentForRepeat(timeline, 2_000)).toBe(1);
    expect(segmentForRepeat(timeline, 6_000)).toBe(1);
  });
});
