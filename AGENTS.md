# Working on bridgeai (for any coding agent or contributor)

Short rules. The long ones live in `aibridge/ops/PIPELINE.md` (build, test, deploy) and `aibridge/ops/MOVE_STACK_HOST.md`.

## Branches and worktrees
- One branch per change, from `origin/main` (`git fetch origin` first: a local `main` can be far behind).
- If the main checkout holds someone else's uncommitted work, do not touch it. Work in a clean worktree:
  `git worktree add -b <branch> ../bridgeai-wt-<name> origin/main`.
- Build, push and deploy from a clean tree. Commit before running the selftests (a pass is remembered per clean tree).

NVIDIA driver work goes to the `nvidia-driver` subagent (`.claude/agents/nvidia-driver.md`; `aibridge/NVIDIA_DRIVER.md`).

## What is never committed
- Keys, tokens, passwords, cookies, `.env` files.
- Personal data of any person who uses the system: names, chats, files, per-person settings, per-person incident details.
- Operational details of a real installation: addresses and topology of a network, hardware events, uptimes, private host names.
- Private notes and research live outside the repository (the git-ignored `local-notes/`); only things that are tested and general go into the repo.
- Examples and tests use synthetic data.

## Language and commits
- Code comments, docs and commit messages are in English. Commit messages say what changed and why, in neutral words.
- Documentation changes with the code in the same commit: a behaviour that is not written down is not finished.

## Tests
- `aibridge/ops/run_selftests.sh` runs every offline selftest; the pre-push hook runs the privacy scan and then the selftests.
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
