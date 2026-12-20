#!/bin/bash
# Put the current subtitle tools into a RUNNING stack without recreating it, and create the two scheduled jobs.
#
#   AIBRIDGE_HOST=user@docker-host ops/install_subs_tools.sh [container=aibridge-hermes-agent] [--no-cron]
#   SUMMARY_LANG="Spanish" SUMMARY_AT="30 7 * * *" ops/install_subs_tools.sh ...      (defaults: Russian, 07:30 container time)
#
# Why: the image already carries these files (Dockerfile.hermes-agent), but recreating a stack that is downloading cuts the downloads.
# This copies subs-fetch, subs-digest and subs_new.py (with aibridge_lang.py and locales/) into the live container (same files as the image will have: a later recreate
# changes nothing), checks the copies by hash, and creates, only if missing:
#   subs-nuevos   every 3h, no model: `subs-fetch --all --new`, then `--backlog 300` for incomplete channels; silent unless it needs a human (subs_new.py)
#   resumen-subs  every morning: one agent turn that runs `subs-digest` and writes the summary for the person (delivered to Telegram)
# An existing resumen-subs cron gets its prompt brought up to date (hermes cron edit), so a stack made before a sentinel was renamed keeps working.
# Nothing is started here: the backlog is started by the person with /retomar. Needs the same ssh access as the other ops scripts.
set -uo pipefail
cd "$(dirname "$0")/.."
HOST="${AIBRIDGE_HOST:?set AIBRIDGE_HOST=user@host of the Docker host (kept out of the repo)}"
C="${1:-aibridge-hermes-agent}"
CRON=1; [ "${2:-}" = "--no-cron" ] || [ "${1:-}" = "--no-cron" ] && CRON=0
[ "$C" = "--no-cron" ] && C=aibridge-hermes-agent
LANG_SUM="${SUMMARY_LANG:-Russian}"
AT="${SUMMARY_AT:-30 7 * * *}"

put() {   # put <local file> <path in the container>
  ssh "$HOST" "docker exec -i $C sh -c 'cat > $2 && chmod 755 $2'" < "$1" || { echo "copy of $1 FAILED" >&2; exit 1; }
  a=$(md5sum "$1" | cut -c1-12); b=$(ssh "$HOST" "docker exec $C md5sum $2" | cut -c1-12)
  [ "$a" = "$b" ] && echo "ok   $2 ($a)" || { echo "HASH MISMATCH for $2: $a vs $b" >&2; exit 1; }
}
put subs_fetch.py  /usr/local/bin/subs-fetch
put subs_digest.py /usr/local/bin/subs-digest
# subs_new.py speaks the person's language: aibridge_lang.py and every language pack first (it stops if the first is missing)
ssh "$HOST" "docker exec $C mkdir -p /usr/local/lib/aibridge /usr/local/share/aibridge" || { echo "mkdir in $C FAILED" >&2; exit 1; }
put aibridge_lang.py /usr/local/lib/aibridge/aibridge_lang.py
tar -cf - locales | ssh "$HOST" "docker exec -i $C tar -C /usr/local/share/aibridge --no-same-owner -xf -" || { echo "copy of locales FAILED" >&2; exit 1; }
find locales -type f -exec md5sum {} + | ssh "$HOST" "docker exec -i -w /usr/local/share/aibridge $C md5sum -c --quiet -" \
  && echo "ok   /usr/local/share/aibridge/locales" || { echo "HASH MISMATCH in locales" >&2; exit 1; }
put subs_new.py    /root/.hermes/scripts/subs_new.py

[ "$CRON" = 1 ] || { echo "(cron jobs skipped)"; exit 0; }
has() { ssh "$HOST" "docker exec $C hermes cron list 2>/dev/null | grep -q '$1'"; }
if has subs-nuevos; then echo "ok   cron subs-nuevos already exists"; else
  ssh "$HOST" "docker exec $C hermes cron create 'every 3h' --name subs-nuevos --no-agent --script subs_new.py --deliver telegram" \
    && echo "created cron subs-nuevos (every 3h, silent unless it fails)" || echo "WARNING: could not create subs-nuevos" >&2
fi
PROMPT="Run in the terminal: subs-digest . If it answers NOTHING NEW, reply with a single line saying so. Otherwise write the morning summary for the person in ${LANG_SUM}: by channel, and for each video 2 or 3 points of what it says and, in one sentence, whether it is worth watching in full; the link of each video; invent nothing that is not in the excerpts (the excerpts are a sample spread across the whole video, say so when it applies); brief, it is read on a phone. If the output ends with MISSING, when you finish writing that part run subs-digest . again and summarise the ones that arrive too (up to 3 times in total); do not say you summarised everything if the last output said MISSING. Close with how many videos you summarised. Run no other command."
if has resumen-subs; then
  # An existing cron keeps the prompt it was created with, which waits for the sentinels of an older subs-digest (NADA NUEVO, FALTAN):
  # bring its prompt up to date, leave its schedule and delivery alone. Job id = the id line above the "Name: resumen-subs" row.
  JOB=$(ssh "$HOST" "docker exec $C hermes cron list 2>/dev/null" | sed 's/\x1b\[[0-9;]*m//g' \
        | awk '/^  [A-Za-z0-9_-]+ \[/ {id=$1} /Name:[ \t]+resumen-subs[ \t]*$/ {print id; exit}')
  if [ -n "$JOB" ] && ssh "$HOST" "docker exec $C hermes cron edit $JOB --prompt \"$PROMPT\"" >/dev/null; then echo "ok   cron resumen-subs ($JOB) prompt brought up to date"
  else echo "WARNING: cron resumen-subs exists but its prompt could not be updated: it may still wait for NADA NUEVO / FALTAN (edit it with hermes cron edit)" >&2; fi
else
  ssh "$HOST" "docker exec $C hermes cron create '$AT' --name resumen-subs --deliver telegram \"$PROMPT\"" \
    && echo "created cron resumen-subs ($AT, summary in $LANG_SUM)" || echo "WARNING: could not create resumen-subs" >&2
fi
ssh "$HOST" "docker exec $C hermes cron list 2>/dev/null | grep -E 'Name:|Schedule:|Next run:' | paste - - - | cut -c1-150"
