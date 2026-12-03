import { type Health, type Me, sha256Hex, type Usage } from "@dls/shared";
import { Hono } from "hono";
import { type AppEnv, allow } from "../app.ts";
import { storedBytes } from "../lessons.ts";

export const systemRoutes = new Hono<AppEnv>();

async function probe(check: () => Promise<boolean>): Promise<boolean> {
  try {
    return await check();
  } catch {
    return false;
  }
}

systemRoutes.get("/health", async (c) => {
  allow(c, "owner", "uploader", "monitor");
  const database = await probe(async () => {
    const row = await c.env.DB.prepare("SELECT 1 AS ok").first<{ ok: number }>();
    return row?.ok === 1;
  });
  const storage = await probe(async () => {
    await c.env.MEDIA.head("health-check");
    return true;
  });
  const health: Health = {
    status: database && storage ? "ok" : "degraded",
    environment: c.var.config.environment,
    version: c.var.config.version,
    checks: { database, storage },
  };
  return c.json(health, health.status === "ok" ? 200 : 503);
});

systemRoutes.get("/usage", async (c) => {
  allow(c, "owner", "monitor");
  const { bytes, lessons } = await storedBytes(c.env.DB);
  const usage: Usage = { stored_bytes: bytes, quota_bytes: c.var.config.maxStorageBytes, lessons };
  return c.json(usage);
});

/** The caller's identity; `user_key` lets clients namespace offline data per user. */
systemRoutes.get("/me", async (c) => {
  const { role, subject } = allow(c, "owner", "uploader", "monitor");
  const digest = await sha256Hex(new TextEncoder().encode(subject) as Uint8Array<ArrayBuffer>);
  const me: Me = {
    role,
    email: role === "owner" ? subject : null,
    user_key: digest.slice(0, 16),
    environment: c.var.config.environment,
    dev_auth: c.var.config.devAuthEmail !== null,
  };
  return c.json(me);
});
