import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { expect, type Page, test } from "@playwright/test";

const LESSON = "Synthetic: Morgenmad";

async function audioState(page: Page) {
  return page.getByTestId("audio").evaluate((element) => {
    const audio = element as HTMLAudioElement;
    return {
      time: audio.currentTime,
      paused: audio.paused,
      rate: audio.playbackRate,
      duration: audio.duration,
      src: audio.currentSrc,
    };
  });
}

async function openLesson(page: Page) {
  await page.goto("/");
  await page
    .getByRole("link", { name: new RegExp(LESSON) })
    .first()
    .click();
  await expect(page.getByRole("heading", { name: LESSON })).toBeVisible();
  await expect.poll(async () => (await audioState(page)).duration).toBeGreaterThan(20);
}

test.beforeEach(async ({ page }) => {
  // Each test starts from the beginning at normal speed.
  await page.goto("/");
  await page.evaluate(() => localStorage.removeItem("dls.preferences"));
});

test("library lists the synthetic lessons with the OPUS-MT attribution", async ({ page }) => {
  await page.goto("/");
  const cards = page.locator(".cards");
  await expect(cards.getByText(LESSON)).toBeVisible();
  await expect(cards.getByText("Synthetic: På arbejde")).toBeVisible();
  await expect(page.getByText(/Local development mode/)).toBeVisible();
  await expect(page.locator("footer")).toContainText("OPUS-MT");
  await expect(page.locator("footer")).toContainText("CC-BY-4.0");
  await page.getByPlaceholder("Search titles and podcasts").fill("supermarked");
  await expect(cards.getByText("Synthetic: I supermarkedet")).toBeVisible();
  await expect(cards.getByText(LESSON)).toHaveCount(0);
});

test("plays with synchronized word highlighting, seeking and speed control", async ({ page }) => {
  await openLesson(page);
  await expect(page.getByText("Good morning, shall we have breakfast?")).toBeVisible();
  await page.getByRole("button", { name: "Play", exact: true }).click();
  await expect.poll(async () => (await audioState(page)).time).toBeGreaterThan(0.5);
  await expect(page.locator(".word.current")).toHaveCount(1);
  const first = await page.locator(".word.current").textContent();
  await expect.poll(() => page.locator(".word.current").textContent()).not.toBe(first);
  expect((await audioState(page)).rate).toBe(1);

  // Click a word: the audio jumps to it and that word is highlighted.
  const target = page.locator(".word", { hasText: "rugbrød" });
  await target.click();
  await expect(target).toHaveClass(/current/);
  const after = (await audioState(page)).time;
  expect(after).toBeGreaterThan(9);

  // Speed: changes the element's rate, is remembered across reloads.
  await page.getByLabel("Playback speed").selectOption("0.75");
  expect((await audioState(page)).rate).toBe(0.75);
  await page.reload();
  await expect(page.getByLabel("Playback speed")).toHaveValue("0.75");
  await expect.poll(async () => (await audioState(page)).rate).toBe(0.75);
});

test("repeats a sentence until repeat is turned off", async ({ page }) => {
  await openLesson(page);
  await page.getByRole("button", { name: "Play from 0:00" }).click();
  await page.getByRole("button", { name: "Repeat sentence" }).click();
  await expect(page.locator(".segment.repeating")).toContainText("God morgen");
  // The first sentence lasts about 3 s; after 5 s we must still be inside it.
  await page.waitForTimeout(5_000);
  const state = await audioState(page);
  expect(state.paused).toBe(false);
  expect(state.time).toBeLessThan(4);
  await expect(page.locator(".segment.active")).toContainText("God morgen");
  await page.getByRole("button", { name: "Repeat sentence" }).click();
  await expect(page.locator(".segment.repeating")).toHaveCount(0);
});

