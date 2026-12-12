#!/bin/sh
# The pre-push hook: which remote gets which branch, and what is checked before a push.
#   - GitHub (public): only the branches listed in `git config bridgeai.githubBranches` (space separated; default: main).
#     Deleting a remote branch is always allowed. Then the privacy scan and the whole battery of selftests, as before.
#   - Any other remote (the internal Gitea): every branch, the privacy scan only (secrets and personal data never go anywhere).
# git passes the remote name and URL as $1 and $2 and one line per ref on stdin: <local ref> <local sha> <remote ref> <remote sha>.
# GUARD_SCAN and GUARD_SELFTESTS replace the two commands (used by pre_push_guard_selftest.py only).
SCAN=${GUARD_SCAN:-aibridge/ops/privacy_scan.sh}
TESTS=${GUARD_SELFTESTS:-aibridge/ops/run_selftests.sh}
url=${2:-}
public=0
case "$url" in *github.com*) public=1 ;; esac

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
      echo "pre-push: GitHub takes only: $allowed (not ${rref#refs/heads/}). Push it to the internal remote instead." >&2
      exit 1
    fi
  done
fi

"$SCAN" --push || exit $?
[ "$public" = 1 ] && exec "$TESTS"
exit 0
