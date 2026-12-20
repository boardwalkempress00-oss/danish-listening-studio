// Publishes a corrected transcript through the owner-only revision API (ADR 0011, 0013).
//
// The owner signs in with Cloudflare Access through `cloudflared access login` (browser); the
// session token stays in ~/.cloudflared and is never printed or passed on a command line.

import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

/** Owner requests through `cloudflared access curl` (Access session of the signed-in owner). */
export function cloudflaredClient(origin, { run = execFileSync } = {}) {
  const call = (path, { method = "GET", body, headers = {} } = {}) => {
    const dir = mkdtempSync(join(tmpdir(), "dls-owner-"));
    try {
      const args = [
        "access",
        "curl",
        `${origin}${path}`,
        "-sS",
        "-X",
        method,
        "-D",
        join(dir, "headers"),
        "-o",
        join(dir, "body"),
        "-w",
        "%{http_code}",
      ];
      for (const [name, value] of Object.entries(headers)) args.push("-H", `${name}: ${value}`);
      if (body !== undefined) {
        writeFileSync(join(dir, "request"), body, { mode: 0o600 });
        args.push("--data-binary", `@${join(dir, "request")}`);
      }
      const status = Number(
        String(run("cloudflared", args, { stdio: ["ignore", "pipe", "ignore"] }))
          .trim()
          .slice(-3),
      );
      const rawHeaders = readFileSync(join(dir, "headers"), "utf8");
      const etag = /^etag:\s*"([0-9a-f]{64})"/imu.exec(rawHeaders)?.[1] ?? null;
      return { status, etag, body: readFileSync(join(dir, "body"), "utf8") };
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  };
  return {
    get: (path) => call(path),
    put: (path, body, headers) => call(path, { method: "PUT", body, headers }),
    login: () =>
      run("cloudflared", ["access", "login", "--quiet", origin], {
        stdio: ["ignore", "ignore", "ignore"],
      }),
  };
}

const english = (segment) => segment.translations.en?.text ?? "";

/**
 * The documents to save, in order, so that the final version is exactly `final`.
 *
 * The API machine-translates sentences whose Danish words changed while their English did not.
 * When the local translation of a corrected sentence happens to equal its old English, that
 * sentence is first saved with the server's translation (at most `perRound` per save), then the
 * final save sets the local English, which the API keeps as written.
 */
export function saveRounds(served, final, pending, perRound = 25) {
  if (pending.length === 0) return [final];
  const rounds = [];
  for (let done = 0; done < pending.length; done += perRound) {
    const later = new Set(pending.slice(done + perRound));
    rounds.push({
      ...final,
      segments: final.segments.map((segment, i) => (later.has(i) ? served.segments[i] : segment)),
    });
  }
  rounds.push(final);
  return rounds;
}

/** Saves `documents` in order with If-Match; returns the final served SHA-256. */
export function publish(client, lessonId, baseSha, documents) {
  let sha = baseSha;
  const results = [];
  for (const document of documents) {
    const response = client.put(
      `/api/v1/lessons/${lessonId}/transcript/edit`,
      JSON.stringify(document),
      {
        "Content-Type": "application/json",
        "X-DLS-Client": "official-check",
        "If-Match": `"${sha}"`,
      },
    );
    const body = JSON.parse(response.body);
    if (response.status !== 200) {
      throw new Error(
        `save failed (HTTP ${response.status}, ${body.error?.code ?? "?"}): ${body.error?.message ?? ""}`,
      );
    }
    sha = body.lesson.transcript.sha256;
    results.push({ sha, translated: body.translated });
  }
  return { sha, results };
}

export { english as englishOf };
