import { describe, expect, it } from "vitest";
import {
  call,
  complete,
  errorCode,
  fixture,
  ingest,
  register,
  uploadAudio,
  uploadTranscript,
} from "./support.ts";

describe("lesson ingestion", () => {
  it("registers, uploads, verifies and publishes a lesson", async () => {
    const f = await fixture();
    const registered = await register(f);
    expect(registered.status).toBe(201);
    expect(await registered.json()).toMatchObject({ id: f.id, status: "pending" });

    expect((await uploadAudio(f)).status).toBe(200);
    const transcript = await uploadTranscript(f);
    expect(await transcript.json()).toMatchObject({
      segment_count: 3,
      transcript: { uploaded: true },
    });
    const done = await complete(f);
    expect(done.status).toBe(200);
    expect(await done.json()).toMatchObject({ status: "ready", audio: { uploaded: true } });

    const library = (await (await call("/api/v1/lessons")).json()) as { lessons: { id: string }[] };
    expect(library.lessons.map((lesson) => lesson.id)).toContain(f.id);
  });

  it("is idempotent: every step can be repeated", async () => {
    const f = await fixture();
    await ingest(f);
    expect((await register(f)).status).toBe(200);
    expect((await uploadAudio(f)).status).toBe(200);
    expect((await uploadTranscript(f)).status).toBe(200);
    expect((await complete(f)).status).toBe(200);
    const library = (await (await call("/api/v1/lessons")).json()) as { lessons: { id: string }[] };
    expect(library.lessons.filter((lesson) => lesson.id === f.id)).toHaveLength(1);
  });

  it("rejects a registration whose identifiers do not match the audio hash", async () => {
    const f = await fixture();
    const wrongId = await call(`/api/v1/lessons/${"0".repeat(32)}`, {
      as: "uploader",
      json: f.registration,
    });
    expect(wrongId.status).toBe(422);
    expect(await errorCode(wrongId)).toBe("integrity_mismatch");
    const otherTranscriptId = await call(`/api/v1/lessons/${f.id}`, {
      as: "uploader",
      json: { ...f.registration, transcript_id: "00000000-0000-4000-8000-000000000000" },
    });
    expect(await errorCode(otherTranscriptId)).toBe("integrity_mismatch");
  });

  it.each([
    ["an unknown field", (r: Record<string, unknown>) => ({ ...r, path: "../x" }), 422],
    ["an empty title", (r: Record<string, unknown>) => ({ ...r, title: " " }), 422],
    [
      "a bad fingerprint",
      (r: Record<string, unknown>) => ({ ...r, profile_fingerprint: "xyz" }),
      422,
    ],
    [
      "an unsupported content type",
      (r: Record<string, unknown>) => ({
        ...r,
        audio: { ...(r.audio as object), content_type: "text/html" },
      }),
      415,
    ],
    [
      "oversized audio",
      (r: Record<string, unknown>) => ({
        ...r,
        audio: { ...(r.audio as object), size_bytes: 10 ** 9 },
      }),
      413,
    ],
  ])("validates the registration: %s", async (_, change, status) => {
    const f = await fixture();
    const response = await call(`/api/v1/lessons/${f.id}`, {
      as: "uploader",
      json: change(f.registration as unknown as Record<string, unknown>),
    });
    expect(response.status).toBe(status);
  });

  it("requires a JSON registration body", async () => {
    const f = await fixture();
    const response = await call(`/api/v1/lessons/${f.id}`, {
      as: "uploader",
      method: "PUT",
      body: "title=x",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
    });
    expect(response.status).toBe(415);
  });

  it("rejects audio whose bytes do not match the registered hash", async () => {
    const f = await fixture();
    await register(f);
    const tampered = new Uint8Array(f.audio);
    tampered[0] = (tampered[0] ?? 0) ^ 0xff;
    const response = await uploadAudio(f, tampered);
    expect(response.status).toBe(422);
    expect(await errorCode(response)).toBe("integrity_mismatch");
    const lesson = (await (await call(`/api/v1/lessons/${f.id}`)).json()) as {
      audio: { uploaded: boolean };
    };
    expect(lesson.audio.uploaded).toBe(false);
  });

  it("checks upload headers against the registration", async () => {
    const f = await fixture();
    await register(f);
    expect((await uploadAudio(f, f.audio, { "Content-Type": "audio/wav" })).status).toBe(415);
    expect((await uploadAudio(f, f.audio, { "Content-Length": "12" })).status).toBe(422);
    expect((await uploadTranscript(f, f.transcript, { "Content-Type": "text/plain" })).status).toBe(
      415,
    );
    const unknown = await call(`/api/v1/lessons/${"f".repeat(32)}/audio`, {
      as: "uploader",
      method: "PUT",
      body: f.audio,
      headers: { "Content-Type": "audio/mpeg" },
    });
    expect(unknown.status).toBe(404);
  });

  it("refuses a transcript that does not match its registration or the contract", async () => {
    const f = await fixture();
    await register(f);
    const altered = new Uint8Array(f.transcript);
    altered[altered.length - 2] = 0x20;
    expect(await errorCode(await uploadTranscript(f, altered))).toBe("integrity_mismatch");
  });

  it("refuses a transcript that violates the contract", async () => {
    const f = await fixture("contract", {
      mutate: (doc) => {
        doc.duration_ms = 0;
      },
    });
    await register(f);
    const response = await uploadTranscript(f);
    expect(response.status).toBe(422);
    const body = (await response.json()) as { error: { code: string; details: string[] } };
    expect(body.error.code).toBe("invalid_request");
    expect(body.error.details.join()).toContain("duration_ms");
  });

  it("never publishes a lesson with missing English translations", async () => {
    const f = await fixture("danish-only", { translate: false });
    await register(f);
    await uploadAudio(f);
    const response = await uploadTranscript(f);
    expect(response.status).toBe(422);
    expect(await errorCode(response)).toBe("translation_incomplete");
    const done = await complete(f);
    expect(done.status).toBe(409);
    expect(await done.json()).toMatchObject({
      error: { code: "lesson_incomplete", details: ["transcript"] },
    });
  });

  it("does not complete a partial upload and reports what is missing", async () => {
    const f = await fixture();
    await register(f);
    await uploadTranscript(f);
    const response = await complete(f);
    expect(await response.json()).toMatchObject({ error: { details: ["audio"] } });
    const pending = (await (await call("/api/v1/lessons")).json()) as { lessons: { id: string }[] };
    expect(pending.lessons.map((lesson) => lesson.id)).not.toContain(f.id);
  });

  it("allows a pending lesson to be re-registered with a new transcript, but not a ready one", async () => {
    const seed = crypto.randomUUID();
    const f = await fixture(seed);
    await register(f);
    const g = await fixture(seed, {
      mutate: (doc) => {
        doc.segments[0]!.text = "Hej igen.";
      },
    });
    const reregistered = await register(g);
    expect(reregistered.status).toBe(200);
    expect(await reregistered.json()).toMatchObject({
      transcript: { sha256: g.registration.transcript.sha256 },
    });
    await ingest(g);
    const conflict = await register(f);
    expect(conflict.status).toBe(409);
  });

  it("enforces the environment's storage quota", async () => {
    const f = await fixture();
    const response = await call(`/api/v1/lessons/${f.id}`, {
      as: "uploader",
      json: f.registration,
      env: { MAX_STORAGE_BYTES: "1000" },
    });
    expect(response.status).toBe(507);
    expect(await errorCode(response)).toBe("quota_exceeded");
  });

  it("frees a deleted lesson's storage for new lessons", async () => {
    const first = await fixture();
    await ingest(first);
    const usage = async () =>
      (await (await call("/api/v1/usage", { as: "monitor" })).json()) as { stored_bytes: number };
    const full = (await usage()).stored_bytes;
    const env = { MAX_STORAGE_BYTES: String(full) };
    const second = await fixture();
    const refused = await call(`/api/v1/lessons/${second.id}`, {
      as: "uploader",
      json: second.registration,
      env,
    });
    expect(await errorCode(refused)).toBe("quota_exceeded");

    const deleted = await call(`/api/v1/lessons/${first.id}`, {
      method: "DELETE",
      headers: { "X-Confirm-Delete": first.id },
    });
    expect(deleted.status).toBe(204);
    expect((await usage()).stored_bytes).toBe(full - first.audio.length - first.transcript.length);
    const accepted = await call(`/api/v1/lessons/${second.id}`, {
      as: "uploader",
      json: second.registration,
      env,
    });
    expect(accepted.status).toBe(201);
  });
});
