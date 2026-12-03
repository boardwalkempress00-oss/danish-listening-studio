import { beforeAll, describe, expect, it } from "vitest";
import { call, errorCode, type Fixture, fixture, ingest, register } from "./support.ts";

let f: Fixture;

beforeAll(async () => {
  f = await fixture(undefined, { size: 10_000 });
  await ingest(f);
});

describe("audio streaming", () => {
  it("serves the whole file with range support advertised", async () => {
    const response = await call(`/api/v1/lessons/${f.id}/audio`);
    expect(response.status).toBe(200);
    expect(response.headers.get("Accept-Ranges")).toBe("bytes");
    expect(response.headers.get("Content-Type")).toBe("audio/mpeg");
    expect(response.headers.get("Content-Length")).toBe("10000");
    expect(response.headers.get("ETag")).toBe(`"${f.registration.audio.sha256}"`);
    expect(response.headers.get("Cache-Control")).toContain("private");
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(f.audio);
  });

  it("serves a byte range with 206 Partial Content (iOS Safari seeking)", async () => {
    const response = await call(`/api/v1/lessons/${f.id}/audio`, {
      headers: { Range: "bytes=100-199" },
    });
    expect(response.status).toBe(206);
    expect(response.headers.get("Content-Range")).toBe("bytes 100-199/10000");
    expect(response.headers.get("Content-Length")).toBe("100");
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(f.audio.slice(100, 200));
    const probe = await call(`/api/v1/lessons/${f.id}/audio`, { headers: { Range: "bytes=0-1" } });
    expect(new Uint8Array(await probe.arrayBuffer())).toEqual(f.audio.slice(0, 2));
  });

  it("serves suffix and open-ended ranges", async () => {
    const suffix = await call(`/api/v1/lessons/${f.id}/audio`, { headers: { Range: "bytes=-10" } });
    expect(suffix.headers.get("Content-Range")).toBe("bytes 9990-9999/10000");
    expect(new Uint8Array(await suffix.arrayBuffer())).toEqual(f.audio.slice(9990));
    const open = await call(`/api/v1/lessons/${f.id}/audio`, { headers: { Range: "bytes=9000-" } });
    expect((await open.arrayBuffer()).byteLength).toBe(1000);
  });

  it("answers an unsatisfiable range with 416 and the size", async () => {
    const response = await call(`/api/v1/lessons/${f.id}/audio`, {
      headers: { Range: "bytes=20000-" },
    });
    expect(response.status).toBe(416);
    expect(response.headers.get("Content-Range")).toBe("bytes */10000");
    expect(await errorCode(response)).toBe("range_not_satisfiable");
  });

  it("supports HEAD, conditional requests and If-Range", async () => {
    const head = await call(`/api/v1/lessons/${f.id}/audio`, {
      method: "HEAD",
      headers: { Range: "bytes=0-9" },
    });
    expect(head.status).toBe(206);
    expect(head.headers.get("Content-Length")).toBe("10");
    const etag = `"${f.registration.audio.sha256}"`;
    expect(
      (await call(`/api/v1/lessons/${f.id}/audio`, { headers: { "If-None-Match": etag } })).status,
    ).toBe(304);
    const stale = await call(`/api/v1/lessons/${f.id}/audio`, {
      headers: { Range: "bytes=0-9", "If-Range": '"other"' },
    });
    expect(stale.status).toBe(200);
  });

  it("serves the bilingual transcript", async () => {
    const response = await call(`/api/v1/lessons/${f.id}/transcript`);
    expect(response.status).toBe(200);
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(f.transcript);
    const etag = `"${f.registration.transcript.sha256}"`;
    expect(
      (await call(`/api/v1/lessons/${f.id}/transcript`, { headers: { "If-None-Match": etag } }))
        .status,
    ).toBe(304);
  });

  it("serves media only to the owner and only for ready lessons", async () => {
    expect((await call(`/api/v1/lessons/${f.id}/audio`, { as: "uploader" })).status).toBe(403);
    expect((await call(`/api/v1/lessons/${f.id}/audio`, { as: "none" })).status).toBe(401);
    const pending = await fixture();
    await register(pending);
    const response = await call(`/api/v1/lessons/${pending.id}/transcript`);
    expect(await errorCode(response)).toBe("lesson_incomplete");
  });

  it.each(["..%2F..%2Fsecret", "lessons", "A".repeat(32), `${"a".repeat(32)}%2Faudio`])(
    "never maps a malformed lesson ID to storage: %s",
    async (id) => {
      const response = await call(`/api/v1/lessons/${id}/audio`);
      expect(response.status).toBe(404);
    },
  );
});
