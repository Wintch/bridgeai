---
name: audio-transcription
description: "Transcribe an arbitrary audio file (not just a native voice message) to text: `gateway transcribe <file>` (Whisper on the home GPU; Groq only if no GPU host answers; a long recording the GPU is still processing is never sent to the cloud)."
version: 2.1.0
author: operator
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [audio, transcription, stt, whisper, local]
---

# Audio Transcription

## Overview

Native voice messages (the round microphone bubble) are transcribed automatically before they reach you, and need
nothing from this skill. This skill covers an **audio file sent as a regular attachment**: an MP3, a voice memo
exported from another app, a recording. That file has to be transcribed explicitly, with the terminal tool.

## When to use

The person sends an audio file (not a live-recorded voice bubble) and asks what is in it, wants it transcribed, or
asks about its content. Also when the message carries `[Replied-to audio ... saved at: PATH]` or `[The user sent an
audio file attachment: PATH]`: a voice note that is quoted, forwarded or replied to is **not** transcribed
automatically, you only get the path. Transcribe it with the command below before answering; try it before saying
that you cannot transcribe audio.

## How to use

```bash
gateway transcribe <path_to_audio_file> --voice
```

- It prints the text. The last line, on stderr, says which machine did it and the detected language.
- `--voice` gives the order: Whisper on the home GPU, then Groq if no GPU host answers. Speech is never
  run on this server's own CPU. A GPU host that is up but still working on a long recording is waited for (up to
  30 minutes for audio over 5 minutes) and never replaced by Groq: the audio stays on the home machine. If it times
  out, the command says so and stops; tell the person.
- Common formats work directly (mp3, wav, m4a, ogg, flac, and the audio track of a video).
- Language: unless you name one (`gateway transcribe <file> es`), the person's own pick applies (`/settings listen`, stored by
  `gateway pref stt`: `auto` or a code such as es, ru, en); without a pick, the language fixed for this stack
  (`ops/stack_voice.sh`), if any; else `auto`. For audio that is not the person's own voice (a downloaded clip, a
  video in another language) pass `auto` or the right code, e.g. `gateway transcribe <file> auto --voice`.
- Vocabulary: a short list of names and jargon (Proxmox, Docker, Gemini...) is sent with every transcription so they are spelled
  right, plus the person's own words. When they say "add X to your vocabulary" run `gateway pref vocab add X`
  (`gateway pref vocab` lists them, `gateway pref vocab remove X` drops one). One word or name each, up to 40 characters.
- The last stderr line also says which language was sent and whether the vocabulary went along.
- If it fails, say so plainly. Do not retry in a loop and never invent a transcript.

## Limits

Text only: no speakers, no timestamps.
