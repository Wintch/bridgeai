#!/usr/bin/env bash
# Puts the MCP code into the service account's read-only base (resolve_mcp/README.md "Service account"). Run ON THE GPU HOST as the
# admin account that owns the base (setup_resolve_mcp_user.sh made it), never as root and never as the service account. Prints by
# default; --apply does it.
#
#   deploy_resolve_mcp.sh code [--from-ref REF | --from-dir GPU_HOST_DIR] [--base DIR] [--apply]
#       mcp_dispatch.sh and the runtime files of resolve_mcp/ into BASE/gpu-host (the forced command of the MCP key runs
#       BASE/gpu-host/mcp_dispatch.sh). Source: a git ref of this checkout (git archive, nothing checked out), a gpu-host directory,
#       or by default the gpu-host tree this script sits in. Syntax-checked first; the files that would change are listed with
#       their md5; --apply keeps a full copy of what was there in BASE/backups/<time>/ (undo: code --from-dir that folder --apply),
#       writes each file through a temp file and a rename, reads every md5 back and records the source in BASE/gpu-host/DEPLOYED.
#   deploy_resolve_mcp.sh community [--tag v5.14.38] [--commit SHA] [--python python3] [--user resolve-mcp] [--base DIR] [--apply]
#       the community server (github.com/samuelgursky/davinci-resolve-mcp) at a pinned tag into BASE/davinci-resolve-mcp-<tag>, its
#       venv (requirements.txt: mcp[cli] <2 and pyaaf2), byte-compiled (the account cannot write __pycache__), logs/ linked to the
#       account's ~/.local/state/davinci-resolve-mcp (the server writes its logs, traces and preferences there), then the link
#       BASE/davinci-resolve-mcp switched to it. The clone must be exactly the pinned commit (a moved tag is refused). The server is
#       never started here. A new tag goes into its own folder: the old one stays until removed by hand.
#   deploy_resolve_mcp.sh status [--base DIR]
#       what is deployed: the code files against this tree, the community link and tag, the venv, gate.env (present, never read)
#
# The gate itself is deployed separately with gpu-host/upkeep (`plan deploy`); deploy both from the same commit.
set -euo pipefail
export LC_ALL=C

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASE=/srv/bridgeai/resolve-mcp
APPLY=0 FROM_REF="" FROM_DIR=""
TAG=v5.14.38 COMMIT="" PYTHON=python3 SVC_USER=resolve-mcp
REPO_URL=https://github.com/samuelgursky/davinci-resolve-mcp.git
declare -A KNOWN_COMMIT=([v5.14.38]=e49b535827eeaf60b5866f2916106b7ed594ec25)   # tag read from GitHub 2026-12-10
# Older releases have published advisories (arbitrary file writes, command execution), the last one fixed in 5.14.16:
# https://github.com/samuelgursky/davinci-resolve-mcp/security/advisories (read 2026-12-10)
MIN_TAG=v5.14.16
# our own changes to the pinned release, applied after the clone (from the resolve-linux repo, MIT)
PATCHES=("$HERE"/patches/*.patch)
# the files the account runs: the dispatcher, the session layer, the wrapper and the vendor tool filter (no selftests, no setup scripts)
FILES=(mcp_dispatch.sh resolve_mcp/resolve_mcp_wrapper.sh resolve_mcp/resolve_session.py resolve_mcp/mcp_filter.py)

usage() { sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }
die() { echo "REFUSED: $*" >&2; exit 2; }
CMD="${1:-}"; [ $# -gt 0 ] && shift
case "$CMD" in code|community|status) ;; -h|--help|"") usage ;; *) echo "unknown command: $CMD" >&2; usage ;; esac
while [ $# -gt 0 ]; do
  case "$1" in
    --from-ref) FROM_REF="${2:?}"; shift 2 ;;
    --from-dir) FROM_DIR="${2:?}"; shift 2 ;;
    --base) BASE="${2:?}"; shift 2 ;;
    --tag) TAG="${2:?}"; shift 2 ;;
    --commit) COMMIT="${2:?}"; shift 2 ;;
    --python) PYTHON="${2:?}"; shift 2 ;;
    --user) SVC_USER="${2:?}"; shift 2 ;;
    --repo-url) REPO_URL="${2:?}"; shift 2 ;;
    --apply) APPLY=1; shift ;;
    -h|--help) usage ;;
    *) echo "unknown argument: $1" >&2; usage ;;
  esac
done
[[ "$BASE" =~ ^/[A-Za-z0-9._/-]+$ ]] && [[ "$BASE" != *..* ]] || die "--base must be an absolute plain path"
BASE="${BASE%/}"
[ "$(id -u)" != 0 ] || die "run as the admin account that owns $BASE, not root (files would become root's)"
[ "$(id -un)" != "$SVC_USER" ] || die "run as the admin account, not as $SVC_USER (it must not be able to write its own code)"

ACTIONS=0
say() { printf '%s\n' "$*"; }
act() {  # $1 = what, rest = the command
  local what=$1; shift
  ACTIONS=$((ACTIONS + 1))
  if [ "$APPLY" = 1 ]; then say "  DO    $what"; "$@" || { echo "FAILED: $what" >&2; exit 1; }
  elif [ "$1" = sh ] || [ "$1" = bash ]; then say "  PLAN  $what"      # a small script: its description is the readable part
  else say "  PLAN  $what: $(printf '%q ' "$@")"; fi
}
md5() { [ -f "$1" ] && md5sum < "$1" | cut -c1-32 || echo -; }
base_ok() {
  [ -d "$BASE" ] && [ ! -L "$BASE" ] || die "$BASE does not exist (or is a symlink): run setup_resolve_mcp_user.sh first"
  [ "$(stat -c %u "$BASE")" = "$(id -u)" ] || die "$BASE belongs to $(stat -c %U "$BASE"), not $(id -un): deploy as its owner"
  [ -w "$BASE" ] || die "$BASE is not writable by $(id -un)"
}
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# ---------------------------------------------------------------- code
do_code() {
  local src dest="$BASE/gpu-host" what f
  if [ -n "$FROM_REF" ] && [ -n "$FROM_DIR" ]; then die "give --from-ref or --from-dir, not both"; fi
  if [ -n "$FROM_REF" ]; then
    local top; top="$(git -C "$HERE" rev-parse --show-toplevel 2>/dev/null)" || die "--from-ref needs this script inside a git checkout"
    local commit; commit="$(git -c core.fsmonitor=false -C "$top" rev-parse --verify --quiet "$FROM_REF^{commit}")" || die "unknown ref $FROM_REF"
    mkdir -p "$TMP/src"
    git -c core.fsmonitor=false -C "$top" archive "$commit" -- "${FILES[@]/#/gpu-host/}" | tar -x -C "$TMP/src" || die "git archive of $FROM_REF failed (a file missing at that commit?)"
    src="$TMP/src/gpu-host"; what="ref $FROM_REF ($commit)"
  else
    src="$(cd "${FROM_DIR:-$HERE/..}" && pwd)"; what="dir $src"
    if git -C "$src" rev-parse --git-dir >/dev/null 2>&1; then
      what="$what, commit $(git -c core.fsmonitor=false -C "$src" rev-parse --short HEAD)$([ -z "$(git -c core.fsmonitor=false -C "$src" status --porcelain -- "${FILES[@]}" 2>/dev/null)" ] || echo ' + uncommitted changes')"
    fi
  fi
  say "code: $what -> $dest"
  for f in "${FILES[@]}"; do
    [ -f "$src/$f" ] && [ ! -L "$src/$f" ] || die "the source has no regular file $f"
    case "$f" in
      *.sh) bash -n "$src/$f" || die "$f does not parse (bash -n)" ;;
      *.py) "$PYTHON" -I -c 'import ast, sys; ast.parse(open(sys.argv[1], "rb").read(), sys.argv[1])' "$src/$f" || die "$f does not parse (python)" ;;
    esac
  done
  base_ok
  for d in "$dest" "$dest/resolve_mcp"; do [ ! -L "$d" ] || die "$d is a symlink"; done
  local changed=() n_same=0
  for f in "${FILES[@]}"; do
    [ ! -L "$dest/$f" ] || die "$dest/$f is a symlink"
    local a b; a="$(md5 "$dest/$f")"; b="$(md5 "$src/$f")"
    if [ "$a" = "$b" ]; then n_same=$((n_same + 1)); else changed+=("$f"); say "  $([ "$a" = - ] && echo added || echo changed)   $f  ${a:0:12} -> ${b:0:12}"; fi
  done
  if [ ${#changed[@]} = 0 ]; then say "  ok    all ${#FILES[@]} files are already this version"; return 0; fi
  [ -d "$dest/resolve_mcp" ] || act "create $dest/resolve_mcp (755)" install -d -m 755 "$dest" "$dest/resolve_mcp"
  local bk; bk="$BASE/backups/$(date +%Y%m%d-%H%M%S-%N)"            # unique: an undo right after a deploy must not reuse its folder
  [ ! -e "$bk" ] || die "$bk exists"
  local had=0; for f in "${FILES[@]}"; do [ -f "$dest/$f" ] && had=1; done
  if [ "$had" = 1 ]; then
    act "back up the deployed files to $bk (undo: $0 code --from-dir $bk --apply)" \
      bash -c 'umask 022; mkdir -p "$2/resolve_mcp" && for f in "${@:3}"; do [ -f "$1/$f" ] && cp -p "$1/$f" "$2/$f"; done; true' _ "$dest" "$bk" "${FILES[@]}"
  fi
  for f in "${changed[@]}"; do
    local mode=644; [[ "$f" == *.sh ]] && mode=755
    act "install $f ($mode)" sh -c 'install -m "$1" "$2" "$3.deploy-tmp" && mv -f "$3.deploy-tmp" "$3"' _ "$mode" "$src/$f" "$dest/$f"
  done
  if [ "$APPLY" = 1 ]; then
    for f in "${FILES[@]}"; do [ "$(md5 "$dest/$f")" = "$(md5 "$src/$f")" ] || { echo "FAILED: $dest/$f does not match the source after the copy" >&2; exit 1; }; done
    printf 'source: %s\nat: %s\nby: %s\n' "$what" "$(date -Is)" "$(id -un)" > "$dest/DEPLOYED.tmp" && chmod 644 "$dest/DEPLOYED.tmp" && mv -f "$dest/DEPLOYED.tmp" "$dest/DEPLOYED"
    say "  ok    ${#changed[@]} file(s) written, every md5 read back; recorded in $dest/DEPLOYED"
  fi
  say "  note  the running MCP sessions keep the old code until they reconnect (recreate the stack, or wait for its next start)"
}

# ---------------------------------------------------------------- community server
do_community() {
  [[ "$TAG" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "--tag must look like v5.14.38"
  [ "$(printf '%s\n' "$MIN_TAG" "$TAG" | sort -V | head -1)" = "$MIN_TAG" ] || die "$TAG has published security advisories: $MIN_TAG or newer"
  [ -n "$COMMIT" ] || COMMIT="${KNOWN_COMMIT[$TAG]:-}"
  [ -n "$COMMIT" ] || die "no known commit for $TAG: check the release on GitHub and give --commit <full sha>"
  [[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || die "--commit must be a full 40-hex sha"
  local home; home="$(getent passwd "$SVC_USER" | cut -d: -f6 || true)"
  [ -n "$home" ] || die "no account $SVC_USER (setup_resolve_mcp_user.sh first)"
  local logs="$home/.local/state/davinci-resolve-mcp" dir="$BASE/davinci-resolve-mcp-$TAG" link="$BASE/davinci-resolve-mcp"
  local py; py="$(command -v "$PYTHON")" || die "$PYTHON not found"
  "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || die "$PYTHON is older than 3.10 (the MCP SDK needs 3.10+)"
  say "community: $REPO_URL $TAG ($COMMIT) -> $dir, python $("$py" -c 'import platform; print(platform.python_version())')"
  "$py" -c 'import sys; v = sys.version_info[:2]; sys.exit(0 if v <= (3, 12) else 1)' \
    || say "  note  Python above 3.12: upstream calls 3.10-3.12 the lowest-risk range (3.13 verified on Resolve 20.3.2); if Resolve does not connect run venv/bin/python scripts/doctor.py"
  base_ok
  [ ! -e "$link" ] || [ -L "$link" ] || die "$link exists and is not a link: move it aside by hand (it is now the folder of <tag> + a link)"
  if [ -d "$dir" ]; then
    local have; have="$(git -c core.fsmonitor=false -C "$dir" rev-parse HEAD 2>/dev/null || echo none)"
    [ "$have" = "$COMMIT" ] || die "$dir exists at $have, not $COMMIT: remove it by hand to clone again"
    say "  ok    $dir is at $COMMIT"
  else
    [ ! -e "$dir.partial" ] || die "$dir.partial is left from an earlier run: remove it by hand"
    act "clone $TAG (depth 1)" git -c core.fsmonitor=false -c advice.detachedHead=false clone -q --depth 1 --branch "$TAG" "$REPO_URL" "$dir.partial"
    act "check the clone is exactly $COMMIT" sh -c '[ "$(git -c core.fsmonitor=false -C "$1" rev-parse HEAD)" = "$2" ] || { echo "the tag points elsewhere: refusing (remove $1)" >&2; exit 1; }' _ "$dir.partial" "$COMMIT"
    act "check the files the session layer imports" sh -c 'for f in src/server.py src/utils/resolve_runtime.py scripts/resolve_headless.py requirements.txt; do [ -f "$1/$f" ] || { echo "missing $f" >&2; exit 1; }; done' _ "$dir.partial"
    act "move it into place" mv -T "$dir.partial" "$dir"
  fi
  local p
  for p in "${PATCHES[@]}"; do
    if [ -d "$dir" ] && git -c core.fsmonitor=false -C "$dir" apply --reverse --check "$p" 2>/dev/null; then say "  ok    ${p##*/} applied"
    else act "apply ${p##*/}" git -c core.fsmonitor=false -C "$dir" apply "$p"; fi
  done
  if [ -L "$dir/logs" ] && [ "$(readlink "$dir/logs")" = "$logs" ]; then say "  ok    $dir/logs -> $logs"
  else act "link logs/ to the account's $logs (upstream's logs/ holds only .gitkeep)" sh -c 'rm -rf "$1/logs" && ln -s "$2" "$1/logs"' _ "$dir" "$logs"; fi
  if [ -x "$dir/venv/bin/python" ] && "$dir/venv/bin/python" -c 'import mcp.server.fastmcp, aaf2' 2>/dev/null; then say "  ok    venv has mcp and pyaaf2"
  else
    act "create the venv" "$py" -m venv "$dir/venv"
    act "install requirements.txt into it" "$dir/venv/bin/pip" install -q --disable-pip-version-check --no-input -r "$dir/requirements.txt"
    act "check the venv imports the MCP SDK (fastmcp, <2)" "$dir/venv/bin/python" -c 'import importlib.metadata as m, mcp.server.fastmcp; v = m.version("mcp"); assert int(v.split(".")[0]) < 2, v; print("mcp", v)'
  fi
  act "byte-compile src/ and scripts/ (the account cannot write __pycache__)" \
    sh -c '"$1" -m compileall -q "$2" "$3" >/dev/null || echo "  note  some files did not byte-compile: Python compiles them in memory at each start"' _ "$dir/venv/bin/python" "$dir/src" "$dir/scripts"
  act "make it readable, not writable, by others" chmod -R go-w,a+rX "$dir"
  if [ -L "$link" ] && [ "$(readlink "$link")" = "davinci-resolve-mcp-$TAG" ]; then say "  ok    $link -> davinci-resolve-mcp-$TAG"
  else act "point $link at davinci-resolve-mcp-$TAG" sh -c 'ln -sfn "$2" "$1.tmp" && mv -T "$1.tmp" "$1"' _ "$link" "davinci-resolve-mcp-$TAG"; fi
  say "  note  the server is not started here: the first Resolve tool call starts it under a gate lease (README: end-to-end tests)"
}

