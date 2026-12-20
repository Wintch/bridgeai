#!/usr/bin/env bash
# Create or start the services of a GPU host, with settings measured on an 8 GB card.
# The Docker host reaches them by the host names in ops/gateways.json; nothing here is person-specific.
#
#   gpu-host/run_services.sh            without the gate: run all (restarts the ones already running)
#                                       with the gate installed (gate/install_gate.sh): same as `create`, nothing starts
#   gpu-host/run_services.sh create     create the containers stopped (restart=no) so the gate can start them on demand;
#                                       a container that is running is left alone
#   gpu-host/run_services.sh start      create and start now, by hand (the gate stops them when idle)
#   gpu-host/run_services.sh print      what `create` would run, one `docker create` line per service; touches nothing (no docker call, no
#                                       folder made) and prints environment NAMES only ("-e IMAGE_TOKEN=<set>"), safe to paste in a chat
#   gpu-host/run_services.sh llm tts    only these (after create/start or alone)
#   gpu-host/run_services.sh stop       stop all, e.g. to free the GPU for VR/games; the stacks use the next host
#   gpu-host/run_services.sh busy on|off|status
#                                       the operator's busy switch: the gate refuses every new wake while it is on
#   gpu-host/run_services.sh maint on [MIN] [WHY] | off | status
#                                       maintenance: no new GPU wake and no new desktop start until the end time (default
#                                       30 min, 0 = until off), across reboots; the bot and the door say "maintenance until HH:MM"
#   BUILD=1 gpu-host/run_services.sh    build the images first (from this repo), each with a dated tag (gpu-host/lib/image_tag.py)
# GPU power cap: the gate (gate/README.md) sets the measured cap per service (power_profiles.conf) and restores the old one.
# Without the gate: gpu_power.sh (cron every minute, `gpu-host/gpu_power.sh --install`) keeps LLM_POWER_W while llm runs.
# Gate keys in host.env (not in git): GATE_TOKEN (required), GATE_PORT 8700, GATE_IDLE_S 600, GATE_IDLE_<SERVICE>,
# GATE_BATCH_TTL_S 7200, GATE_BLOCK_PROCS, GATE_STATE_DIR (all described in gate/README.md).
#
# Port  Service      What                                                  VRAM alone (measured on the media host, warm)
# 8600  upscaler     4x image upscale                                      ~0.2 GB, ready in ~3 s
# 8610  transcoder   NVENC video jobs                                      ~0 GB idle, ready in ~1 s
# 8620  stt          faster-whisper large-v3-turbo int8, es/ru/en          ~1.1 GB, ready in ~3 s warm (~13 s right after a cold boot)
# 8630  llm          llama.cpp + Gemma 4 E4B (Q4, vision), 2 slots / 80k   ~5.1 GB, ready in ~3 s warm
# 8640  tts          Piper on CPU, voice by the text's language            0, ready in ~2 s
# 8650  tts-hq       Chatterbox (or Kokoro: TTS_HQ_ENGINE; opt-in TTS_HQ=1)  ~3.5 GB, ready in ~35 s ALWAYS (Chatterbox: PyTorch model
#                    load + GPU warm-up, not disk I/O, so this one never gets faster on a warm host) -- and Pascal cards
#                    can't run it at all, recent PyTorch dropped Pascal support.
# 8660  imggen       text to image (klein/Z-Image/SDXL, IMAGE_TOKEN)        0 idle, ~7.5 GB during a job and IDLE_S after it
# 8670  vidgen       text to video with sound (MiniMax H3, VIDEO_TOKEN)    0 idle, ~7.6 GB + ~11 GB RAM during a job (minutes)
# 8680  vidpost      2x upscale and 48 fps for a short video (VIDPOST_TOKEN) 0 idle, ~6 GB RAM during a job (in pieces); Pascal: vidpost/run_venv.sh
# 8690  mosher       datamosh with FFglitch (MOSH_TOKEN), CPU only            0 VRAM; work in a 1 GB tmpfs (RAM), no disk writes
# llm + tts-hq together need ~8.6 GB: never fits on an 8 GB card. Set LLM=0 in host.env to dedicate a host to voice
# (stt + tts-hq + tts, ~4.9 GB, leaves ~3 GB of headroom) instead of swapping the two in and out on demand.
# Total with llm: ~6.4 GB of 8. Do not raise the llm context (-c) or add slots without measuring.
#
# MODELS_DIR holds the GGUF files (on the desktop: the NVMe, mounted at /mnt/nvme; needs its fstab line with
# `nofail` or llm cannot start after a reboot). Per-host settings go in gpu-host/host.env (not in git), e.g.
# `MODELS_DIR=/mnt/<data disk>/bridgeai/models` on a host whose system disk is small.
# AIBRIDGE_LANGS (host.env, e.g. `es,ru`): the installation's languages, first one primary; a text whose language the TTS cannot tell
# is read in the first one (else English), and the desktops of people with no language of their own speak it.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f gpu-host/host.env ] && . gpu-host/host.env
ALL=(upscaler transcoder stt tts imggen vidgen vidpost mosher)
[ "${LLM:-1}" = 1 ] && ALL+=(llm)
[ "${TTS_HQ:-0}" = 1 ] && ALL+=(tts-hq)
GATE_UNIT="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/bridgeai-gate.service"
gate_installed() { [ -f "$GATE_UNIT" ]; }
GATE_STATE_DIR=${GATE_STATE_DIR:-$HOME/.local/state/bridgeai-gate}
if [ "${1:-}" = busy ]; then
  case "${2:-status}" in
    on)  mkdir -p "$GATE_STATE_DIR" && : > "$GATE_STATE_DIR/busy" && echo "busy: on (the gate refuses new wakes; running services stay until idle)" ;;
    off) rm -f "$GATE_STATE_DIR/busy" && echo "busy: off" ;;
    status) if [ -e "$GATE_STATE_DIR/busy" ]; then echo "busy: on"; else echo "busy: off"; fi ;;
    *) echo "usage: run_services.sh busy on|off|status" >&2; exit 2 ;;
  esac
  exit 0
