#!/bin/bash
# Unattended install of bridgeai on a clean Debian 13, from a file of values. No questions. See INSTALL.md (same folder).
#   install.sh --answers FILE [--dry-run]        run as root on the target, from a copy of the repository
# ROLE=server (the machine that runs the assistant) or ROLE=gpu (a GPU machine) in the answers file picks the role file.
# Safe to run again: a finished step is checked and skipped.
# Exit: 0 done; 1 a step failed; 2 usage; 3 (ROLE=gpu) reboot and run again; 4 (ROLE=server) installed, but Telegram rejects the bot token.
set -Eeuo pipefail
umask 022

usage() { echo "usage: install.sh --answers FILE [--dry-run]" >&2; exit 2; }
ANSWERS_FILE=""; DRY_RUN=0
ORIG_ARGS=("$@")
while [ $# -gt 0 ]; do
  case "$1" in
    --answers) [ $# -ge 2 ] || usage; ANSWERS_FILE="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done
[ -n "$ANSWERS_FILE" ] || usage

INSTALL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$INSTALL_DIR/../.." && pwd)"
[[ $ANSWERS_FILE == /* ]] || ANSWERS_FILE="$PWD/$ANSWERS_FILE"
export ANSWERS_FILE DRY_RUN INSTALL_DIR REPO_ROOT
# nothing run as root may load code from the folder the installer was started in (a planted json.py, say)
cd /
# shellcheck source=lib.sh
. "$INSTALL_DIR/lib.sh"
trap on_error ERR

[ "$DRY_RUN" = 1 ] || [ "$(id -u)" = 0 ] || die "run it as root"
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
# a real run (root) always uses the system's directories; the selftest, never root, keeps its PATH of fake system commands
if [ "$(id -u)" = 0 ] || [ -z "${AIBRIDGE_TEST_PATH:-}" ]; then
  export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
else
  export PATH="$AIBRIDGE_TEST_PATH"
fi

answers_load "$ANSWERS_FILE"
# the filled file holds secrets: inside a copied folder it would end up in the service account's code (or in a commit)
answers_real=$(readlink -f "$ANSWERS_FILE")
for part in aibridge stt gpu-host llm tts; do
  case "$answers_real" in
    "$(readlink -f "$REPO_ROOT")/$part"/*) die "keep the answers file outside the code folders (not under $REPO_ROOT/$part): for example ~/aibridge-answers" ;;
  esac
done
ROLE="$(ans ROLE)"
case "$ROLE" in
  server|gpu) ;;
  "") die "missing required key in the answers file: ROLE" ;;
  *) die "ROLE must be server or gpu" ;;
esac
ROLE_FILE="$INSTALL_DIR/role_$ROLE.sh"
[ -f "$ROLE_FILE" ] || die "no role file for ROLE=$ROLE: $ROLE_FILE"

if [ "$DRY_RUN" = 0 ]; then
  # one installer at a time (the commands it starts inherit the lock: after kill -9 they keep it until they end)
  exec 8>/run/aibridge-install.lock
  if ! flock -n 8; then
    exec 8>&-
    holders=$(lock_holders /run/aibridge-install.lock | tr '\n' ' ')
    die "another install is running on this machine, or commands a killed run left behind are still working: ${holders:-holder not found}. Wait for them to end (or stop them with kill), then run again"
  fi
  trap on_signal INT TERM HUP
  log_init
  log "install.sh: role $ROLE"
fi

# shellcheck source=/dev/null
. "$ROLE_FILE" "${ORIG_ARGS[@]}"
declare -F role_main >/dev/null || die "$ROLE_FILE does not define role_main"
role_main
summary
exit "$INSTALL_RC"
