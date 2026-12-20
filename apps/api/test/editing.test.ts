import { env } from "cloudflare:workers";
import {
  type EditResult,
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
    const result = (await response.json()) as EditResult;
    const lesson = result.lesson;
    expect(result).toMatchObject({ transcript: edit, translated: 0 });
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
    const saved = ((await (await save(f.id, corrected(doc), etag)).json()) as EditResult).lesson;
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
    const saved = ((await (await save(f.id, corrected(doc), etag)).json()) as EditResult).lesson;
    const back = await save(f.id, doc, `"${saved.transcript.sha256}"`);
    expect(((await back.json()) as EditResult).lesson.transcript.edited).toBe(false);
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

  it("does not save new Danish speech when it cannot be translated", async () => {
    const { f, doc, etag } = await published();
    const edit = structuredClone(doc);
    // The music segment gets words but no translation, and no translator is available.
    edit.segments[1] = withDanishText(edit.segments[1]!, "Hm ja");
    delete edit.segments[1]!.translations.en;
    const response = await save(f.id, edit, etag);
    expect(response.status).toBe(503);
    expect(await errorCode(response)).toBe("translation_unavailable");
    expect((await served(f.id)).etag).toBe(etag);
    expect(await objects(f.id)).toHaveLength(2);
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
    const saved = ((await (await save(f.id, corrected(doc), etag)).json()) as EditResult).lesson;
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

/** A stand-in Workers AI binding recording what it was asked. */
function fakeAi(reply: (text: string) => unknown = (text) => ({ translated_text: `EN(${text})` })) {
  const calls: {
    model: string;
    input: { text: string; source_lang: string; target_lang: string };
  }[] = [];
  const ai = {
    run: async (
      model: string,
      input: { text: string; source_lang: string; target_lang: string },
    ) => {
      calls.push({ model, input });
      const output = reply(input.text);
      if (output instanceof Error) throw output;
      return output;
    },
  };
  return { ai, calls };
}

/** The first sentence with only its Danish corrected (its English left as it was). */
function danishOnly(doc: Transcript, danish = "Hej og velkomne."): Transcript {
  const copy = structuredClone(doc);
  copy.segments[0] = withDanishText(copy.segments[0]!, danish);
  return copy;
}

describe("automatic English for corrected Danish", () => {
  it("translates sentences whose Danish changed and saves both languages together", async () => {
    const { f, doc, etag } = await published();
    const { ai, calls } = fakeAi();
    const response = await save(f.id, danishOnly(doc), etag, { env: { AI: ai } });
    expect(response.status).toBe(200);
    const result = (await response.json()) as EditResult;
    expect(calls).toEqual([
      {
        model: "@cf/meta/m2m100-1.2b",
        input: { text: "Hej og velkomne.", source_lang: "da", target_lang: "en" },
      },
    ]);
    expect(result.translated).toBe(1);
    const now = await served(f.id);
    expect(now.etag).toBe(`"${result.lesson.transcript.sha256}"`);
    expect(now.doc).toEqual(result.transcript);
    expect(now.doc.segments[0]!.text).toBe("Hej og velkomne.");
    expect(now.doc.segments[0]!.translations.en?.text).toBe("EN(Hej og velkomne.)");
    // Unchanged sentences keep their translations; timestamps are those of the Danish edit.
    expect(now.doc.segments.slice(1)).toEqual(doc.segments.slice(1));
    expect(now.doc.segments[0]!.words).toEqual(danishOnly(doc).segments[0]!.words);
  });

  it("keeps the English when a correction does not change the meaning", async () => {
    const { f, doc, etag } = await published();
    const { ai, calls } = fakeAi();
    const response = await save(f.id, danishOnly(doc, "Hej, og velkommen"), etag, {
      env: { AI: ai },
    });
    expect(response.status).toBe(200);
    expect(calls).toEqual([]);
    expect(((await response.json()) as EditResult).transcript.segments[0]!.translations).toEqual(
      doc.segments[0]!.translations,
    );
  });

  it("translates again when a question mark changes the meaning", async () => {
    const { f, doc, etag } = await published();
    const { ai, calls } = fakeAi();
    const response = await save(f.id, danishOnly(doc, "Hej og velkommen?"), etag, {
      env: { AI: ai },
    });
    expect(response.status).toBe(200);
    expect(calls.map((call) => call.input.text)).toEqual(["Hej og velkommen?"]);
  });

  it("keeps English the owner wrote and calls no translator", async () => {
    const { f, doc, etag } = await published();
    const { ai, calls } = fakeAi();
    expect((await save(f.id, corrected(doc), etag, { env: { AI: ai } })).status).toBe(200);
    expect(calls).toEqual([]);
  });

  it("uses the uploaded English again when the Danish is changed back", async () => {
    const { f, doc, etag } = await published();
    const { ai, calls } = fakeAi();
    const first = (await (
      await save(f.id, danishOnly(doc), etag, { env: { AI: ai } })
    ).json()) as EditResult;
    const back = structuredClone(first.transcript);
    back.segments[0] = withDanishText(back.segments[0]!, doc.segments[0]!.text);
    // No translation is needed, so no translator is either.
    const response = await save(f.id, back, `"${first.lesson.transcript.sha256}"`);
    const result = (await response.json()) as EditResult;
    expect(calls).toHaveLength(1);
    expect(result.transcript.segments[0]!.translations).toEqual(doc.segments[0]!.translations);
  });

  it.each([
    ["the model fails", () => new Error("model overloaded")],
    ["the model returns nothing", () => ({ translated_text: "  " })],
    ["the model returns no text", () => ({ request_id: "queued" })],
    [
      "the model output runs away",
      (text: string) => ({ translated_text: "x".repeat(text.length * 5 + 201) }),
    ],
  ])("saves nothing when %s", async (_, reply) => {
    const { f, doc, etag } = await published();
    const response = await save(f.id, danishOnly(doc), etag, { env: { AI: fakeAi(reply).ai } });
    expect(response.status).toBe(503);
    expect(await errorCode(response)).toBe("translation_unavailable");
    expect((await served(f.id)).etag).toBe(etag);
    expect(await objects(f.id)).toHaveLength(2);
  });

  it("refuses translation beyond the daily allowance, without saving", async () => {
    const { f, doc, etag } = await published();
    const { ai, calls } = fakeAi();
    // Tests share the database: the allowance is what earlier tests used today plus one sentence.
    const used =
      (await env.DB.prepare("SELECT characters FROM translation_usage WHERE day = ?")
        .bind(new Date().toISOString().slice(0, 10))
        .first<number>("characters")) ?? 0;
    const limit = {
      MAX_TRANSLATION_CHARACTERS_PER_DAY: String(used + "Hej og velkomne.".length),
    };
    const late = await save(f.id, danishOnly(doc, "Hej og velkomne allesammen."), etag, {
      env: { AI: ai, ...limit },
    });
    expect(late.status).toBe(429);
    expect(await errorCode(late)).toBe("translation_limit_exceeded");
    expect(calls).toEqual([]);
    expect(await objects(f.id)).toHaveLength(2);
    // Exactly the allowance is fine, once; the next translation the same day is refused.
    expect((await save(f.id, danishOnly(doc), etag, { env: { AI: ai, ...limit } })).status).toBe(
      200,
    );
    const next = await served(f.id);
    const again = await save(f.id, danishOnly(next.doc, "Hej og velkommen igen."), next.etag, {
      env: { AI: ai, ...limit },
    });
    expect(again.status).toBe(429);
  });

  it("keeps a concurrent save's protection while translating", async () => {
    const { f, doc, etag } = await published();
    const { ai } = fakeAi();
    expect((await save(f.id, corrected(doc), etag)).status).toBe(200);
    const late = await save(f.id, danishOnly(doc), etag, { env: { AI: ai } });
    expect(late.status).toBe(412);
  });

  it("translates the release-check sentence for the owner and monitor only", async () => {
    const { ai, calls } = fakeAi();
    for (const as of ["owner", "monitor"] as const) {
      const response = await call("/api/v1/translation/check", { as, env: { AI: ai } });
      expect(response.status).toBe(200);
      expect(await response.json()).toMatchObject({
        model: "@cf/meta/m2m100-1.2b",
        danish: "Jeg drikker kaffe hver morgen.",
        english: "EN(Jeg drikker kaffe hver morgen.)",
      });
    }
    expect(calls).toHaveLength(2);
    for (const as of ["uploader", "stranger"] as const) {
      expect((await call("/api/v1/translation/check", { as, env: { AI: ai } })).status).toBe(403);
    }
    expect((await call("/api/v1/translation/check")).status).toBe(503);
  });

  it("uses the local stand-in translator only in the local environment", async () => {
    const local = await call("/api/v1/translation/check", { env: { DEV_FAKE_TRANSLATION: "1" } });
    expect(await local.json()).toMatchObject({ english: "[EN] Jeg drikker kaffe hver morgen." });
    const deployed = await call("/api/v1/translation/check", {
      env: { DEV_FAKE_TRANSLATION: "1", ENVIRONMENT: "prod" },
    });
    expect(deployed.status).toBe(500);
  });
});
