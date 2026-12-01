#!/bin/bash
# Least privilege (S7, SEC-POL-16), one stack at a time: the agent's container runs as the unprivileged uid 10001 instead of root.
# Run on the Docker host from ~/aibridge; nothing here needs sudo (the owners are changed from a throwaway container).
#
#   ops/stack_nonroot.sh status                       every stack and guest: marker or not, and the uid its agent runs as now
#   ops/stack_nonroot.sh on  NAME [--dry-run]         NAME: a person stack (stacks/NAME), hernik (the main stack) or guest:NAME
#   ops/stack_nonroot.sh off NAME [--dry-run]
#
# on: holds the stack from the waker, stops its container, records the owner of every entry of its writable folders (persist, workdir,
#     videos, web-outputs, telegram-outbox, the hub inbox) in <stack folder>/.owners-before-nonroot, gives them to 10001:10001, writes the
#     marker <stack folder>/nonroot (ops/recreate_hermes.sh, provision_stack.sh, stack_voice.sh, stack_tgapi.py, provision_guest.sh and
#     the pipeline's guest steps then add the nonroot override) and recreates it. Then `ops/hardening_smoke.sh <container>`.
# off: the same way back: stop, the recorded owners (what the agent made meanwhile goes to root), no marker, recreate as root.
# Shared group (B28): the host account and the always-on VM's workers write in workdir and the other folders too. With STACK_SHARED_GID=<gid>
# in the stack's .env (a group made only for this, with the host account and the VM's worker user in it: never the host account's own
# group, whose files include the waker's code), those folders become 10001:<gid>, setgid, group rw; the nonroot override then adds that
# group to the agent and AGENT_UMASK (007) so what the agent makes is group-writable too. Without it, as before (owner only).
# The record keeps each entry's mode as well, so `off` puts modes back too.
# hernik (the main stack: ~/aibridge itself is its folder, docker-compose.yml its compose file, ~/aibridge/.env its .env): the same steps on its
# folders (hermes-config is its persist; user1-workdir, hermes-videos, web-outputs, telegram-outbox, the hub inbox) plus its resolve-host
# key files (hermes-ssh-keys/id_ed25519, id_ed25519_mcp: mounted read-only, ssh needs them the agent's and 0600, so they are private like
# persist). The marker is ~/aibridge/nonroot, the record ~/aibridge/.owners-before-nonroot; ops/recreate_hermes.sh hernik then adds
# stacks/nonroot.hernik.override.yml.
# Both: the stack's nginx (web) is recreated too (ops/recreate_hermes.sh NAME --web), so the override's DAC_READ_SEARCH reaches it, and a person
# stack's SFTP account follows (ops/stack_sftp.py follow: the agent's uid, the shared group, umask 007; root again on `off`).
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
  [ -f .env ] && printf '%-16s marker=%-3s runs as uid %s\n' hernik "$([ -e nonroot ] && echo yes || echo no)" "$(agent_uid aibridge-hermes-agent)"
  for d in stacks/*/ guests/*/; do
    d=${d%/}; [ -f "$d/.env" ] || continue
    n=${d#*/}; case "$d" in guests/*) c="guest-$n"; label="guest:$n";; *) c="stack-$n-hermes"; label=$n;; esac
    printf '%-16s marker=%-3s runs as uid %s\n' "$label" "$([ -e "$d/nonroot" ] && echo yes || echo no)" "$(agent_uid "$c")"
  done
  exit 0
fi
[[ "$ACT" =~ ^(on|off)$ ]] || usage
KEYS=()   # single files, private to the agent (hernik's resolve-host keys)
case "$NAME" in
  guest:*) n=${NAME#guest:}; DIR="guests/$n"; MOUNTS=(persist workdir videos); PERSIST=persist ;;
  hernik) n=hernik; DIR=.; MOUNTS=(hermes-config user1-workdir hermes-videos web-outputs telegram-outbox); PERSIST=hermes-config
          KEYS=(hermes-ssh-keys/id_ed25519 hermes-ssh-keys/id_ed25519_mcp) ;;
  *) n=$NAME; DIR="stacks/$n"; MOUNTS=(persist workdir videos web-outputs telegram-outbox); PERSIST=persist ;;
