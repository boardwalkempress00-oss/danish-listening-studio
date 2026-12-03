import type { Me } from "@dls/shared";
import { sha256Hex } from "@dls/shared";
import { afterEach, describe, expect, it, vi } from "vitest";
import { call, errorCode, fixture, ingest, OWNER, UPLOADER } from "./support.ts";

const DEV = "Learner@Localhost";
const LOCAL = "http://127.0.0.1:8787";

const keyOf = async (subject: string): Promise<string> =>
  (await sha256Hex(new TextEncoder().encode(subject) as Uint8Array<ArrayBuffer>)).slice(0, 16);

afterEach(() => {
  vi.restoreAllMocks();
});

describe("GET /me", () => {
  it("describes the owner with a stable user key", async () => {
    const response = await call("/api/v1/me");
    expect(response.status).toBe(200);
    const me = (await response.json()) as Me;
    expect(me).toEqual({
      role: "owner",
      email: OWNER,
      user_key: await keyOf(OWNER),
      environment: "local",
      dev_auth: false,
    });
    expect(me.user_key).toMatch(/^[0-9a-f]{16}$/);
  });

  it("describes the uploader without an email", async () => {
    const me = (await (await call("/api/v1/me", { as: "uploader" })).json()) as Me;
    expect(me).toMatchObject({ role: "uploader", email: null, user_key: await keyOf(UPLOADER) });
  });

  it("requires authentication", async () => {
    expect((await call("/api/v1/me", { as: "none" })).status).toBe(401);
  });
});

describe("local development authentication (DEV_AUTH_EMAIL)", () => {
  it("authenticates every request as the lowercased owner in the local environment", async () => {
    const logs: string[] = [];
    vi.spyOn(console, "log").mockImplementation((line: string) => {
      logs.push(line);
    });
    const response = await call("/api/v1/me", {
      as: "none",
      env: { DEV_AUTH_EMAIL: DEV },
      origin: LOCAL,
    });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({
      role: "owner",
      email: "learner@localhost",
      user_key: await keyOf("learner@localhost"),
      environment: "local",
      dev_auth: true,
    });
    const request = logs.map((line) => JSON.parse(line)).find((entry) => entry.event === "request");
    expect(request).toMatchObject({ dev_auth: true, role: "owner", status: 200 });
    expect(logs.join("\n")).not.toContain("learner@localhost");
  });

  it("serves owner data and still requires the client header", async () => {
    const f = await fixture();
    await ingest(f);
    const env = { DEV_AUTH_EMAIL: DEV };
    const lessons = await call("/api/v1/lessons", { as: "none", env, origin: LOCAL });
    expect(lessons.status).toBe(200);
    const path = "/api/v1/vocabulary/00000000-0000-4000-8000-000000000001";
    const blocked = await call(path, {
      as: "none",
      env,
      origin: LOCAL,
      method: "DELETE",
      withoutClientHeader: true,
    });
    expect(blocked.status).toBe(403);
    expect((await call(path, { as: "none", env, origin: LOCAL, method: "DELETE" })).status).toBe(
      204,
    );
  });

  it.each(["dev", "test", "prod", "staging", ""])(
    "fails closed in the %s environment, even with a valid Access JWT",
    async (environment) => {
      const logs: string[] = [];
      vi.spyOn(console, "log").mockImplementation((line: string) => {
        logs.push(line);
      });
      const f = await fixture();
      await ingest(f);
      const env = { ENVIRONMENT: environment, DEV_AUTH_EMAIL: DEV };
      for (const as of ["none", "owner"] as const) {
        for (const path of ["/api/v1/me", "/api/v1/lessons", `/api/v1/lessons/${f.id}/audio`]) {
          const response = await call(path, { as, env, origin: LOCAL });
          expect(response.status).toBe(500);
          expect(await errorCode(response)).toBe("internal_error");
        }
      }
      expect(logs.join("\n")).toContain("DEV_AUTH_EMAIL is only allowed in the local environment");
    },
  );

  it("fails closed on a malformed development email", async () => {
    const response = await call("/api/v1/me", {
      as: "none",
      env: { DEV_AUTH_EMAIL: "not an email" },
      origin: LOCAL,
    });
    expect(response.status).toBe(500);
  });

  it.each(["https://api.test", "http://192.168.1.20:8787", "http://localhost.example.com"])(
    "refuses development authentication on the non-loopback host %s",
    async (origin) => {
      const env = { DEV_AUTH_EMAIL: DEV };
      for (const as of ["none", "owner"] as const) {
        const response = await call("/api/v1/me", { as, env, origin });
        expect(response.status).toBe(403);
        expect(await errorCode(response)).toBe("forbidden");
      }
    },
  );

  it("requires the Access JWT locally when DEV_AUTH_EMAIL is empty or absent", async () => {
    for (const env of [{}, { DEV_AUTH_EMAIL: "" }, { DEV_AUTH_EMAIL: "  " }]) {
      expect((await call("/api/v1/me", { as: "none", env })).status).toBe(401);
      expect((await call("/api/v1/me", { env })).status).toBe(200);
    }
  });
});

describe("monitor service token", () => {
  it("reads health, usage and its identity only", async () => {
    expect((await call("/api/v1/health", { as: "monitor" })).status).toBe(200);
    const usage = await call("/api/v1/usage", { as: "monitor" });
    expect(usage.status).toBe(200);
    expect(await usage.json()).toMatchObject({ quota_bytes: expect.any(Number) });
    const me = (await (await call("/api/v1/me", { as: "monitor" })).json()) as Me;
    expect(me).toMatchObject({ role: "monitor", email: null });
    for (const path of ["/api/v1/lessons", "/api/v1/progress", "/api/v1/vocabulary"]) {
      const response = await call(path, { as: "monitor" });
      expect(response.status).toBe(403);
      expect(await errorCode(response)).toBe("forbidden");
    }
    const upload = await call(`/api/v1/lessons/${"a".repeat(32)}`, {
      as: "monitor",
      json: { title: "x" },
    });
    expect(upload.status).toBe(403);
  });

  it("is refused when its client ID is not configured", async () => {
    const response = await call("/api/v1/health", {
      as: "monitor",
      env: { MONITOR_CLIENT_IDS: "" },
    });
    expect(response.status).toBe(403);
  });
});
