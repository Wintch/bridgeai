#!/bin/sh
# stage-lang.sh: copies the language module and its packs (aibridge/locales/README.md) into lang/, inside the build context, so the place images
# carry the words of their own programs (place-apagar, place-load). Called by build-places.sh and build-steam.sh before a build.
# A gpu-host tree copied without aibridge/ beside it takes the packs upkeep's gate deploy put in ../lang; without those either, lang/ stays as
# it is: with nothing there, those programs speak English.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=$HERE/../../aibridge
[ -f "$SRC/aibridge_lang.py" ] || [ ! -f "$HERE/../lang/aibridge_lang.py" ] || SRC=$HERE/../lang
[ -f "$SRC/aibridge_lang.py" ] || { echo "stage-lang: no $SRC/aibridge_lang.py: nothing copied into lang/ (without it the images speak English)" >&2; exit 0; }
rm -rf "$HERE/lang/locales"
mkdir -p "$HERE/lang"
cp "$SRC/aibridge_lang.py" "$HERE/lang/"
cp -R "$SRC/locales" "$HERE/lang/locales"
