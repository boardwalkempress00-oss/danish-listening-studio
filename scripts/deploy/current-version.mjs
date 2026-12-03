// Prints the Worker version currently serving 100% of traffic, read from
// `wrangler deployments list --json` on stdin; prints nothing for a first deployment.
//
//   npx wrangler deployments list --json | node scripts/deploy/current-version.mjs
import { pathToFileURL } from "node:url";

/** The version ID of the most recent deployment, or "" when there is none. */
export function currentVersion(text) {
  let deployments;
  try {
    deployments = JSON.parse(text);
  } catch {
    return "";
  }
  if (!Array.isArray(deployments) || deployments.length === 0) return "";
  const latest = [...deployments].sort((a, b) =>
    String(b.created_on ?? "").localeCompare(String(a.created_on ?? "")),
  )[0];
  const versions = Array.isArray(latest?.versions) ? latest.versions : [];
  const serving = versions.find((v) => v.percentage === 100) ?? versions[0];
  const id = serving?.version_id ?? "";
  return /^[0-9a-f-]{36}$/.test(id) ? id : "";
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  let input = "";
  process.stdin.setEncoding("utf8");
  process.stdin.on("data", (chunk) => {
    input += chunk;
  });
  process.stdin.on("end", () => process.stdout.write(currentVersion(input)));
}
