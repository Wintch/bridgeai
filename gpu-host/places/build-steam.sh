#!/bin/sh
# build-steam.sh [BASE_IMAGE] [TAG]: builds bridgeai-place-steam on top of the Sunshine image (see Dockerfile.steam). Run it on the GPU host, in this folder.
set -eu
BASE=${1:-bridgeai-place-sunshine:latest}; TAG=${2:-bridgeai-place-steam:latest}
HERE=$(cd "$(dirname "$0")" && pwd)
sh "$HERE/stage-lang.sh"      # the language packs the image carries
# dated tag + :prev + keep the last 3 (../lib/image_tag.py)
python3 -I "$HERE/../lib/image_tag.py" build "$TAG" --src "$HERE" -- -f "$HERE/Dockerfile.steam" --build-arg "BASE=$BASE" "$HERE"
