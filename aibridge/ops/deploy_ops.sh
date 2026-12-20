#!/bin/bash
# Bring the Docker host's ~/aibridge/ops (and workers/safefs.py and the shared compose files in stacks/ and guests/) in line with the repo and install the user timers. Run on the operator's
# machine from the repo. Nothing here needs sudo.
#
#   AIBRIDGE_HOST=user@host ops/deploy_ops.sh            list what differs on the VM (files and user units); changes nothing
#   AIBRIDGE_HOST=user@host ops/deploy_ops.sh --apply    copy the differing files, install changed units, enable the timers
# Nothing is removed on the VM, with one exception: files under locales/ that this checkout no longer has (listed; kept in the backup).
#
# Why: ops/ scripts reached the VM by hand-picked scp lists (redeploy_router.sh, NEW_PERSON_STACK.md step 2), so the VM
# drifted from the repo and provider-status.timer was never installed. Only files tracked by git are sent (`git ls-files
# ops`), so private files (gateways.json, ops.env, wake/stacks.json, hostcare.json, projects.json) are never touched.
# Units: the TRACKED ops/*.service, ops/*.timer, ops/wake/aibridge-waker.service and ops/scan/*.service|timer (same `git
# ls-files` list as the files, so a unit and its script always travel together; untracked files under ops/scan are
# reported and skipped) except the desktop's project-publish.*, the units the host masked or lists in ops/host-skip-units, and the build machine's registry-gc.* (the image registry lives on the
# operator's PC; a copy on the Docker host fails at every run, there is no registry_gc.py there). A changed unit is copied and
# daemon-reload runs; timers are
# enabled and started, except the ones named in the host's own ops/host-managed-timers (one unit per line, git-ignored: a Docker host
# that runs its maintenance in its awake window before suspending keeps those timers disabled there, and a deploy must not
# switch them back on); services are never started or restarted here (the waker serves live wakes: restart it yourself when
# it sleeps, `systemctl --user restart aibridge-waker`; the scan service is enabled by the operator after `scanner.py
# --update --init`, and restarted with `systemctl --user restart aibridge-scan` when no scan is running).
set -uo pipefail
cd "$(dirname "$0")/.."
HOST="${AIBRIDGE_HOST:?set AIBRIDGE_HOST=user@host of the Docker host (kept out of the repo)}"
APPLY=; [ "${1:-}" = --apply ] && APPLY=1

