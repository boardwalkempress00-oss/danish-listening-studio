import { CLIENT_HEADER, REQUEST_ID_HEADER } from "@dls/shared";
import type { Context } from "hono";
import { Hono } from "hono";
import { authenticate, type KeyResolver, type Principal, type Role, remoteKeys } from "./auth.ts";
import { type Config, type Env, readConfig } from "./config.ts";
import { AppError, notFound } from "./errors.ts";
import { editingRoutes } from "./routes/editing.ts";
import { ingestRoutes } from "./routes/ingest.ts";
import { lessonRoutes } from "./routes/lessons.ts";
import { mediaRoutes } from "./routes/media.ts";
import { progressRoutes } from "./routes/progress.ts";
import { systemRoutes } from "./routes/system.ts";
import { vocabularyRoutes } from "./routes/vocabulary.ts";

export interface AppEnv {
  Bindings: Env;
  Variables: { requestId: string; config: Config; principal: Principal };
}

export type AppContext = Context<AppEnv>;

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
const REQUEST_ID = /^[A-Za-z0-9-]{8,64}$/;

/** Requires one of `roles`; returns the principal. */
export function allow(c: AppContext, ...roles: Role[]): Principal {
  const principal = c.get("principal");
  if (!roles.includes(principal.role)) {
    throw new AppError("forbidden", "This identity may not use this endpoint.");
  }
  return principal;
}

function log(entry: Record<string, unknown>): void {
  console.log(JSON.stringify({ ts: new Date().toISOString(), ...entry }));
}

export function createApp(options: { keys?: KeyResolver } = {}): Hono<AppEnv> {
  const keys = options.keys ?? remoteKeys;
  const app = new Hono<AppEnv>();

  app.use("*", async (c, next) => {
    const incoming = c.req.header(REQUEST_ID_HEADER);
    const requestId =
      incoming !== undefined && REQUEST_ID.test(incoming) ? incoming : crypto.randomUUID();
    c.set("requestId", requestId);
    const started = Date.now();
    await next();
    c.header(REQUEST_ID_HEADER, requestId);
    c.header("X-Content-Type-Options", "nosniff");
    c.header("Referrer-Policy", "no-referrer");
    c.header("X-Frame-Options", "DENY");
    if (!c.res.headers.has("Cache-Control")) {
      c.header("Cache-Control", "no-store");
    }
    const principal = c.var.principal as Principal | undefined;
    log({
      level: c.res.status >= 500 ? "error" : "info",
      event: "request",
      environment: c.env.ENVIRONMENT,
      request_id: requestId,
      method: c.req.method,
      route: c.req.routePath,
      status: c.res.status,
      duration_ms: Date.now() - started,
      role: principal?.role ?? null,
      dev_auth: typeof (c.var.config as Config | undefined)?.devAuthEmail === "string",
      error_code: c.res.headers.get("X-Error-Code"),
    });
  });

  app.use("/api/v1/*", async (c, next) => {
    const config = readConfig(c.env);
    c.set("config", config);
    c.set("principal", await authenticate(c.req.raw, config, keys));
    if (!SAFE_METHODS.has(c.req.method) && c.req.header(CLIENT_HEADER) === undefined) {
      throw new AppError(
        "forbidden",
        `State-changing requests require the ${CLIENT_HEADER} header.`,
      );
    }
    await next();
  });

  app.route("/api/v1", systemRoutes);
  app.route("/api/v1", lessonRoutes);
  app.route("/api/v1", ingestRoutes);
  app.route("/api/v1", mediaRoutes);
  app.route("/api/v1", editingRoutes);
  app.route("/api/v1", progressRoutes);
  app.route("/api/v1", vocabularyRoutes);

  app.notFound((c) => respond(c, notFound("Route")));
  app.onError((error, c) => respond(c, error));
  return app;
}

function respond(c: AppContext, error: Error): Response {
  {
    const known = error instanceof AppError ? error : null;
    if (known === null || known.extra.cause !== undefined) {
      log({
        level: known === null ? "error" : "warn",
        event: "error",
        environment: c.env.ENVIRONMENT,
        request_id: c.var.requestId,
        error_code: known?.code ?? "internal_error",
        cause: known?.extra.cause ?? error.name,
      });
    }
    const failure = known ?? new AppError("internal_error", "An unexpected error occurred.");
    const body = {
      error: {
        code: failure.code,
        message: failure.message,
        request_id: c.var.requestId ?? "unknown",
        ...(failure.extra.details === undefined ? {} : { details: failure.extra.details }),
      },
    };
    c.header("X-Error-Code", failure.code);
    for (const [name, value] of Object.entries(failure.extra.headers ?? {})) {
      c.header(name, value);
    }
    return c.json(body, failure.status as 400);
  }
}
