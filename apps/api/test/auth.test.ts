import { describe, expect, it } from "vitest";
import { AUDIENCE, call, errorCode, OWNER, token } from "./support.ts";

describe("Cloudflare Access authentication", () => {
  it("accepts the owner's verified Access JWT", async () => {
    const response = await call("/api/v1/health");
    expect(response.status).toBe(200);
    expect(response.headers.get("X-Request-Id")).toMatch(/^[0-9a-f-]{36}$/);
    expect(await response.json()).toMatchObject({ status: "ok", environment: "local" });
  });

  it("rejects requests without a JWT, even with identity headers", async () => {
    const response = await call("/api/v1/lessons", {
      as: "none",
      headers: { "Cf-Access-Authenticated-User-Email": OWNER },
    });
    expect(response.status).toBe(401);
    expect(await response.json()).toMatchObject({
      error: { code: "unauthenticated", message: "Authentication required." },
    });
  });

  it.each([
    ["signed by another key", { email: OWNER }, { key: "other" as const }],
    ["expired", { email: OWNER }, { expiresIn: Math.floor(Date.now() / 1000) - 60 }],
  ])("rejects a token %s", async (_, claims, options) => {
    const response = await call("/api/v1/health", { jwt: await token(claims, options) });
    expect(response.status).toBe(401);
  });

  it("rejects a token for another application or issuer", async () => {
    const { SignJWT } = await import("jose");
    const forged = await new SignJWT({ email: OWNER })
      .setProtectedHeader({ alg: "HS256" })
      .setAudience(AUDIENCE)
      .setExpirationTime("5m")
      .sign(new TextEncoder().encode("x".repeat(32)));
    expect((await call("/api/v1/health", { jwt: forged })).status).toBe(401);
    expect((await call("/api/v1/health", { jwt: "not-a-jwt" })).status).toBe(401);
    for (const options of [
      { audience: "another-app" },
      { issuer: "https://evil.cloudflareaccess.com" },
    ]) {
      const response = await call("/api/v1/health", {
        jwt: await token({ email: OWNER }, options),
      });
      expect(response.status).toBe(401);
    }
  });

  it("forbids identities that are not allowed", async () => {
    const response = await call("/api/v1/lessons", { as: "stranger" });
    expect(response.status).toBe(403);
    expect(await errorCode(response)).toBe("forbidden");
    const unknownToken = await call("/api/v1/health", {
      jwt: await token({ common_name: "other.access" }),
    });
    expect(unknownToken.status).toBe(403);
  });

  it("limits the uploader service token to ingestion", async () => {
    expect((await call("/api/v1/health", { as: "uploader" })).status).toBe(200);
    for (const path of [
      "/api/v1/lessons",
      "/api/v1/progress",
      "/api/v1/vocabulary",
      "/api/v1/usage",
    ]) {
      expect((await call(path, { as: "uploader" })).status).toBe(403);
    }
  });

  it("requires the client header on state-changing requests (CSRF)", async () => {
    const path = "/api/v1/vocabulary/00000000-0000-4000-8000-000000000000";
    const blocked = await call(path, { method: "DELETE", withoutClientHeader: true });
    expect(blocked.status).toBe(403);
    expect(await errorCode(blocked)).toBe("forbidden");
    expect((await call(path, { method: "DELETE" })).status).toBe(204);
  });

  it("fails closed when the Access configuration is incomplete", async () => {
    const response = await call("/api/v1/health", { env: { ACCESS_AUD: "REPLACE-me" } });
    expect(response.status).toBe(500);
    expect(await errorCode(response)).toBe("internal_error");
  });

  it("answers unknown routes with a structured 404 only after authentication", async () => {
    expect((await call("/api/v1/nope", { as: "none" })).status).toBe(401);
    const response = await call("/api/v1/nope");
    expect(response.status).toBe(404);
    expect(await errorCode(response)).toBe("not_found");
    expect((await call("/", { as: "none" })).status).toBe(404);
  });

  it("sets defensive headers", async () => {
    const response = await call("/api/v1/health");
    expect(response.headers.get("X-Content-Type-Options")).toBe("nosniff");
    expect(response.headers.get("Cache-Control")).toBe("no-store");
  });
});
