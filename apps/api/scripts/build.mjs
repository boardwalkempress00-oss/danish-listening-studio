// Bundles the Worker with `wrangler deploy --dry-run` (no upload). The web app build output
// (apps/web/dist) is the static assets directory; when it has not been built yet, an empty
// temporary directory stands in so that the Worker bundle can still be checked.
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const webDist = new URL("../../web/dist", import.meta.url);
const args = ["wrangler", "deploy", "--dry-run", "--outdir", "dist", "--env", "dev"];
let placeholder = null;
if (!existsSync(webDist)) {
  placeholder = mkdtempSync(join(tmpdir(), "dls-assets-"));
  args.push("--assets", placeholder);
  console.log("apps/web/dist does not exist; bundling with an empty assets directory.");
}
const result = spawnSync("npx", args, { stdio: "inherit" });
if (placeholder !== null) rmSync(placeholder, { recursive: true, force: true });
process.exit(result.status ?? 1);
