// Tests scripts/infra/terraform.sh with a fake `terraform` and throwaway credential files.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const SCRIPT = fileURLToPath(new URL("./terraform.sh", import.meta.url));
const ACCOUNT = "0123456789abcdef0123456789abcdef";
const SECRET = "s3cr3t-value-that-must-never-appear";

function setup(contents, { fileMode = 0o600, dirMode = 0o700 } = {}) {
  const root = mkdtempSync(join(tmpdir(), "dls-tf-"));
  const dir = join(root, "config");
  mkdirSync(dir);
  const file = join(dir, "cloudflare.env");
  writeFileSync(file, contents);
  chmodSync(file, fileMode);
  chmodSync(dir, dirMode);
  // Fake terraform: records its arguments and which variables it received (names, and whether
  // the secret value arrived intact), never the values themselves.
  const bin = join(root, "bin");
  mkdirSync(bin);
  const fake = join(bin, "terraform");
  writeFileSync(
    fake,
    `#!/usr/bin/env bash
{
  echo "args=$*"
  for name in AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_ENDPOINT_URL_S3 TF_VAR_account_id CLOUDFLARE_API_TOKEN; do
    if [[ -n "\${!name:-}" ]]; then echo "$name=set"; fi
  done
  [[ "\${AWS_SECRET_ACCESS_KEY:-}" == "${SECRET}" ]] && echo "secret=intact"
  echo "endpoint=\${AWS_ENDPOINT_URL_S3:-}"
} > "${root}/calls"
if [[ "$*" == *"state pull"* ]]; then echo '{"version":4,"resources":[]}'; fi
if [[ "$*" == *"output -raw app_hostname"* ]]; then printf 'dls-api-dev.example.workers.dev'; fi
if [[ "$*" == *"output -raw uploader_service_token_client_secret"* ]]; then printf 'upload-${SECRET}'; fi
`,
  );
  chmodSync(fake, 0o755);
  const gh = join(bin, "gh");
  writeFileSync(
    gh,
    `#!/usr/bin/env bash
input="$(cat)"
{
  echo "gh $*"
  [[ "\${input}" == "deploy-${SECRET}" ]] && echo "stdin=intact"
} > "${root}/gh-calls"
`,
  );
  chmodSync(gh, 0o755);
  // Fake node for the deployment token check: records whether the token arrived in the
  // environment (never in the arguments); fails when the file "check-fails" exists.
  const node = join(bin, "node");
  writeFileSync(
    node,
    `#!/usr/bin/env bash
{
  echo "node $*"
  [[ "\${DLS_DEPLOY_TOKEN_CHECK:-}" == "deploy-${SECRET}" ]] && echo "check-env=intact"
} > "${root}/node-calls"
[[ -e "${root}/check-fails" ]] && exit 1
exit 0
`,
  );
  chmodSync(node, 0o755);
  // Fake uv for the upload command: records its arguments and whether the uploader secret
  // arrived in the environment.
  const uv = join(bin, "uv");
  writeFileSync(
    uv,
    `#!/usr/bin/env bash
{
  echo "uv $*"
  [[ "\${DLS_ACCESS_CLIENT_SECRET:-}" == "upload-${SECRET}" ]] && echo "upload-env=intact"
} > "${root}/uv-calls"
`,
  );
  chmodSync(uv, 0o755);
  return { root, file, bin };
}

function run({ file, bin }, args) {
  return spawnSync("bash", [SCRIPT, ...args], {
    encoding: "utf8",
    env: { PATH: `${bin}:/usr/bin:/bin`, HOME: "/nonexistent", DLS_CREDENTIALS_FILE: file },
  });
}

const complete = (extra = "") => `# comment
CLOUDFLARE_ACCOUNT_ID=${ACCOUNT}
R2_S3_ENDPOINT=https://${ACCOUNT}.r2.cloudflarestorage.com/
AWS_ACCESS_KEY_ID=key-id
AWS_SECRET_ACCESS_KEY="${SECRET}"
${extra}`;

test("passes the credentials to terraform as environment variables only", () => {
  const ctx = setup(complete("CLOUDFLARE_API_TOKEN=api-token\n"));
  const result = run(ctx, ["dev", "plan", "-out=tfplan"]);
  assert.equal(result.status, 0, result.stderr);
  const calls = readFileSync(join(ctx.root, "calls"), "utf8");
  assert.match(calls, /args=-chdir=.*environments\/dev plan -out=tfplan/);
  for (const name of [
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_ENDPOINT_URL_S3",
    "TF_VAR_account_id",
    "CLOUDFLARE_API_TOKEN",
  ]) {
    assert.match(calls, new RegExp(`${name}=set`));
  }
  assert.match(calls, /secret=intact/);
  assert.match(calls, new RegExp(`endpoint=https://${ACCOUNT}.r2.cloudflarestorage.com\n`));
  assert.equal(calls.includes("args=") && /args=.*s3cr3t/.test(calls), false);
  assert.equal(`${result.stdout}${result.stderr}`.includes(SECRET), false);
});

