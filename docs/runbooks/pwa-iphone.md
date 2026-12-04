# Runbook: iPhone acceptance testing

The PWA needs HTTPS, so testing on an iPhone requires a deployed environment behind Cloudflare Access: normally `dev`, with synthetic lessons (see the [production runbook](production.md)). The local development server is bound to `127.0.0.1` and must not be exposed on the network.

## What is verified where

| Behaviour | Automated (Playwright, Chromium desktop and Pixel 7 emulation, local stack) | Physical iPhone (Safari, iOS) |
| --- | --- | --- |
| Playback, highlighting, seeking, speed (1.0× default, remembered) | Yes | Checklist below |
| Sentence repeat | Yes | Checklist below |
| Download, offline playback and seeking | Yes (simulated offline) | Checklist below |
| Progress and vocabulary sync after reconnecting | Yes | Checklist below |
| Expired session keeps changes, syncs after sign-in | Yes (simulated Access redirect) | Checklist below |
| Remove local data | Yes | Checklist below |
| Cloudflare Access sign-in and sign-out | No (one-time PIN by email) | Checklist below |
| Add to Home Screen, standalone launch, icon | No (iOS only) | Checklist below |
| Lock screen and Control Center controls | No (iOS only) | Checklist below |
| Background playback with the screen locked | No (iOS only) | Checklist below |
| Safari storage eviction | No | Observe over weeks |

Against the deployed DEV environment, `scripts/deploy/live-check.mjs` and an iPhone-sized Chromium run (2026-12-03) confirmed:

- Access blocks every anonymous request, including the manifest and service worker;
- the manifest, icons and security headers are served;
- the service worker activates and precaches the shell;
- the app reopens offline.

Automated browser tests do not prove iOS behaviour. Only the physical checks below do.

## Install

1. Open `https://<dev host>/` in **Safari**, enter your email, then the one-time PIN from the email.
2. Tap **Share**, then **Add to Home Screen**, then **Add**.
3. Open the app from the Home Screen icon.

The installed app keeps its own website data, separate from Safari. It may ask you to sign in again; downloads made in Safari do not appear in it.

## Checklist (record iOS version, date and result)

| # | Check | Expected |
| --- | --- | --- |
| 1 | Safari sign-in | Access asks for email and PIN; then the library shows the synthetic lessons |
| 2 | Add to Home Screen | Teal waveform icon named **Lytte** |
| 3 | Standalone launch | Opens without Safari's address bar; status bar readable in light and dark mode |
| 4 | Play a lesson | Audio plays at 1.0×; the current word and sentence are highlighted in sync; tapping a word jumps to it |
| 5 | Speed | 0.75× plays slower at the same pitch; after closing and reopening the app it is still 0.75×; set it back to 1.0× |
| 6 | Sentence repeat | **Repeat sentence** loops one sentence without changing the speed; previous and next move the loop |
| 7 | Lock screen | Lock the phone while playing: title shown, play, pause and skip work where iOS offers them |
| 8 | Background playback | Audio continues with the screen locked, and after switching to another app. iOS decides this; record the result, not a guarantee |
| 9 | Download | **Download** on a lesson: progress, then **Offline** badge; the **Offline** page lists it with its size |
| 10 | Airplane mode | Enable Airplane Mode, force-quit and reopen the app: the library shows the downloaded lesson; it plays, seeks and highlights |
| 11 | Offline changes | In Airplane Mode, listen a while and save a word: the badge shows changes waiting to sync |
| 12 | Sync | Disable Airplane Mode: the badge returns to **Synced**; on a computer, the same position and word appear |
| 13 | Deleted word stays deleted | Delete a word on the computer while the phone is offline and has edited it; after reconnecting the word is gone on both |
| 14 | Session expiry | After the Access session ends (24 h by default), the app shows **Sign in required** or **Sign in to sync**; signing in keeps local changes |
| 15 | Sign out and remove data | **Offline → Sign out and remove local data**: confirm; Access shows it signed out; reopening the app needs sign-in and shows no downloads |
| 16 | Storage | **Offline** page shows storage use; **Ask to keep downloads** reports Safari's answer |

## Recorded results

| Date | Environment | Device | Result |
| --- | --- | --- | --- |
| 2026-12-04 | dev (commit 73c7ab3) | iPhone, iOS 27.2.1, Safari and Home Screen app | **Passed.** The owner ran the 10-step condensed checklist (sign-in, Home Screen install and standalone launch, playback with highlighting, speed, sentence repeat, background and lock screen, download, Airplane Mode playback, offline changes and sync, sign out and remove data): 10 of 10 passed, no defects. Steps 13, 14 and 16 were not part of the run; the automated tests cover their logic |

Repeat the condensed run on prod after its first deployment, with a real lesson.

## Known iOS limitations

- Safari may delete website data for sites not used for several weeks, and under storage pressure. Downloads are then shown as not downloaded and can be fetched again.
- Background audio and lock-screen controls are controlled by iOS and can change between versions.
- Icons and the manifest are behind Cloudflare Access. If the Home Screen icon is missing, sign in first, then add the app to the Home Screen again.
- Offline playback loads the whole lesson into memory (about 58 MB for a 60-minute MP3 at 128 kbit/s). Report stutters or reloads on long lessons.
