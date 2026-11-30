# The person's side of the browser stream: a check once per setup

A place's desktop reaches the person through the Selkies web client in their browser. What happens on the person's computer (its browser, its
graphics card, its connection mode) is checked **once per setup**, meaning once per computer plus browser, and again only when one of those
changes. The door's browser guide carries the short form of this check in every language ("Revisá tu equipo una vez" / "Проверь свой компьютер
один раз" / "Check your setup once"); this page is the long form, for the operator and for the bot that answers the person.

Only proven facts are written as facts here. What is still being tried is marked as such and kept out of the person's guide.

## What is proven (2026-11-30)

- **The browser stream plays well.** With the per-second client statistics off, the browser stream (WebRTC, LAN) runs a steady 60 FPS in games
  and in 3D apps (Substance Painter), by the page's own FPS meter; the pointer on the desktop moves well outside game mode; an uncapped game
  (Shadow Warrior 2, a median of about 215 FPS, up to 300) played perfectly. Capping the game is not needed for the stream. Moonlight is an
  equal choice for a person who has it (an app, lowest delay on a weak connection, paired once with a PIN), not a fix for the browser.
- **Per-second client statistics break the stream.** `SELKIES_ENABLE_WEBRTC_STATISTICS=true` makes the page call `getStats` every second and
  send it to the server, and the picture stalls about once a second (games and 3D work alike). It stays off on every place (PLACES.md, Ports).
  To measure a session, use the panel's **Copy stats** (below), the server side, or a short on-demand diagnostic switched off again.
- **Firefox and WebRTC.** Firefox (ESR 153 on Debian, Linux with an NVIDIA card, OpenH264 and libavcodec present) shows "This session streams
  H.264 video, which this browser cannot decode" in WebRTC mode; switched to WebSocket in the side menu it plays. The cause is not confirmed.
  Chrome, Edge and Brave work in either mode.
- **WebRTC over WebSocket for freezes.** Measured 2026-11-28 in the LAN: WebSocket had freezes, WebRTC had none in 8 minutes (PLACES.md, Ports).

## The four indicators

The web client's side menu (Ctrl+Shift+M) shows four status indicators. Green is the best state of each; white is the fallback.

| # | Indicator | Green means | White means | Impact when white | Fix |
|---|---|---|---|---|---|
| 1 | Encoder | the server encodes the picture on the GPU (NVENC) | a software encoder on the server | more of the shared host's CPU per stream | server side: the person tells the operator or the bot; check the place's GPU access and the encoder Selkies picked |
| 2 | Capture | zero-copy capture on the GPU | the screen is copied through system memory | more server CPU and memory bandwidth per frame | server side, as for 1 |
| 3 | Decoder | the person's browser decodes the video in hardware | the browser decodes in software | it works, but uses the person's CPU: about 3 to 9 ms per frame instead of about 1 | turn on hardware decoding in the person's browser for their OS and card (see the checklist; recipes are added once proven) |
| 4 | Connection | WebRTC (video over UDP: a lost packet does not hold the next ones) | WebSocket (over TCP: a lost packet holds the next ones, so a lossy line freezes the picture for a moment) | freezes on WiFi or from outside | pick WebRTC in the side menu where the place offers it and the browser plays it; Firefox stays on WebSocket when it shows the H.264 error |

The Decoder indicator has four states in the client: hardware, software, "A hardware decoder is available for this stream" and
"Software preferred after a decoder fallback". Yellow was seen on 2026-11-30 after a hardware decode failed and the browser went back to
software: the video plays in software, as with white. The guide tells the person: white works but uses their processor, yellow means the
browser tried the graphics card and went back to software, and either way it plays.

Seen on 2026-11-30 on the operator's Linux + NVIDIA computer: 1, 2 and 4 green, 3 white in both Chrome and Firefox, and the stream was perfect
over WebRTC with 3 white. So a white 3 costs the person's CPU, not the picture, on a computer with CPU to spare.

## When something looks wrong: Copy stats

The same menu has a **Copy stats** button: it copies the session's figures (end-to-end delay, frames lost or not shown, freezes) to the
clipboard. That is what the person sends to the operator or pastes to their bot when the picture stutters, lags or sticks. It is taken once, at
that moment, so it costs nothing while nobody looks; nothing on a place records the client's statistics all the time.

## Checklist per setup

Fill a row the first time a person's setup is checked; "not validated yet" means nobody has looked at that combination.

| OS | Graphics card | Browser | 1 Encoder | 2 Capture | 3 Decoder | 4 Connection | Notes |
|---|---|---|---|---|---|---|---|
| Linux (Debian 13) | NVIDIA | Chrome | green | green | white (software) | green (WebRTC) | GTX 1070 Ti, driver 550, Chrome 158, Wayland: software decode only, plays perfectly at 60 FPS. Hardware decode tested 2026-11-30 and fails (see below); retest with the 580 driver series |
| Linux (Debian 13) | NVIDIA | Firefox ESR 153 | green | green | white (software) | white (WebSocket) | WebRTC shows "cannot decode H.264"; WebSocket plays |
| Linux | Intel or AMD | any | | | | | not validated yet |
| Windows | NVIDIA, Intel or AMD | Chrome, Edge, Brave, Firefox | | | | | not validated yet |
| macOS | Apple | Chrome, Safari, Firefox | | | | | not validated yet |
| Android, iOS | | | | | | | not validated yet |

## Hardware decoding on Linux + NVIDIA: tested, not working yet (2026-11-30)

Debian 13 (Wayland), GTX 1070 Ti, NVIDIA driver 550, Chrome 158, with a VA-API driver for NVIDIA that `vainfo` showed decoding H.264 and HEVC.
Three ways of starting Chrome with hardware decoding, all failed:

| Variant | Result |
|---|---|
| A: Wayland | the GPU process crashed in a loop (context lost) |
| B: X11, GL | no crash, but the page went white and then flickered (decoded frames could not be handed to GL) |
| C: X11, ANGLE on Vulkan | the picture showed; one GPU process crash when the video started, then Chrome fell back to software and indicator 3 turned yellow |

Plain Chrome with no flags (software decode) works perfectly. Next: retest with the 580 driver series. The exact build steps and flags are not
written here until a setup is proven working; then they become the recipe for that row.
