#!/bin/sh
# image_rollback.sh NAME[:LIVE] [TAG]   point NAME:LIVE (default latest) back to NAME:prev, or to a dated TAG (e.g. 20261201-b671b62)
# image_rollback.sh --list NAME[:LIVE]  the dated tags, newest first: which one LIVE and prev name, and which containers use each
# It only moves tags (the image LIVE leaves becomes :prev, so running it twice undoes it) and says which containers must be remade to run
# the image: services with `gpu-host/run_services.sh create NAME`, places with `sudo bridgeai-place recreate PLACE` while closed.
# Nothing is deleted and nothing is restarted. See gpu-host/IMAGES.md ("Dated tags and rollback").
set -eu
HELPER="$(cd "$(dirname "$0")" && pwd)/lib/image_tag.py"
case "${1:-}" in
  ""|-h|--help) sed -n '2,6p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
  --list) shift; exec python3 -I "$HELPER" list "$@" ;;
  *) exec python3 -I "$HELPER" rollback "$@" ;;
esac
