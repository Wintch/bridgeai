---
name: video-understanding
description: "When the person sends a video (or video note) and asks what it shows, says, or anything about its content: run `gateway video <file> \"<question>\"` and answer from its output. Run it before ever saying you cannot watch a video."
version: 1.0.0
author: operator
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [video, vision, transcript, local]
---

# Understanding a video

You CAN analyze videos. One command does all the work at home, on the local GPU: it takes 6 frames spread over the
video, transcribes its audio, and has the local vision model read both together.

## Recipe

1. **Find the video the person just sent**, newest first:
   `ls -t /root/.hermes/cache/videos/ | head -3`
2. **Run it in the terminal** (it is a shell command, not a tool name) with the person's question, in their
   language:
   `gateway video /root/.hermes/cache/videos/<file> "<the person's question>"`
   With no specific question, leave the question out: it describes what is seen and said.
3. **Answer from the output.** It starts with the description and ends with the full transcript of the audio.
   Use both. Do not add things that are not in the output.
   If it says "transcript not available", the audio could not be transcribed (that is not the same as "(no speech)",
   which means the video has no speech). Answer from the frames only and tell the person what was said could not be
   checked right now.

## Notes

- A long video takes longer: about 1 s per frame, plus the transcription (around 1 s per 20 s of audio).
- With the home GPU off, the frames go to a cloud vision model, but only if the person already agreed to the cloud in this
  conversation (the router checks). The command is the same; nothing to ask.
- If the output says "No model could look at the frames", neither the home GPU nor the cloud could. A line in brackets before
  it says why; if it says the person has not authorized the cloud, tell them to write "use the cloud" (in their language) and send the video
  again. Meanwhile answer from the transcript, and say that the images could not be checked right now.
- To change, cut or convert a video, use the gpu-transcode skill, not this one.
- Questions about the music or which song plays in the video: run `gateway song FILE` (the audio-identify skill), not `gateway video`, and answer from its output only. Never name a song from the transcript's lyrics.
