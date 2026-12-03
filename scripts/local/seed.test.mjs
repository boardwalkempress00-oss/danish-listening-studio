import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { createServer } from "node:http";
import { test } from "node:test";
import { apiOrigin, seed } from "./seed.mjs";
import { syntheticLessons } from "./synthetic.mjs";

const lessons = await syntheticLessons();

/** A minimal in-memory stand-in for the ingestion protocol of apps/api. */
async function fakeApi(handler = () => undefined) {
  const state = new Map();
  const requests = [];
  const server = createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const body = Buffer.concat(chunks);
    requests.push({ method: request.method, url: request.url, headers: request.headers });
    const reply = (status, data) => {
      response.writeHead(status, { "Content-Type": "application/json" });
      response.end(JSON.stringify(data));
    };
    const injected = handler(request);
    if (injected !== undefined) return reply(...injected);
    if (request.headers["x-dls-client"] !== "local-seed") return reply(403, {});
    const [, , , , id, part] = request.url.split("/");
    if (part === undefined) {
      const registration = JSON.parse(body.toString());
      if (!state.has(id))
        state.set(id, { registration, status: "pending", audio: false, transcript: false });
    } else if (part === "audio" || part === "transcript") {
      const expected = state.get(id).registration[part];
      assert.equal(createHash("sha256").update(body).digest("hex"), expected.sha256);
      assert.equal(Number(request.headers["content-length"]), expected.size_bytes);
      assert.equal(
        request.headers["content-type"],
        part === "audio" ? "audio/wav" : "application/json",
      );
      state.get(id)[part] = true;
    } else if (part === "complete") {
      const lesson = state.get(id);
      if (lesson.audio && lesson.transcript) lesson.status = "ready";
    }
    const lesson = state.get(id);
    return reply(200, {
      id,
      status: lesson.status,
      audio: { uploaded: lesson.audio },
      transcript: { uploaded: lesson.transcript },
    });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  return {
    url: `http://127.0.0.1:${server.address().port}`,
    requests,
    state,
    close: () => new Promise((resolve) => server.close(resolve)),
  };
}

test("seeds every lesson through the protocol, then skips ready lessons", async () => {
  const api = await fakeApi();
  try {
    const first = await seed(api.url, lessons, () => undefined);
    assert.deepEqual(
      first.map((r) => r.status),
      ["ingested", "ingested", "ingested"],
    );
    assert.deepEqual(
      api.requests.slice(0, 4).map((r) => `${r.method} ${r.url.split("/").slice(5).join("/")}`),
      ["PUT ", "PUT audio", "PUT transcript", "POST complete"],
    );
    const count = api.requests.length;
    const second = await seed(api.url, lessons, () => undefined);
    assert.deepEqual(
      second.map((r) => r.status),
      ["skipped", "skipped", "skipped"],
    );
    assert.equal(api.requests.length, count + 3);
  } finally {
    await api.close();
  }
});

test("resumes without re-sending uploaded parts", async () => {
  let failed = false;
  const api = await fakeApi((request) => {
    if (!failed && request.url.endsWith("/transcript")) {
      failed = true;
      return [503, { error: { code: "internal_error", message: "try again" } }];
    }
    return undefined;
  });
  try {
    await assert.rejects(
      seed(api.url, lessons.slice(0, 1), () => undefined),
      /HTTP 503/,
    );
    const before = api.requests.length;
    await seed(api.url, lessons.slice(0, 1), () => undefined);
    assert.deepEqual(
      api.requests.slice(before).map((r) => r.url.split("/").slice(5).join("/")),
      ["", "transcript", "complete"],
    );
  } finally {
    await api.close();
  }
});

test("only talks to loopback APIs", () => {
  assert.equal(apiOrigin("http://127.0.0.1:8787/"), "http://127.0.0.1:8787");
  assert.equal(apiOrigin("http://localhost:8787"), "http://localhost:8787");
  assert.equal(apiOrigin("http://[::1]:8787"), "http://[::1]:8787");
  for (const url of ["https://dls.example.com", "http://192.168.1.2:8787", "ftp://127.0.0.1"]) {
    assert.throws(() => apiOrigin(url), /local API/);
  }
});
