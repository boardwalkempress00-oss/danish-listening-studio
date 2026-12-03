// Uploads the synthetic test lessons (generated tones, no real recordings) to a deployed dev or
// test environment with the uploader service token. Refuses prod.
//
//   DLS_ACCESS_CLIENT_ID=… DLS_ACCESS_CLIENT_SECRET=… \
//     node scripts/deploy/seed-synthetic.mjs --url https://<dev host>
import { pathToFileURL } from "node:url";
import { seed, send } from "../local/seed.mjs";
import { syntheticLessons } from "../local/synthetic.mjs";

export async function seedDeployed({ url, auth, lessons, log = console.log }) {
  const origin = new URL(url);
  if (origin.protocol !== "https:") {
    throw new Error("A deployed environment is reached over HTTPS only.");
  }
  const health = await send(origin.origin, "GET", "/health", { auth });
  if (!["dev", "test"].includes(health.environment)) {
    throw new Error(`Synthetic lessons go to dev or test only, not ${health.environment}.`);
  }
  log(`Seeding synthetic lessons into ${health.environment} (${origin.host})`);
  return seed(origin.origin, lessons, log, auth);
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  try {
    const index = process.argv.indexOf("--url");
    const url = index === -1 ? undefined : process.argv[index + 1];
    const id = process.env.DLS_ACCESS_CLIENT_ID ?? "";
    const secret = process.env.DLS_ACCESS_CLIENT_SECRET ?? "";
    if (url === undefined || id.length === 0 || secret.length === 0) {
      throw new Error(
        "Usage: DLS_ACCESS_CLIENT_ID=… DLS_ACCESS_CLIENT_SECRET=… seed-synthetic.mjs --url https://<host>",
      );
    }
    await seedDeployed({
      url,
      auth: { "CF-Access-Client-Id": id, "CF-Access-Client-Secret": secret },
      lessons: await syntheticLessons(),
    });
  } catch (error) {
    console.error(`Seeding failed: ${error.message}`);
    process.exit(1);
  }
}
