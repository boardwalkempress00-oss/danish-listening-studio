import { env } from "cloudflare:workers";
import {
  type Lesson,
  sha256Hex,
  type Transcript,
  withDanishText,
  withEnglishText,
} from "@dls/shared";
import { describe, expect, it } from "vitest";
import {
  type CallOptions,
  call,
  errorCode,
  type Fixture,
  fixture,
  type Identity,
  ingest,
  register,
  uploadTranscript,
} from "./support.ts";

async function published(): Promise<{ f: Fixture; doc: Transcript; etag: string }> {
  const f = await fixture();
  await ingest(f);
  const response = await call(`/api/v1/lessons/${f.id}/transcript`);
  return {
    f,
    doc: (await response.json()) as Transcript,
    etag: response.headers.get("ETag") as string,
  };
}

/** The first sentence with one word corrected and its English improved. */
function corrected(
  doc: Transcript,
  danish = "Hej og velkomne.",
  english = "Hi and welcome.",
): Transcript {
  const copy = structuredClone(doc);
  copy.segments[0] = withEnglishText(withDanishText(copy.segments[0]!, danish), english);
  return copy;
}

const save = (id: string, doc: unknown, etag: string | null, options: CallOptions = {}) =>
  call(`/api/v1/lessons/${id}/transcript/edit`, {
    method: "PUT",
    json: doc,
    ...options,
    headers: { ...(etag === null ? {} : { "If-Match": etag }), ...options.headers },
  });

const restore = (id: string, etag: string | null, as: Identity = "owner") =>
  call(`/api/v1/lessons/${id}/transcript/edit`, {
    method: "DELETE",
    as,
    headers: etag === null ? {} : { "If-Match": etag },
  });

const served = async (id: string) => {
  const response = await call(`/api/v1/lessons/${id}/transcript`);
  return {
    doc: (await response.json()) as Transcript,
    etag: response.headers.get("ETag") as string,
  };
};

const objects = async (id: string) =>
  (await env.MEDIA.list({ prefix: `lessons/${id}/` })).objects.map((o) => o.key).sort();