fi
if [ "${1:-}" = maint ]; then      # maintenance with an end time (gate/maintenance.py): no new GPU wake, no new desktop
  shift
  GATE_STATE_DIR="$GATE_STATE_DIR" exec python3 -I "$(dirname "$(readlink -f "$0")")/gate/maintenance.py" "${@:-status}"
fi
if [ "${1:-}" = stop ]; then
  docker stop "${ALL[@]}" 2>/dev/null || true
  # With the gate installed it notices the stop within seconds and restores the cap itself.
  gate_installed || gpu-host/gpu_power.sh            # back to the cap from before the home model ran
  exit 0
fi
# create: containers stay stopped for the gate. start: create and start now. Neither: start, unless the gate is installed.
MODE=run
case "${1:-}" in
  create) MODE=create; shift ;;
  start) MODE=run; shift ;;
  print) MODE=print; shift ;;   # show what `create` would run, touch nothing; environment values are never printed (names only)
  *) if gate_installed; then MODE=create; echo "gate installed: creating the containers stopped (use 'start' to run them now)" >&2; fi ;;
esac
MODELS_DIR=${MODELS_DIR:-/mnt/nvme/bridgeai-models}
VOICE_ES=${VOICE_ES:-es_AR-daniela-high}       # chosen by ear
VOICE_RU=${VOICE_RU:-ru_RU-ruslan-medium}
# TTS_HQ_ENGINE (host.env): chatterbox (default) or kokoro; the tts-hq image is tts-<engine>, built from tts/Dockerfile.<engine>.
TTS_HQ_ENGINE=${TTS_HQ_ENGINE:-chatterbox}
[[ "$TTS_HQ_ENGINE" =~ ^(chatterbox|kokoro)$ ]] || { echo "TTS_HQ_ENGINE must be chatterbox or kokoro" >&2; exit 2; }
SEL=("$@")
sel() { [ ${#SEL[@]} -eq 0 ] || [[ " ${SEL[*]} " == *" $1 "* ]]; }

# Every build gets a dated tag (NAME:YYYYMMDD-<rev>, or NAME:LIVE-YYYYMMDD-<rev> for stt:gpu, llm:cuda, tts-piper:multi), the image the
# live tag named before stays as :prev (LIVE-prev) and only the last 3 dated tags are kept: gpu-host/lib/image_tag.py, rollback with
# gpu-host/image_rollback.sh NAME (IMAGES.md, "Dated tags and rollback"). A tree that is not a git checkout: IMAGE_TAG_REV=<short commit>.
build_img() { local ref=$1; shift; python3 -I gpu-host/lib/image_tag.py build "$ref" -- "$@"; }
# The TTS images carry the language packs (aibridge/locales/README.md): the words that tell Spanish from English. tts/lang/ is their copy
# inside the build context.
tts_lang() { rm -rf tts/lang/locales && cp aibridge/aibridge_lang.py tts/lang/ && cp -R aibridge/locales tts/lang/locales; }
if [ "${BUILD:-0}" = 1 ] && [ "$MODE" != print ]; then
  if sel tts || sel tts-hq; then
    if [ -f aibridge/aibridge_lang.py ]; then tts_lang
    else echo "run_services: no aibridge/ beside gpu-host: the TTS images get only the language packs already in tts/lang/ (without any, text that is not Cyrillic is read as English)" >&2; fi
  fi
  sel upscaler   && build_img upscaler:latest upscaler
  sel transcoder && build_img transcoder:latest transcoder
  sel imggen     && build_img imggen:latest -f gpu-host/imggen/Dockerfile.cu130 gpu-host/imggen   # the cu130 build the host runs (IMAGES.md)
  sel vidgen     && build_img vidgen:latest gpu-host/vidgen
  sel vidpost    && build_img vidpost:latest gpu-host/vidpost
  sel mosher     && build_img mosher:latest gpu-host/mosher
  sel stt        && build_img stt:gpu stt
  sel llm        && build_img llm:cuda llm
  sel tts        && build_img tts-piper:multi -f tts/Dockerfile.piper tts
  sel tts-hq     && build_img "tts-$TTS_HQ_ENGINE:latest" -f "tts/Dockerfile.$TTS_HQ_ENGINE" tts
fi

# GPU_BIND_ADDR (host.env, e.g. the LAN address the production VM reaches): publish every port only there instead of on all
# interfaces (4.1/13.1). GPU_RESTART (host.env): the restart policy, default "no" (on demand: a service runs only while
# needed, and a reboot leaves the GPU free); "unless-stopped" only for a host dedicated to these services.
run() {
  local name=$1; shift; local args=() prev=
  for a in "$@"; do
    if [ "$prev" = -p ] && [ -n "${GPU_BIND_ADDR:-}" ]; then a="$GPU_BIND_ADDR:$a"; fi
    args+=("$a"); prev=$a
  done
  if [ "$MODE" = print ]; then       # the command `create` would run; "-e NAME=value" shows as "-e NAME=<set>" (a token must never reach a log or a chat)
    local out="docker create --name $name --restart ${GPU_RESTART:-no}" p= x
    for x in "${args[@]}"; do
      local shown=$x
      if [ "$p" = -e ] && [[ "$x" == *=* ]]; then shown="${x%%=*}=<set>"; fi
      out+=" $shown"; p=$x
    done
    echo "$out"
    return 0
  fi
  if [ "$MODE" = create ]; then
    if [ "$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null)" = true ]; then
      echo "$name is running: not recreated (stop it first)" >&2; return 0
    fi
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker create --name "$name" --restart "${GPU_RESTART:-no}" "${args[@]}" >/dev/null && echo "created $name"
    return
  fi
  docker rm -f "$name" >/dev/null 2>&1 || true
  docker run -d --name "$name" --restart "${GPU_RESTART:-no}" "${args[@]}" >/dev/null && echo "started $name"
}

# UPSCALE_TOKEN / TRANSCODE_TOKEN (host.env; recommended, these ports are reachable from the LAN): the service then requires
# "Authorization: Bearer <token>"; register the same token for the stacks with
#   python3 ops/gateways_host_service.py HOST upscale 8600 --token-stdin   (and: HOST transcode 8610 --token-stdin), then gateways_sync.
# Both run without capabilities, without privilege escalation and with a process and memory cap; transcoder also as the service user
# (GPU_SVC_UID below: its work files go to a fresh mkdtemp under /tmp, and the NVIDIA device nodes are open to every uid).
HARDEN=(--cap-drop ALL --security-opt no-new-privileges --pids-limit 256 --log-opt max-size=1m --log-opt max-file=2)
# GPU_SVC_UID / GPU_SVC_GID (host.env): the uid:gid the services that run as a user (transcoder, imggen, vidgen, vidpost, mosher, llm) run as. Set it
# to a host account of its own without login (e.g. gpu-svc, 2900): unset, they run as 1000, which on a desktop host is the operator's own
# account, so a process that broke out of one of them would land in it. Their read-only mounts (ComfyUI, models) are read through
# "other" permissions then (o+r files, o+x folders inside the mounted trees; Docker itself resolves the path above them).
if [ -n "${GPU_SVC_UID:-}" ]; then
  [[ "$GPU_SVC_UID" =~ ^[1-9][0-9]*$ && "${GPU_SVC_GID:-$GPU_SVC_UID}" =~ ^[1-9][0-9]*$ ]] || { echo "GPU_SVC_UID/GPU_SVC_GID must be numbers, not 0" >&2; exit 2; }
  SVC_UID=$GPU_SVC_UID; SVC_GID=${GPU_SVC_GID:-$GPU_SVC_UID}
else
  SVC_UID=1000; SVC_GID=1000
  [ "$(id -u)" != 1000 ] || echo "note: GPU_SVC_UID is not set in host.env: services run as uid 1000, your own account here" >&2
fi
SVC=(--user "$SVC_UID:$SVC_GID")
# UPSCALE_MEM / TRANSCODE_MEM (host.env): the containers' RAM caps, lower on a host that also runs the stacks (16 GB shared).
sel upscaler   && run upscaler   --gpus all "${HARDEN[@]}" --memory "${UPSCALE_MEM:-12g}" -p 8600:8600 ${UPSCALE_TOKEN:+-e UPSCALE_TOKEN="$UPSCALE_TOKEN"} upscaler:latest
sel transcoder && run transcoder --gpus all "${HARDEN[@]}" "${SVC[@]}" --memory "${TRANSCODE_MEM:-8g}" -e NVIDIA_DRIVER_CAPABILITIES=video,compute,utility -p 8610:8610 ${TRANSCODE_TOKEN:+-e TRANSCODE_TOKEN="$TRANSCODE_TOKEN"} transcoder:latest
[ -n "${UPSCALE_TOKEN:-}" ] || ! sel upscaler || echo "upscaler: no UPSCALE_TOKEN in host.env: anyone on the LAN can use it" >&2
[ -n "${TRANSCODE_TOKEN:-}" ] || ! sel transcoder || echo "transcoder: no TRANSCODE_TOKEN in host.env: anyone on the LAN can use it" >&2
# The /work tmpfs of imggen, vidgen, vidpost and mosher is owned by the service user (SVC_UID/SVC_GID): Docker mounts a fresh tmpfs on every
# start, root-owned 755 unless told otherwise, and a job after a restart would fail with PermissionError.
# imggen (8660): text to image. IMAGE_TOKEN is required (host.env); the SDXL checkpoints are read from IMGGEN_CKPT_BASE and IMGGEN_CKPT_GPU,
# FLUX.2 klein 4B and Z-Image Turbo (videobench/fetch_models.sh img) from IMGGEN_DIT, the
# ComfyUI code from IMGGEN_COMFY. The ComfyUI process lives only inside this container, starts on the first request and exits after
# IDLE_S seconds (default 60) so the 7 GB of VRAM return to VR, Resolve or the LLM. Fails with 503 when there is not enough free VRAM.
if sel imggen && [ -n "${IMAGE_TOKEN:-}" ]; then
  run imggen --gpus all -p 8660:8660 -e IMAGE_TOKEN="$IMAGE_TOKEN" -e IDLE_S="${IMGGEN_IDLE_S:-60}" --cap-drop ALL --security-opt no-new-privileges \
    --pids-limit 512 --memory 16g --tmpfs /work:rw,size=3g,uid=$SVC_UID,gid=$SVC_GID "${SVC[@]}" \
    -e TRITON_CACHE_DIR=/triton --tmpfs /triton:rw,exec,nosuid,size=128m,uid=$SVC_UID,gid=$SVC_GID \
    -v "${IMGGEN_COMFY:-$HOME/imggen/ComfyUI}":/w/ComfyUI:ro -v "${IMGGEN_CKPT_BASE:-$MODELS_DIR/comfyui/checkpoints}":/models/base:ro \
    -v "${IMGGEN_CKPT_GPU:-$MODELS_DIR/../gpu-media/models/checkpoints}":/models/gpu:ro -v "${IMGGEN_DIT:-$MODELS_DIR/../videogen/models}":/models/dit:ro \
    --log-opt max-size=1m --log-opt max-file=2 imggen:latest
elif sel imggen; then
  echo "imggen: IMAGE_TOKEN is not set in host.env: not started" >&2
fi
# vidgen (8670): text to video with sound (MiniMax H3, aibridge/SKILL_video_generation.md). VIDEO_TOKEN is required (host.env); the weights
# (videobench/fetch_models.sh h3, ~45 GB) are read from VIDGEN_MODELS, the ComfyUI code from IMGGEN_COMFY. Idle, the wrapper holds no
# VRAM: ComfyUI starts on a request only when ~7 GB of VRAM and 16 GB of RAM are free (else 503), and exits after VIDGEN_IDLE_S.
# RAM: ComfyUI's pinned memory is off by default (VIDGEN_COMFY_ARGS, default --disable-pinned-memory; set it empty to turn it back on):
# with it a 2 s clip held ~24-26 GB and left 6 GB of the 31 GB host free (a person's desktop could not start), without it ~11 GB at the
# same speed (96.2 s against 94.8-96.4 s). The container is capped at VIDGEN_MEM (16g, + 8 GB swap) so a runaway is killed
# here, not the desktop.
# A 5 s clip took 395 s at 130 W; nothing raises the power cap for it yet.
if sel vidgen && [ -n "${VIDEO_TOKEN:-}" ]; then
  # Triton (the nvfp4 text encoder on cards before Blackwell) compiles a small CUDA helper and loads it: Docker mounts a tmpfs noexec, so
  # it gets its own small one with exec (TRITON_CACHE_DIR) instead of /work (otherwise: "failed to map segment from shared object").
  run vidgen --gpus all -p 8670:8670 -e VIDEO_TOKEN="$VIDEO_TOKEN" -e IDLE_S="${VIDGEN_IDLE_S:-120}" --cap-drop ALL --security-opt no-new-privileges \
    --pids-limit 512 --memory "${VIDGEN_MEM:-16g}" --memory-swap "${VIDGEN_MEM_SWAP:-24g}" --tmpfs /work:rw,size=3g,uid=$SVC_UID,gid=$SVC_GID "${SVC[@]}" \
    -e COMFY_ARGS="${VIDGEN_COMFY_ARGS---disable-pinned-memory}" -e TRITON_CACHE_DIR=/triton --tmpfs /triton:rw,exec,size=512m,uid=$SVC_UID,gid=$SVC_GID \
    -v "${IMGGEN_COMFY:-$HOME/imggen/ComfyUI}":/w/ComfyUI:ro -v "${VIDGEN_MODELS:-$MODELS_DIR/../videogen/models}":/models:ro \
    --log-opt max-size=1m --log-opt max-file=2 vidgen:latest
elif sel vidgen && [ ${#SEL[@]} -gt 0 ]; then
  echo "vidgen: VIDEO_TOKEN is not set in host.env: not started" >&2
fi
# vidpost (8680): finishes a short video (Real-ESRGAN general-x4v3 2x and/or RIFE 4.26 to 48 fps), meant for a second card while
# another one generates. VIDPOST_TOKEN is required; the two small models (videobench/fetch_models.sh) are read from VIDPOST_MODELS.
# This container needs a card the comfy-bench torch supports (Turing or newer); on a GTX 10xx run vidpost/run_venv.sh instead.
if sel vidpost && [ -n "${VIDPOST_TOKEN:-}" ]; then
  run vidpost --gpus all -p 8680:8680 -e VIDPOST_TOKEN="$VIDPOST_TOKEN" -e IDLE_S="${VIDPOST_IDLE_S:-120}" "${HARDEN[@]}" --pids-limit 512 \
    --memory 16g --tmpfs /work:rw,size=6g,uid=$SVC_UID,gid=$SVC_GID "${SVC[@]}" -v "${IMGGEN_COMFY:-$HOME/imggen/ComfyUI}":/w/ComfyUI:ro \
    -v "${VIDPOST_MODELS:-$MODELS_DIR/../videogen/models}":/models:ro vidpost:latest
elif sel vidpost && [ ${#SEL[@]} -gt 0 ]; then
  echo "vidpost: VIDPOST_TOKEN is not set in host.env: not started" >&2
fi
# mosher (8690): datamosh (FFglitch moves one clip's motion vectors onto another picture). CPU only, no --gpus: it
# can run on any machine with Docker. MOSH_TOKEN is required (host.env). Disk: the image shares transcoder's Debian + ffmpeg layer and
# adds ~56 MB; every job works in the tmpfs below (RAM) and deletes its files, so nothing grows on disk.
if sel mosher && [ -n "${MOSH_TOKEN:-}" ]; then
  run mosher "${HARDEN[@]}" --memory 3g --cpus "${MOSH_CPUS:-4}" "${SVC[@]}" --tmpfs /work:rw,size=1g,uid=$SVC_UID,gid=$SVC_GID \
    -p 8690:8690 -e MOSH_TOKEN="$MOSH_TOKEN" mosher:latest
elif sel mosher && [ ${#SEL[@]} -gt 0 ]; then
  echo "mosher: MOSH_TOKEN is not set in host.env: not started" >&2
fi
# stt, tts and tts-hq: no capabilities, no privilege escalation and a process cap, like upscaler and transcoder.
# STT_MODELS_DIR / TTS_HQ_MODELS_DIR (host.env): a host folder for the model cache instead of the named volume (stt-models,
# tts-hq-models). With GPU_SVC_UID and the folder set, the service runs as the service user with the folder READ-ONLY and Hugging Face
# offline, so it cannot change its own models: they must be in the folder already (download them once, e.g. as root without
# GPU_SVC_UID, then set it). A voice that was never used before is then missing until the next such download. Without a folder the
# service stays root inside (the named volume was made by root). tts (Piper) carries its voices in the image: it runs as the service
# user whenever GPU_SVC_UID is set.
voice_models() {   # voice_models DIR VOLUME: sets VM to the model mount (and user) arguments of a voice service
  if [ -n "$1" ] && [ -n "${GPU_SVC_UID:-}" ]; then
    VM=(-v "$1":/models:ro -e HF_HUB_OFFLINE=1 -e HOME=/tmp "${SVC[@]}")
  elif [ -n "$1" ]; then VM=(-v "$1":/models)
  else VM=(-v "$2":/models); fi
}
voice_models "${STT_MODELS_DIR:-}" stt-models
sel stt        && run stt        --gpus all "${HARDEN[@]}" -p 8620:8620 "${VM[@]}" stt:gpu
if sel llm && [ "${LLM:-1}" = 1 ]; then
  # Per host (host.env): LLM_MODEL, LLM_MMPROJ (empty = no vision), LLM_ALIAS, LLM_CTX, LLM_SLOTS. Defaults: the 8 GB media host's
  # Gemma 4 E4B with vision. A 6 GB card (GTX 1660 SUPER) takes a smaller model, e.g. Qwen3.5-4B Q4_K_M without vision.
  LLM_MODEL=${LLM_MODEL:-gemma-4-E4B_q4_0-it.gguf}; LLM_MMPROJ=${LLM_MMPROJ-gemma-4-E4B-mmproj-Q8_0.gguf}
  [ -f "$MODELS_DIR/$LLM_MODEL" ] || [ "$MODE" = print ] || { echo "llm: $MODELS_DIR/$LLM_MODEL missing (NVMe not mounted?)" >&2; exit 1; }
  mm=(); [ -n "$LLM_MMPROJ" ] && mm=(--mmproj "/m/$LLM_MMPROJ")
  # -np 2 -kvu: Hermes's small calls (title, memory) take the second slot instead of evicting the conversation cache.
  # --no-cache-idle-slots: with a unified KV, llama.cpp (v0.7.0) otherwise saves the idle slot to its RAM prompt cache and CLEARS it when the
  # other slot gets a task, and Gemma's slot did not come back from there: every small call on slot 1 made the next turn re-read the whole
  # conversation (51k tokens, ~170 s on the 1070 Ti; measured: 20k tokens re-read in 40 s, 14 tokens in 0.3 s with this flag).
  # 80k shared: Hermes needs >= 64k; 96k + vision left too little VRAM for the upscaler and NVENC.
  # LLM_SLOTS_DIR (host.env, a local folder): the gate saves the prompt cache there before the idle stop and puts it back after the
  # next start (a 32k-token conversation is ~3 min of prefill on a 6 GB card, a restore under a second). The container then runs as
  # this user so the gate can delete the files when they expire (24 h). Needs llama.cpp >= v0.7.0 (llm/Dockerfile).
  sl=(); sp=()
  if [ -n "${LLM_SLOTS_DIR:-}" ]; then
    mkdir() { [ "$MODE" = print ] || command mkdir "$@"; }; chmod() { [ "$MODE" = print ] || command chmod "$@"; }   # print touches nothing
    # With GPU_SVC_UID the folder is the operator's with mode 1733: the service writes its files there, nobody else can list them, and
    # the sticky bit still lets the folder's owner (the gate) delete them. Without it, as before: 0700 and the operator's own uid.
    if [ -n "${GPU_SVC_UID:-}" ]; then
      mkdir -p "$LLM_SLOTS_DIR" && chmod 1733 "$LLM_SLOTS_DIR"; sl=(-v "$LLM_SLOTS_DIR":/slots)
    else
      mkdir -p "$LLM_SLOTS_DIR" && chmod 700 "$LLM_SLOTS_DIR"; sl=(--user "$(id -u):$(id -g)" -v "$LLM_SLOTS_DIR":/slots)
    fi
    sp=(--slot-save-path /slots/)
    unset -f mkdir chmod
  fi
  lu=(); [ -n "${GPU_SVC_UID:-}" ] && lu=("${SVC[@]}")
  run llm --gpus all "${HARDEN[@]}" -p 8630:8630 -v "$MODELS_DIR":/m:ro "${lu[@]}" "${sl[@]}" llm:cuda \
    -m "/m/$LLM_MODEL" "${mm[@]}" --alias "${LLM_ALIAS:-gemma-4-e4b}" \
    -ngl 99 -fa on -c "${LLM_CTX:-81920}" -np "${LLM_SLOTS:-2}" -kvu --no-cache-idle-slots --jinja "${sp[@]}"
fi
tu=(); [ -n "${GPU_SVC_UID:-}" ] && tu=("${SVC[@]}" -e HOME=/tmp)
sel tts && run tts --init "${HARDEN[@]}" "${tu[@]}" -p 8640:5002 --cpus 4 --memory 1g -e VOICE_ES="$VOICE_ES" -e VOICE_RU="$VOICE_RU" ${AIBRIDGE_LANGS:+-e AIBRIDGE_LANGS="$AIBRIDGE_LANGS"} tts-piper:multi
# Chatterbox: the clips in VOICES_DIR (optional, <name>.wav) are the reference voices; first start downloads ~3 GB of weights.
# A host that runs llm cannot also hold this too (~5.1 + 3.5 GB): set LLM=0 in that host's host.env to dedicate it to voice.
voice_models "${TTS_HQ_MODELS_DIR:-}" tts-hq-models
sel tts-hq && [ "${TTS_HQ:-0}" = 1 ] && run tts-hq --gpus all "${HARDEN[@]}" -p 8650:5002 "${VM[@]}" ${VOICES_DIR:+-v "$VOICES_DIR":/voices:ro} ${AIBRIDGE_LANGS:+-e AIBRIDGE_LANGS="$AIBRIDGE_LANGS"} "tts-$TTS_HQ_ENGINE"

[ "$MODE" = create ] || [ "$MODE" = print ] && exit 0     # nothing runs yet: the gate starts them and sets the power cap per service
sleep "${RUN_SERVICES_SETTLE_S:-3}"   # the started containers settle before the power cap and the memory line (gate_selftest.py sets 0)
gate_installed || gpu-host/gpu_power.sh   # the measured optimum cap while llm runs (LLM_POWER_W in host.env)
nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader
