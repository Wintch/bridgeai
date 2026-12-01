# Docker images on a GPU host: what each one is and how to rebuild it

A GPU host runs its services as containers started on demand (all `restart=no`; `gpu-host/run_services.sh` is the reference). The containers are created stopped (`gpu-host/run_services.sh create`) and the GPU gate (`gpu-host/gate/README.md`) starts and stops them on demand, so a rebuilt image takes effect on the next start after `create` is run again; `create` leaves a running container alone. Point Docker's data root at a big disk: these images are several GB each. Every image below is rebuilt from a Dockerfile in this repo, except `comfy-bench`, whose two small files are kept in `gpu-host/comfy-image/`. Build contexts are the folders of this repo (`upscaler/`, `transcoder/`, `stt/`, `llm/`, `tts/`); commands run from the repo root. **Every build goes through `gpu-host/lib/image_tag.py build NAME:LIVE -- <docker build arguments without -t>`** (`BUILD=1 run_services.sh` and the place build scripts already do): the image gets a dated tag, the previous one stays as `:prev`, and a rollback is one command (see "Dated tags and rollback" below). `IT` in the table stands for `python3 -I gpu-host/lib/image_tag.py build`.

## Services (one stopped container each)

| image | what it is | rebuild | container: port, volumes |
|---|---|---|---|
| `upscaler:latest` | 4x image upscale with Real-ESRGAN, CUDA | `IT upscaler:latest -- upscaler` | `upscaler`: `--gpus all -p 8600:8600` |
| `transcoder:latest` | NVENC video jobs (ffmpeg) | `IT transcoder:latest -- transcoder` | `transcoder`: `--gpus all -e NVIDIA_DRIVER_CAPABILITIES=video,compute,utility -p 8610:8610`; optional `TRANSCODE_TOKEN` |
| `stt:gpu` | faster-whisper large-v3-turbo int8, es/ru/en | `IT stt:gpu -- stt` | `stt`: `--gpus all -p 8620:8620 -v stt-models:/models` (models download on first use) |
| `llm:cuda` | llama.cpp with a Gemma 4 E4B Q4 GGUF (vision), 2 slots, 80k context | `IT llm:cuda -- llm` | `llm`: `--gpus all -p 8630:8630 -v <models dir>:/m:ro`; the GGUF is a file on the host, not in the image |
| `tts-piper:multi` | Piper voices (es/ru/en), CPU, models baked in | `IT tts-piper:multi -- -f tts/Dockerfile.piper tts` | `tts`: `--init -p 8640:5002 --cpus 4 --memory 1g -e VOICE_ES=... -e VOICE_RU=...` |
| `tts-chatterbox:latest` | Chatterbox Multilingual TTS on the GPU (PyTorch), about 35 s to load | `IT tts-chatterbox:latest -- -f tts/Dockerfile.chatterbox tts` (Kokoro: `tts-kokoro`, `tts/Dockerfile.kokoro`) | `tts-hq`: `--gpus all -p 8650:5002 -v tts-hq-models:/models -v <voices dir>:/voices:ro` |
| `tts-csm:latest` | experimental CSM TTS (transformers) | `IT tts-csm:latest -- -f tts/Dockerfile.csm tts` | `tts-csm`: `--gpus all -p 8651:5002 -v csm-models:/models` |
| `imggen:latest` | text-to-image service on ComfyUI (see below) | `IT imggen:latest -- -f gpu-host/imggen/Dockerfile.cu130 gpu-host/imggen` (the one the media host runs; `BUILD=1 gpu-host/run_services.sh imggen` builds the older `Dockerfile`, FROM comfy-bench) | see `run_services.sh` |
| `vidgen:latest` | text to video with sound (MiniMax H3 on ComfyUI) | `IT vidgen:latest -- gpu-host/vidgen` (FROM comfy-bench) | see `run_services.sh` |
| `vidpost:latest` | 2x upscale and 48 fps for a short video | `IT vidpost:latest -- gpu-host/vidpost` (FROM comfy-bench) | see `run_services.sh` |
| `mosher:latest` | datamosh service (CPU only, see below) | `IT mosher:latest -- gpu-host/mosher` or `BUILD=1 gpu-host/run_services.sh mosher` | `mosher`: port 8690, needs `MOSH_TOKEN` |

Model volumes (`stt-models`, `tts-hq-models`, `csm-models`) are filled by the first start of their container; only the Gemma GGUF has to be placed by hand. Docker's "reclaimable" figure overstates what a prune frees, because images share layers.

## `comfy-bench:latest`: the ComfyUI engine

The engine for local image and video generation (`aibridge/GPU_MEDIA_TOOLS.md`) and for GPU power A/B tests. It is **built on top of `tts-chatterbox:latest`** (conda Python 3.11), so that image must exist first. `gpu-host/comfy-image/Dockerfile` adds torch 2.9.1 for CUDA 12.8 and ComfyUI's `requirements.txt`; the ComfyUI code and its models are mounted from the host, not copied in. Rebuild: `python3 -I gpu-host/lib/image_tag.py build comfy-bench:latest -- gpu-host/comfy-image` (after `tts-chatterbox`). No container exists for it; the benchmark scripts start it with the ComfyUI folder mounted.

## `imggen:latest`: text to image

`gpu-host/imggen/` holds the Dockerfile (FROM `comfy-bench:latest`), a stdlib wrapper `server.py` and `extra_paths.yaml`. The ComfyUI code and the checkpoints are mounted read-only, never copied in.