test("check reports names, never values, and notes a missing provider token", () => {
  const ctx = setup(complete("CLOUDFLARE_API_TOKEN=REPLACE_WITH_DLS_TERRAFORM_API_TOKEN\n"));
  const result = run(ctx, ["check"]);
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /CLOUDFLARE_API_TOKEN: missing/);
  assert.equal(result.stdout.includes(SECRET), false);
  assert.equal(result.stdout.includes("key-id"), false);
});

test("refuses unsafe or incomplete credential files", () => {
  const cases = [
    [setup(complete(), { fileMode: 0o644 }), /mode 600/],
    [setup(complete(), { dirMode: 0o755 }), /mode 700/],
    [setup(complete().replace("key-id", "REPLACE_WITH_R2_ACCESS_KEY_ID")), /AWS_ACCESS_KEY_ID/],
    [setup(`${complete()}EVIL=$(touch /tmp/x)\n`), /unknown name EVIL/],
    [setup(`${complete()}export FOO=1\n`), /expected NAME=value/],
    [
      setup(complete().replace(`https://${ACCOUNT}`, "https://ffffffffffffffffffffffffffffffff")),
      /R2_S3_ENDPOINT/,
    ],
  ];
  for (const [ctx, message] of cases) {
    const result = run(ctx, ["dev", "plan"]);
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, message);
    assert.equal(result.stderr.includes(SECRET), false);
  }
  const bad = setup(complete());
  assert.match(run(bad, ["staging", "plan"]).stderr, /usage/);
});

test("pushes the deployment token to GitHub on stdin only", () => {
  const ctx = setup(complete(`DLS_DEPLOY_API_TOKEN=deploy-${SECRET}\n`));
  const result = run(ctx, ["push-deploy-token", "dev"]);
  assert.equal(result.status, 0, result.stderr);
  const check = readFileSync(join(ctx.root, "node-calls"), "utf8");
  assert.match(check, /deploy-token-check\.mjs/);
  assert.match(check, /check-env=intact/);
  assert.equal(check.includes(`deploy-${SECRET} `), false);
  const calls = readFileSync(join(ctx.root, "gh-calls"), "utf8");
  assert.match(calls, /^gh secret set CLOUDFLARE_API_TOKEN --env dev$/m);
  assert.match(calls, /stdin=intact/);
  assert.equal(`${result.stdout}${result.stderr}`.includes(SECRET), false);
  // Terraform never receives the deployment token.
  assert.equal(run(ctx, ["dev", "plan"]).status, 0);
  assert.equal(readFileSync(join(ctx.root, "calls"), "utf8").includes("DLS_DEPLOY"), false);
  const missing = setup(complete());
  assert.match(
    run(missing, ["push-deploy-token", "dev"]).stderr,
    /DLS_DEPLOY_API_TOKEN is missing/,
  );
  assert.match(run(missing, ["push-deploy-token", "staging"]).stderr, /usage/);
});

test("sends nothing to GitHub when the deployment token fails its check", () => {
  const ctx = setup(complete(`DLS_DEPLOY_API_TOKEN=deploy-${SECRET}\n`));
  writeFileSync(join(ctx.root, "check-fails"), "");
  const result = run(ctx, ["push-deploy-token", "dev"]);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /nothing was sent to GitHub/);
  assert.throws(() => readFileSync(join(ctx.root, "gh-calls"), "utf8"));
  assert.equal(run(ctx, ["verify-deploy-token"]).status, 1);
});

test("backs up the state next to the credential file with private permissions", () => {
  const ctx = setup(complete());
  const result = run(ctx, ["backup-state", "dev"]);
  assert.equal(result.status, 0, result.stderr);
  const path = /saved to (\S+) /.exec(result.stdout)?.[1] ?? "";
  assert.ok(path.startsWith(join(ctx.root, "config", "state-backups")), path);
  assert.equal(statSync(path).mode & 0o777, 0o600);
  assert.equal(statSync(dirname(path)).mode & 0o777, 0o700);
  assert.match(readFileSync(path, "utf8"), /"version":4/);
  assert.match(run(ctx, ["backup-state", "qa"]).stderr, /usage/);
});

test("runs the usage report and refuses a release check of an unknown environment", () => {
  const ctx = setup(complete());
  assert.equal(run(ctx, ["usage"]).status, 0);
  assert.match(readFileSync(join(ctx.root, "node-calls"), "utf8"), /account-usage\.mjs/);
  assert.match(run(ctx, ["release-check", "staging"]).stderr, /usage: terraform\.sh release-check/);
});

test("uploads with the uploader token in the environment, never in the arguments", () => {
  const ctx = setup(complete());
  const result = run(ctx, ["upload", "dev", "lesson.m4a", "-o", "out", "--podcast", "P"]);
  assert.equal(result.status, 0, result.stderr);
  const calls = readFileSync(join(ctx.root, "uv-calls"), "utf8");
  assert.match(
    calls,
    /audio-processor upload --api-url https:\/\/dls-api-dev\.example\.workers\.dev lesson\.m4a -o out --podcast P/,
  );
  assert.match(calls, /upload-env=intact/);
  assert.equal(calls.split("\n")[0].includes(SECRET), false);
  assert.equal(`${result.stdout}${result.stderr}`.includes(SECRET), false);
  assert.match(run(ctx, ["upload", "staging"]).stderr, /usage: terraform\.sh upload/);
});
