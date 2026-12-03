import { describe, expect, it } from "vitest";
import { call, errorCode, fixture, ingest, register } from "./support.ts";

const put = (id: string, position_ms: number, client_updated_at: number, completed = false) =>
  call(`/api/v1/lessons/${id}/progress`, { json: { position_ms, completed, client_updated_at } });

describe("listening progress", () => {
  it("stores progress and lets the latest client write win", async () => {
    const f = await fixture();
    await ingest(f);
    expect(await (await put(f.id, 1000, 200)).json()).toMatchObject({
      applied: true,
      progress: { position_ms: 1000 },
    });
    const stale = (await (await put(f.id, 50, 100)).json()) as {
      applied: boolean;
      progress: { position_ms: number };
    };
    expect(stale).toMatchObject({ applied: false, progress: { position_ms: 1000 } });
    expect(await (await put(f.id, 2000, 300, true)).json()).toMatchObject({
      applied: true,
      progress: { completed: true },
    });
    expect(await (await put(f.id, 2000, 300, true)).json()).toMatchObject({ applied: false });
    expect(await (await call(`/api/v1/lessons/${f.id}/progress`)).json()).toMatchObject({
      position_ms: 2000,
    });
    const all = (await (await call("/api/v1/progress")).json()) as {
      progress: { lesson_id: string }[];
    };
    expect(all.progress.map((item) => item.lesson_id)).toContain(f.id);
  });

  it("clamps the position to the lesson duration and validates input", async () => {
    const f = await fixture();
    await ingest(f);
    expect(await (await put(f.id, 999_999, 1)).json()).toMatchObject({
      progress: { position_ms: 4200 },
    });
    const bad = await call(`/api/v1/lessons/${f.id}/progress`, {
      json: { position_ms: -1, completed: false, client_updated_at: 1 },
    });
    expect(bad.status).toBe(422);
    const extra = await call(`/api/v1/lessons/${f.id}/progress`, {
      json: { position_ms: 1, completed: "yes", client_updated_at: 1 },
    });
    expect(await errorCode(extra)).toBe("invalid_request");
  });

  it("only records progress for ready lessons", async () => {
    const f = await fixture();
    await register(f);
    expect((await put(f.id, 1, 1)).status).toBe(404);
    expect((await call(`/api/v1/lessons/${f.id}/progress`)).status).toBe(404);
  });
});
