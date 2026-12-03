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
});
