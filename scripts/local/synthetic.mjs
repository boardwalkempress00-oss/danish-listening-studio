// Deterministic synthetic lessons for local development: every "word" is a soft sine tone
// whose timing matches the transcript exactly, so synchronized highlighting can be checked by
// ear without any real recording. The Danish sentences and English translations are original.
//
// Lesson 1 deliberately contains the player's edge cases: a zero-duration word, a gap of
// about 6 s without speech, and two consecutive segments that overlap by 30 ms.
import { createHash } from "node:crypto";
import { lessonIdFor, transcriptIdFor } from "../../packages/shared/src/identity.ts";

export const SAMPLE_RATE = 16_000;
const SAMPLES_PER_MS = SAMPLE_RATE / 1000;
const AMPLITUDE = 0.25;
const FADE_MS = 10;
const LEAD_MS = 600;
const TAIL_MS = 900;
const WORD_GAP_MS = 110;
const SEGMENT_GAP_MS = 900;
export const LONG_GAP_MS = 6000;
export const OVERLAP_MS = 30;
export const PROFILE_FINGERPRINT = "5e1f0c0ffee0d15c";
/** Pentatonic steps above 196 Hz (G3): soft, clearly distinct pitches. */
const STEPS = [0, 2, 4, 7, 9, 12, 14, 16, 19, 21];

/**
 * Sentences: [danish, english, options]. `options.zero` marks the index of a zero-duration
 * word; `options.gapAfter` and `options.overlapNext` shape the following pause.
 */
const LESSONS = [
  {
    title: "Synthetic: Morgenmad",
    podcast: "Synthetic Danish",
    episode: "1",
    sentences: [
      ["God morgen, skal vi spise morgenmad?", "Good morning, shall we have breakfast?"],
      ["Jeg vil gerne have en kop kaffe.", "I would like a cup of coffee."],
      [
        "Har vi, øh, mere brød?",
        "Do we have, um, any more bread?",
        { zero: 2, gapAfter: LONG_GAP_MS },
      ],
      ["Ja, der ligger et rugbrød i skabet.", "Yes, there is a loaf of rye bread in the cupboard."],
      ["Kan du sende smørret?", "Could you pass the butter?", { overlapNext: true }],
      ["Tak, det smager dejligt.", "Thanks, it tastes lovely."],
      ["Hvad skal vi lave i dag?", "What shall we do today?"],
    ],
  },
  {
    title: "Synthetic: På arbejde",
    podcast: "Hverdagsdansk (synthetic)",
    episode: "1",
    sentences: [
      ["Jeg cykler på arbejde hver dag.", "I cycle to work every day."],
      ["Det tager cirka tyve minutter.", "It takes about twenty minutes."],
      ["Når det regner, tager jeg toget.", "When it rains, I take the train."],
      ["Mit første møde starter klokken ni.", "My first meeting starts at nine o'clock."],
      [
        "Bagefter spiser vi frokost sammen i kantinen.",
        "Afterwards we have lunch together in the canteen.",
      ],
      ["Om eftermiddagen er der kage.", "In the afternoon there is cake."],
      ["Jeg tager hjem klokken fire.", "I go home at four o'clock."],
    ],
  },
  {
    title: "Synthetic: I supermarkedet",
    podcast: "Hverdagsdansk (synthetic)",
    episode: "2",
    sentences: [
      ["Vi mangler mælk, æg og ost.", "We need milk, eggs and cheese."],
      ["Undskyld, hvor står pastaen?", "Excuse me, where is the pasta?"],
      ["Den står i gang tre ved siden af risen.", "It's in aisle three, next to the rice."],
      ["Skal du have en pose?", "Would you like a bag?"],
      ["Nej tak, jeg har min egen.", "No thanks, I have my own."],
      ["Det bliver hundrede og fem kroner.", "That comes to one hundred and five kroner."],
      ["Kan jeg betale med kort?", "Can I pay by card?"],
    ],
  },
];

const wordDurationMs = (word) =>
  Math.min(520, 140 + 30 * word.replace(/[^\p{L}\p{N}]/gu, "").length);

