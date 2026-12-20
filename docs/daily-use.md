# Daily use: add recordings and listen

**App:** <https://dls-api-prod.qz-mip-90.workers.dev> (PROD; sign in with your email and a one-time PIN)

Everything except the upload runs on this Mac, offline. Run the commands from the repository folder (`~/Projects/danish-listening-studio`).

## Install the app on the iPhone (once)

1. Open the app URL in **Safari**. Enter your email, then the PIN from the email.
2. Tap **Share**, then **Add to Home Screen**, then **Add**.
3. Open **Lytte** from the Home Screen. It may ask you to sign in once more, because it keeps its own data, separate from Safari.

The DEV test app has the same name and icon. Delete the DEV icon from the Home Screen so you always open PROD.

## Folder structure

```text
data/                         (Git-ignored; never leaves the Mac except as lessons)
├── audio/
│   ├── <podcast name>/       one folder per podcast or series
│   │   ├── Episode 12 - Hygge.mp3
│   │   └── …
│   └── <another podcast>/
└── transcripts/              created by the processor: transcripts, translations, reports
```

The lesson title is the file name without its extension, so name files the way you want them listed. AAC, FLAC, M4A, MP3 and WAV work, up to 95 MiB per file.

## Add recordings

**One file:**

```sh
scripts/add-lessons.sh --podcast "Hverdagsdansk" "data/audio/Hverdagsdansk/Episode 12 - Hygge.mp3"
```

**A whole folder** (subfolders are included):

```sh
scripts/add-lessons.sh --podcast "Hverdagsdansk" data/audio/Hverdagsdansk
```

Each run first transcribes (Whisper) and translates (OPUS-MT) the recordings on this Mac. That takes roughly a third of the recording's length, so a 30-minute episode takes about 10 minutes. It then uploads them to PROD.

Files already processed or uploaded are skipped, so after adding new files just run the same folder command again. An interrupted run continues where it stopped. Without `--podcast`, lessons have no podcast name. `--env test` sends them to TEST instead.

## Listen

- Open **Lytte**. New lessons appear when the library opens; if one is missing, close and reopen the app.
- Tap a lesson to play it:
  - the current word and sentence are highlighted, and tapping a word jumps to it;
  - the speed control changes the speed, and the setting is remembered;
  - **Repeat sentence** loops the current sentence;
  - the bookmark icon saves a word to **Vocabulary**.
- **Download** keeps a lesson on the phone for listening without a connection. Position and saved words sync when the phone is back online.
- If the app shows **Sign in required**, sign in again with your email and PIN (sessions last 24 hours). Downloads and offline changes are kept.

## Correct a transcript

Speech recognition sometimes misspells names or mishears a word. To fix it:

1. Open the lesson and tap **Edit transcript** (it needs a connection).
2. Tap the sentence. **Play** plays it once and **Repeat** loops it while you edit.
3. Fix it:
   - **One word:** tap the word, type the correction and press Enter. Type a space to split a word; clear the word to remove it.
   - **Whole sentence:** edit the **Danish sentence** box. Words can be added, removed or joined.
   - **Translation:** you don't need to. When you correct the Danish and leave the English as it is, the English is translated again from your corrected Danish when you save (the old English is struck through until then). To use your own English instead, edit the **English translation** box: what you write is kept.
4. Tap **Save**. "Transcript saved. English translated for 1 sentence." confirms it, and your other devices pick up the correction the next time they open the library online, including downloaded lessons.

Unchanged words keep their exact timing. New or re-spaced words get estimated timing within the sentence (dotted underline in the editor), and highlighting, tapping words and **Repeat sentence** keep working. Sentence start and end times never change.

If the translation can't be made (for example, Cloudflare's AI service is busy, or today's translation allowance is used up), nothing is saved and your corrections stay in the editor: try again later, or write the English yourself. Automatic translation runs on Cloudflare, so it works from your iPhone with your Mac switched off. Only the corrected Danish sentences are sent to it.

**Cancel** discards your changes, and the app asks before leaving with unsaved changes. If the transcript was changed on another device in the meantime, saving stops and offers to load the latest version instead of overwriting it.

Dansk i ørerne episodes are checked against the official episode text on the podcast's website before they appear in the app (add them with `--podcast "Dansk i ørerne"`). Spelling, names and punctuation follow the website, words the speaker said differently are kept, and the English is translated from the corrected Danish. If the website has no text for an episode yet, it stays on your Mac as *pending verification*: run the same command again later, or add `--publish-unverified` to publish it as it is ([official transcript check](runbooks/official-transcripts.md)).

**Restore original transcript** (in the editor) brings back the AI-generated transcript after you confirm, discarding all corrections to that lesson. Re-uploading a recording never overwrites your corrections.

## Manage and delete lessons

- The library lists all lessons, newest first, with search and podcast filters. **Offline** lists downloads and their size; the trash icon next to a download frees space on the phone only.
- **To delete a lesson everywhere:**
  1. Open it.
  2. Tap **Delete** in the toolbar.
  3. Tap **Delete lesson** to confirm.

  This removes the audio, transcript (and any corrections) and listening progress from the server and frees the storage. It also removes the download from this phone, and from your other devices the next time they open the library online. Saved words are kept. Deleting needs a connection.
- **To restore a deleted lesson,** run `scripts/add-lessons.sh` on the same file again. Only the upload repeats.

## When something goes wrong

| Message | What to do |
| --- | --- |
| `not found: …` | Check the path; quote paths with spaces |
| Batch `stopped` (memory pressure) | Close large apps and run the same command again |
| `payload_too_large` | The file is over 95 MiB: convert it to MP3 or AAC at 64–128 kbit/s, then rerun |
| `quota_exceeded` | PROD's 2 GiB is full (about 70 hours at 64 kbit/s, 35 hours at 128 kbit/s). Delete finished lessons, then rerun |
| `redirected to a login page`, 401 or 403 | The uploader token expired or was replaced: see [renewals](#renewals) |
| Anything else | Rerun. If it fails again, the newest report in `data/transcripts/reports/` names the file and the step |

## Maintenance

- **Monitoring.** A daily GitHub check (06:17 UTC) emails you if PROD is unhealthy or its storage passes 80%. GitHub pauses scheduled checks after 60 days without repository activity; re-enable **Actions → Monitor** if that happens.
- **Costs.** Once a month, run `scripts/infra/terraform.sh usage` and glance at **Cloudflare → Billing**. Every line should be $0.
- **Backups.** Keep `data/audio/` and `data/transcripts/` backed up: they can rebuild every lesson.

### Renewals

| Credential | Expires | Renew |
| --- | --- | --- |
| Service tokens: PROD and TEST uploader and monitor | 2027-12-04 | [Production runbook, section 9](runbooks/production.md#9-routine-maintenance), a month before |
| Service tokens: DEV uploader and monitor | 2027-12-03 | Same |
| `dls-deploy` API token | When it was created to expire | Create a new one, update `cloudflare.env`, run `scripts/infra/terraform.sh push-deploy-token prod` (and `test`, `dev`) |
| `dls-terraform` API token, R2 state keys | Same | Update `cloudflare.env` |
