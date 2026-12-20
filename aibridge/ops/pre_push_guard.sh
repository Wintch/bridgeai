#!/bin/sh
# The pre-push hook: which remote gets which branch, and what is checked before a push.
#   - A remote is INTERNAL only if its URL contains one of the strings in `git config bridgeai.internalHosts` (space separated;
#     set once per clone). Every other remote is treated as PUBLIC: an unset or mistyped setting fails closed.
#   - Public (GitHub): only the branches in `git config bridgeai.githubBranches` (space separated; default: main). Deleting a remote
#     branch is always allowed. Then the privacy scan and the whole battery of selftests.
#   - Internal (the Gitea): every branch and tag, the privacy scan only (secrets and personal data never go anywhere).
# The scan looks at what THAT remote lacks (`--push <remote>`), so a commit that only the internal remote holds is still scanned
# before it goes public. git passes the remote name and URL as $1 and $2 and one line per ref on stdin:
# <local ref> <local sha> <remote ref> <remote sha>. This file is COPIED into the hooks directory by `privacy_scan.sh --install`:
# run it again after this file or the scanner changes. The install also copies the scanner next to the hook, so that a
# worktree on an older branch cannot push with an older scan.
# GUARD_SCAN and GUARD_SELFTESTS replace the two commands (used by pre_push_guard_selftest.py only).
hookdir=$(cd "$(dirname "$0")" && pwd) || exit 1
cd "$(git rev-parse --show-toplevel)" || exit 1
SCAN=${GUARD_SCAN:-}
if [ -z "$SCAN" ]; then
  SCAN=$hookdir/scan/privacy_scan.sh
  [ -x "$SCAN" ] || SCAN=aibridge/ops/privacy_scan.sh
fi
TESTS=${GUARD_SELFTESTS:-aibridge/ops/run_selftests.sh}
url=${2:-}
public=1
for h in $(git config --get-all bridgeai.internalHosts); do
  case "$url" in *"$h"*) public=0 ;; esac
done

# The commits being pushed (a delete pushes none): the scan and the checks below look at these, not at the checked-out branch.
zero=0000000000000000000000000000000000000000
pushed=
allowed=$(git config --get-all bridgeai.githubBranches | tr '\n' ' ')
[ -n "$(echo "$allowed" | tr -d ' ')" ] || allowed=main
while read -r lref lsha rref rsha; do
  [ -n "$rref" ] || continue
  [ "$lsha" = "$zero" ] && continue          # a delete of a remote branch
  if [ "$public" = 1 ]; then
    ok=0
    for a in $allowed; do [ "refs/heads/$a" = "$rref" ] && ok=1; done
    if [ "$ok" != 1 ]; then
      echo "pre-push: this remote is public and takes only: $allowed (not ${rref#refs/}). Push it to the internal remote instead;" >&2
      echo "          to publish it on purpose: git config --add bridgeai.githubBranches <branch>. An internal remote must be listed in" >&2
      echo "          git config bridgeai.internalHosts (a part of its URL), otherwise it is treated as public." >&2
      exit 1
    fi
  fi
  pushed="$pushed $lsha"
done

# Once the public copy is an export (ops/export_public.py), a public remote takes only commits of the local branch
# "public". This mode is on with `git config bridgeai.publicIsExport true`, and also, unless that says false, in any clone
# that knows a branch "public" (its own or a remote's): a development clone without the setting does not fail open.
mode=$(git config --bool bridgeai.publicIsExport)
[ -z "$mode" ] && [ -n "$(git for-each-ref --format=x refs/heads/public 'refs/remotes/*/public')" ] && mode=true
LIST=aibridge/ops/publish/public_exclude.txt
if [ "$public" = 1 ] && [ "$mode" = true ] && [ -n "$pushed" ]; then
  refuse() { echo "pre-push: $1: this remote takes only the public branch (ops/export_public.py)" >&2; exit 1; }
  git rev-parse -q --verify 'refs/heads/public^{commit}' >/dev/null || refuse "there is no local branch public"
  # the list of the last export, not the one of whatever is checked out
  paths=$(git show "refs/heads/public:$LIST" 2>/dev/null | grep -v '^[[:space:]]*\(#\|$\)')
  [ -n "$paths" ] || refuse "$LIST is missing or empty on the branch public, so nothing can be checked"
  set -f
  for sha in $pushed; do
    new=$(git rev-list "$sha" --not "--remotes=${1:-}") || exit 1
    for c in $new; do      # every new commit's tree, so that neither a merged side branch nor a bad export slips through
      held=$(git ls-tree -r --name-only "$c" -- $paths) || exit 1
      [ -z "$held" ] || refuse "commit $(git rev-parse --short "$c") holds a path of public_exclude.txt"
    done
    git merge-base --is-ancestor "$sha" refs/heads/public || refuse "commit $(git rev-parse --short "$sha") is not on the branch public"
  done
  set +f
fi

# "none": git sends no commit (up to date, only deletes, or only refs it rejected itself), so there is nothing to scan
"$SCAN" --push "${1:-}" ${pushed:-none} || exit $?
[ "$public" = 1 ] && exec "$TESTS"
exit 0
