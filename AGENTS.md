# Working on bridgeai (for any coding agent or contributor)

Short rules. The long ones live in `aibridge/ops/PIPELINE.md` (build, test, deploy) and `aibridge/ops/MOVE_STACK_HOST.md`.

## Branches and worktrees
- One branch per change, from `origin/main` (`git fetch origin` first: a local `main` can be far behind).
- If the main checkout holds someone else's uncommitted work, do not touch it. Work in a clean worktree:
  `git worktree add -b <branch> ../bridgeai-wt-<name> origin/main`.
- Build, push and deploy from a clean tree. Commit before running the selftests (a pass is remembered per clean tree).
- Keep branches short-lived: merge and delete when done, and remove the worktree with `git worktree remove` (never `rm -rf`) at the same time.
  A branch idle for weeks is a cleanup candidate: archive it first (a tag `archive/<branch>` on the internal remote only), then delete it.
  Never reuse a branch name while the old branch still has commits that no remote holds. ([trunk-based development](https://trunkbaseddevelopment.com/short-lived-feature-branches/), read 2026-12-11)

## Remotes: what goes where
- **Internal remote** (the Gitea on the LAN, named `gitea`): takes every branch and tag. Push work there as often as you like: it is the backup of work in
  progress and where review happens. Only the privacy scan runs on that push.
- **`origin` (GitHub, public)**: takes only `main` and the branches listed in `git config bridgeai.githubBranches` (default: `main`; the usual setting is `main` and `release`). The hook refuses any other
  branch, then runs the privacy scan and every selftest. Deleting a remote branch is always allowed. `origin` stays the name of GitHub: the deploy gate checks `origin/main`.
- Nothing reaches GitHub that was not first on the internal remote and passed the scan. Branches that hold internal documents stay on the internal remote.
- Set up once per clone: `git remote add gitea <url>`, `git config --add bridgeai.internalHosts <a part of that url>` (a remote that does not match is
  treated as public: an unset or mistyped setting fails closed), `aibridge/ops/privacy_scan.sh --install` (again whenever `ops/pre_push_guard.sh` changes: the hook is a copy).
- Never `--mirror`, `--all` or `--tags` to GitHub, and never a bare `--force` anywhere (`--force-with-lease`). Gitea's push mirror pushes every branch and tag, so it
  is not used to feed GitHub. ([git-push](https://git-scm.com/docs/git-push), [Gitea 1.21 mirror code](https://github.com/go-gitea/gitea/blob/release/v1.21/services/mirror/mirror_push.go), read 2026-12-11)
- The hook is a guard against mistakes, not a wall: `--no-verify` skips it and a clone without it has none. Never bypass it (`--no-verify`, `PRIVACY_SCAN_SKIP=1`)
  for a change that touches personal or operational data. If the internal remote is down there is no bypass: the work stays in local branches.
- Once something is public, rewriting history does not undo it (forks, cached views, pull-request refs keep it): the first push to GitHub is the only one that
  counts. ([GitHub: removing sensitive data](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository), read 2026-12-11)

NVIDIA driver work goes to the `nvidia-driver` subagent (`.claude/agents/nvidia-driver.md`; `aibridge/NVIDIA_DRIVER.md`).

## What is never committed
- Keys, tokens, passwords, cookies, `.env` files.
- Personal data of any person who uses the system: names, chats, files, per-person settings, per-person incident details.
- Operational details of a real installation: addresses and topology of a network, hardware events, uptimes, private host names.
- Private notes and research live outside the repository (the git-ignored `local-notes/`); only things that are tested and general go into the repo.
- Examples and tests use synthetic data.
- Large binaries and model files (they stay in history after deletion, on every remote): use the blob store, see `aibridge/BLOB_STORAGE.md`.

## Language and commits
- Code comments, docs and commit messages are in English. Commit messages say what changed and why, in neutral words.
- Documentation changes with the code in the same commit: a behaviour that is not written down is not finished.

## Tests
- `aibridge/ops/run_selftests.sh` runs every offline selftest. The pre-push hook always runs the privacy scan on what that remote lacks, and the selftests only for a push to GitHub.
- A new behaviour comes with a selftest that fails without it. Never lower or delete a test to make a change pass.
- Do not test through a real person's bot or profile. Use the guest stack (`ops/ask_guest.py`).

## Push and deploy
- Push to `main` and deploy only when the operator says so. A deploy goes through `aibridge/ops/pipeline.sh` (see PIPELINE.md),
  never by copying files by hand, and never while someone else is editing the tree it ships.
- A deploy refuses code older than what production runs; a rollback on purpose is `ALLOW_OLDER_THAN_DEPLOYED=1`.
- Do not push a branch that holds commits with private content: remove them first (they are not in any remote until pushed).

## End of a round
Committed, pushed (if the operator asked), selftests green, docs updated, and the operator told in plain words what was done,
what was not, and what is left.