esac
[[ "$n" =~ ^[a-z][a-z0-9-]{0,30}$ ]] || { echo "not a stack name: '$NAME'" >&2; exit 2; }
[ "$DIR" = . ] || [ "$n" != hernik ] || { echo "hernik is the main stack: use the name hernik alone" >&2; exit 2; }
[ -f "$DIR/.env" ] || { echo "no stack or guest at $DIR" >&2; exit 2; }
if [ "$DIR" = . ]; then ABS="$PWD"; else ABS="$PWD/$DIR"; fi
REC="$ABS/.owners-before-nonroot"
paths=(); for m in "${MOUNTS[@]}"; do [ -d "$ABS/$m" ] && paths+=("$ABS/$m"); done
for k in "${KEYS[@]}"; do [ -f "$ABS/$k" ] && [ ! -L "$ABS/$k" ] && paths+=("$ABS/$k"); done
hub=$(grep -m1 '^HUB_DIR=' "$DIR/.env" 2>/dev/null | cut -d= -f2- || true)
[ -n "$hub" ] && [ -d "$hub/people/$n/inbox" ] && paths+=("$hub/people/$n/inbox")
[ ${#paths[@]} -gt 0 ] || { echo "no writable folders found under $DIR" >&2; exit 2; }
# The record names entries by the position of their folder in this list, so `off` must use the list `on` recorded ($REC.paths), not one made
# again now: a folder or key file that appeared or went away in between (docker makes a missing bind folder; HUB_DIR set later) would shift
# the positions and put the owners and modes of one folder onto another. A record from before this list existed: the list made now, as before.
if [ "$ACT" = off ] && [ -f "$REC.paths" ]; then
  mapfile -d '' recp < "$REC.paths"
  for p in "${recp[@]}"; do [ -e "$p" ] && [ ! -L "$p" ] || { echo "$p was recorded at 'on' and is gone (or a link) now: put it back first" >&2; exit 2; }; done
  [ "${recp[*]}" = "${paths[*]}" ] || echo "note: the folders differ from the ones at 'on'; restoring the recorded ones: ${recp[*]}" >&2
  paths=("${recp[@]}")
fi
vols=(); args=(); i=0
for p in "${paths[@]}"; do vols+=(-v "$p:/m/$i"); args+=("/m/$i"); i=$((i + 1)); done
run_tool() {   # run_tool [extra docker args] -- tool args: nonroot_owners.py as root in a throwaway container, no network
  local extra=(); while [ "$1" != -- ]; do extra+=("$1"); shift; done; shift
  docker run --rm -i --network none --user 0:0 --entrypoint python3 -v "$PWD/ops/nonroot_owners.py:/tool.py:ro" "${vols[@]}" "${extra[@]}" "$IMG" -I /tool.py "$@"
}
echo "$NAME: ${#paths[@]} folder(s): ${paths[*]}"

case "$NAME" in guest:*) C="guest-$n";; hernik) C=aibridge-hermes-agent;; *) C="stack-$n-hermes";; esac
# The container must be stopped before the owners change: a running one, still root, writes its state back to /hermes-persist on its
# way down (SIGTERM flush) as NEW root-owned files the agent then cannot read (guest 29/11: .env, config.yaml, state.db). A person stack
# is held while this runs (ops/wake/<name>.hold, plus its recreate lock) so the waker does not start it in between; a message that
# arrives meanwhile waits for the recreate like during any update.
LOCKFD=
hold_on() {
  case "$NAME" in guest:*) return 0;; esac
  mkdir -p ops/wake; : > "ops/wake/$n.hold"
  exec 8>"ops/wake/$n.recreate.lock"; flock -w 120 8 || { rm -f "ops/wake/$n.hold"; echo "$n is being recreated by someone else: try again later" >&2; exit 3; }; LOCKFD=8
}
hold_off() { [ -n "$LOCKFD" ] && { flock -u 8; exec 8>&-; LOCKFD=; }; rm -f "ops/wake/$n.hold"; }
stop_it() {
  if [ "$(docker inspect -f '{{.State.Running}}' "$C" 2>/dev/null)" = true ]; then
    echo "stopping $C first (it saves its state on the way down; up to 60 s)"; docker stop -t 60 "$C" >/dev/null
  fi
}
recreate_it() {   # with the marker in place (on) or gone (off), so the right override is used
  case "$NAME" in
    guest:*) local f=(-f guests/docker-compose.guest.yml); [ -f "$DIR/image.override.yml" ] && f+=(-f "$DIR/image.override.yml")
             [ -e "$ABS/nonroot" ] && f+=(-f guests/nonroot.override.yml)
             [ -e "$ABS/credproxy/credproxy.env" ] && f+=(-f guests/credproxy.override.yml)
             docker compose -p "guest-$n" "${f[@]}" --env-file "$DIR/.env" up -d 2>&1 | tail -1 ;;
    *) hold_off; ops/recreate_hermes.sh "$n" 2>&1 | tail -3
       # nginx gets (on) or loses (off) the override's DAC_READ_SEARCH; a failure here leaves the agent done and says what to rerun
       ops/recreate_hermes.sh "$n" --web 2>&1 | tail -2 || echo "WARN: $n's nginx was not recreated: ops/recreate_hermes.sh $n --web" >&2
       # the person's SFTP account (if any) becomes the agent's uid with the shared group and umask 007, or root again (same folders, port)
       if [ "$n" != hernik ] && [ -f "$DIR/sftp/docker-compose.yml" ]; then
         AIBRIDGE_ROOT="$PWD" python3 ops/stack_sftp.py follow "$n" 2>&1 | tail -2 \
           || echo "WARN: $n's SFTP account did not follow: python3 ops/stack_sftp.py follow $n" >&2
       fi ;;
  esac
}

