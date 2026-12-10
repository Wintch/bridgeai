#!/usr/bin/env bash
# The root steps for the GPU host's MCP account (resolve_mcp/README.md "Service account"). Run by the operator with sudo ON THE GPU
# HOST. Prints every action by default (dry run, works without root); --apply does them. Idempotent: what is already right is
# reported as "ok" and left alone; what exists with OTHER settings is refused, never changed behind the operator's back.
#
#   sudo gpu-host/resolve_mcp/setup_resolve_mcp_user.sh --mcp-key mcp.pub --shell-key shell.pub \
#        --host-env /home/<admin>/bridgeai/gpu-host/host.env [--admin <admin>] [--from <docker-host-address>] \
#        [--resolve-config-from /home/<admin>] [--uid 2901] [--user resolve-mcp] [--base /srv/bridgeai/resolve-mcp] [--apply]
#
# What it sets up:
#   * account USER (uid = gid = UID, home /home/USER, shell /bin/bash, password locked), in NO privileged group (sudo, docker,
#     adm, ...) and with no sudo rule: an existing account with other settings is a refusal
#   * /home/USER/.ssh 0750 root:USER and authorized_keys 0640 root:USER (the account reads, cannot edit), two lines rebuilt from
#     the two public keys (type + base64 only; their comments and options are dropped):
#       restrict[,from="..."],command="BASE/gpu-host/mcp_dispatch.sh" <mcp key> bridgeai-resolve-mcp
#       restrict[,from="..."] <shell key> bridgeai-resolve-shell
#     the MCP key runs the dispatcher and nothing else; the shell key has no pty and no forwarding (the skills copy files to ~/input
#     and read ~/output with scp, and run short read-only commands)
#   * the account's writable places: ~/input, ~/output, ~/Videos (Resolve renders only under a Media Storage root, the skill uses
#     ~/Videos), ~/.local/state/davinci-resolve-mcp (the community server's logs/)
#   * ~/.asoundrc with a null default sound device, only when there is none: with no desktop session the account cannot open the
#     sound card, and Resolve with no device leaves a render with audio at 0 %. The account is NOT added to the audio group
#   * BASE (default /srv/bridgeai/resolve-mcp) 0755 owned by ADMIN (the account reads, cannot write; ADMIN deploys there with
#     deploy_resolve_mcp.sh, no sudo)
#   * BASE/gate.env 0640 root:USER with only GATE_TOKEN, GATE_PORT, GATE_PORT_RESOLVE (and GATE_URL when the gate is bound to one
#     address) taken from the gate's host.env. Values are never printed
#   * with --resolve-config-from HOME: HOME/.local/share/DaVinciResolve/configs copied to the account (Resolve's per-user
#     preferences, e.g. external scripting = Local) when the account has none yet. Try WITHOUT it first: copied preferences can
#     name the other account's folders (Media Storage, databases), which this account cannot open, and -nogui hangs on that dialog
#   * the account hidden from the login screen (AccountsService SystemAccount=true) when AccountsService is installed
# It does NOT edit the gate's host.env: it prints the GATE_RESOLVE_UID line for ADMIN to add (the file is ADMIN's and holds the
# gate's secrets; the gate reads it at its next restart, which upkeep's deploy does anyway).
set -euo pipefail
umask 077
export LC_ALL=C

USER_NAME=resolve-mcp
UID_NUM=2901
BASE=/srv/bridgeai/resolve-mcp
ADMIN="${SUDO_USER:-}"
MCP_KEY="" SHELL_KEY="" HOST_ENV="" FROM="" CONFIG_FROM=""
APPLY=0
PRIV_GROUPS="root sudo admin wheel adm docker lxd incus libvirt kvm disk shadow systemd-journal"

usage() { sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }
die() { echo "REFUSED: $*" >&2; exit 2; }
while [ $# -gt 0 ]; do
  case "$1" in
    --mcp-key) MCP_KEY="${2:?}"; shift 2 ;;
    --shell-key) SHELL_KEY="${2:?}"; shift 2 ;;
    --host-env) HOST_ENV="${2:?}"; shift 2 ;;
    --admin) ADMIN="${2:?}"; shift 2 ;;
    --from) FROM="${2:?}"; shift 2 ;;
    --resolve-config-from) CONFIG_FROM="${2:?}"; shift 2 ;;
    --uid) UID_NUM="${2:?}"; shift 2 ;;
    --user) USER_NAME="${2:?}"; shift 2 ;;
    --base) BASE="${2:?}"; shift 2 ;;
    --apply) APPLY=1; shift ;;
    -h|--help) usage ;;
    *) echo "unknown argument: $1" >&2; usage ;;
  esac