# ---------------------------------------------------------------- status
do_status() {
  local f dest="$BASE/gpu-host" link="$BASE/davinci-resolve-mcp"
  say "status of $BASE"
  for f in "${FILES[@]}"; do
    local a b; a="$(md5 "$dest/$f")"; b="$(md5 "$HERE/../$f")"
    say "  $([ "$a" = "$b" ] && echo 'same     ' || { [ "$a" = - ] && echo 'missing  ' || echo 'differs  '; })$f"
  done
  [ -f "$dest/DEPLOYED" ] && sed 's/^/  deployed /' "$dest/DEPLOYED"
  if [ -L "$link" ]; then
    say "  community -> $(readlink "$link") at $(git -c core.fsmonitor=false -C "$link/" rev-parse --short HEAD 2>/dev/null || echo '?')"
    [ -x "$link/venv/bin/python" ] && say "  venv     $("$link/venv/bin/python" -c 'import importlib.metadata as m; print("mcp", m.version("mcp"))' 2>/dev/null || echo 'BROKEN')" || say "  venv     missing"
    [ -L "$link/logs" ] && say "  logs     -> $(readlink "$link/logs")" || say "  logs     NOT a link (the account cannot write there)"
  else say "  community missing"; fi
  [ -e "$BASE/gate.env" ] && say "  gate.env $(stat -c '%U:%G %a' "$BASE/gate.env") (not read)" || say "  gate.env missing"
}

case "$CMD" in
  code) do_code ;;
  community) do_community ;;
  status) do_status; exit 0 ;;
esac
say ""
if [ "$APPLY" = 1 ]; then say "done: $ACTIONS action(s)"; else say "dry run: $ACTIONS action(s) planned; run again with --apply"; fi
