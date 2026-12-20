#!/bin/bash
# build-places.sh [STEP...]: builds the place images on the GPU host, in this folder, one build at a time, and leaves a status file that a
# watcher can trust. Steps, in order: place sunshine steam quake resolve (default: all). Run with nohup; follow the status, not the processes.
#
#   nohup ./build-places.sh > ~/build-places.log 2>&1 &
#   cat ~/.cache/bridgeai/build-places.status      # "running STEP", then "done SECONDS" or "failed STEP RC"
#
# Lessons of earlier builds, built in:
# - One build at a time (flock): two runs over the same Resolve folder unpacked over each other and the image was never made.
# - Watch the status file, never `pgrep -f NAME` over ssh: the ssh command line holds NAME, so pgrep finds itself and "it still runs" forever.
# - Never grep the log for "ERROR": makeresolvedeb prints "[ERROR: MISSING]" lines as normal output. Docker's own failures end the step's rc.
# - The .dockerignore is an allow-list: a new file the images COPY must be added there.
# - A multi-stage Dockerfile needs its build ARGs before the first FROM.
# - The Quake demo's data comes from the data-only image (bridgeai-quake3-demo-data:N, PLACES.md), never from the vendor's mirrors.
# - Keep the host awake for the build: a maintenance mark (gpu-host-sleep-mark HOURS) is set here and removed at the end.
# - Every image gets a dated tag (NAME:YYYYMMDD-<rev>) and the one :latest named before stays as :prev (../lib/image_tag.py; the last 3 dated
#   tags are kept, never one a place uses); a place takes the new image at its next recreate (closed), ../image_rollback.sh NAME goes back.
#   A tree copied without .git: IMAGE_TAG_REV=<short commit> nohup ./build-places.sh ... names the commit (else the upkeep deploy's, else norev).
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
STATE=${XDG_CACHE_HOME:-$HOME/.cache}/bridgeai; mkdir -p "$STATE"
STATUS=$STATE/build-places.status
RESOLVE_DIR=${RESOLVE_DIR:-$HOME/resolve-free-build}
exec 9>"$STATE/build-places.lock"
flock -n 9 || { echo "another build-places run holds the lock"; exit 1; }
STEPS=("$@"); [ ${#STEPS[@]} -gt 0 ] || STEPS=(place sunshine steam quake resolve)
MARK=/usr/local/sbin/gpu-host-sleep-mark   # by path: /usr/local/sbin is not in a normal account's PATH, so `command -v` never found it
[ -x "$MARK" ] && sudo -n "$MARK" 3 build-places >/dev/null 2>&1 || true
# Lowest CPU and disk priority: a build must never take frames from a person playing on this host. It covers what runs here (unzip,
# makeresolvedeb, dpkg-deb: the heaviest part); the RUN steps of `docker build` run under dockerd and keep its priority.
renice -n 19 -p $$ >/dev/null 2>&1 || true
ionice -c 3 -p $$ >/dev/null 2>&1 || true
cd "$HERE"
sh stage-lang.sh      # the language packs the images carry
t0=$(date +%s)
for s in "${STEPS[@]}"; do
  echo "running $s $(date +%H:%M:%S)" > "$STATUS"; echo "== $(date +%H:%M:%S) $s"
  case "$s" in
    place)    python3 -I ../lib/image_tag.py build bridgeai-place:latest --src . -- -q -f Dockerfile.place . ;;
    sunshine) sh build-sunshine.sh ;;
    steam)    sh build-steam.sh ;;
    quake)    python3 -I ../lib/image_tag.py build bridgeai-place-quake:latest --src . -- -q -f Dockerfile.quake . ;;
    resolve)  rm -rf "$RESOLVE_DIR"/unpack-* "$RESOLVE_DIR"/davinci-resolve*_amd64; bash build-resolve.sh "$RESOLVE_DIR" ;;
    *)        echo "unknown step $s"; false ;;
  esac
  rc=$?
  if [ $rc -ne 0 ]; then echo "failed $s $rc" > "$STATUS"; echo "== FAILED $s (rc $rc)"; break; fi
done
[ "${rc:-0}" -eq 0 ] && echo "done $(( $(date +%s) - t0 ))" > "$STATUS" && echo "== done in $(( $(date +%s) - t0 )) s"
[ -x "$MARK" ] && sudo -n "$MARK" off >/dev/null 2>&1 || true
docker images --format '{{.Repository}}:{{.Tag}} {{.ID}} {{.CreatedSince}} {{.Size}}' | grep -E 'bridgeai-(place|quake3)'
exit "${rc:-0}"
