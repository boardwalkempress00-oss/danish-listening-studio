import { describe, expect, it } from "vitest";
import { call, errorCode, fixture, ingest, OWNER, token } from "./support.ts";

const entry = (overrides: Record<string, unknown> = {}) => ({
  danish: "bølge",
  english: "wave",
  note: null,
  lesson_id: null,
  segment_id: null,
  client_updated_at: 1,
  ...overrides,
});

describe("vocabulary", () => {
  it("creates, updates idempotently, filters and deletes entries", async () => {
    const f = await fixture();
    await ingest(f);
    const id = crypto.randomUUID();
    const created = await call(`/api/v1/vocabulary/${id}`, {
      json: entry({ lesson_id: f.id, segment_id: 0 }),
    });
    expect(await created.json()).toMatchObject({
      applied: true,
      entry: { id, danish: "bølge", lesson_id: f.id },
    });
    const repeated = await call(`/api/v1/vocabulary/${id}`, {
      json: entry({ lesson_id: f.id, segment_id: 0 }),
    });
    expect(await repeated.json()).toMatchObject({ applied: false });
    const updated = await call(`/api/v1/vocabulary/${id}`, {
      json: entry({ english: "a wave", client_updated_at: 2 }),
    });
    expect(await updated.json()).toMatchObject({
      applied: true,
      entry: { english: "a wave", lesson_id: null },
    });

    const listed = (await (await call("/api/v1/vocabulary")).json()) as {
      vocabulary: { id: string }[];
    };
    expect(listed.vocabulary.map((item) => item.id)).toContain(id);
    const filtered = (await (await call(`/api/v1/vocabulary?lesson_id=${f.id}`)).json()) as {
      vocabulary: unknown[];
    };
    expect(filtered.vocabulary).toEqual([]);
    expect((await call("/api/v1/vocabulary?lesson_id=../x")).status).toBe(422);

    expect((await call(`/api/v1/vocabulary/${id}`, { method: "DELETE" })).status).toBe(204);
    expect((await call(`/api/v1/vocabulary/${id}`, { method: "DELETE" })).status).toBe(204);
  });

  it("never recreates a deleted entry (a deletion wins over later offline edits)", async () => {
    const id = crypto.randomUUID();
    await call(`/api/v1/vocabulary/${id}`, { json: entry({ client_updated_at: 1 }) });
    expect((await call(`/api/v1/vocabulary/${id}`, { method: "DELETE" })).status).toBe(204);
    // A device that edited the entry offline syncs afterwards, with a newer client time.
    const resurrect = await call(`/api/v1/vocabulary/${id}`, {
      json: entry({ english: "edited offline", client_updated_at: 99 }),
    });
    expect(resurrect.status).toBe(410);
    expect(await errorCode(resurrect)).toBe("gone");
    const listed = (await (await call("/api/v1/vocabulary")).json()) as {
      vocabulary: { id: string }[];
    };
    expect(listed.vocabulary.map((item) => item.id)).not.toContain(id);
    // Deleting again stays idempotent; a fresh ID still works.
    expect((await call(`/api/v1/vocabulary/${id}`, { method: "DELETE" })).status).toBe(204);
    const fresh = await call(`/api/v1/vocabulary/${crypto.randomUUID()}`, { json: entry() });
    expect(fresh.status).toBe(200);
  });

  it("does not let one user delete another user's entry", async () => {
    const id = crypto.randomUUID();
    await call(`/api/v1/vocabulary/${id}`, { json: entry() });
    const env = { ALLOWED_EMAILS: `${OWNER},second@example.com` };
    const other = await token({ email: "second@example.com" });
    expect(
      (await call(`/api/v1/vocabulary/${id}`, { method: "DELETE", jwt: other, env })).status,
    ).toBe(204);
    const update = await call(`/api/v1/vocabulary/${id}`, {
      json: entry({ english: "still mine", client_updated_at: 2 }),
    });
    expect(await update.json()).toMatchObject({ applied: true, entry: { english: "still mine" } });
  });

  it("validates entries and their lesson reference", async () => {
    const id = crypto.randomUUID();
    expect((await call(`/api/v1/vocabulary/${id}`, { json: entry({ danish: "" }) })).status).toBe(
      422,
    );
    expect(
      (await call(`/api/v1/vocabulary/${id}`, { json: entry({ lesson_id: "f".repeat(32) }) }))
        .status,
    ).toBe(422);
    expect((await call("/api/v1/vocabulary/not-a-uuid", { json: entry() })).status).toBe(404);
  });

  it("keeps entries private to their owner", async () => {
    const id = crypto.randomUUID();
    await call(`/api/v1/vocabulary/${id}`, { json: entry() });
    const other = await token({ email: "second@example.com" });
    const response = await call(`/api/v1/vocabulary/${id}`, {
      json: entry({ client_updated_at: 5 }),
      jwt: other,
      env: { ALLOWED_EMAILS: `${OWNER},second@example.com` },
    });
    expect(await errorCode(response)).toBe("conflict");
    const listed = await call("/api/v1/vocabulary", {
      jwt: other,
      env: { ALLOWED_EMAILS: `${OWNER},second@example.com` },
    });
    expect(
      ((await listed.json()) as { vocabulary: { id: string }[] }).vocabulary.map((v) => v.id),
    ).not.toContain(id);
  });

  it("stores the sentence context with last-write-wins", async () => {
    const f = await fixture();
    await ingest(f);
    const id = crypto.randomUUID();
    const context = {
      lesson_id: f.id,
      segment_id: 0,
      context_da: "Hej og velkommen.",
      context_en: "Hello and welcome.",
    };
    const created = await call(`/api/v1/vocabulary/${id}`, {
      json: entry({ ...context, english: null, client_updated_at: 10 }),
    });
    expect(created.status).toBe(200);
    expect(await created.json()).toMatchObject({
      applied: true,
      entry: { ...context, english: null, client_updated_at: 10 },
    });

    const stale = await call(`/api/v1/vocabulary/${id}`, {
      json: entry({ ...context, context_da: "Old", client_updated_at: 9 }),
    });
    expect(await stale.json()).toMatchObject({
      applied: false,
      entry: { context_da: "Hej og velkommen.", client_updated_at: 10 },
    });

    const cleared = await call(`/api/v1/vocabulary/${id}`, {
      json: entry({ english: "welcome", context_en: null, client_updated_at: 11 }),
    });
    expect(await cleared.json()).toMatchObject({
      applied: true,
      entry: { english: "welcome", context_da: null, context_en: null },
    });

    await call(`/api/v1/vocabulary/${id}`, { json: entry({ ...context, client_updated_at: 12 }) });
    const listed = (await (await call(`/api/v1/vocabulary?lesson_id=${f.id}`)).json()) as {
      vocabulary: Record<string, unknown>[];
    };
    expect(listed.vocabulary).toEqual([
      expect.objectContaining({
        id,
        context_da: "Hej og velkommen.",
        context_en: "Hello and welcome.",
      }),
    ]);
  });

  it("validates the sentence context", async () => {
    const id = crypto.randomUUID();
    for (const bad of [{ context_da: "x".repeat(2001) }, { context_en: 5 }, { context: "x" }]) {
      expect((await call(`/api/v1/vocabulary/${id}`, { json: entry(bad) })).status).toBe(422);
    }
    const longest = await call(`/api/v1/vocabulary/${id}`, {
      json: entry({ context_da: "æ".repeat(2000), context_en: "y".repeat(2000) }),
    });
    expect(longest.status).toBe(200);
  });
});