# Plus the shared compose files of stacks/ and guests/ (docker-compose.*.yml and the *.override.yml that ops/recreate_hermes.sh,
# provision_*.sh and stack_nonroot.sh add): git tracks only those there, each person's folder (.env, keys, data) is not in git and never
# sent. A changed one takes effect at a stack's next recreate.
# The waker writes to people in their language: aibridge_lang.py and its packs (locales/) travel with ops/ (ops/wake/wake_lang.py reads them).
# ops/tareas_setup.py touches a person's .env only through workers/safefs.py, so that file travels with ops/ too.
mapfile -t FILES < <(git ls-files ops stacks guests aibridge_lang.py locales workers/safefs.py | grep -v -e '__pycache__' -e '\.pyc$')
# Run on the VM with the list of changed paths on stdin: tar the ones that exist there into $KEEP (0600)
KEEP_SH='cd ~/aibridge && mkdir -p "$(dirname "$KEEP")" && ex=() && while read -r f; do [ -e "$f" ] && ex+=("$f"); done
  if [ ${#ex[@]} -gt 0 ]; then (umask 077; tar czf "$KEEP" "${ex[@]}") || exit 1; fi; echo "  previous versions kept in $KEEP"'
mapfile -t UNITS < <(printf '%s\n' "${FILES[@]}" | grep -E '^ops/(wake/aibridge-waker|scan/[^/]+|[^/]+)\.(service|timer)$' | grep -v -e 'project-publish' -e 'registry-gc')
untracked_scan="$(git status --porcelain -- ops/scan | grep '^??' || true)"   # `git ls-files` does not list these: they would be silently left out
[ -n "$untracked_scan" ] && { echo "warning: untracked files under ops/scan are NOT deployed (git add them first):" >&2; printf '%s\n' "$untracked_scan" | sed 's/^/  /' >&2; }

# sha256 of each file here and on the VM; the VM side reads the same relative paths (missing -> "-")
here="$(sha256sum "${FILES[@]}" | awk '{print $2" "$1}' | sort)"
there="$(printf '%s\n' "${FILES[@]}" | ssh "$HOST" 'cd ~/aibridge && while read -r f; do
  if [ -f "$f" ]; then printf "%s %s\n" "$f" "$(sha256sum < "$f" | cut -d" " -f1)"; else printf "%s -\n" "$f"; fi; done' | sort)"
mapfile -t CHANGED < <(join -a1 <(echo "$here") <(echo "$there") | awk '$2 != $3 {print $1}')
units_there="$(ssh "$HOST" 'cd ~/.config/systemd/user 2>/dev/null && for f in *.service *.timer; do printf "%s %s\n" "$f" "$(sha256sum < "$f" | cut -d" " -f1)"; done' | sort)"
# Units the host does not want: the ones masked there (a link to /dev/null: for example zabbix-hook and gpu-watch when they run on the always-on
# host and are masked on the Docker host on purpose) and the ones in its git-ignored ops/host-skip-units (one unit name per line, # comments).
# They are neither copied nor enabled; without this, --apply tried to install them again at every run.
skip_units="$(ssh "$HOST" 'cd ~/.config/systemd/user 2>/dev/null && find . -maxdepth 1 -type l -lname /dev/null -printf "%f\n";
  [ -f ~/aibridge/ops/host-skip-units ] && grep -v "^[[:space:]]*#" ~/aibridge/ops/host-skip-units | tr -d " \t"' | grep . | sort -u)"
if [ -n "$skip_units" ]; then
  mapfile -t UNITS < <(for u in "${UNITS[@]}"; do grep -qxF "$(basename "$u")" <<<"$skip_units" || echo "$u"; done)
  echo "units the host skips (masked there or in ops/host-skip-units): $(echo $skip_units)"
fi
mapfile -t UNIT_CHANGED < <(for u in "${UNITS[@]}"; do
  b=$(basename "$u"); h=$(sha256sum < "$u" | cut -d' ' -f1)
  grep -qx "$b $h" <<<"$units_there" || echo "$u"; done)

# A language or a file removed from the repository stays on the VM (the copy only adds), and every file of a language's folder is read there:
# locales/ on the VM is a copy of the repository's, so what this checkout's locales/ no longer has is removed (kept first, like the changed files).
# The folder, not `git ls-files`: a pack of the operator's own that is not committed is there (redeploy_router.sh ships it) and is not removed.
STALE=()
mapfile -t PACKS < <(find -L locales -type f 2>/dev/null)
# Both lists are sorted in C order and comm reads them in C order too: in another locale it lost its place and listed files that
# the checkout has, which --apply then removed.
if [ ${#PACKS[@]} -gt 0 ]; then   # a checkout with no packs removes none
  mapfile -t STALE < <(LC_ALL=C comm -13 <(printf '%s\n' "${PACKS[@]}" | LC_ALL=C sort) \
    <(ssh "$HOST" 'cd ~/aibridge 2>/dev/null && [ -d locales ] && find locales -type f ! -name "*.pyc" ! -path "*/__pycache__/*" | LC_ALL=C sort'))
fi
echo "ops files that differ on the VM: ${#CHANGED[@]}"; printf '  %s\n' "${CHANGED[@]}"
[ ${#STALE[@]} -eq 0 ] || { echo "language files on the VM that the repository no longer has: ${#STALE[@]}"; printf '  %s\n' "${STALE[@]}"; }
echo "user units that differ or are missing: ${#UNIT_CHANGED[@]}"; printf '  %s\n' "${UNIT_CHANGED[@]}"
if [ -z "$APPLY" ]; then echo; echo "nothing changed (dry run): rerun with --apply"; exit 0; fi

# Review finding: a broken waker.py copied here stays latent until the next restart or reboot, and then wake-on-message
# stops for every person at once. Nothing is copied unless every changed .py compiles and the offline selftests pass.
mapfile -t CHANGED_PY < <(printf '%s\n' "${CHANGED[@]}" | grep '\.py$')
if [ ${#CHANGED_PY[@]} -gt 0 ]; then
  # compile() in memory: py_compile with cfile=/dev/null is refused by Python 3.13 (non-regular file), and no .pyc is wanted
  python3 -I -c 'import sys
for f in sys.argv[1:]:
    compile(open(f, "rb").read(), f, "exec")' "${CHANGED_PY[@]}" || { echo "a changed .py does not compile: nothing copied" >&2; exit 1; }
fi
ops/run_selftests.sh >/dev/null || { echo "a selftest failed (ops/run_selftests.sh -v shows which): nothing copied" >&2; exit 1; }

if [ ${#CHANGED[@]} -gt 0 ] || [ ${#STALE[@]} -gt 0 ]; then
  # the VM's current versions first, in case one was edited there on purpose (all 48 were older copies)
  keep="backups/keep/ops-before-deploy-$(date +%Y%m%d-%H%M).tar.gz"
  printf '%s\n' "${CHANGED[@]}" "${STALE[@]}" | ssh "$HOST" "KEEP=\$HOME/$keep bash -c $(printf %q "$KEEP_SH")" \
    || { echo "could not keep the previous versions: nothing copied" >&2; exit 1; }
fi
if [ ${#CHANGED[@]} -gt 0 ]; then
  tar czf - "${CHANGED[@]}" | ssh "$HOST" 'cd ~/aibridge && tar xzf - && echo "  copied"' || { echo "copy failed" >&2; exit 1; }
fi
if [ ${#STALE[@]} -gt 0 ]; then
  printf '%s\n' "${STALE[@]}" | ssh "$HOST" 'cd ~/aibridge && while IFS= read -r f; do rm -f -- "$f"; done && find locales -mindepth 1 -type d -empty -delete && echo "  old language files removed"' \
    || { echo "removing the old language files failed" >&2; exit 1; }
fi
if [ ${#UNIT_CHANGED[@]} -gt 0 ]; then
  tar czf - "${UNIT_CHANGED[@]}" | ssh "$HOST" 'd=$(mktemp -d) && tar xzf - -C "$d" && mkdir -p ~/.config/systemd/user &&
    find "$d" -type f \( -name "*.service" -o -name "*.timer" \) -exec cp {} ~/.config/systemd/user/ \; && rm -rf "$d" && echo "  units copied"' \
    || { echo "unit copy failed" >&2; exit 1; }
fi
timers="$(printf '%s\n' "${UNITS[@]}" | grep '\.timer$' | xargs -n1 basename | tr '\n' ' ')"
ssh "$HOST" "export XDG_RUNTIME_DIR=\${XDG_RUNTIME_DIR:-/run/user/\$(id -u)}; systemctl --user daemon-reload &&
  for t in $timers; do
    if [ -f ~/aibridge/ops/host-managed-timers ] && grep -qx \"\$t\" ~/aibridge/ops/host-managed-timers; then echo \"  \$t: run by the host itself (ops/host-managed-timers), left as it is\"; continue; fi
    systemctl --user is-enabled \$t >/dev/null 2>&1 || { systemctl --user enable --now \$t && echo \"  enabled \$t\"; }; done;
  systemctl --user list-timers --no-pager | head -20; systemctl --user --failed --no-pager | head -5" || { echo "systemctl step failed" >&2; exit 1; }
printf '%s\n' "${UNIT_CHANGED[@]}" | grep -q aibridge-waker && echo "note: aibridge-waker.service changed: restart it when no stack is waking"
printf '%s\n' "${CHANGED[@]}" "${STALE[@]}" | grep -E '^ops/(wake|lib)/[^/]+\.py$|^aibridge_lang\.py$|^locales/' >/dev/null \
  && echo "note: the waker's code changed (ops/wake, ops/lib, aibridge_lang.py or locales): it runs the old code until restarted; restart it when no stack is waking (systemctl --user restart aibridge-waker); after_batch checks waker_code"
printf '%s\n' "${CHANGED[@]}" "${UNIT_CHANGED[@]}" | grep -qxF -e ops/scan/scanner.py -e ops/scan/aibridge-scan.service \
  && echo "note: ops/scan/scanner.py or aibridge-scan.service changed: restart it when no scan is running (systemctl --user restart aibridge-scan)"
echo "done"
