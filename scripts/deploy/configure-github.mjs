// Copies one environment's Terraform outputs into its GitHub environment, so the Deploy and
// Monitor workflows can render the Wrangler configuration and run smoke tests. Run by the owner
// after `terraform apply`, with the GitHub CLI signed in.
//
//   node scripts/deploy/configure-github.mjs <dev|test|prod> [--enable-monitor] [--dry-run]
//
// Identifiers become environment variables; the allowed emails and the monitor token secret
// become environment secrets (sent to `gh` on stdin, never printed or passed as arguments).
// The scheduled Monitor workflow checks an environment only once its settings exist in the
// `monitor` GitHub environment; pass --enable-monitor after the first successful deployment, so
// the daily check does not fail while no Worker exists yet.
// The deployment API token is NOT handled here: `scripts/infra/terraform.sh push-deploy-token <env>`.
import { spawnSync } from "node:child_process";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { ENVIRONMENTS } from "./render-wrangler.mjs";

const ROOT = fileURLToPath(new URL("../../", import.meta.url));

/** The GitHub settings of `environment` from `terraform output -json`. */
export function settingsFrom(environment, outputs) {
  const value = (name) => {
    const output = outputs[name];
    if (output === undefined || output.value === undefined || output.value === null) {
      throw new Error(`terraform output ${name} is missing; run terraform apply first.`);
    }
    return output.value;
  };
  const upper = environment.toUpperCase();
  return {
    // Deploy job (GitHub environment `<env>`).
    variables: {
      CLOUDFLARE_ACCOUNT_ID: value("account_id"),
      DLS_APP_HOSTNAME: value("app_hostname"),
      DLS_D1_DATABASE_ID: value("d1_database_id"),
      DLS_ACCESS_TEAM_DOMAIN: value("access_team_domain"),
      DLS_ACCESS_AUD: value("access_application_aud"),
      DLS_UPLOADER_CLIENT_IDS: value("uploader_service_token_client_id"),
      DLS_MONITOR_CLIENT_IDS: value("monitor_service_token_client_id"),
      DLS_MONITOR_CLIENT_ID: value("monitor_service_token_client_id"),
    },
    secrets: {
      DLS_ALLOWED_EMAILS: value("allowed_emails").join(","),
      DLS_MONITOR_CLIENT_SECRET: value("monitor_service_token_client_secret"),
    },
    // Scheduled monitoring (unprotected GitHub environment `monitor`, read-only token).
    monitor: {
      variables: {
        [`DLS_${upper}_URL`]: `https://${value("app_hostname")}`,
        [`DLS_${upper}_MONITOR_CLIENT_ID`]: value("monitor_service_token_client_id"),
      },
      secrets: {
        [`DLS_${upper}_MONITOR_CLIENT_SECRET`]: value("monitor_service_token_client_secret"),
      },
    },
  };
}

function run(command, args, { input, cwd = ROOT } = {}) {
  const result = spawnSync(command, args, {
    cwd,
    input,
    encoding: "utf8",
    stdio: ["pipe", "pipe", "inherit"],
  });
  if (result.status !== 0) {
    throw new Error(`${command} ${args.slice(0, 2).join(" ")} failed`);
  }
  return result.stdout;
}

export function main(argv = process.argv.slice(2)) {
  const environment = argv[0] ?? "";
  if (!ENVIRONMENTS.includes(environment)) {
    throw new Error(
      `Usage: configure-github.mjs <${ENVIRONMENTS.join("|")}> [--enable-monitor] [--dry-run]`,
    );
  }
  const dryRun = argv.includes("--dry-run");
  // Reads the remote state with the protected local credentials (scripts/infra/terraform.sh);
  // the JSON, which includes sensitive outputs, goes straight into this process.
  const wrapper = join(ROOT, "scripts/infra/terraform.sh");
  const outputs = JSON.parse(run("bash", [wrapper, environment, "output", "-json"]));
  const settings = settingsFrom(environment, outputs);
  const apply = (target, { variables, secrets }) => {
    for (const [name, body] of Object.entries(variables)) {
      console.log(`${dryRun ? "[dry run] " : ""}variable ${target}/${name}`);
      if (!dryRun) run("gh", ["variable", "set", name, "--env", target, "--body", body]);
    }
    for (const [name, body] of Object.entries(secrets)) {
      console.log(`${dryRun ? "[dry run] " : ""}secret   ${target}/${name}`);
      if (!dryRun) run("gh", ["secret", "set", name, "--env", target], { input: body });
    }
  };
  apply(environment, settings);
  if (argv.includes("--enable-monitor")) {
    apply("monitor", settings.monitor);
  } else {
    console.log(
      `Monitoring of ${environment} not enabled; after the first deployment run again with --enable-monitor.`,
    );
  }
  console.log(
    `\nDone. If not set yet: scripts/infra/terraform.sh push-deploy-token ${environment}` +
      " (the deployment token, sent to GitHub on stdin).",
  );
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  try {
    main();
  } catch (error) {
    console.error(error.message);
    process.exit(1);
  }
}
