import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { test } from "node:test";
import { lessonIdFor, transcriptIdFor } from "../../packages/shared/src/identity.ts";
import { untranslatedSegments, validateTranscript } from "../../packages/shared/src/transcript.ts";
import { LONG_GAP_MS, OVERLAP_MS, SAMPLE_RATE, syntheticLessons } from "./synthetic.mjs";

const lessons = await syntheticLessons();
const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");

function header(wav) {
  const view = new DataView(wav.buffer, wav.byteOffset, wav.byteLength);
  const text = (offset) => String.fromCharCode(...wav.slice(offset, offset + 4));
  return {
    riff: text(0),
    wave: text(8),
    format: view.getUint16(20, true),
    channels: view.getUint16(22, true),
    rate: view.getUint32(24, true),
    bits: view.getUint16(34, true),
    dataBytes: view.getUint32(40, true),
    /** Samples from `fromMs` (inclusive) to `toMs` (exclusive). */
    samples: (fromMs, toMs) => {
      const values = [];
      for (let i = (fromMs * SAMPLE_RATE) / 1000; i < (toMs * SAMPLE_RATE) / 1000; i += 1) {
        values.push(view.getInt16(44 + i * 2, true));
      }
      return values;
    },
  };
}

test("three distinct lessons with 16 kHz mono 16-bit PCM WAV of 20 to 45 s", () => {
  assert.equal(lessons.length, 3);
  assert.equal(new Set(lessons.map((lesson) => lesson.id)).size, 3);
  for (const { wav, transcript } of lessons) {
    const h = header(wav);
    assert.deepEqual(
      [h.riff, h.wave, h.format, h.channels, h.rate, h.bits],
      ["RIFF", "WAVE", 1, 1, 16_000, 16],
    );
    assert.equal(h.dataBytes, wav.length - 44);
    const durationMs = (h.dataBytes / 2 / SAMPLE_RATE) * 1000;
    assert.equal(transcript.duration_ms, durationMs);
    assert.ok(durationMs >= 20_000 && durationMs <= 45_000, `duration ${durationMs}`);
  }
});

test("transcripts satisfy the transcript contract and are fully translated", () => {
  for (const { transcript, transcriptBytes, registration } of lessons) {
    const result = validateTranscript(transcript);
    assert.equal(result.ok, true, JSON.stringify(result.errors));
    assert.deepEqual(untranslatedSegments(transcript, "en"), []);
    assert.equal(transcript.language, "da");
    assert.deepEqual(transcript.transcription, {
      backend: "synthetic",
      model: "synthetic-tones",
      model_revision: null,
    });
    assert.equal(registration.transcript.sha256, sha256(transcriptBytes));
    assert.equal(registration.transcript.size_bytes, transcriptBytes.length);
  }
});

test("identities follow the shared lesson identity rules", async () => {
  for (const { id, wav, transcript, registration } of lessons) {
    const audioSha256 = sha256(wav);
    assert.equal(registration.audio.sha256, audioSha256);
    assert.equal(id, audioSha256.slice(0, 32));
    assert.equal(id, lessonIdFor(audioSha256));
    assert.equal(transcript.transcript_id, await transcriptIdFor(audioSha256));
    assert.equal(registration.transcript_id, transcript.transcript_id);
    assert.equal(registration.audio.size_bytes, wav.length);
    assert.equal(registration.audio.content_type, "audio/wav");
  }
});

test("tones sound exactly during words and silence fills the gaps", () => {
  for (const { wav, transcript } of lessons) {
    const h = header(wav);
    const words = transcript.segments.flatMap((segment) => segment.words);
    const peak = (from, to) => Math.max(...h.samples(from, to).map(Math.abs));
    for (const word of words.filter((w) => w.end_ms > w.start_ms)) {
      const values = h.samples(word.start_ms + 20, word.end_ms - 20);
      const rms = Math.sqrt(values.reduce((sum, v) => sum + v * v, 0) / values.length);
      assert.ok(rms > 3000, `word ${word.text} should be audible (rms ${rms})`);
    }
    assert.equal(peak(0, words[0].start_ms), 0, "silence before the first word");
    assert.equal(peak(words.at(-1).end_ms, transcript.duration_ms), 0, "silence at the end");
    for (let index = 1; index < words.length; index += 1) {
      const [from, to] = [words[index - 1].end_ms, words[index].start_ms];
      if (to > from) {
        assert.equal(peak(from, to), 0, `silence before word ${index}`);
      }
    }
  }
});

test("lesson 1 contains the player's edge cases", () => {
  const { segments } = lessons[0].transcript;
  const words = segments.flatMap((segment) => segment.words);
  assert.equal(words.filter((word) => word.start_ms === word.end_ms).length, 1);
  const pauses = segments
    .slice(1)
    .map((segment, index) => segment.start_ms - segments[index].end_ms);
  assert.equal(pauses.filter((pause) => pause === LONG_GAP_MS).length, 1);
  assert.equal(pauses.filter((pause) => pause === -OVERLAP_MS).length, 1);
});

test("generation is deterministic", async () => {
  const again = await syntheticLessons();
  assert.deepEqual(
    again.map((lesson) => lesson.registration),
    lessons.map((lesson) => lesson.registration),
  );
});