## `mosher:latest`: datamosh

`gpu-host/mosher/` holds the Dockerfile, a stdlib `server.py` and `server_selftest.py`. CPU only: no `--gpus`, so it can also run on a machine without a card. It is built `FROM transcoder:latest`, so the Debian + ffmpeg layer is shared and this image adds only FFglitch's `ffgac` and `ffedit` (fetched at build time and checked against a pinned SHA-256). Jobs work in a 1 GB tmpfs (RAM) and delete their files, so the container never writes to disk. Test inside the image: `docker run --rm -v $PWD/gpu-host/mosher:/t:ro mosher:latest python3 -I /t/server_selftest.py`.

## The selfcheck image

`gpu_selfcheck.py` (does the card still perform as unlocked?) runs its CUDA probe in a throwaway container of an image that already has torch: `imggen:latest` by default (`GPU_SELFCHECK_IMAGE` changes it), `--gpus all --network none --read-only --rm`. No image of its own to build. See `gpu-host/GPU_WATCH.md`.

## Dated tags and rollback

Decided 2026-12-01: every image built on a GPU host carries its build date and the commit it was built from, so a rebuild never overwrites the
only copy and a bad build can be undone. One helper does it for every builder (`run_services.sh` with `BUILD=1`, `places/build-places.sh`,
`build-sunshine.sh`, `build-steam.sh`, `build-resolve.sh`, `places/q3ded/run.sh`, and the commands in the table above):
`gpu-host/lib/image_tag.py` (stdlib Python, no root).

`image_tag.py build NAME[:LIVE] [--src DIR] -- <docker build arguments>` builds under a temporary tag and only after a successful build:

| step | example (`bridgeai-place-resolve`, LIVE `latest`) | example (`stt:gpu`) |
|---|---|---|
| the new image gets a dated tag | `bridgeai-place-resolve:20261201-b671b62` | `stt:gpu-20261201-b671b62` |
| the image LIVE named moves to prev | `bridgeai-place-resolve:prev` | `stt:gpu-prev` |
| LIVE points to the new image | `bridgeai-place-resolve:latest` | `stt:gpu` |
| only the newest 3 dated tags stay (`IMAGE_TAG_KEEP`) | older `bridgeai-place-resolve:2026...` tags are removed | older `stt:gpu-2026...` tags |

- **The revision.** The short commit of the git tree the build came from (`--src`, default the build context), with `-dirty` when that folder has
  uncommitted or untracked changes. For a tree that is not a git checkout (a copy on the GPU host): `IMAGE_TAG_REV=<short commit>` given by the
  operator, else the commit of the last applied `upkeep.py plan deploy` of this `gpu-host/` tree (`-dirty` when the tree's digest is no longer the
  one the deploy recorded), else `norev`. `image_tag.py rev [DIR]` shows what a build would carry without building.
- **Same day, same rev, another image** (a rebuild of a dirty tree, a base image that changed): `20261201-b671b62.2`, `.3`. A dated tag never moves
  to another image. A build that gives the very image LIVE already names (all layers cached) changes nothing: prev is not moved.
- **What is never removed.** A tag on an image a container uses (running, stopped or only created), the images LIVE and prev name, any tag that is not a
  dated tag of this NAME and LIVE (`imggen:cu130`, `llm:cuda-v0.7.0`, `stt:cpu`), and every other repository (`lscr.io/linuxserver/webtop`,
  `debian`, the Quake data image...). A name with a registry or a `/` is refused outright. `docker rmi` is never forced: removing a tag only deletes
  the image when no tag and no container is left on it. When docker cannot list the containers, nothing is pruned.
- **Images from before.** An image that would lose its last tag of NAME when prev moves first gets a dated tag of its own build day with rev `norev`
  (`bridgeai-place:20261128-norev`), so it stays listed and reachable by rollback until the keep-3 rule retires it.
- Builds and rollbacks of the same NAME wait for each other (a lock in `IMAGE_TAG_STATE_DIR`, default `~/.local/state/bridgeai-images`), and each
  promote or rollback adds one line to `images.jsonl` there (NAME, dated tag, image ids before and after, rev, the tags pruned).
- After a build the helper names the containers made from NAME:LIVE that still run the previous image and how to remake each. A container keeps
  the image it was made from until it is remade: services with `gpu-host/run_services.sh create NAME` (a running one is left alone), places with
  `sudo bridgeai-place recreate PLACE` (root's installed copy of `places/place.py`, with the operator's password) while the place is closed.

**Rollback:** `gpu-host/image_rollback.sh NAME[:LIVE] [TAG]` points LIVE back to `:prev` (default) or to a dated TAG; the image LIVE leaves becomes
`:prev`, so the same command again undoes it. It deletes nothing, restarts nothing, and lists the containers to remake. `gpu-host/image_rollback.sh
--list NAME[:LIVE]` shows the dated tags newest first, which one LIVE and prev name, and which containers use each.

    gpu-host/image_rollback.sh --list bridgeai-place-steam
    gpu-host/image_rollback.sh bridgeai-place-steam                        # back to :prev
    gpu-host/image_rollback.sh stt:gpu gpu-20261128-1a2b3c4                 # a given dated build

The gate's place view and the operator's overview show a place's image by its dated tag (`imagen 20261201-b671b62 (5f8c55765a28)`) when it has
one. Selftest: `python3 -I gpu-host/lib/image_tag_selftest.py` (a fake docker, `gpu-host/lib/fake_docker.py`).
