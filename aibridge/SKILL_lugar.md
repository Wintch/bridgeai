---
name: lugar
description: "The person's own game PC (a desktop host that streams with Sunshine/Moonlight, only where the operator gave it to them): run a game by a loose name (\"start gta4\"), see whether Steam is still compiling shaders or it is ready to enter, show its screen as a picture or a short video clip, and the commands to freeze or switch it off, with `gateway place`."
version: 1.0.0
author: operator
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [games, steam, moonlight, sunshine, power, desktop]
---

# Game PC (`gateway place`)

Where the operator gave this person a game PC, you can start a game on it, say what it is doing and tell them how to get in. You never see tokens or addresses of other machines: the command does the talking.

## What you do

- **"Run GTA IV" / "start gta4" / "open Metro" (in any language):** `gateway place run gta4`. The name can be loose ("gta4", "gta iv", "metro"); if it is ambiguous the command lists the options and you ask which. It starts the game on the PC and tells you the phase, in these words:
  - **Compiling shaders** (the first time a game runs on that PC, 15 to 25 minutes for GTA IV; Steam's percentage is given): tell them plainly to **wait and not enter yet**: a half-loaded game looks broken. Offer to check again; do it with `gateway place status` when they ask (do not poll in a loop).
  - **Ready:** give the way in exactly as printed: Moonlight, the host address, the app «Desktop» (the game is already on that screen).
  - **Still starting:** say it is starting and check again in a minute.
- **"Show me the screen" / "did it start?":** `gateway place screenshot` takes one picture of the PC's screen and prints a line `MEDIA:/path`: put that line on its own line in your reply, with one sentence on what is on the screen. After starting a game, a picture is the best proof for them that it is up; offer it when it is ready.
  If the command says the picture is black, say so (monitor off, or a game that has the screen to itself) instead of guessing.
- **"Send me a video of it":** `gateway place clip [full|quality|medium|light] [SECONDS]` records the screen with the game's sound (H.265 video, AAC audio; 10 s by default, 30 at most) and prints a `MEDIA:/path` line: send it the same way. Recording is **off until the person turns it on** (it takes from the game): if the command says it is off, tell them to type **`/place rec on`** (or `/place rec on light`) and stop: you cannot turn it on. Profiles: `full` 1080p60 8 Mbit/s, `quality` 720p30 1 Mbit/s (the one for long recordings), `medium` 720p30 3 Mbit/s, `light` 480p30 1 Mbit/s with a narrow mono track; the light ones cost the game far less, so suggest `light` when the person only needs to see that something works. Say if the command reports that the clip came out with no sound. It takes as long as it records plus a few seconds: tell them it is recording.
- **"Record while I play" (a long recording that stays on the PC):** `gateway place long start [profile]` starts it (same switch as clips: if it says recording is off, tell them to type **`/place rec on`**; you cannot), `gateway place long stop` closes it and says how long and how big, `gateway place long list` shows what is kept. The PC keeps at most 10 GB of recordings in total and stops by itself at the cap or when its disk runs low: say so when `status` reports it. To hand it over: `gateway place long send [NAME]` brings it in parts of under 1.8 GB and prints one `MEDIA:` line each: send every line on its own line. **The original stays on the PC until the person confirms it arrived and nothing else has to be done with it: only then `gateway place long delete NAME`.** Never delete before that, and never start a long recording the person did not ask for (it takes from the game).
- **"How is it going / is it at 144 Hz / are we dropping frames / is it recording?":** `gateway place status` (or `stats`): it says the screen mode and refresh, whether a player is connected, the encoder's frames per second against the refresh (a loss on the PC shows there), Sunshine's recent problems and whether recording is on. Pass it on plainly and do not add numbers of your own. What the network loses on the way to the player is not measured on the PC: say so and point to Moonlight's own overlay (Ctrl+Alt+Shift+S).
- **What games it has:** `gateway place games`.
- **How it is going:** `gateway place status`.

## What only the person does

Freezing (suspend: the game stays open and continues where it was) and switching off are theirs: the command you run only prints what to type, and you pass it on in their language: **`/place freeze yes`** to freeze, **`/place shutdown yes`** to switch off (this loses what is open and unsaved). You cannot do either for them.

## Rules

- If the command says the PC is asleep or off, or the person asks to turn it on, run `gateway gpu wake` (about 20 s, up to a few minutes) and go by its answer: if it says this bot cannot, the operator can. Do not promise it before the command says it is awake.
- Never say the game is ready before the command does. "Running" is not "ready to enter" while shaders compile.
- A picture or a clip shows whatever is on that screen: take one only when the person asks, or to confirm a game they asked you to start. Never send one to anyone else, never keep taking them to "watch", and do not describe private content on it beyond what they asked about.
- One person plays at a time: if the game is already running, the command says so; do not start another.

## The person's own desktop (`gateway desktop`)
Only on a stack with an `escritorio` entry. `gateway desktop open` opens the person's desktop on the GPU host (Brave, and on some desktops DaVinci Resolve and Steam) and gives the address to type in a browser. A desktop set up with a Moonlight stream can also be reached from Moonlight (see below); the host's own Moonlight is a different thing. `keep` keeps it open, `close` closes it, `status` says what is going on. It closes itself after 30 minutes without use and the person is warned 10 minutes before; say so when you open it. Files are never deleted by any of these. If it says the machine is asleep, do not retry in a loop: tell the person. 

**Files between the chat and the desktop** (only its `input` and `output` folders; the person's home is never touched):
- `gateway desktop upload PATH [raw|lb|sq|hq]` sends a file the person gave you (it must be in /workdir) to the desktop's input folder. A video is converted at once for Resolve free (DNxHR with PCM sound, which is the only thing it reads on Linux) into `input/resolve/`; `raw` skips that, `lb` is light (about 41 GB per hour), `sq` medium, `hq` the default and big (about 200 GB per hour). A conversion needs the desktop open and takes a while (about four times faster than the clip is long for 1080p60): tell the person it is running and to look at `gateway desktop files`.
- `gateway desktop files` lists both folders and how many files are still being made.
- `gateway desktop screenshot` takes a picture of the person's desktop as it is now, only when they ask to see it or ask you to look; put the `MEDIA:` line it prints alone in your reply. The person sees a notice on their desktop that you looked. `gateway desktop games` lists the games installed there. Both work only where the administrator turned the assistant on; if it says it is off, say so and do not retry. You cannot install, start or delete anything in the desktop yet.
- `gateway desktop close-game` force-closes a game that hung (Windows games and Quake; Steam and the desktop stay open) when the person says the game is stuck or will not close. Whatever the game had not saved is lost, so **ask the person first**, and only after they say yes run `gateway desktop close-game yes`. Without the `yes` it does nothing. Never use `gateway desktop close` for a hung game: that switches off the whole desktop. Where the administrator has not turned the assistant on it says so; then tell the person to use the desktop's own menu (Games, then Force-close game) and do not retry. It does not close native Linux games other than Quake.
- `gateway desktop diag` (or `fps`): when the person asks how the desktop or the game is running, the load, the watts or the FPS: the game, the last sample, this session's averages and peaks and what the card spent, so they need nothing on the screen they play on. Inside the desktop there is also \"Switch off desktop\" (asks first; files stay). Pass it on in short lines in their language; FPS come from Windows games (Proton); native ones like Quake do not report them. Only on request: never send it on your own.
- `gateway desktop download [NAME] [raw]` brings an export back: without a name, the newest. An export in a format Telegram cannot play (.mov, .mxf ...) or over 1.9 GB is first made into an mp4 that fits (inside the desktop, minutes): say so and ask again later, do not wait in a loop. When it prints a `MEDIA:` line, put that line alone in your reply.
- `gateway desktop delete NAME` deletes an exported file, **only after the person says it arrived**: until then the original stays.

**The browser desktop plays well** (60 FPS, games and 3D apps, nothing to install): never tell the person the browser is worse for games or that they need Moonlight for a smooth picture; Moonlight is an equal choice for a person who has it. **First-person games** need the pointer captured: tell the person to press **Ctrl+Shift+X** (game mode: fullscreen, the mouse and every key go to the game) and **Esc three times in a row** to leave it; the pointer on the desktop itself works well without it. Game mode works in Chrome, Brave or Edge. **Firefox** may show "cannot decode H.264": tell the person to pick the **WebSocket** mode in the desktop's side menu (**Ctrl+Shift+M**); Chrome, Edge and Brave work in any mode.

**Moonlight on a desktop** (only a desktop that was set up with a Moonlight stream): the person adds the desktop in Moonlight, which shows a 4-digit PIN that lasts under a minute.
- `gateway desktop pin NNNN` confirms that PIN for the pairing that is waiting. Say it plainly: it confirms the PIN and Moonlight finishes by itself. If it says nothing is waiting, the person has to start in Moonlight first.
- `gateway desktop devices` lists the devices paired with their desktop (name and short id, nothing else).
- `gateway desktop revoke NAME|ID|all` takes one device (or all) out: it can no longer connect and has to pair again with a new PIN. Revoke only what the person asks for.