/** Builds the timed transcript segments and the list of tones (start, end, frequency). */
function layout(sentences) {
  const segments = [];
  const tones = [];
  let cursor = LEAD_MS;
  let toneIndex = 0;
  sentences.forEach(([danish, english, options = {}], id) => {
    const words = [];
    danish.split(" ").forEach((text, index) => {
      if (index > 0) cursor += WORD_GAP_MS;
      const zero = options.zero === index;
      const start = cursor;
      const end = zero ? start : start + wordDurationMs(text);
      words.push({
        text,
        start_ms: start,
        end_ms: end,
        probability: zero ? null : Number((0.8 + ((toneIndex * 7) % 20) / 100).toFixed(2)),
      });
      if (!zero) {
        const step = STEPS[toneIndex % STEPS.length];
        tones.push({ start, end, frequency: 196 * 2 ** (step / 12) });
      }
      toneIndex += 1;
      cursor = end;
    });
    segments.push({
      id,
      start_ms: words[0].start_ms,
      end_ms: cursor,
      text: danish,
      words,
      translations: { en: { text: english } },
    });
    cursor += options.overlapNext ? -OVERLAP_MS : (options.gapAfter ?? SEGMENT_GAP_MS);
  });
  return { segments, tones, durationMs: cursor - SEGMENT_GAP_MS + TAIL_MS };
}

/** 16 kHz mono 16-bit PCM WAV with the tones mixed in (overlapping tones add up). */
function renderWav(tones, durationMs) {
  const samples = durationMs * SAMPLES_PER_MS;
  const mix = new Float64Array(samples);
  const fade = FADE_MS * SAMPLES_PER_MS;
  for (const { start, end, frequency } of tones) {
    const first = start * SAMPLES_PER_MS;
    const count = (end - start) * SAMPLES_PER_MS;
    for (let n = 0; n < count; n += 1) {
      const envelope = Math.min(1, n / fade, (count - 1 - n) / fade);
      mix[first + n] +=
        AMPLITUDE * envelope * Math.sin((2 * Math.PI * frequency * n) / SAMPLE_RATE);
    }
  }
  const bytes = new Uint8Array(44 + samples * 2);
  const view = new DataView(bytes.buffer);
  const ascii = (offset, text) => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i));
  };
  ascii(0, "RIFF");
  view.setUint32(4, 36 + samples * 2, true);
  ascii(8, "WAVE");
  ascii(12, "fmt ");
  view.setUint32(16, 16, true); // PCM chunk size
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, SAMPLE_RATE, true);
  view.setUint32(28, SAMPLE_RATE * 2, true); // byte rate
  view.setUint16(32, 2, true); // block align
  view.setUint16(34, 16, true); // bits per sample
  ascii(36, "data");
  view.setUint32(40, samples * 2, true);
  for (let i = 0; i < samples; i += 1) {
    const value = Math.max(-1, Math.min(1, mix[i]));
    view.setInt16(44 + i * 2, Math.round(value * 32767), true);
  }
  return bytes;
}

const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");

/**
 * The three synthetic lessons, each with its WAV bytes, transcript document and bytes, and
 * the `LessonRegistration` body for `PUT /api/v1/lessons/:id`.
 */
export async function syntheticLessons() {
  return Promise.all(
    LESSONS.map(async ({ title, podcast, episode, sentences }) => {
      const { segments, tones, durationMs } = layout(sentences);
      const wav = renderWav(tones, durationMs);
      const audioSha256 = sha256(wav);
      const transcript = {
        schema_version: "1.0.0",
        transcript_id: await transcriptIdFor(audioSha256),
        language: "da",
        duration_ms: durationMs,
        transcription: { backend: "synthetic", model: "synthetic-tones", model_revision: null },
        segments,
      };
      const transcriptBytes = new TextEncoder().encode(JSON.stringify(transcript));
      return {
        id: lessonIdFor(audioSha256),
        wav,
        transcript,
        transcriptBytes,
        registration: {
          transcript_id: transcript.transcript_id,
          title,
          podcast,
          episode,
          profile_fingerprint: PROFILE_FINGERPRINT,
          audio: {
            sha256: audioSha256,
            size_bytes: wav.length,
            content_type: "audio/wav",
            duration_ms: durationMs,
          },
          transcript: { sha256: sha256(transcriptBytes), size_bytes: transcriptBytes.length },
        },
      };
    }),
  );
}
