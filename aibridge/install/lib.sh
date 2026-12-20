# shellcheck shell=bash
# Shared helpers of the unattended installer (aibridge/install/INSTALL.md). Sourced by install.sh and by the role files.
#
# What a role file gets:
#   ANSWERS_FILE, DRY_RUN (0|1), INSTALL_DIR (this folder), REPO_ROOT (the folder that holds aibridge/), LOG_FILE, STATE_DIR
#   ans KEY [default]                       the value of an answers key
#   answers_allow "K1 K2 ..." "R1 R2 ..."   refuse unknown keys and missing required ones, naming the key
#   secret VALUE                            register a value that must never reach the screen or the log
#   step ID "what it does" check_fn apply_fn
#       check_fn: read-only, exit 0 = the effect is there (sets WHY="..." when it is not). apply_fn: makes it so; `fail "why"`.
#       A step whose check already passes is skipped. After apply_fn the check must pass, or the run stops.
#   run cmd...                              run a command with its output in the log as it comes (redacted); a failure shows the tail
#   PLAN_ONLY=1                             a dry run that cannot evaluate the checks: every further step is listed as "would run"
#   apt_repair, account_refuse, key_is_only, docker_start, arm_rollback: things both roles need
#   say "text" / note_ok "text" / note_skip "text" / note_todo "text" / summary
# A role file defines role_main; install.sh sources it and calls it.

LOG_FILE="${LOG_FILE:-/var/log/aibridge-install.log}"
STATE_DIR="${STATE_DIR:-/var/lib/aibridge-install}"
declare -A ANS=()
SECRETS=()
SUM_OK=(); SUM_SKIP=(); SUM_TODO=(); SUM_KNOW=()
STEP_ID=""; STEP_NAME=""; WHY=""
STEPS_DONE=0; STEPS_SKIPPED=0
PLAN_ONLY=0; RUN_TMP=""; EXIT_CMDS=(); APT_REPAIRED=0
INSTALL_RC=0            # a role sets this when the install is complete but something it was given does not work

# ---------- output ----------
redact() {   # stdin -> stdout: registered secrets and generated passwords never pass
  local line s
  while IFS= read -r line || [ -n "$line" ]; do
    for s in "${SECRETS[@]}"; do line="${line//"$s"/<redacted>}"; done
    if [[ $line =~ ^(.*[Pp]assword:[[:space:]]+)([^[:space:]]+)(.*)$ ]]; then
      line="${BASH_REMATCH[1]}<redacted>${BASH_REMATCH[3]}"
    fi
    printf '%s\n' "$line"
  done
}
log() {
  [ "${DRY_RUN:-0}" = 1 ] && return 0
  [ -w "$LOG_FILE" ] || return 0
  printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" | redact >> "$LOG_FILE"
}
say() { printf '%s\n' "$*" | redact; log "$*"; }
note_ok()   { SUM_OK+=("$*"); }
note_skip() { SUM_SKIP+=("$*"); }
note_todo() { SUM_TODO+=("$*"); }
note_know() { SUM_KNOW+=("$*"); }   # a limit of what was installed: nothing to do, but it must not be a surprise
secret() { [ "${#1}" -ge 6 ] && SECRETS+=("$1"); return 0; }

die() {   # die "reason": names the step, the reason and the log
  local where=""
  [ -n "$STEP_ID" ] && where=" in step $STEP_ID ($STEP_NAME)"
  { printf 'FAILED%s: %s\n' "$where" "$*"
    [ "${DRY_RUN:-0}" = 1 ] || [ ! -w "$LOG_FILE" ] || printf 'log: %s\n' "$LOG_FILE"; } | redact >&2
  log "FAILED$where: $*"
  exit 1
}
fail() { die "$*"; }

log_init() {
  [ "${DRY_RUN:-0}" = 1 ] && return 0
  mkdir -p "$STATE_DIR" && chmod 755 "$STATE_DIR"
  ( umask 077; touch "$LOG_FILE" ) && chmod 600 "$LOG_FILE"
}

