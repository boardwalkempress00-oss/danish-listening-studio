# Daily use: add recordings and listen

How to turn a Danish recording into a lesson and listen to it on the iPhone. Everything except the upload runs on this Mac, offline.

## Once per Mac

Already done on the owner's Mac. Repeat only on a new machine.

1. Install the processor: `cd tools/audio-processor && uv sync --locked --extra mlx --extra translate`.
2. Download the two models: [bilingual batch runbook, section 2](runbooks/bilingual-batch.md#2-explicit-model-downloads-once).
3. Copy the credential file, `~/.config/danish-listening-studio/cloudflare.env` (mode 600), and the environment's `terraform.tfvars`. Then run `scripts/infra/terraform.sh prod init`. Uploads read the uploader token from the Terraform state, so nothing else needs configuring.

## Add new recordings

1. Put the audio files in a folder under `data/audio/`, one folder per podcast, for example `data/audio/<podcast>/`. AAC, FLAC, M4A, MP3 and WAV work, up to 95 MiB per file. The folder is ignored by Git and never leaves the Mac.
2. From the repository folder, run:

   ```sh
   scripts/add-lessons.sh --podcast "<podcast name>" data/audio/<podcast>
   ```

   The lesson title is the file name, so name files the way you want them listed (for example `Episode 12 - Hygge.mp3`).

   The command does two things:

   1. **Processing:** Danish transcription (Whisper) and English translation (OPUS-MT) on this Mac, at roughly a third of the recording's length, plus about 15 seconds of model loading (a 30-minute episode takes about 10 minutes).
   2. **Upload:** sends the audio and the bilingual transcript to PROD.

3. Run the same command again whenever you add files. Recordings already processed or uploaded are skipped, and an interrupted run continues where it stopped.

**Options:**

- `--env test` uploads to TEST instead.
- `--podcast` sets the name shown in the library; without it, lessons appear without a podcast.
- Each run writes a report to `data/transcripts/reports/`.

## Listen on the iPhone

1. Open **Lytte** from the Home Screen. The library loads new lessons when it opens; if one is missing, close and reopen the app.
2. Tap a lesson to play it.
   - The current word and sentence are highlighted, and tapping a word jumps to it.
   - Change the speed with the speed control; the setting is remembered.
   - **Repeat sentence** loops the current sentence.
3. Tap **Download** to listen without a connection, for example on the metro or in Airplane Mode. Listening position and saved words sync automatically when the phone is back online.
4. Translations are by OPUS-MT. Proper nouns and specialist terms can come out too literally.

## Delete a lesson

1. Open the lesson.
2. Tap **Delete** in the toolbar, then **Delete lesson** to confirm.

This permanently removes the audio, transcript and listening progress from the server and frees the storage. It also removes the download on this device, and on your other devices the next time they open the library online. Saved words stay in your vocabulary. Deleting needs a connection.

To get a deleted lesson back, run `scripts/add-lessons.sh` on the same file again. The local transcript is reused, so only the upload repeats.

If the app shows **Sign in required**, sign in again with your email and the one-time PIN; the Access session lasts 24 hours. Your downloads and offline changes are kept.

## When something goes wrong

| Message | What to do |
| --- | --- |
| `not found: …` | Check the file or folder path |
| Batch `stopped` because of memory pressure | Close large apps and run the same command again |
| `payload_too_large` | The file is over 95 MiB: convert it to MP3 or AAC (for example 64–128 kbit/s) and rerun |
| `quota_exceeded` | PROD's 2 GiB storage is full (about 70 hours of 64 kbit/s audio, fewer at higher bitrates). Delete finished lessons in the app, then rerun |
| `redirected to a login page`, 401 or 403 | The uploader service token expired (one year after creation) or was replaced: [production runbook, section 9](runbooks/production.md#9-routine-maintenance) |
| Anything else | Rerun the command. If it fails again, the report in `data/transcripts/reports/` names the file and the step |

## Good to know

- **Monitoring.** The daily Monitor checks PROD and emails you through GitHub when the app is unhealthy or storage passes 80%.
- **Costs.** Monthly, run `scripts/infra/terraform.sh usage` to see the whole account's usage against the free tier.
- **Your files stay the source of truth.** Keep the original audio and `data/transcripts/`: they can rebuild every lesson. Back them up like other personal files.
