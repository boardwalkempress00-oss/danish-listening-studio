# Runbook: installing and verifying the app on iPhone

The PWA needs HTTPS, so testing on an iPhone requires a deployed environment behind Cloudflare Access (see the [deployment runbook](cloudflare-deployment.md)). The local development server is bound to `127.0.0.1` and must not be exposed on the network.

## Install

1. Open the app's URL in **Safari** and sign in through Cloudflare Access.
2. Tap **Share**, then **Add to Home Screen**, then **Add**.
3. Open the app from the Home Screen icon; it runs without Safari's toolbars.

The installed app keeps its own website data, separate from Safari: sign in and download lessons again inside the installed app.

## Verification checklist

These behaviours depend on iOS and have not yet been verified on a device. Record results (iOS version, date) when checking them.

| Check | Expected |
| --- | --- |
| Install from Safari | Home Screen icon (teal waveform), standalone window |
| Play, pause, seek, speed | Works; speed starts at 1.0× and is remembered |
| Lock screen and Control Center | Title shown; play, pause and skip work where iOS supports the Media Session actions |
| Screen locked during playback | Audio continues (iOS usually allows this for audio elements started by the user; not guaranteed) |
| Download a lesson, enable Airplane Mode, reopen the app | Library shows the downloaded lesson; it plays and seeks |
| Progress offline, then reconnect | The offline badge shows pending changes; they sync after reconnecting |
| Offline page | Shows storage use; **Ask to keep downloads** reports the browser's answer |
| Access session expires | The app shows **Sign in required**; reload signs in |

## Known iOS limitations

- Safari may delete website data for sites not used for several weeks, and under storage pressure. Downloads are then shown as not downloaded and can be fetched again.
- Background audio and lock-screen controls are controlled by iOS and can change between versions.
- Icons and the manifest are behind Cloudflare Access; if the Home Screen icon is missing, sign in first, then add the app to the Home Screen again.
