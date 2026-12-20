# Sourced by ops/run_selftests.sh: a fingerprint of the parts of a git config file that a broken test could damage.
#   repo_cfg_sum <config file>    prints a sha256 of: core.bare, core.worktree, core.hooksPath, user.*, remote URLs, include/includeIf,
#                                 extensions.* (sorted, so the order of the lines does not count)
# Left out on purpose: [branch "..."] and [worktree]-style bookkeeping, fetch refspecs and the like. Other sessions create
# branches and worktrees while the battery runs, and those lines changing made the guard fail runs that had broken nothing.
repo_cfg_sum() {
  git config --file "$1" --list 2>/dev/null \
    | grep -Ei '^(core\.(bare|worktree|hookspath)=|user\.|remote\.[^=]+\.(push)?url=|include\.|includeif\.|extensions\.)' \
    | LC_ALL=C sort | sha256sum | cut -d' ' -f1
}