describe("transcript corrections", () => {
  it("saves a corrected word and translation, keeping timestamps and the original", async () => {
    const { f, doc, etag } = await published();
    const edit = corrected(doc);
    const response = await save(f.id, edit, etag);
    expect(response.status).toBe(200);
    const lesson = (await response.json()) as Lesson;
    const bytes = new TextEncoder().encode(JSON.stringify(edit)) as Uint8Array<ArrayBuffer>;
    expect(lesson.transcript).toMatchObject({
      edited: true,
      sha256: await sha256Hex(bytes),
      size_bytes: bytes.length,
    });
    expect(lesson.transcript.edited_at).not.toBeNull();
    expect(lesson.id).toBe(f.id);
    expect(response.headers.get("ETag")).toBe(`"${lesson.transcript.sha256}"`);

    const now = await served(f.id);
    expect(now.etag).toBe(`"${lesson.transcript.sha256}"`);
    const segment = now.doc.segments[0]!;
    expect(segment.text).toBe("Hej og velkomne.");
    expect(segment.translations.en?.text).toBe("Hi and welcome.");
    expect(segment.words.map((w) => [w.start_ms, w.end_ms])).toEqual(
      doc.segments[0]!.words.map((w) => [w.start_ms, w.end_ms]),
    );

    const original = await call(`/api/v1/lessons/${f.id}/transcript?version=original`);
    expect(original.headers.get("ETag")).toBe(etag);
    expect(await original.json()).toEqual(doc);
    // Audio and lesson identity are untouched.
    expect((await call(`/api/v1/lessons/${f.id}/audio`)).status).toBe(200);
    expect(await objects(f.id)).toEqual([
      `lessons/${f.id}/audio`,
      `lessons/${f.id}/transcript.edited.${lesson.transcript.sha256}.json`,
      `lessons/${f.id}/transcript.json`,
    ]);
  });

  it("restores the AI transcript after a correction and deletes the corrected copy", async () => {
    const { f, doc, etag } = await published();
    const saved = (await (await save(f.id, corrected(doc), etag)).json()) as Lesson;
    expect((await restore(f.id, etag)).status).toBe(412);
    const restored = await restore(f.id, `"${saved.transcript.sha256}"`);
    expect(restored.status).toBe(200);
    expect(((await restored.json()) as Lesson).transcript).toMatchObject({
      edited: false,
      edited_at: null,
      sha256: f.registration.transcript.sha256,
    });
    expect(await served(f.id)).toEqual({ doc, etag });
    expect(await objects(f.id)).toEqual([
      `lessons/${f.id}/audio`,
      `lessons/${f.id}/transcript.json`,
    ]);
    // Restoring an unedited transcript is a no-op.
    expect((await restore(f.id, etag)).status).toBe(200);
  });

  it("treats saving the original text again as restoring it", async () => {
    const { f, doc, etag } = await published();
    const saved = (await (await save(f.id, corrected(doc), etag)).json()) as Lesson;
    const back = await save(f.id, doc, `"${saved.transcript.sha256}"`);
    expect(((await back.json()) as Lesson).transcript.edited).toBe(false);
    expect(await objects(f.id)).toHaveLength(2);
  });

  it("refuses to overwrite a newer version (concurrent edits)", async () => {
    const { f, doc, etag } = await published();
    expect((await save(f.id, corrected(doc, "Hej og velkomne."), etag)).status).toBe(200);
    const late = await save(f.id, corrected(doc, "Hej og velkommen!"), etag);
    expect(late.status).toBe(412);
    expect(await errorCode(late)).toBe("precondition_failed");
    expect((await served(f.id)).doc.segments[0]!.text).toBe("Hej og velkomne.");
    expect(await objects(f.id)).toHaveLength(3);
  });

  it("requires If-Match naming the transcript version", async () => {
    const { f, doc } = await published();
    const missing = await save(f.id, corrected(doc), null);
    expect(missing.status).toBe(428);
    expect(await errorCode(missing)).toBe("precondition_required");
    expect((await save(f.id, corrected(doc), "*")).status).toBe(422);
    expect((await save(f.id, corrected(doc), `"${"0".repeat(64)}"`)).status).toBe(412);
    expect((await restore(f.id, null)).status).toBe(428);
  });

  it.each(["uploader", "monitor", "stranger"] as const)("refuses %s tokens", async (as) => {
    const { f, doc, etag } = await published();
    expect((await save(f.id, corrected(doc), etag, { as })).status).toBe(403);
    expect((await restore(f.id, etag, as)).status).toBe(403);
    expect((await served(f.id)).etag).toBe(etag);
  });

  it("refuses unauthenticated and cross-site (no client header) requests", async () => {
    const { f, doc, etag } = await published();
    expect((await save(f.id, corrected(doc), etag, { as: "none" })).status).toBe(401);
    expect((await save(f.id, corrected(doc), etag, { withoutClientHeader: true })).status).toBe(
      403,
    );
  });

  it.each([
    [
      "changed sentence times",
      (d: Transcript) => {
        d.segments[0]!.end_ms += 100;
      },
      "invalid_request",
    ],
    ["a removed sentence", (d: Transcript) => void d.segments.pop(), "invalid_request"],
    [
      "text that disagrees with its words",
      (d: Transcript) => {
        d.segments[0]!.text = "Noget andet.";
      },
      "invalid_request",
    ],
    [
      "a word outside its sentence",
      (d: Transcript) => {
        d.segments[0]!.words[0]!.start_ms = 5_000;
      },
      "invalid_request",
    ],
    [
      "a missing English translation",
      (d: Transcript) => {
        d.segments[0] = withEnglishText(withDanishText(d.segments[0]!, "Hej og velkomne."), "");
      },
      "invalid_request",
    ],
    [
      "another transcript",
      (d: Transcript) => {
        d.transcript_id = "00000000-0000-4000-8000-000000000000";
      },
      "invalid_request",
    ],
  ])("rejects %s and keeps the served version", async (_, change, code) => {
    const { f, doc, etag } = await published();
    const edit = structuredClone(doc);
    change(edit);
    const response = await save(f.id, edit, etag);
    expect(response.status).toBe(422);
    expect(await errorCode(response)).toBe(code);
    expect((await served(f.id)).etag).toBe(etag);
    expect(await objects(f.id)).toHaveLength(2);
  });

  it("requires an English translation for Danish speech", async () => {
    const { f, doc, etag } = await published();
    const edit = structuredClone(doc);
    // The music segment gets words but no translation.
    edit.segments[1] = withDanishText(edit.segments[1]!, "Hm ja");
    delete edit.segments[1]!.translations.en;
    const response = await save(f.id, edit, etag);
    expect(response.status).toBe(422);
    const body = (await response.json()) as { error: { details: string[] } };
    expect(body.error.details).toContain("sentence 2: the English translation is empty");
  });

  it("only edits ready lessons", async () => {
    const f = await fixture();
    await register(f);
    expect((await save(f.id, {}, `"${f.registration.transcript.sha256}"`)).status).toBe(409);
    expect((await save("f".repeat(32), {}, `"${f.registration.transcript.sha256}"`)).status).toBe(
      404,
    );
  });

  it("keeps corrections through upload retries", async () => {
    const { f, doc, etag } = await published();
    const saved = (await (await save(f.id, corrected(doc), etag)).json()) as Lesson;
    const retry = await register(f);
    expect(retry.status).toBe(200);
    expect(await retry.json()).toMatchObject({ status: "ready", transcript: { edited: true } });
    expect((await uploadTranscript(f)).status).toBe(200);
    expect((await served(f.id)).etag).toBe(`"${saved.transcript.sha256}"`);
  });

  it("keeps listening progress and saved vocabulary", async () => {
    const { f, doc, etag } = await published();
    await call(`/api/v1/lessons/${f.id}/progress`, {
      json: { position_ms: 1234, completed: false, client_updated_at: 5 },
    });
    const word = crypto.randomUUID();
    await call(`/api/v1/vocabulary/${word}`, {
      json: {
        danish: "velkommen",
        english: "welcome",
        note: null,
        lesson_id: f.id,
        segment_id: 0,
        client_updated_at: 1,
      },
    });
    await save(f.id, corrected(doc), etag);
    const lesson = (await (await call(`/api/v1/lessons/${f.id}`)).json()) as Lesson;
    expect(lesson.progress?.position_ms).toBe(1234);
    const vocabulary = (await (await call("/api/v1/vocabulary")).json()) as {
      vocabulary: { id: string; lesson_id: string }[];
    };
    expect(vocabulary.vocabulary.find((entry) => entry.id === word)?.lesson_id).toBe(f.id);
  });

  it("counts corrections in the storage quota and refuses them when it is full", async () => {
    const { f, doc, etag } = await published();
    const usage = async () =>
      (await (await call("/api/v1/usage", { as: "monitor" })).json()) as { stored_bytes: number };
    const before = (await usage()).stored_bytes;
    const edit = corrected(doc);
    const size = new TextEncoder().encode(JSON.stringify(edit)).length;
    const full = await save(f.id, edit, etag, {
      env: { MAX_STORAGE_BYTES: String(before + size - 1) },
    });
    expect(full.status).toBe(507);
    expect(await errorCode(full)).toBe("quota_exceeded");
    expect(await objects(f.id)).toHaveLength(2);
    expect(
      (await save(f.id, edit, etag, { env: { MAX_STORAGE_BYTES: String(before + size) } })).status,
    ).toBe(200);
    expect((await usage()).stored_bytes).toBe(before + size);
  });

  it("deletes corrected transcripts with the lesson", async () => {
    const { f, doc, etag } = await published();
    await save(f.id, corrected(doc), etag);
    // An orphan, as an interrupted save could leave.
    await env.MEDIA.put(`lessons/${f.id}/transcript.edited.${"e".repeat(64)}.json`, "{}");
    const deleted = await call(`/api/v1/lessons/${f.id}`, {
      method: "DELETE",
      headers: { "X-Confirm-Delete": f.id },
    });
    expect(deleted.status).toBe(204);
    expect(await objects(f.id)).toEqual([]);
  });
});