if [ "$ACT" = on ]; then
  [ ! -e "$ABS/nonroot" ] || { echo "$NAME already has the marker: nothing to do (off first to redo)" >&2; exit 0; }
  if [ -n "$DRY" ]; then
    run_tool -- record "${args[@]}" > /dev/null
    echo "dry run: would stop $C, record the owners above in $REC, give them to $AGENT, write $ABS/nonroot and recreate it"; exit 0
  fi
  [ ! -e "$REC" ] || { echo "$REC exists from an earlier run: look at it first (off restores from it)" >&2; exit 2; }
  hold_on; trap hold_off EXIT; stop_it
  run_tool -- record "${args[@]}" > "$REC.tmp" && mv "$REC.tmp" "$REC" && chmod 600 "$REC"
  printf '%s\0' "${paths[@]}" > "$REC.paths" && chmod 600 "$REC.paths"   # the folders the record's positions refer to (off uses them)
  # S7 shared group (B28): with STACK_SHARED_GID in the stack's .env, every folder but persist is shared with the host's writers (the host
  # account, the always-on VM's workers): owner 10001, group STACK_SHARED_GID, setgid folders, group rw. persist (keys) stays private, and
  # so do hernik's key files.
  sgid=$(grep -m1 '^STACK_SHARED_GID=' "$DIR/.env" 2>/dev/null | cut -d= -f2- | tr -dc 0-9)
  if [ -n "$sgid" ]; then
    shared=""
    for i in "${!paths[@]}"; do
      private=; [ "${paths[$i]}" = "$ABS/$PERSIST" ] && private=1
      for k in "${KEYS[@]}"; do [ "${paths[$i]}" = "$ABS/$k" ] && private=1; done
      [ -n "$private" ] || shared="$shared${shared:+,}$i"
    done
    give=(give-shared "$AGENT" "$sgid" "$shared"); echo "shared with group $sgid: every folder but $PERSIST${KEYS[*]:+ (and the key files)}"
  else
    give=(give "$AGENT")
  fi
  if ! run_tool -- "${give[@]}" "${args[@]}"; then
    echo "some entries could not be given to $AGENT (an NFS export that squashes root?): restoring the recorded owners" >&2
    run_tool -v "$REC:/rec:ro" -- restore /rec "${args[@]}" || true
    rm -f "$REC" "$REC.paths"; exit 1
  fi
  : > "$ABS/nonroot"
  recreate_it
  echo "done: $C recreated as $AGENT. Next: ops/hardening_smoke.sh $C (a stack that was asleep stays asleep: wake it first)"
else
  [ -e "$REC" ] || { echo "no $REC: nothing recorded to put back" >&2; exit 2; }
  if [ -n "$DRY" ]; then echo "dry run: would stop $C, restore the owners in $REC, remove $ABS/nonroot and recreate it"; exit 0; fi
  hold_on; trap hold_off EXIT; stop_it
  rm -f "$ABS/nonroot"
  run_tool -v "$REC:/rec:ro" -- restore /rec "${args[@]}"
  used="$(date +%Y%m%d-%H%M%S)"; mv "$REC" "$REC.used-$used"; [ ! -f "$REC.paths" ] || mv "$REC.paths" "$REC.paths.used-$used"
  recreate_it
  echo "done: owners restored, marker removed, $C recreated as root."
fi
