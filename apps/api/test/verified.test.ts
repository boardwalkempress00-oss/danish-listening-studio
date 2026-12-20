import { describe, expect, it } from "vitest";
import {
  call,
  complete,
  errorCode,
  type Fixture,
  fixture,
  ingest,
  register,
  uploadAudio,
  uploadTranscript,
} from "./support.ts";

interface Doc {
  segments: {
    text: string;
    words: { text: string }[];
    translations: Record<string, { text: string }>;
  }[];
}

/** The fixture's transcript with its first word corrected and new English for that sentence. */
function corrected(f: Fixture): Doc {
  const doc = JSON.parse(new TextDecoder().decode(f.transcript)) as Doc;
  const segment = doc.segments.find((s) => s.words.length > 0);
  if (segment === undefined) throw new Error("fixture has no speech");
  const first = segment.words[0] as { text: string };
  const fixed = `${first.text}x`;
  segment.text = segment.text.replace(first.text, fixed);
  first.text = fixed;
  segment.translations.en = { text: "Corrected English." };
  return doc;
}

const putVerified = (f: Fixture, doc: unknown, as: "uploader" | "owner" | "monitor" = "uploader") =>
  call(`/api/v1/lessons/${f.id}/transcript/verified`, { as, json: doc });

async function pending(f: Fixture): Promise<void> {
  for (const step of [register, uploadAudio, uploadTranscript]) {
    expect((await step(f)).ok).toBe(true);
  }
}

describe("verified transcript before publication", () => {
  it("publishes the verified version and keeps the upload as the original", async () => {
    const f = await fixture();
    await pending(f);
    const doc = corrected(f);
    const saved = await putVerified(f, doc);
    expect(saved.status).toBe(200);
    expect(await saved.json()).toMatchObject({ status: "pending", transcript: { edited: true } });
    expect((await putVerified(f, doc)).status).toBe(200);
    expect((await complete(f)).status).toBe(200);

    const served = await call(`/api/v1/lessons/${f.id}/transcript`);
    expect(
      ((await served.json()) as Doc).segments.some(
        (s) => s.translations.en?.text === "Corrected English.",
      ),
    ).toBe(true);
    const original = await call(`/api/v1/lessons/${f.id}/transcript?version=original`);
    expect(new Uint8Array(await original.arrayBuffer())).toEqual(f.transcript);
  });

  it("never changes a published lesson", async () => {
    const f = await fixture();
    await ingest(f);
    const response = await putVerified(f, corrected(f));
    expect(response.status).toBe(409);
    expect(await errorCode(response)).toBe("conflict");
  });

  it("applies the editing rules and requires complete English", async () => {
    const f = await fixture();
    await pending(f);
    const moved = corrected(f) as Doc & { segments: { start_ms: number }[] };
    (moved.segments[0] as { start_ms: number }).start_ms += 1;
    expect((await putVerified(f, moved)).status).toBe(422);
    const untranslated = corrected(f);
    for (const segment of untranslated.segments) segment.translations = {};
    expect(await errorCode(await putVerified(f, untranslated))).toBe("translation_incomplete");
  });

  it("is for the uploader and the owner only", async () => {
    const f = await fixture();
    await pending(f);
    expect((await putVerified(f, corrected(f), "monitor")).status).toBe(403);
    expect(
      (await call(`/api/v1/lessons/${f.id}/transcript/verified`, { as: "none", json: {} })).status,
    ).toBe(401);
  });

  it("requires the transcript first", async () => {
    const f = await fixture();
    expect((await register(f)).ok).toBe(true);
    expect(await errorCode(await putVerified(f, corrected(f)))).toBe("lesson_incomplete");
  });

  it("forgets the verified version when the transcript is registered again", async () => {
    const f = await fixture("same-audio");
    await pending(f);
    expect((await putVerified(f, corrected(f))).status).toBe(200);
    const g = await fixture("same-audio", {
      mutate: (doc) => {
        doc.segments[0]!.text = doc.segments[0]!.text;
        (doc as { duration_ms: number }).duration_ms += 1;
      },
    });
    const again = await register(g);
    expect(await again.json()).toMatchObject({ transcript: { edited: false } });
  });
});