run_log() {   # stdin -> the log, line by line while the command runs, so `tail -f` shows a long build moving
  if [ "${DRY_RUN:-0}" != 1 ] && [ -w "$LOG_FILE" ]; then redact >> "$LOG_FILE"; else cat > /dev/null; fi
}

run() {
  local rc=0 tmp
  log "\$ $*"
  tmp=$(mktemp); RUN_TMP=$tmp
  # in the background and waited for: a signal then reaches this shell at once (on_signal), not when the command ends
  { "$@" </dev/null 2>&1 | tee "$tmp" | run_log; } &
  wait "$!" || rc=$?
  if [ "$rc" != 0 ]; then
    echo "--- last lines of the command that failed ($1) ---" >&2
    tail -n 25 "$tmp" | redact >&2
    rm -f "$tmp"; RUN_TMP=""
    die "'$1' exited with $rc"
  fi
  rm -f "$tmp"; RUN_TMP=""
}

# ---------- leaving: nothing this run started may outlive it ----------
child_pids() {   # PID: its direct children
  local f line ppid
  for f in /proc/[0-9]*/stat; do
    { read -r line < "$f"; } 2>/dev/null || continue
    line=${line##*) }; read -r _ ppid _ <<<"$line"
    if [ "$ppid" = "$1" ]; then f=${f#/proc/}; echo "${f%/stat}"; fi
  done
}
kill_tree() {
  local c kids
  kids=$(child_pids "$1")          # listed first: they are re-parented once their parent is gone
  kill -TERM "$1" 2>/dev/null || true
  for c in $kids; do kill_tree "$c"; done
}
on_exit_add() { EXIT_CMDS+=("$1"); trap run_exit_cmds EXIT; }
run_exit_cmds() { local c; for c in "${EXIT_CMDS[@]}"; do eval "$c" || true; done; }
on_signal() {
  trap '' INT TERM HUP
  local p
  for p in $(child_pids "$$"); do kill_tree "$p"; done
  [ -z "$RUN_TMP" ] || rm -f "$RUN_TMP"
  log "stopped by a signal${STEP_ID:+ in step $STEP_ID}"
  printf 'stopped by a signal%s: what it had started was stopped too; run the same command again\n' "${STEP_ID:+ in step $STEP_ID}" >&2
  exit 143
}
lock_holders() {   # FILE: "PID (command)" of every process that still has it open (an install killed with -9 leaves some)
  local f pid cmd
  # one find, not one readlink per open file of the machine: on a busy one that took longer than the holder lived
  for f in $(find /proc/[0-9]*/fd -maxdepth 1 -lname "$1" 2>/dev/null || true); do
    pid=${f#/proc/}; pid=${pid%%/*}
    [ "$pid" != "$$" ] && [ "$pid" != "$BASHPID" ] || continue
    cmd=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | cut -c1-90)
    echo "PID $pid (${cmd% })"
  done | sort -u -k2,2n
}

# ---------- apt ----------
APT_HOLD_MARK="# aibridge/install holds service starts"
apt_hold_services() {   # POLICY-RC.D: a package does not start its daemon until apt_release_services
  [ ! -e "$1" ] || return 1
  printf '#!/bin/sh\n%s\nexit 101\n' "$APT_HOLD_MARK" > "$1"; chmod 755 "$1"
  on_exit_add "apt_release_services '$1'"
}
apt_release_services() { if grep -qxF "$APT_HOLD_MARK" "$1" 2>/dev/null; then rm -f "$1"; fi; }
apt_repair() {   # before the first apt command: a run that was killed while apt worked leaves dpkg refusing every later one
  [ "$APT_REPAIRED" = 0 ] || return 0
  APT_REPAIRED=1
  apt_release_services "${GPU_ROOT:-}/usr/sbin/policy-rc.d"
  run dpkg --configure -a
}

# ---------- accounts and keys ----------
account_refuse() {   # KEY NAME: an account that exists already must be an ordinary one, it gets the docker group
  local line uid shell min
  line=$(getent passwd "$2" 2>/dev/null) || return 0
  IFS=: read -r _ _ uid _ _ _ shell <<<"$line"
  [ -n "$uid" ] || return 0
  min=$(awk '$1 == "UID_MIN" {print $2}' /etc/login.defs 2>/dev/null || true)
  if [ "$uid" -lt "${min:-1000}" ] || [[ $shell == */nologin || $shell == */false ]]; then
    die "$1=$2 is a system account of this machine (uid $uid, shell $shell) and would get the docker group, which is root: name an ordinary account, or one that does not exist yet"
  fi
}
key_is_only() {   # FILE FINGERPRINT GNUPGHOME: the file holds exactly one primary key, and it is that one
  gpg --homedir "$3" --show-keys --with-colons "$1" 2>/dev/null \
    | awk -F: -v want="$2" '$1 == "pub" || $1 == "sec" {n++; first = 1} $1 == "fpr" && first {first = 0; got = $10}
                           END {exit !(n == 1 && got == want)}'
}

# ---------- answers: KEY=VALUE, parsed, never sourced ----------
answers_load() {
  local f="$1" line n=0 k v mode
  [ -n "$f" ] && [ -f "$f" ] && [ ! -L "$f" ] || die "answers file not found (or it is a link): ${f:-<none>}"
  mode=$(stat -c %a "$f")
  [ "$mode" = 600 ] || die "answers file must be mode 0600, it is 0$mode (chmod 600 $f)"
  ANS=()
  while IFS= read -r line || [ -n "$line" ]; do
    n=$((n + 1)); line="${line%$'\r'}"
    [[ $line =~ ^[[:space:]]*(#.*)?$ ]] && continue
    # the line itself is never printed: it may hold a secret
    [[ $line =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]] || die "answers file line $n is not KEY=VALUE"
    k="${BASH_REMATCH[1]}"; v="${BASH_REMATCH[2]}"
    v="${v#"${v%%[![:space:]]*}"}"; v="${v%"${v##*[![:space:]]}"}"
    if [[ $v =~ ^\"(.*)\"$ ]] || [[ $v =~ ^\'(.*)\'$ ]]; then v="${BASH_REMATCH[1]}"; fi
    [ -z "${ANS[$k]+x}" ] || die "answers file sets $k twice"
    ANS[$k]="$v"
  done < "$f"
}
ans() { local v="${ANS[$1]:-}"; printf '%s' "${v:-${2:-}}"; }
answers_allow() {
  local k allowed=" $1 " r
  for k in "${!ANS[@]}"; do
    [[ $allowed == *" $k "* ]] || die "unknown key in the answers file: $k"
  done
  for r in ${2:-}; do
    [ -n "${ANS[$r]:-}" ] || die "missing required key in the answers file: $r"
  done
}

# ---------- steps ----------
on_error() {
  local rc=$? cmd=$BASH_COMMAND line=${BASH_LINENO[0]}
  [ "$BASH_SUBSHELL" = 0 ] || exit "$rc"     # the parent reports it once
  die "command failed with $rc (line $line): $cmd"
}

step() {
  local id="$1" name="$2" check="$3" apply="$4"
  STEP_ID="$id"; STEP_NAME="$name"; WHY=""
  if [ "$PLAN_ONLY" = 1 ]; then
    say "[$id] $name: would run"
  elif "$check"; then
    say "[$id] $name: already done"
    STEPS_SKIPPED=$((STEPS_SKIPPED + 1))
  elif [ "${DRY_RUN:-0}" = 1 ]; then
    say "[$id] $name: would run${WHY:+ ($WHY)}"
  else
    say "[$id] $name ..."
    "$apply"
    WHY=""
    "$check" || die "the step ran but its check does not pass: ${WHY:-no detail}"
    say "[$id] $name: done"
    STEPS_DONE=$((STEPS_DONE + 1))
  fi
  STEP_ID=""; STEP_NAME=""
}

# ---------- automatic rollback ----------
arm_rollback() {   # arm_rollback UNIT SCRIPT: the script runs by itself unless disarm_rollback UNIT comes in time
  local unit="$1" script="$2" secs="${FW_ROLLBACK_S:-120}"
  chmod 700 "$script"
  systemctl stop "$unit.timer" 2>/dev/null || true
  systemctl reset-failed "$unit.service" 2>/dev/null || true
  run systemd-run --quiet --unit="$unit" --on-active="$secs" --timer-property=AccuracySec=1s /bin/bash "$script"
  systemctl is-active --quiet "$unit.timer" || fail "could not arm the automatic rollback: not making the change"
}
disarm_rollback() {
  run systemctl stop "$1.timer"
  if systemctl is-active --quiet "$1.timer"; then fail "the rollback timer $1 is still armed"; fi
}

# ---------- Docker: ranges that cover nothing the machine talks to, and a start with a way back ----------
helper() { python3 -I -B "$INSTALL_DIR/server_helper.py" "$@"; }
DOCKER_WAS_ACTIVE=0; DOCKER_WAS_ENABLED=0; DOCKER_HAD_BRIDGE=0
docker_note_state() {   # before anything is installed: what a rollback may take away, and nothing more
  DOCKER_WAS_ACTIVE=0; DOCKER_WAS_ENABLED=0; DOCKER_HAD_BRIDGE=0
  command -v docker >/dev/null 2>&1 || return 0
  if systemctl is-active --quiet docker 2>/dev/null; then DOCKER_WAS_ACTIVE=1; fi
  if systemctl is-enabled --quiet docker 2>/dev/null; then DOCKER_WAS_ENABLED=1; fi
  if ip link show docker0 >/dev/null 2>&1; then DOCKER_HAD_BRIDGE=1; fi
}
docker_start() {   # PEERS: start the daemon; if it takes over an SSH client's address, it is stopped again
  local out peers="$1" script="$STATE_DIR/docker-rollback.sh"
  # a daemon that was already running is never stopped by this installer: enabling it changes no network
  if [ "$DOCKER_WAS_ACTIVE" = 1 ]; then run systemctl enable docker; return 0; fi
  { echo '#!/bin/bash'
    echo '# written by aibridge/install: undoes the start of Docker if it cut the machine off and the installer could not confirm'
    if [ "$DOCKER_WAS_ENABLED" = 1 ]; then echo 'systemctl stop docker.socket docker.service'
    else echo 'systemctl disable --now docker.socket docker.service'; fi
    [ "$DOCKER_HAD_BRIDGE" = 1 ] || echo 'ip link delete docker0'
  } > "$script"
  arm_rollback aibridge-docker-rollback "$script"
  run systemctl enable --now docker
  sleep 3
  if ! out=$(helper peers-ok "$peers" 2>&1); then
    bash "$script" >>"$LOG_FILE" 2>&1 || true
    disarm_rollback aibridge-docker-rollback
    fail "starting Docker would cut this machine off ($out); Docker was stopped again. Change bip and default-address-pools in /etc/docker/daemon.json"
  fi
  disarm_rollback aibridge-docker-rollback
}

summary() {
  local x
  say ""
  say "==== summary ===="
  if [ "${DRY_RUN:-0}" = 1 ]; then say "dry run: nothing was changed"; return 0; fi
  say "steps run: $STEPS_DONE, already done: $STEPS_SKIPPED"
  say "Verified working:";      for x in "${SUM_OK[@]}"; do say "  - $x"; done
  [ "${#SUM_SKIP[@]}" = 0 ] || { say "Skipped:"; for x in "${SUM_SKIP[@]}"; do say "  - $x"; done; }
  [ "${#SUM_TODO[@]}" = 0 ] || { say "Still to do by hand:"; for x in "${SUM_TODO[@]}"; do say "  - $x"; done; }
  [ "${#SUM_KNOW[@]}" = 0 ] || { say "Good to know:"; for x in "${SUM_KNOW[@]}"; do say "  - $x"; done; }
  say "log: $LOG_FILE"
}
