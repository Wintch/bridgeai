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
# run it again after this file changes.
# GUARD_SCAN and GUARD_SELFTESTS replace the two commands (used by pre_push_guard_selftest.py only).
cd "$(git rev-parse --show-toplevel)" || exit 1
SCAN=${GUARD_SCAN:-aibridge/ops/privacy_scan.sh}
TESTS=${GUARD_SELFTESTS:-aibridge/ops/run_selftests.sh}
url=${2:-}
public=1
for h in $(git config --get-all bridgeai.internalHosts); do
  case "$url" in *"$h"*) public=0 ;; esac
done

if [ "$public" = 1 ]; then
  allowed=$(git config --get-all bridgeai.githubBranches | tr '\n' ' ')
  [ -n "$(echo "$allowed" | tr -d ' ')" ] || allowed=main
  zero=0000000000000000000000000000000000000000
  while read -r lref lsha rref rsha; do
    [ -n "$rref" ] || continue
    [ "$lsha" = "$zero" ] && continue          # a delete of a remote branch
    ok=0
    for a in $allowed; do [ "refs/heads/$a" = "$rref" ] && ok=1; done
    if [ "$ok" != 1 ]; then
      echo "pre-push: this remote is public and takes only: $allowed (not ${rref#refs/}). Push it to the internal remote instead;" >&2
      echo "          to publish it on purpose: git config --add bridgeai.githubBranches <branch>. An internal remote must be listed in" >&2
      echo "          git config bridgeai.internalHosts (a part of its URL), otherwise it is treated as public." >&2
      exit 1
    fi
  done
fi

"$SCAN" --push "${1:-}" || exit $?
[ "$public" = 1 ] && exec "$TESTS"
exit 0
