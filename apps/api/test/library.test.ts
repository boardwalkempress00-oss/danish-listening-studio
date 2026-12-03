import { env } from "cloudflare:workers";
import { describe, expect, it } from "vitest";
import { call, errorCode, fixture, ingest } from "./support.ts";

describe("library and lesson management", () => {
  it("lists ready lessons with their progress, filters by podcast and paginates", async () => {
    const f = await fixture();
    await ingest(f);
    await call(`/api/v1/lessons/${f.id}/progress`, {
      json: { position_ms: 1500, completed: false, client_updated_at: 1 },
    });
    const body = (await (
      await call("/api/v1/lessons?podcast=Synthetic%20Podcast&limit=500")
    ).json()) as {
      lessons: { id: string; progress: { position_ms: number } | null }[];
    };
    expect(body.lessons.find((lesson) => lesson.id === f.id)?.progress?.position_ms).toBe(1500);
    const none = (await (await call("/api/v1/lessons?podcast=Other")).json()) as {
      lessons: unknown[];
    };
    expect(none.lessons).toEqual([]);
    expect((await call("/api/v1/lessons?status=bogus")).status).toBe(422);
    const all = await call("/api/v1/lessons?status=all&limit=1&offset=0");
    expect(((await all.json()) as { lessons: unknown[] }).lessons).toHaveLength(1);
  });

  it("groups lessons by podcast and reports storage usage", async () => {
    const f = await fixture();
    await ingest(f);
    const podcasts = (await (await call("/api/v1/podcasts")).json()) as {
      podcasts: { podcast: string; lessons: number }[];
    };
    expect(
      podcasts.podcasts.find((p) => p.podcast === "Synthetic Podcast")?.lessons,
    ).toBeGreaterThan(0);
    const usage = (await (await call("/api/v1/usage")).json()) as {
      stored_bytes: number;
      quota_bytes: number;
    };
    expect(usage.stored_bytes).toBeGreaterThanOrEqual(f.audio.length + f.transcript.length);
    expect(usage.quota_bytes).toBe(1073741824);
  });

  it("updates lesson metadata", async () => {
    const f = await fixture();
    await ingest(f);
    const response = await call(`/api/v1/lessons/${f.id}`, {
      method: "PATCH",
      json: { title: "Renamed", podcast: null },
    });
    expect(await response.json()).toMatchObject({ title: "Renamed", podcast: null, episode: "1" });
    expect(
      (await call(`/api/v1/lessons/${f.id}`, { method: "PATCH", json: { id: "x" } })).status,
    ).toBe(422);
    expect(
      (
        await call(`/api/v1/lessons/${f.id}`, {
          method: "PATCH",
          json: { title: "x" },
          as: "uploader",
        })
      ).status,
    ).toBe(403);
  });

  it("deletes a lesson only with explicit confirmation, removing storage and progress", async () => {
    const f = await fixture();
    await ingest(f);
    await call(`/api/v1/lessons/${f.id}/progress`, {
      json: { position_ms: 1, completed: false, client_updated_at: 1 },
    });
    const entry = crypto.randomUUID();
    await call(`/api/v1/vocabulary/${entry}`, {
      json: {
        danish: "hej",
        english: "hi",
        note: null,
        lesson_id: f.id,
        segment_id: 0,
        client_updated_at: 1,
      },
    });

    const unconfirmed = await call(`/api/v1/lessons/${f.id}`, { method: "DELETE" });
    expect(unconfirmed.status).toBe(400);
    const wrong = await call(`/api/v1/lessons/${f.id}`, {
      method: "DELETE",
      headers: { "X-Confirm-Delete": "x" },
    });
    expect(wrong.status).toBe(400);
    const uploader = await call(`/api/v1/lessons/${f.id}`, {
      method: "DELETE",
      as: "uploader",
      headers: { "X-Confirm-Delete": f.id },
    });
    expect(uploader.status).toBe(403);

    const deleted = await call(`/api/v1/lessons/${f.id}`, {
      method: "DELETE",
      headers: { "X-Confirm-Delete": f.id },
    });
    expect(deleted.status).toBe(204);
    expect(await env.MEDIA.head(`lessons/${f.id}/audio`)).toBeNull();
    expect(await env.MEDIA.head(`lessons/${f.id}/transcript.json`)).toBeNull();
    expect((await call(`/api/v1/lessons/${f.id}`)).status).toBe(404);
    const progress = await env.DB.prepare("SELECT COUNT(*) AS n FROM progress WHERE lesson_id = ?")
      .bind(f.id)
      .first<{ n: number }>();
    expect(progress?.n).toBe(0);
    const vocabulary = (await (await call("/api/v1/vocabulary")).json()) as {
      vocabulary: { id: string; lesson_id: string | null; segment_id: number | null }[];
    };
    expect(vocabulary.vocabulary.find((item) => item.id === entry)).toMatchObject({
      lesson_id: null,
      segment_id: null,
    });
    const again = await call(`/api/v1/lessons/${f.id}`, {
      method: "DELETE",
      headers: { "X-Confirm-Delete": f.id },
    });
    expect(await errorCode(again)).toBe("not_found");
  });

  it("finishes an interrupted deletion and blocks re-registration until then", async () => {
    const f = await fixture();
    await ingest(f);
    await env.DB.prepare("UPDATE lessons SET status = 'deleting' WHERE id = ?").bind(f.id).run();
    expect(
      (
        (await (await call("/api/v1/lessons?status=all&limit=500")).json()) as {
          lessons: { id: string }[];
        }
      ).lessons.map((l) => l.id),
    ).not.toContain(f.id);
    expect(
      (await call(`/api/v1/lessons/${f.id}`, { as: "uploader", json: f.registration })).status,
    ).toBe(409);
    expect(
      (
        await call(`/api/v1/lessons/${f.id}`, {
          method: "DELETE",
          headers: { "X-Confirm-Delete": f.id },
        })
      ).status,
    ).toBe(204);
    expect(
      (await call(`/api/v1/lessons/${f.id}`, { as: "uploader", json: f.registration })).status,
    ).toBe(201);
  });

  it("reports a degraded health check", async () => {
    const response = await call("/api/v1/health", {
      env: {
        DB: {
          prepare: () => {
            throw new Error("down");
          },
        } as unknown as string,
      },
    });
    expect(response.status).toBe(503);
    expect(await response.json()).toMatchObject({
      status: "degraded",
      checks: { database: false },
    });
  });
});
