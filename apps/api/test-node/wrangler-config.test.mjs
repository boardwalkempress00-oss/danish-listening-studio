// Guards the deployed Worker configuration (runs in Node, outside workerd).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { parseJsonc } from "../../../scripts/lib/jsonc.mjs";

const raw = readFileSync(new URL("../wrangler.jsonc", import.meta.url), "utf8");
const config = parseJsonc(raw);
const DEPLOYED = ["dev", "test", "prod"];

test("the JSONC parser keeps // inside strings", () => {
  assert.deepEqual(parseJsonc('{"a": "https://x" // c\n, /* b */ "b": 1}'), {
    a: "https://x",
    b: 1,
  });
});

test("development authentication is never configured in wrangler.jsonc", () => {
  assert.equal(raw.includes("DEV_AUTH_EMAIL"), false);
  for (const scope of [config, ...Object.values(config.env)]) {
    assert.equal(Object.hasOwn(scope.vars ?? {}, "DEV_AUTH_EMAIL"), false);
  }
});

test("the top level is the local environment", () => {
  assert.equal(config.vars.ENVIRONMENT, "local");
});

test("deployed environments are named, private and not on workers.dev", () => {
  assert.deepEqual(Object.keys(config.env).sort(), [...DEPLOYED].sort());
  for (const name of DEPLOYED) {
    const env = config.env[name];
    assert.equal(env.vars.ENVIRONMENT, name, `env.${name}.vars.ENVIRONMENT`);
    assert.equal(env.workers_dev, false, `env.${name}.workers_dev`);
    assert.equal(env.preview_urls, false, `env.${name}.preview_urls`);
    assert.equal(env.name, `dls-api-${name}`);
  }
});

test("the web app is served as static assets with the API routed to the Worker first", () => {
  assert.deepEqual(config.assets, {
    directory: "../web/dist",
    not_found_handling: "single-page-application",
    run_worker_first: ["/api/*"],
  });
  // `assets` is inheritable; an environment override must keep the API routed to the Worker.
  for (const name of DEPLOYED) {
    const assets = config.env[name].assets ?? config.assets;
    assert.deepEqual(assets.run_worker_first, ["/api/*"]);
  }
});
