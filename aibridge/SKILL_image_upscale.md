---
name: image-upscale
description: "Upscale or sharpen a low-resolution photo or image 4x ('improve the photo', 'make the image bigger', in any language) with Real-ESRGAN on a home GPU: `gateway upscale`. Not for creating new images (see image-requests)."
version: 1.0.0
author: operator
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [image, upscale, gpu, real-esrgan]
---

# Image Upscale

> **Needs a GPU host.** The upscaler is the service in `../upscaler/`, run on a GPU machine; the host list is in the stack's
> `gateways.json`. Point that entry at wherever you run the service, or delete this skill if you have no GPU host.

## Overview

`gateway upscale` sends an image to the Real-ESRGAN (x4) service on a GPU host and writes the enlarged picture. The service
runs apart from the Hermes container, which is not meant for heavy work. It speaks plain HTTP: run it on a private network
only and set a token (`UPSCALE_TOKEN` on the host; see "Limits").

## When to use

When the user sends an image and asks to upscale/enhance/improve its
resolution or quality ("upscale this", "enhance it", "improve this image",
"make it bigger", or similar -- people write in Spanish, Russian or English), or when
upscaling would obviously help a stated goal (e.g. a blurry screenshot they
want to read).

## How to use

1. Locate the local file path of the image the user actually sent (check
   however your attachment/cache handling exposes incoming media paths).
2. `gateway upscale <input_path> <output_path.jpg>` (use a `.jpg` extension: the service returns JPEG to stay under
   Telegram's 10 MB photo limit). It picks a GPU host that answers and records the job (time and size only) for the
   operator. Do not call the host with curl yourself.
3. The last line says where it ran. Exit code 3 = no GPU host answered (it is off): there is no CPU fallback for this. Exit code 5 = a host
   answered but refused or failed (the message gives the HTTP code; 401 is a token mismatch, 413 an image too large), or the GPU machine is in use right now (`GPU: in
   use`: VR, a game or video editing; `GPU: reserved`: the operator marked it busy; `GPU: busy`: another job): say so, do not retry in a loop.
   A GPU machine that starts its services on demand may take half a minute on the first job after a quiet while: the command waits by itself.
4. Send `<output_path>` back to the user as an image reply.
5. If no host answered (exit 3) or one failed (exit 5): say so plainly. A GPU host may be switched off. Do not retry in a loop or
   fabricate a result.

## Quick health check

`gateway status` lists this person's GPU hosts and whether each one is UP.

## Limits

- Fixed 4x upscale only, no other scale factor configured.
- The token is optional in the service: with `UPSCALE_TOKEN` set on the host (and the matching `upscale_token` for it in the
  operator's host list) a request without it is refused. Set it. Never suggest exposing the service to the internet.
- There is no CPU fallback: with no GPU host answering, the image is not upscaled.