done
[ -n "$MCP_KEY" ] && [ -n "$SHELL_KEY" ] && [ -n "$HOST_ENV" ] || { echo "--mcp-key, --shell-key and --host-env are required" >&2; usage; }
[ -n "$ADMIN" ] || die "--admin is required when not run through sudo (the account that deploys into $BASE)"
if [ "$APPLY" = 1 ] && [ "$(id -u)" != 0 ]; then die "--apply needs root (sudo); without --apply it only prints"; fi
IS_ROOT=0; [ "$(id -u)" = 0 ] && IS_ROOT=1

# ---------------------------------------------------------------- argument checks (nothing is touched yet)
[[ "$USER_NAME" =~ ^[a-z_][a-z0-9_-]{0,30}$ ]] || die "--user '$USER_NAME' is not a valid account name"
[[ "$UID_NUM" =~ ^[0-9]+$ ]] && [ "$UID_NUM" -ge 1000 ] && [ "$UID_NUM" -le 59999 ] || die "--uid must be a number from 1000 to 59999"
[[ "$BASE" =~ ^/[A-Za-z0-9._/-]+$ ]] && [[ "$BASE" != *..* ]] && [ "$BASE" != / ] || die "--base must be an absolute plain path"
BASE="${BASE%/}"
[ -z "$FROM" ] || [[ "$FROM" =~ ^[0-9A-Fa-f.:/*?,!]+$ ]] || die "--from takes ssh from= patterns (addresses, CIDR, * ? , !), not '$FROM'"
[ "$ADMIN" != "$USER_NAME" ] || die "--admin must be another account than $USER_NAME"
admin_ent="$(getent passwd "$ADMIN" || true)"
[ -n "$admin_ent" ] || die "--admin $ADMIN does not exist"
ADMIN_UID="$(cut -d: -f3 <<<"$admin_ent")"
[ "$ADMIN_UID" != 0 ] || die "--admin must not be root (it deploys into $BASE without sudo)"
[ "$ADMIN_UID" != "$UID_NUM" ] || die "--uid $UID_NUM is $ADMIN's uid"
HOME_DIR="/home/$USER_NAME"
# tests only, and never as root: look for the home somewhere else
[ "$IS_ROOT" = 1 ] || HOME_DIR="${RESOLVE_MCP_TEST_HOMES:-/home}/$USER_NAME"
DISPATCH="$BASE/gpu-host/mcp_dispatch.sh"

TMP="$(mktemp -d)"
HOME_HELD=0
cleanup() {
  [ "$HOME_HELD" = 0 ] || { chown -h "$USER_NAME:$USER_NAME" "$HOME_DIR" || echo "$HOME_DIR is still root's: give it back by hand" >&2; }
  rm -rf "$TMP"
}
trap cleanup EXIT

key_line() {  # $1 = file, $2 = label -> "type base64" on stdout; refuses anything but one plain public key
  local f=$1 label=$2 lines t b
  [ -f "$f" ] && [ -r "$f" ] || die "$label: $f is not a readable file"
  [ "$(stat -c %s "$f")" -le 16384 ] || die "$label: $f is too big for a public key"
  if grep -q "PRIVATE KEY" "$f"; then die "$label: $f is a PRIVATE key: give the .pub"; fi
  lines="$(grep -v '^[[:space:]]*\(#\|$\)' "$f" || true)"
  [ -n "$lines" ] && [ "$(wc -l <<<"$lines")" = 1 ] || die "$label: $f must hold exactly one public key line"
  read -r t b _ <<<"$lines"
  case "$t" in
    ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521|sk-ssh-ed25519@openssh.com|sk-ecdsa-sha2-nistp256@openssh.com) ;;
    *) die "$label: $f does not start with a key type (a line with options? give the plain .pub: this script adds the options)" ;;
  esac
  [[ "$b" =~ ^[A-Za-z0-9+/]+=*$ ]] || die "$label: $f has no valid base64 key"
  printf '%s %s\n' "$t" "$b"
}
fingerprint() {  # $1 = "type base64" -> "bits fp type" (ssh-keygen -lf), refuses what ssh-keygen does not read
  printf '%s\n' "$1" > "$TMP/k.pub"
  local out
  out="$(ssh-keygen -lf "$TMP/k.pub" 2>/dev/null)" || die "ssh-keygen cannot read the key ($2)"
  read -r bits fp _ <<<"$out"
  [[ "$1" != ssh-rsa* ]] || [ "$bits" -ge 3072 ] || die "$2: an RSA key of $bits bits (3072 at least, or use ed25519)"
  printf '%s %s %s\n' "$bits" "$fp" "${1%% *}"
}
MCP_LINE="$(key_line "$MCP_KEY" "--mcp-key")"
SHELL_LINE="$(key_line "$SHELL_KEY" "--shell-key")"
MCP_FP="$(fingerprint "$MCP_LINE" "--mcp-key")"
SHELL_FP="$(fingerprint "$SHELL_LINE" "--shell-key")"
[ "$(cut -d' ' -f2 <<<"$MCP_FP")" != "$(cut -d' ' -f2 <<<"$SHELL_FP")" ] \
  || die "the MCP key and the shell key are the same key: sshd would use the first line only, give two keys"

parse_env() {  # $1 = file, $2 = KEY -> value (KEY=VALUE lines, never sourced: the gate's parse)
  awk -v k="$2" '{ sub(/^[ \t]+/, ""); sub(/^export[ \t]+/, "") }
    index($0, k "=") == 1 { v = substr($0, length(k) + 2); gsub(/^[ \t]+|[ \t]+$/, "", v)
      if (v ~ /^".*"$/ || v ~ /^'"'"'.*'"'"'$/) v = substr(v, 2, length(v) - 2); out = v } END { printf "%s", out }' "$1"
}
[ -f "$HOST_ENV" ] && [ -r "$HOST_ENV" ] || die "--host-env $HOST_ENV is not readable (the gate's host.env: run with sudo)"
HOST_ENV="$(realpath "$HOST_ENV")"
G_TOKEN="$(parse_env "$HOST_ENV" GATE_TOKEN)"
[ -n "$G_TOKEN" ] || die "$HOST_ENV has no GATE_TOKEN"
tok_re='^[^][:space:]"'"'"'\\[]+$'
[[ "$G_TOKEN" =~ $tok_re ]] || die "GATE_TOKEN in $HOST_ENV has spaces, quotes, brackets or backslashes: not copied"
G_PORT="$(parse_env "$HOST_ENV" GATE_PORT)"
G_PORT_RESOLVE="$(parse_env "$HOST_ENV" GATE_PORT_RESOLVE)"
G_BIND="$(parse_env "$HOST_ENV" GATE_BIND)"; [ -n "$G_BIND" ] || G_BIND="$(parse_env "$HOST_ENV" GPU_BIND_ADDR)"
G_RUID="$(parse_env "$HOST_ENV" GATE_RESOLVE_UID)"
for v in "$G_PORT" "$G_PORT_RESOLVE"; do [ -z "$v" ] || [[ "$v" =~ ^[0-9]+$ ]] || die "a GATE_PORT* value in $HOST_ENV is not a number"; done
G_URL=""
case "$G_BIND" in
  ""|0.0.0.0|::|127.0.0.1|localhost) ;;    # the gate answers on loopback: the session's default URL works
  *:*) G_URL="http://[$G_BIND]:${G_PORT:-8700}" ;;
  *) G_URL="http://$G_BIND:${G_PORT:-8700}" ;;
esac
url_re='^http://[]A-Za-z0-9.:[-]+$'
[ -z "$G_URL" ] || [[ "$G_URL" =~ $url_re ]] || die "the gate's bind address in $HOST_ENV is not an address"
{
  echo "# written by setup_resolve_mcp_user.sh from the gate's host.env: the MCP session's lease settings only"
  echo "GATE_TOKEN=$G_TOKEN"
  [ -z "$G_PORT" ] || echo "GATE_PORT=$G_PORT"
  [ -z "$G_PORT_RESOLVE" ] || echo "GATE_PORT_RESOLVE=$G_PORT_RESOLVE"
  [ -z "$G_URL" ] || echo "GATE_URL=$G_URL"
} > "$TMP/gate.env"
GATE_KEYS="GATE_TOKEN${G_PORT:+ GATE_PORT}${G_PORT_RESOLVE:+ GATE_PORT_RESOLVE}${G_URL:+ GATE_URL}"
unset G_TOKEN

OPTS="restrict${FROM:+,from=\"$FROM\"}"
{
  echo "# bridgeai resolve-mcp: written by setup_resolve_mcp_user.sh (root-owned: the account cannot add keys here)"
  printf '%s,command="%s" %s bridgeai-resolve-mcp\n' "$OPTS" "$DISPATCH" "$MCP_LINE"
  printf '%s %s bridgeai-resolve-shell\n' "$OPTS" "$SHELL_LINE"
} > "$TMP/authorized_keys"

CONFIG_SRC=""
if [ -n "$CONFIG_FROM" ]; then
  [ -d "$CONFIG_FROM" ] || die "--resolve-config-from $CONFIG_FROM is not a directory"
  CONFIG_SRC="${CONFIG_FROM%/}/.local/share/DaVinciResolve/configs"
fi

# ---------------------------------------------------------------- what exists now
ACTIONS=0
say() { printf '%s\n' "$*"; }
ok() { say "  ok    $*"; }
note() { say "  note  $*"; }
act() {  # $1 = what, rest = the command
  local what=$1; shift
  ACTIONS=$((ACTIONS + 1))
  if [ "$APPLY" = 1 ]; then say "  DO    $what"; "$@" || { echo "FAILED: $what" >&2; exit 1; }
  elif [ "$1" = sh ] || [ "$1" = bash ]; then say "  PLAN  $what"      # a small script: its description is the readable part
  else say "  PLAN  $what: $(printf '%q ' "$@")"; fi
}

say "setup_resolve_mcp_user: $([ "$APPLY" = 1 ] && echo APPLY || echo 'dry run (nothing is changed; --apply does it)')"
say "  account $USER_NAME uid $UID_NUM, home $HOME_DIR, base $BASE (owner $ADMIN), dispatcher $DISPATCH"
say "  MCP key   $MCP_FP"
say "  shell key $SHELL_FP"
[ -z "$FROM" ] && note "no --from: both keys are accepted from any address (give the Docker host's address to narrow them)" || ok "both keys only from $FROM"

say "1. account"
ent="$(getent passwd "$USER_NAME" || true)"
by_uid="$(getent passwd "$UID_NUM" || true)"
grp="$(getent group "$USER_NAME" || true)"
grp_by_gid="$(getent group "$UID_NUM" || true)"
[ -z "$by_uid" ] || [ "$(cut -d: -f1 <<<"$by_uid")" = "$USER_NAME" ] || die "uid $UID_NUM belongs to $(cut -d: -f1 <<<"$by_uid"), not $USER_NAME"
[ -z "$grp_by_gid" ] || [ "$(cut -d: -f1 <<<"$grp_by_gid")" = "$USER_NAME" ] || die "gid $UID_NUM belongs to group $(cut -d: -f1 <<<"$grp_by_gid"), not $USER_NAME"
[ -z "$grp" ] || [ "$(cut -d: -f3 <<<"$grp")" = "$UID_NUM" ] || die "group $USER_NAME exists with gid $(cut -d: -f3 <<<"$grp"), not $UID_NUM"
EXISTS=0
if [ -n "$ent" ]; then
  IFS=: read -r _ _ e_uid e_gid _ e_home e_shell <<<"$ent"
  [ "$e_uid" = "$UID_NUM" ] || die "$USER_NAME exists with uid $e_uid, not $UID_NUM"
  [ "$e_gid" = "$UID_NUM" ] || die "$USER_NAME exists with primary gid $e_gid, not $UID_NUM"
  [ "$e_home" = "$HOME_DIR" ] || die "$USER_NAME exists with home $e_home, not $HOME_DIR"
  case "$e_shell" in /bin/bash|/usr/bin/bash) ;; *) die "$USER_NAME exists with shell $e_shell (the forced command and scp need /bin/bash)" ;; esac
  EXISTS=1
  ok "$USER_NAME exists with uid/gid $UID_NUM, home $HOME_DIR, shell $e_shell"
else
  [ -n "$grp" ] && ok "group $USER_NAME exists with gid $UID_NUM" || act "create group $USER_NAME (gid $UID_NUM)" groupadd --gid "$UID_NUM" "$USER_NAME"
  act "create account $USER_NAME" useradd --uid "$UID_NUM" --gid "$UID_NUM" --home-dir "$HOME_DIR" --create-home --shell /bin/bash \
    --comment "bridgeai Resolve MCP (no sudo, no docker)" "$USER_NAME"
fi
if [ "$EXISTS" = 1 ] || [ "$APPLY" = 1 ]; then
  groups=" $(id -nG "$USER_NAME" 2>/dev/null || true) "
  for g in $PRIV_GROUPS; do
    [[ "$groups" != *" $g "* ]] || die "$USER_NAME is in the group $g: this account must have no admin, docker or disk rights (remove it by hand first)"
  done
  ok "groups:$groups(none privileged)"
  if [ "$IS_ROOT" = 1 ]; then
    if sudo -n -l -U "$USER_NAME" 2>/dev/null | grep -qi "may run the following"; then
      die "$USER_NAME has a sudo rule (sudo -l -U $USER_NAME): remove it first"
    fi
    ok "no sudo rule"
    st="$(passwd -S "$USER_NAME" 2>/dev/null | awk '{print $2}' || true)"
    [ "$st" = L ] && ok "password locked" || act "lock the password (keys only)" usermod --lock "$USER_NAME"
  else
    note "sudo rules and password state are checked as root only"
  fi
else
  act "lock the password (keys only)" usermod --lock "$USER_NAME"
fi

say "2. home and ssh keys"
# The account owns its home and has a shell key, so it can rename what is in there or plant links. Root never writes
# through a path the account controls: its own folders are handled as the account, and the home is held as root while
# the keys are written.
for p in "" /.ssh /.ssh/authorized_keys /.asoundrc /input /output /Videos /.local /.local/share /.local/state /.local/state/davinci-resolve-mcp \
         /.local/share/DaVinciResolve /.local/share/DaVinciResolve/configs; do
  [ ! -L "$HOME_DIR$p" ] || die "$HOME_DIR$p is a symlink: look at it and remove it by hand"
done
# a FIFO or a device where the keys go would hang root, and a huge file would eat the machine's memory in ssh-keygen
plain_keys() {
  [ ! -e "$1" ] || [ -f "$1" ] || die "$1 is not a regular file: look at it and remove it by hand"
  [ ! -f "$1" ] || [ "$(stat -c %s "$1")" -le 65536 ] || die "$1 is too big for authorized_keys: look at it and remove it by hand"
}
# The account can swap what is at that path while root looks (until the home is held, and by an open file afterwards), so
# root reads the keys once into its own folder: bounded, never blocking, never through a link. Everything else uses the copy.
read_keys() {  # $1 = file -> $TMP/old; fails when there is nothing regular to read
  rm -f "$TMP/old"
  [ -f "$1" ] && dd if="$1" of="$TMP/old" iflag=nofollow,nonblock bs=65536 count=1 status=none 2>/dev/null
}
# --- backup_keys (the selftest runs this function by itself)
# A new file with a random suffix (mktemp creates it exclusively): the account may have planted links under any name it
# can guess while .ssh was still its own.
backup_keys() {  # $1 = authorized_keys, $2 = the copy to keep
  local b
  b="$(mktemp "$1.bak-$(date +%Y%m%d%H%M%S)-XXXXXX")" || return 1
  cat "$2" > "$b" && say "          saved as $b"
}
# --- end backup_keys
plain_keys "$HOME_DIR/.ssh/authorized_keys"
want_mode() {  # $1 path, $2 owner:group, $3 octal mode -> "" when it already matches
  [ -e "$1" ] || { echo missing; return; }
  [ "$(stat -c '%U:%G %a' "$1")" = "$2 $3" ] || stat -c '%U:%G %a' "$1"
}
dir_as() {  # $1 path, $2 owner, $3 group, $4 mode. Only for paths whose parent the account cannot write
  local now; now="$(want_mode "$1" "$2:$3" "$4")"
  if [ -z "$now" ]; then ok "$1 $2:$3 $4"
  elif [ "$now" = missing ]; then act "create $1 ($2:$3 $4)" install -d -o "$2" -g "$3" -m "$4" "$1"
  else act "set $1 to $2:$3 $4 (now $now)" sh -c 'chown -h "$1" "$3" && chmod "$2" "$3"' _ "$2:$3" "$4" "$1"; fi
}
as_acct() { runuser -u "$USER_NAME" -- "$@"; }
acct_dir() {  # $1 path inside the home, $2 mode: done as the account
  local now; now="$(want_mode "$1" "$USER_NAME:$USER_NAME" "$2")"
  if [ -z "$now" ]; then ok "$1 $USER_NAME:$USER_NAME $2"
  elif [ "$now" = missing ]; then act "create $1 ($USER_NAME:$USER_NAME $2)" runuser -u "$USER_NAME" -- install -d -m "$2" "$1"
  elif [ "$(stat -c '%U:%G' "$1")" = "$USER_NAME:$USER_NAME" ]; then act "set $1 to $2 (now $now)" runuser -u "$USER_NAME" -- chmod "$2" "$1"
  else die "$1 is '$now', not the account's: give it back by hand (chown -h $USER_NAME:$USER_NAME)"; fi
}
dir_as "$HOME_DIR" "$USER_NAME" "$USER_NAME" 750
AK="$HOME_DIR/.ssh/authorized_keys"
if read_keys "$AK" && cmp -s "$TMP/authorized_keys" "$TMP/old" && [ -z "$(want_mode "$AK" "root:$USER_NAME" 640)" ] \
   && [ -z "$(want_mode "$HOME_DIR/.ssh" "root:$USER_NAME" 750)" ]; then
  ok "$AK already holds these two keys (root:$USER_NAME 640)"
else
  [ "$APPLY" != 1 ] || HOME_HELD=1
  act "hold $HOME_DIR as root while the keys are written" sh -c 'chown -h "root:$1" "$2" && chmod 750 "$2"' _ "$USER_NAME" "$HOME_DIR"
  [ ! -L "$HOME_DIR/.ssh" ] || die "$HOME_DIR/.ssh became a symlink: stop what $USER_NAME is running and look"
  dir_as "$HOME_DIR/.ssh" root "$USER_NAME" 750
  [ ! -L "$AK" ] || die "$AK is a symlink: look at it and remove it by hand"
  plain_keys "$AK"
  if read_keys "$AK"; then
    act "keep the old authorized_keys beside it (.bak-<time>-<random>)" backup_keys "$AK" "$TMP/old"
    note "old keys: $(ssh-keygen -lf "$TMP/old" 2>/dev/null | awk '{print $2}' | tr '\n' ' ')"
  fi
  act "write $AK (root:$USER_NAME 640)" install -o root -g "$USER_NAME" -m 640 "$TMP/authorized_keys" "$AK"
  sed 's/^/          | /' "$TMP/authorized_keys"
  act "give $HOME_DIR back to $USER_NAME" chown -h "$USER_NAME:$USER_NAME" "$HOME_DIR"
  HOME_HELD=0
fi
for d in input output Videos .local .local/share .local/state .local/state/davinci-resolve-mcp; do   # Videos: the render root (Media Storage)
  case "$d" in input|output|Videos) m=750 ;; *) m=700 ;; esac
  acct_dir "$HOME_DIR/$d" "$m"
done
RC="$HOME_DIR/.asoundrc"
if [ -e "$RC" ]; then ok "$RC exists: kept (a render with audio needs a default sound device this account can open)"
else act "write $RC: a null default sound device" runuser -u "$USER_NAME" -- sh -c 'printf "pcm.!default { type null }\n" > "$1"' _ "$RC"; fi

say "3. code base $BASE"
parent="$(dirname "$BASE")"
if [ -d "$parent" ]; then
  pm="$(stat -c '%U %a' "$parent")"
  case "$pm" in "root 755"|"root 711"|"$ADMIN 755") ok "$parent ($pm)" ;;
    *) die "$parent is '$pm': it must be root's (or $ADMIN's), traversable by everyone and not group/world writable" ;; esac
else
  act "create $parent (root:root 755)" install -d -o root -g root -m 755 "$parent"
fi
dir_as "$BASE" "$ADMIN" "$(id -gn "$ADMIN")" 755
note "$ADMIN fills $BASE/gpu-host and $BASE/davinci-resolve-mcp with deploy_resolve_mcp.sh (no sudo)"

say "4. gate settings $BASE/gate.env (keys: $GATE_KEYS; values never shown)"
GE="$BASE/gate.env"
[ ! -L "$GE" ] || die "$GE is a symlink"
if [ -f "$GE" ] && [ "$IS_ROOT" = 1 ] && cmp -s "$TMP/gate.env" "$GE" && [ -z "$(want_mode "$GE" "root:$USER_NAME" 640)" ]; then
  ok "$GE is current (root:$USER_NAME 640)"
else
  [ -f "$GE" ] && note "$GE exists and will be replaced (its values differ, or its mode, or not root to compare)"
  act "write $GE (root:$USER_NAME 640)" install -o root -g "$USER_NAME" -m 640 "$TMP/gate.env" "$GE"
fi

say "5. Resolve per-user settings"
DST="$HOME_DIR/.local/share/DaVinciResolve/configs"
if [ -z "$CONFIG_SRC" ]; then
  note "no --resolve-config-from: Resolve starts with its defaults for $USER_NAME (external scripting must be Local)"
elif [ ! -d "$CONFIG_SRC" ]; then
  note "$CONFIG_SRC does not exist: nothing to copy"
elif [ -e "$DST" ]; then
  ok "$DST exists: kept (remove it by hand to copy again)"
else
  acct_dir "$HOME_DIR/.local/share/DaVinciResolve" 700
  # root reads the admin's folder, the account writes its own
  act "copy $CONFIG_SRC to $DST, as $USER_NAME (private)" bash -c 'set -o pipefail; tar -C "$2" -cf - . | runuser -u "$1" -- sh -c '\''umask 077 && mkdir "$1" && tar -C "$1" -xf - && chmod -R go-rwx "$1"'\'' _ "$3"' _ "$USER_NAME" "$CONFIG_SRC" "$DST"
fi

say "6. login screen"
if [ -d /var/lib/AccountsService/users ]; then
  AS="/var/lib/AccountsService/users/$USER_NAME"
  if [ -f "$AS" ] && grep -q '^SystemAccount=true' "$AS"; then ok "hidden from the login screen"
  else printf '[User]\nSystemAccount=true\n' > "$TMP/as"; act "hide $USER_NAME from the login screen" install -o root -g root -m 644 "$TMP/as" "$AS"; fi
else
  note "no AccountsService: nothing to hide"
fi

say "7. sshd"
if [ "$IS_ROOT" = 1 ] && command -v sshd >/dev/null; then
  cfg="$(sshd -T 2>/dev/null || true)"
  for k in usepam allowusers allowgroups denyusers denygroups authorizedkeysfile; do
    v="$(awk -v k="$k" '$1 == k { $1 = ""; print substr($0, 2) }' <<<"$cfg" | tr '\n' ' ')"
    [ -z "$v" ] || note "sshd $k: $v"
  done
  if grep -qi '^usepam no' <<<"$cfg"; then
    note "UsePAM no: sshd refuses keys for a LOCKED account; use 'usermod -p \"*\" $USER_NAME' instead of the lock"
  fi
  if grep -qiE '^(allowusers|allowgroups) ' <<<"$cfg"; then note "AllowUsers/AllowGroups is set: $USER_NAME must be in it"; fi
else
  note "sshd settings are read as root only"
fi

say "8. the gate (NOT done here)"
if [ "$G_RUID" = "$UID_NUM" ]; then ok "$HOST_ENV already has GATE_RESOLVE_UID=$UID_NUM"
else
  [ -z "$G_RUID" ] || note "$HOST_ENV has GATE_RESOLVE_UID=$G_RUID: change it to $UID_NUM"
  say "  TODO  as $ADMIN (not root), then restart the gate (upkeep deploy does it):"
  say "          grep -q '^GATE_RESOLVE_UID=' $HOST_ENV || echo 'GATE_RESOLVE_UID=$UID_NUM' >> $HOST_ENV"
fi

say ""
if [ "$APPLY" = 1 ]; then say "done: $ACTIONS action(s)"; else say "dry run: $ACTIONS action(s) planned; run again with --apply"; fi
cat <<EOF
Verify (as root on this host):
  id $USER_NAME; passwd -S $USER_NAME; sudo -l -U $USER_NAME
  stat -c '%U:%G %a %n' $HOME_DIR $HOME_DIR/.ssh $AK $BASE $GE
  ssh-keygen -lf $AK
  sudo -u $USER_NAME sh -c 'test -w $BASE && echo BAD: base writable || echo ok: base read-only; test -r $GE && echo ok: gate.env readable'
  sudo -u $USER_NAME sh -c 'test -w $HOME_DIR/.ssh/authorized_keys && echo BAD: keys writable || echo ok: keys read-only'
From the Docker host, once the code is deployed (resolve_mcp/README.md, "Moving to the service account"):
  ssh <resolve-host-mcp-alias> effectcraft </dev/null    (answers nothing and exits: the dispatcher ran)
EOF