test("saves vocabulary with sentence context and syncs it", async ({ page, request }) => {
  const meaning = `coffee ${Date.now()}`;
  await openLesson(page);
  const segment = page.locator('[data-segment="1"]');
  await segment.getByRole("button", { name: /save a word/i }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("not a definition of the word");
  await dialog.getByRole("button", { name: "kaffe", exact: true }).click();
  await dialog.getByLabel(/your meaning/i).fill(meaning);
  await dialog.getByRole("button", { name: "Save word" }).click();
  await expect(dialog).toHaveCount(0);

  await page.getByRole("link", { name: "Vocabulary" }).click();
  const item = page.locator(".vocab-item", { hasText: meaning });
  await expect(item).toContainText("Jeg vil gerne have en kop kaffe.");
  await expect(item).toContainText("I would like a cup of coffee.");
  await expect
    .poll(async () => {
      const body = await (await request.get("/api/v1/vocabulary")).json();
      return body.vocabulary.some(
        (e: { english: string | null; context_en: string | null }) =>
          e.english === meaning && e.context_en === "I would like a cup of coffee.",
      );
    })
    .toBe(true);

  // Delete it again (also removed on the server).
  await item.getByRole("button", { name: /Delete kaffe/ }).click();
  await item.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(page.locator(".vocab-item", { hasText: meaning })).toHaveCount(0);
  await expect
    .poll(async () => {
      const body = await (await request.get("/api/v1/vocabulary")).json();
      return body.vocabulary.some((e: { english: string | null }) => e.english === meaning);
    })
    .toBe(false);
});

test("downloads a lesson and plays it offline, syncing progress later", async ({
  page,
  context,
  request,
}) => {
  await openLesson(page);
  await page.getByRole("button", { name: /Download/ }).click();
  await expect(page.locator(".badge.success", { hasText: "Offline" })).toBeVisible();
  // The service worker must control the page before the shell works offline.
  await page.evaluate(async () => {
    await navigator.serviceWorker.ready;
  });
  await page.reload();
  await expect
    .poll(() => page.evaluate(() => navigator.serviceWorker.controller !== null))
    .toBe(true);

  await context.setOffline(true);
  await page.goto("/#/offline");
  await page.reload();
  await expect(page.getByRole("heading", { name: "Downloaded lessons" })).toBeVisible();
  await page.getByRole("link", { name: LESSON }).click();
  await expect(page.getByRole("heading", { name: LESSON })).toBeVisible();
  await expect.poll(async () => (await audioState(page)).src).toMatch(/^blob:/);

  // Offline seeking and playback from the device copy.
  await page.locator(".word", { hasText: "kaffe" }).click();
  await expect.poll(async () => (await audioState(page)).time).toBeGreaterThan(5);
  await page.getByRole("button", { name: "Pause" }).click();
  const position = Math.round((await audioState(page)).time * 1000);
  await expect(page.locator(".sync-badge")).toContainText(/Offline/);

  // Back online: the queued progress reaches the server.
  await context.setOffline(false);
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect
    .poll(async () => {
      const body = await (await request.get("/api/v1/progress")).json();
      const entry = body.progress.find(
        (p: { position_ms: number }) => Math.abs(p.position_ms - position) < 1_500,
      );
      return entry !== undefined;
    })
    .toBe(true);

  // Safe removal.
  await page.goto("/#/offline");
  await page.getByRole("button", { name: new RegExp(`Remove download of ${LESSON}`) }).click();
  await expect(page.getByText(/No downloads/)).toBeVisible();
});

test("the API rejects state changes without the client header (CSRF defence)", async ({
  request,
}) => {
  const response = await request.put("/api/v1/vocabulary/11111111-2222-4333-8444-555555555555", {
    data: { danish: "x", client_updated_at: 1 },
  });
  expect(response.status()).toBe(403);
  const health = await request.get("/api/v1/health");
  expect(health.status()).toBe(200);
});

test("keeps changes through an expired session and syncs them after signing in again", async ({
  page,
  request,
}) => {
  await openLesson(page);
  // Cloudflare Access answers an expired session with a redirect to its login page.
  await page.route("**/api/v1/**", (route) =>
    route.fulfill({
      status: 302,
      headers: { location: "https://team.cloudflareaccess.com/cdn-cgi/access/login" },
    }),
  );
  await page.locator(".word", { hasText: "kaffe" }).click();
  await page.getByRole("button", { name: "Pause" }).click();
  const position = Math.round((await audioState(page)).time * 1000);
  await page.goto("/#/offline");
  await page.getByRole("button", { name: "Sync now" }).click();
  await expect(page.locator(".sync-badge")).toContainText("Sign in to sync");
  await expect(page.getByText(/Your session has expired/)).toBeVisible();

  // Signing in again (Access issues a new session): the queued progress reaches the server.
  await page.unroute("**/api/v1/**");
  await page.getByRole("button", { name: "Sync now" }).click();
  await expect(page.locator(".sync-badge")).toContainText("Synced");
  await expect
    .poll(async () => {
      const body = await (await request.get("/api/v1/progress")).json();
      return body.progress.some(
        (p: { position_ms: number }) => Math.abs(p.position_ms - position) < 1_500,
      );
    })
    .toBe(true);
});

test("removes all private data from the device", async ({ page }) => {
  await openLesson(page);
  await page.getByRole("button", { name: /Download/ }).click();
  await expect(page.locator(".badge.success", { hasText: "Offline" })).toBeVisible();
  const stored = () =>
    page.evaluate(async () => ({
      databases: (await indexedDB.databases()).filter((d) => d.name?.startsWith("dls-")).length,
      // Stored audio entries in every user's media cache (an empty cache may be reopened).
      media: (
        await Promise.all(
          (
            await caches.keys()
          )
            .filter((name) => name.startsWith("dls-media-"))
            .map(async (name) => (await (await caches.open(name)).keys()).length),
        )
      ).reduce((sum, count) => sum + count, 0),
    }));
  expect(await stored()).toEqual({ databases: 1, media: 1 });

  await page.goto("/#/offline");
  await page.getByRole("button", { name: "Remove local data from this device" }).click();
  await page.getByRole("button", { name: "Remove local data", exact: true }).click();
  await expect(page.locator(".cards").getByText(LESSON)).toBeVisible();
  // The app starts again with an empty database; no downloaded media remains.
  await page.goto("/#/offline");
  await expect(page.getByText(/No downloads/)).toBeVisible();
  expect((await stored()).media).toBe(0);
});

test("deletes a lesson after confirmation, with its download, and frees its storage", async ({
  page,
  request,
  baseURL,
}) => {
  const title = "Synthetic: I supermarkedet";
  const usage = async () =>
    (await (await request.get("/api/v1/usage")).json()) as {
      stored_bytes: number;
      lessons: number;
    };
  try {
    await page.goto("/");
    await page
      .getByRole("link", { name: new RegExp(title) })
      .first()
      .click();
    await expect(page.getByRole("heading", { name: title })).toBeVisible();
    await page.getByRole("button", { name: /Download/ }).click();
    await expect(page.locator(".badge.success", { hasText: "Offline" })).toBeVisible();
    const before = await usage();

    await page.getByRole("button", { name: "Delete", exact: true }).click();
    await expect(page.getByRole("alertdialog")).toContainText("permanently");
    await page.getByRole("button", { name: "Delete lesson" }).click();

    await expect(page).toHaveURL(/#\/$/);
    await expect(page.locator(".cards").getByText("Synthetic: Morgenmad")).toBeVisible();
    await expect(page.locator(".cards").getByText(title)).toHaveCount(0);
    const after = await usage();
    expect(after.lessons).toBe(before.lessons - 1);
    expect(after.stored_bytes).toBeLessThan(before.stored_bytes);
    await page.goto("/#/offline");
    await expect(page.getByText(/No downloads/)).toBeVisible();
  } finally {
    // Restore the synthetic lesson for the other tests (the seed is idempotent).
    const seed = fileURLToPath(new URL("../../../scripts/local/seed.mjs", import.meta.url));
    const restored = spawnSync(process.execPath, [seed, "--api", baseURL ?? ""], {
      encoding: "utf8",
    });
    expect(restored.status, restored.stderr).toBe(0);
  }
});

test("corrects a transcript, keeps highlighting, warns before leaving and restores the original", async ({
  page,
  request,
}) => {
  const title = "Synthetic: På arbejde";
  await page.goto("/");
  await page
    .getByRole("link", { name: new RegExp(title) })
    .first()
    .click();
  await expect(page.getByRole("heading", { name: title })).toBeVisible();
  const id = /#\/lesson\/([0-9a-f]{32})/.exec(page.url())?.[1] as string;
  const lesson = async () =>
    (await (await request.get(`/api/v1/lessons/${id}`)).json()) as {
      transcript: { sha256: string; edited: boolean };
    };
  try {
    await page.getByRole("button", { name: "Edit transcript" }).click();
    const editor = page.getByRole("region", { name: "Edit transcript" });
    await editor.getByRole("button", { name: "Edit sentence 1" }).click();
    await editor.getByRole("button", { name: "cykler", exact: true }).click();
    const word = editor.getByRole("textbox", { name: "Word 2" });
    await word.fill("cyklede");
    await word.press("Enter");
    // Only the Danish was corrected: its English is translated again on Save (locally by the
    // stand-in translator, in deployed environments by Workers AI).
    await expect(editor.getByText(/translated again from your corrected Danish/)).toBeVisible();
    await expect(editor.getByText("1 sentence changed")).toBeVisible();
    await editor.getByRole("button", { name: "Save" }).click();
    await expect(
      page.getByText("Transcript saved. English translated for 1 sentence."),
    ).toBeVisible();
    expect((await lesson()).transcript.edited).toBe(true);
    await expect(page.getByText(/^\[EN\] .*cyklede/)).toBeVisible();

    // English written by hand is kept as written.
    await page.getByRole("button", { name: "Edit transcript" }).click();
    await editor.getByRole("button", { name: "Edit sentence 1" }).click();
    await editor.getByLabel("English translation").fill("I cycled to work every day.");
    await editor.getByRole("button", { name: "Save" }).click();
    await expect(page.getByText("Transcript saved.", { exact: true })).toBeVisible();

    // Synchronized playback with the corrected word: tap to seek, then it is highlighted.
    const corrected = page.locator(".word", { hasText: "cyklede" });
    await corrected.click();
    await expect(corrected).toHaveClass(/current/);
    await expect(page.getByText("I cycled to work every day.")).toBeVisible();
    expect((await audioState(page)).rate).toBe(1);

    // Saved on the server: still there after a reload; the original is kept.
    await page.reload();
    await expect(page.locator(".word", { hasText: "cyklede" })).toBeVisible();
    const original = await request.get(`/api/v1/lessons/${id}/transcript?version=original`);
    expect(await original.text()).toContain("cykler");

    // Unsaved changes: leaving asks first.
    await page.getByRole("button", { name: "Edit transcript" }).click();
    await editor.getByRole("button", { name: "Edit sentence 2" }).click();
    await editor.getByLabel("Danish sentence").fill("Det tager cirka tyve minutter!");
    page.once("dialog", (dialog) => void dialog.dismiss());
    await page.getByRole("link", { name: "Back to library" }).click();
    await expect(editor).toBeVisible();
    await expect(page).toHaveURL(new RegExp(id));

    // Restore the AI transcript, after confirming.
    await editor.getByRole("button", { name: /Restore original transcript/ }).click();
    await expect(page.getByRole("alertdialog")).toContainText("All corrections");
    await page.getByRole("button", { name: "Restore original", exact: true }).click();
    await expect(page.getByText("Original transcript restored.")).toBeVisible();
    await expect(page.locator(".word", { hasText: "cykler" }).first()).toBeVisible();
    expect((await lesson()).transcript.edited).toBe(false);
  } finally {
    // Leave the synthetic lesson as it was for the other tests.
    const current = await lesson();
    if (current.transcript.edited) {
      await request.delete(`/api/v1/lessons/${id}/transcript/edit`, {
        headers: { "X-DLS-Client": "e2e", "If-Match": `"${current.transcript.sha256}"` },
      });
    }
  }
});
