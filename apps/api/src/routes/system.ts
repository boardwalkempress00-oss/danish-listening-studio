import type { Health, Usage } from "@dls/shared";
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
  allow(c, "owner", "uploader");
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
  allow(c, "owner");
  const { bytes, lessons } = await storedBytes(c.env.DB);
  const usage: Usage = { stored_bytes: bytes, quota_bytes: c.var.config.maxStorageBytes, lessons };
  return c.json(usage);
});
