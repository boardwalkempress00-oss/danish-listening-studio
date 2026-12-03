// Deletes the local development state of the Worker (emulated D1 database and R2 bucket in
// apps/api/.wrangler/state). It holds only local development data; nothing deployed is touched.
import { existsSync, rmSync } from "node:fs";
import { fileURLToPath } from "node:url";

const state = fileURLToPath(new URL("../../apps/api/.wrangler/state", import.meta.url));
if (existsSync(state)) {
  console.log(`Deleting local development state: ${state}`);
  console.log("(local D1 database and R2 objects of `npm start`; stop `npm start` first)");
  rmSync(state, { recursive: true, force: true });
  console.log("Done. The next `npm start` recreates and reseeds it.");
} else {
  console.log(`Nothing to delete: ${state} does not exist.`);
}
