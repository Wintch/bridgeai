#!/bin/bash
# Least privilege (S7, SEC-POL-16), one stack at a time: the agent's container runs as the unprivileged uid 10001 instead of root.
# Run on the Docker host from ~/aibridge; nothing here needs sudo (the owners are changed from a throwaway container).
#
#   ops/stack_nonroot.sh status                       every stack and guest: marker or not, and the uid its agent runs as now
#   ops/stack_nonroot.sh on  NAME [--dry-run]         NAME: a person stack (stacks/NAME) or guest:NAME (guests/NAME)
#   ops/stack_nonroot.sh off NAME [--dry-run]
#
# on: records the owner of every entry of the stack's writable folders (persist, workdir, videos, web-outputs, telegram-outbox, the hub
#     inbox) in <stack folder>/.owners-before-nonroot, gives them to 10001:10001 and writes the marker <stack folder>/nonroot, which makes
#     ops/recreate_hermes.sh, provision_stack.sh, stack_voice.sh, stack_tgapi.py, provision_guest.sh and the pipeline's guest steps add
#     stacks/nonroot.override.yml. It does NOT recreate: next, `ops/recreate_hermes.sh NAME` (a guest: its compose up -d), then
#     `ops/hardening_smoke.sh <container>` and after_batch's agents_nonroot.
# off: removes the marker and puts the recorded owners back (what the agent made meanwhile goes to root, as if it had stayed root); then
#     recreate the same way.
# hernik (the main stack, its own compose file) is not handled here yet: it goes last (S7 plan).
set -euo pipefail
cd "$(dirname "$0")/.."
AGENT="10001:10001"
IMG="${NONROOT_IMG:-aibridge-hermes-agent:latest}"
ACT="${1:-}"; NAME="${2:-}"; DRY=; [ "${3:-}" = --dry-run ] && DRY=1
usage() { sed -n 2,17p "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }

agent_uid() {   # the uid the agent's process runs as now ("-" when the container is not running)
  docker exec "$1" sh -c 'id -u' 2>/dev/null || echo -
}

if [ "$ACT" = status ]; then
  for d in stacks/*/ guests/*/; do
    d=${d%/}; [ -f "$d/.env" ] || continue
    n=${d#*/}; case "$d" in guests/*) c="guest-$n"; label="guest:$n";; *) c="stack-$n-hermes"; label=$n;; esac
    printf '%-16s marker=%-3s runs as uid %s\n' "$label" "$([ -e "$d/nonroot" ] && echo yes || echo no)" "$(agent_uid "$c")"
  done
  exit 0
fi
[[ "$ACT" =~ ^(on|off)$ ]] || usage
case "$NAME" in
  guest:*) n=${NAME#guest:}; DIR="guests/$n"; MOUNTS=(persist workdir videos) ;;
  *) n=$NAME; DIR="stacks/$n"; MOUNTS=(persist workdir videos web-outputs telegram-outbox) ;;
esac
[[ "$n" =~ ^[a-z][a-z0-9-]{0,30}$ ]] || { echo "not a stack name: '$NAME'" >&2; exit 2; }
[ "$n" != hernik ] || { echo "hernik (the main stack) is not handled by this script yet" >&2; exit 2; }
[ -f "$DIR/.env" ] || { echo "no stack or guest at $DIR" >&2; exit 2; }
ABS="$PWD/$DIR"; REC="$ABS/.owners-before-nonroot"
paths=(); for m in "${MOUNTS[@]}"; do [ -d "$ABS/$m" ] && paths+=("$ABS/$m"); done
hub=$(grep -m1 '^HUB_DIR=' "$DIR/.env" 2>/dev/null | cut -d= -f2- || true)
[ -n "$hub" ] && [ -d "$hub/people/$n/inbox" ] && paths+=("$hub/people/$n/inbox")
[ ${#paths[@]} -gt 0 ] || { echo "no writable folders found under $DIR" >&2; exit 2; }
vols=(); args=(); i=0
for p in "${paths[@]}"; do vols+=(-v "$p:/m/$i"); args+=("/m/$i"); i=$((i + 1)); done
run_tool() {   # run_tool [extra docker args] -- tool args: nonroot_owners.py as root in a throwaway container, no network
  local extra=(); while [ "$1" != -- ]; do extra+=("$1"); shift; done; shift
  docker run --rm -i --network none --user 0:0 --entrypoint python3 -v "$PWD/ops/nonroot_owners.py:/tool.py:ro" "${vols[@]}" "${extra[@]}" "$IMG" -I /tool.py "$@"
}
echo "$NAME: ${#paths[@]} folder(s): ${paths[*]}"

if [ "$ACT" = on ]; then
  [ ! -e "$ABS/nonroot" ] || { echo "$NAME already has the marker: nothing to do (off first to redo)" >&2; exit 0; }
  if [ -n "$DRY" ]; then
    run_tool -- record "${args[@]}" > /dev/null
    echo "dry run: would record the owners above in $REC, give them to $AGENT and write $ABS/nonroot"; exit 0
  fi
  [ ! -e "$REC" ] || { echo "$REC exists from an earlier run: look at it first (off restores from it)" >&2; exit 2; }
  run_tool -- record "${args[@]}" > "$REC.tmp" && mv "$REC.tmp" "$REC" && chmod 600 "$REC"
  if ! run_tool -- give "$AGENT" "${args[@]}"; then
    echo "some entries could not be given to $AGENT (an NFS export that squashes root?): restoring the recorded owners" >&2
    run_tool -v "$REC:/rec:ro" -- restore /rec "${args[@]}" || true
    rm -f "$REC"; exit 1
  fi
  : > "$ABS/nonroot"
  case "$NAME" in guest:*) next="docker compose -p guest-$n -f guests/docker-compose.guest.yml -f guests/nonroot.override.yml --env-file $DIR/.env up -d";;
                  *) next="ops/recreate_hermes.sh $n";; esac
  echo "done: marker written. Next: $next, then ops/hardening_smoke.sh $( [ "${NAME#guest:}" != "$NAME" ] && echo "guest-$n" || echo "stack-$n-hermes")"
else
  [ -e "$REC" ] || { echo "no $REC: nothing recorded to put back" >&2; exit 2; }
  if [ -n "$DRY" ]; then echo "dry run: would restore the owners in $REC and remove $ABS/nonroot"; exit 0; fi
  rm -f "$ABS/nonroot"
  run_tool -v "$REC:/rec:ro" -- restore /rec "${args[@]}"
  mv "$REC" "$REC.used-$(date +%Y%m%d-%H%M%S)"
  echo "done: owners restored and marker removed. Recreate the stack so it runs as root again."
fi
