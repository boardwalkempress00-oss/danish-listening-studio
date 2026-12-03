# ADR 0009: Web Player, Offline Storage and Local Development Stack

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

Milestones 3 and 4 deliver the learner-facing application: a bilingual player with word-level highlighting, sentence repeat, vocabulary, and offline listening on iPhone, synchronized with the API from [ADR 0008](0008-cloudflare-backend-and-ingestion.md). It must work in iOS Safari as an installed PWA, keep each user's private content separate, and be testable without a Cloudflare account.

## Decision

1. **Stack:** React 19, TypeScript and Vite in `apps/web`. There is no router or state library: a hash router (no server fallback needed) and small `useSyncExternalStore` stores. Fonts are system fonts only, which works offline and needs no third-party request.
2. **Audio is the only clock.**
   - `PlayerController` wraps one `<audio>` element and samples `currentTime` with `requestAnimationFrame`, only while playing.
   - `timeline.ts` maps time to the active segment and word with binary searches.
   - **Display rules:**
     - a word stays highlighted for at least 180 ms, so zero-duration words remain visible;
     - pauses between words shorter than 300 ms are bridged, so the highlight doesn't flicker;
     - where segments or words overlap, the later one wins;
     - nothing is highlighted 1.5 s into a long gap.
   - The transcript re-renders only when the highlighted word changes, and only the affected memoized segments.
3. **Sentence repeat** loops the active segment's time range and never changes the playback speed. The speed defaults to 1.0×, preserves pitch and is remembered per device.
4. **Vocabulary:**
   - Each entry stores the Danish word, the user's own meaning, a note, the sentence it came from and the machine translation of that sentence.
   - The sentence translation is always labelled as a translation of the whole sentence, never as a definition of the word.
   - Migration `0002` adds the context columns.
5. **Offline:**
   - **Explicit downloads.** Audio goes into Cache Storage and the transcript and lesson metadata into IndexedDB. A download is recorded only after the audio's SHA-256 and the transcript contract are verified.
   - **Offline playback** uses an object URL of the cached audio, so seeking works without the service worker serving byte ranges.
   - **The service worker caches only the app shell.** It never handles `/api/`, so private data never ends up in its cache, and it never caches redirected responses, such as Access login pages.
6. **Per-user isolation:**
   - `/api/v1/me` returns `user_key`, a hash of the Access identity. Local data lives in `dls-<user_key>` (IndexedDB) and `dls-media-<user_key>` (Cache Storage).
   - When a different identity signs in on the same browser, the previous user's local data is deleted before anything else happens.
7. **Sync:**
   - Progress and vocabulary are written locally first, marked dirty, and pushed when online: at start-up, when the connection returns, when the app becomes visible, every minute, and shortly after each change.
   - Conflicts use the API's ordering by the client's timestamp. Vocabulary deletions are kept as local tombstones until the server confirms them.
8. **Local development stack:**
   - `npm start` builds the app, migrates the emulated D1, and starts `wrangler dev` serving both the API and the web app (Workers static assets, as in production). It then seeds synthetic lessons through the real ingestion protocol.
   - **Development authentication** (`DEV_AUTH_EMAIL`, passed only on the command line) is accepted only when `ENVIRONMENT=local` and the request is addressed to a loopback host (`127.0.0.1`, `localhost`, `[::1]`). In any other environment the Worker refuses to serve; on any other host it answers 403.
9. **Audio over the 95 MiB upload limit:**
   - **Measured need:** a 60-minute MP3 at 128 kbit/s is about 58 MB and at 192 kbit/s about 86 MB, so typical podcast episodes fit. Only uncompressed audio (WAV) exceeds the limit.
   - **Decision:** the uploader refuses oversized files before hashing and tells the user to convert the source to MP3 or M4A *before* processing. Lesson identity and transcript timestamps belong to the exact audio file, so re-encoding after processing would invalidate them.
   - **Not chosen for now:** resumable multipart upload.

## Alternatives considered

| Alternative | Reason not chosen |
| --- | --- |
| Service worker serving cached audio with Range responses | Behaviour differs across Safari versions and is hard to test; object URLs give reliable seeking from the cached copy |
| Workbox or vite-plugin-pwa | A shell-only service worker is about 90 lines; avoids a dependency and generated code |
| Cache API responses in the service worker | Would mix private data into a shared cache and blur the per-user boundary |
| React Router, Redux or Zustand | Four screens and a few stores do not justify them |
| Server-side vocabulary tombstones | One user on a few devices; a resurrected deletion is a minor annoyance, documented below |
| Automatic re-encoding of large uploads | Changes the audio identity and can shift timestamps (encoder delay) |
| Multipart R2 upload through the Worker | The whole-object SHA-256 check would need the Worker to re-read large objects, beyond free-plan CPU limits; not needed for typical episodes |

## Positive consequences

- The whole application can be used and tested in a browser with one command, without credentials. Playwright tests exercise ingestion, playback, offline mode and sync against the real Worker code.
- Offline lessons are verified copies, and partial downloads are never offered.
- One person's private lessons are never readable under another identity on the same browser.

## Negative consequences and trade-offs

- An object URL holds the lesson's audio in memory while it plays offline; a lesson near 95 MiB uses that much memory.
- iOS may evict website data, and Safari can do so after several weeks without use. Downloads are re-checked at start-up and shown honestly, but they are not guaranteed to persist. The app asks for persistent storage and reports the browser's answer.
- Background playback, lock-screen controls and installation behaviour on iPhone have not been verified on a device. They depend on Safari, and Media Session support varies.
- On a shared browser, the last user's downloads remain readable offline until someone else signs in or the user signs out. **Sign out and remove local data** was added in [ADR 0010](0010-production-release.md). The vocabulary resurrection issue is fixed there with server tombstones.

## Mitigation strategies

- The offline page shows storage use, persistence status and per-lesson removal, and **Remove all downloads** is available.
- The verification checklist for a real iPhone is in the [PWA runbook](../../runbooks/pwa-iphone.md).
- Transcript notes explain machine-translation limits (proper nouns, specialist terms) and flag long gaps and sparse segments that suggest missed speech.

## Conditions for revisiting

- Lessons regularly exceed 95 MiB: add multipart upload with per-part checksums.
- Offline audio memory becomes a problem on iPhone: serve cached ranges from the service worker.
- More than one person uses the app: add per-user lesson access.
