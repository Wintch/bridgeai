---
title: Image pipeline (build, smoke, guest, canary, deploy)
scope: how a change to the Hermes image reaches every stack
when_to_use: any change to the Dockerfiles, start_hermes.sh, router.py, gateway.py, patches/ or a pinned version
related: [build_local.sh, staging_local.sh, image_smoke.sh, redeploy_router.sh, recreate_hermes.sh, deploy_ops.sh, deploy_sched.py, deploy_log.py, run_selftests.sh, lib/pipeline_env.sh, lib/lane_lock.sh, lib/ssh_mux.sh, wake/waker.py, canary_selftest.py, pipeline_overlap_selftest.py]
---
# Image pipeline

One path from a commit to every stack, run the same way each time by `ops/pipeline.sh`. Heavy work (builds, smoke tests,
parallel containers) runs on the operator's machine; the Docker host only loads a finished image and recreates stacks.

| Stage | Command | Where | Stops when |
|---|---|---|---|
| build | `ops/pipeline.sh build` | operator's machine (`ops/build_local.sh`, BuildKit state on an ext4 image in `BUILD_DIR`); pushed to the private registry, or a tar | the build or the push fails |
| smoke | `ops/pipeline.sh smoke [TAR]` | local staging Docker (`ops/staging_local.sh`) | a selftest fails, a check that passes on the baseline fails on the new image, or `router_smoke.py` fails inside it |
| guest | `AIBRIDGE_HOST=... ops/pipeline.sh guest [TAR]` | Docker host, guest `prueba` only | the load fails or the guest does not answer `/health` |
| canary | `AIBRIDGE_HOST=... ops/pipeline.sh canary TAR STACK` | Docker host, one real stack | the stack, the host's canary support, the disk, the backup (must list `state.db`) or the recreate fails |
| canary-undo | `AIBRIDGE_HOST=... ops/pipeline.sh canary-undo STACK [--restore]` | Docker host, that stack | no marker, a missing backup (`--restore`), or the recreate fails |
| deploy | `AIBRIDGE_HOST=... ops/pipeline.sh deploy [TAR] [stack ...] [--include-canary]` | Docker host, every stack except canaries | the test battery has not passed for this tree, nothing is left once the canary stacks are skipped, the tar is not this commit's, the deploy remote's `main` does not have it, or `deploy_ops.sh` / `redeploy_router.sh` fails |
| prepare | `AIBRIDGE_HOST=... ops/pipeline.sh prepare` | build machine (battery, build, smoke) and guest `prueba` | the tree is not committed, a stage fails, or the battery fails (the build is then discarded) |

`ops/pipeline.sh all` runs build and smoke and prints the guest and deploy commands: those two touch the Docker host and
run only when the operator says so.

The fast order for a commit is `ops/pipeline.sh prepare`, then push `main`, then `ops/pipeline.sh deploy` (see "Prepare: the battery
beside the build"). The deploy checks that the commit is in the `main` of one remote: `origin`, or the one named by
`git config bridgeai.deployRemote`. The pre-push hook (`ops/privacy_scan.sh --install`) treats a remote as public unless its URL contains
one of the strings in `git config bridgeai.internalHosts`: a public remote takes only `main` (more with `bridgeai.githubBranches`), after
the privacy scan and the whole test battery (a remembered pass counts); an internal one takes every branch after the privacy scan.

## The test battery's temporary files

`ops/run_selftests.sh` gives every test a `TMPDIR` of its own inside the run's work folder and removes it when the test ends, so what a test
creates with `tempfile` and does not remove does not stay in `/tmp` (a full `/tmp` fails the tests that need free space there). A test run by
hand, outside the runner, still cleans up only what it removes itself (run it that way to inspect what a failing test left). An interrupted
battery stops its tests before it removes their stubs.

## Prepare: the battery beside the build

Measured on 2026-12-01: the push's test battery took 161-234 s, then build 46-92 s, smoke 41-57 s and guest 44-49 s ran one after the other,
so 292-432 s passed before the deploy could start. Build, smoke and guest do not need the battery's verdict to run, only the deploy does.
`ops/pipeline.sh prepare` (committed, clean tree) therefore:

1. starts the battery of HEAD's tree in the background (`ops/run_selftests.sh`, log `BUILD_DIR/logs/selftests-<rev>.log`; it takes the
   `selftests` lane and remembers its pass by tree, as always); `PREPARE_SELFTEST_JOBS` sets how many tests run at once (default: the battery's own);
2. runs `build`, `smoke` and `guest` as their own stages (each with its lane lock), smoke and guest on this revision's build; smoke is told
   (`SMOKE_SELFTESTS=0`) to leave the selftests to the battery beside it;
3. checks the battery before each stage: once it has failed, the next stage does not start (a guest is never touched for a failed tree);
4. waits for the battery at the end.

A failed battery **discards** the build: its files in `BUILD_DIR/out` (tar, digest, phases) are removed, so no later deploy can pick them,
and guest `prueba`, when the guest stage had put it on the build, is put back on `latest` (recreated, or, when it is awake, left an update note
for the waker as `redeploy_router.sh` does). Nothing was deployed: no stack but the guest saw the build. A stage that fails stops `prepare`;
the battery then goes on alone and its pass, if any, is still remembered.

The deploy stage keeps the old guarantee: before anything is logged or touched it runs `ops/run_selftests.sh` for this tree (the battery
gate). A remembered pass answers at once; a battery of the same tree still running is waited for through its lane lock and its pass read
afterwards (`run_selftests.sh` looks for a remembered pass before it waits for the lane and again once it has it, so a caller never waits
minutes behind a battery whose answer it already has: smoke and `deploy_ops.sh` waited up to 4.4 and 3 minutes that way on 2026-12-01);
no pass runs the battery there.

The trade: the battery and smoke share this machine's cores. The battery runs `min(CPUs, 8)` tests at once and smoke two image checks
(Chromium, and a CPU Blender render with `BLENDER_DIR`) in staging, so both run somewhat slower side by side than alone. The lane locks
that matter stay: one battery at a time (two batteries were ~1.5x slower and broke timing tests), one build, one smoke, one deploy. The
battery's timing-sensitive tests still run alone after the parallel ones, and a test that fails among the parallel ones is retried alone
(a pass alone is FLAKY, not a failure). Lower `PREPARE_SELFTEST_JOBS` when the battery gets flaky beside smoke. The guest stage puts a
build whose battery has not ended yet on guest `prueba` only (never on a person's stack); a failed battery takes it back.

## The pipeline at a glance

Machines by role: the **build machine** (the operator's, with BuildKit, the private registry and the staging Docker), the **Docker
host** (every stack, the waker) and the **always-on VM** (each person's data, served to the Docker host over NFS; untouched by a
deploy). Arrows carry the protocol.

```mermaid
flowchart LR
  subgraph SRC["Source"]
    wt["working tree"] -->|"git push over SSH<br/>public remote (main only): privacy scan + every selftest<br/>internal remote: privacy scan"| gh[("git remotes: public (main), internal (all branches)")]
    gh --> cw["clean worktree of main<br/>(one per deploy)"]
  end
  subgraph BM["Build machine"]
    cw -->|"pipeline.sh build<br/>docker buildx bake (remote driver)"| bk["BuildKit container<br/>(cache on BUILD_DIR)"]
    bk -->|"HTTPS, own CA, basic auth: pusher<br/>only new layers"| reg[("private registry<br/>tag build-REV, digest file")]
    reg -->|"HTTPS pull by digest: puller"| stg["staging Docker-in-Docker"]
    stg --> sm{"smoke: selftests in the image,<br/>baseline compare, router_smoke<br/>(no network)"}
  end
  sm -->|"fails"| stop["stop: nothing reaches the host"]
  sm -->|"ok: pipeline.sh deploy"| ops
  subgraph DH["Docker host"]
    ops["deploy_ops.sh<br/>tar over SSH: ops scripts, user units"] --> pull
    pull["docker pull by digest over HTTPS (puller)<br/>tag latest + build-REV, keep prev- for rollback<br/>(fallback: tar over SSH, docker load)"] --> sched
    sched{"deploy_sched.py<br/>next recreate while load per CPU is under 0.75,<br/>RAM stays above the reserve, awake at most max_awake"}
    sched -->|"stack asleep"| rec["recreate_hermes.sh per stack<br/>flock recreate lock, docker compose up,<br/>HTTP /health, config + keys verify"]
    sched -->|"stack awake: skipped"| pend["update_pending note"]
    rec --> slp["waker: unused recreated brain<br/>goes back to sleep at once"]
    pend -->|"when idle (waker)"| rec
  end
  VM[("always-on VM<br/>persist, workdir")] -. "NFS (data only)" .- rec
  rec --> log["deploys.log: one phase line each,<br/>rc line with recreated / skipped / failed"]
  log --> cl["CHANGELOG.md entry<br/>(git push with the next change)"]
```

| Hop | Protocol | Auth | What moves |
|---|---|---|---|
| working tree → git remotes | git over SSH | the operator's key; the pre-push hook blocks a privacy hit (every remote) or a failing selftest (a public remote) | commits |
| BuildKit → registry | HTTPS (TLS with our CA) | basic auth, push account (password file, a throwaway client config) | only the layers the registry lacks |
| registry → staging, registry → Docker host | HTTPS, pull **by digest** | basic auth, pull account | the new layers; the digest is the integrity check |
| build machine → Docker host | SSH (`tar` stream, `scp`, remote commands) | the operator's key | ops scripts, units, files the Dockerfile copies |
| deploy → stacks | local Docker socket, `docker compose` | host user | containers recreated |
| recreate → stack | HTTP `/health` on the stack's bridge | none (host-local) | readiness |
| deploy ↔ waker | files in `ops/wake/` (`*.update_pending`, `*.booted_image`, `*.recreate.lock` with flock) | file permissions | who updates when, who may stop a brain |
| always-on VM → Docker host | NFS | export restricted to the host | each person's data (never touched by a deploy) |

## Details

- **TAR** is a build's file, by default the newest `.tar` or `.digest` in `BUILD_DIR/out` (see "Registry" below). Its name carries the commit (`aibridge-hermes-agent-<rev>.tar`, `-dirty`
  when built from uncommitted changes); the deploy stage refuses a `-dirty` tar and a tar that is not HEAD's.
- **Baseline** for the smoke comparison: `BASELINE=<image tag in staging>`, by default the build of the newest other tar, which
  is normally what production runs. Set it explicitly when several experimental tars exist.
- **Smoke checks** (`ops/image_smoke.sh`, one throwaway container, no network, no keys): OS and versions, ffmpeg encoders and
  AV1/x264 encodes, ImageMagick (text, resize, AVIF write), PDF create/read/raster, OCR in eng/spa/rus, QR (zbar and the
  `/opt/qrlibs` stack), pandoc with weasyprint, typst, the Python libraries the skills import, yt-dlp, network tools,
  no compiler in the runtime image, a headless Chromium screenshot and PDF, the Hermes CLI and, with `BLENDER_DIR`, a CPU
  Blender render. A check that fails on both images (today: ImageMagick reading PDF, which needs Ghostscript) is reported
  but does not stop the pipeline.
- **Guest stage**: the tar is loaded, `aibridge-hermes-agent:latest` is put back on the image it had (so no stack changes and
  the deploy's rollback tag stays right), and the guest is recreated on `aibridge-hermes-agent:build-<rev>` through
  `guests/prueba/image.override.yml`. A person then tries it: a normal chat, a document (PDF in and out), an image or video,
  a QR. The deploy stage removes the override and puts the guest back on `latest`. When the guest stage saw the guest answer `/health`
  on this build (it writes `ops/wake/guest-prueba.guest_stage_ok`, the build and the image id, only then; cleared when the stage starts and
  with the override) and the guest (managed by the waker) still runs that image, the deploy does not recreate it a second time: it is left out of `redeploy_router.sh`'s list,
  and once `latest` is that same image it is only recorded as booted on it (`ops/wake/guest-prueba.booted_image`, the waker's first-boot
  estimate; an older update note is dropped). When `latest` turns out to be another image (a tar fallback, a failed pull) it is recreated
  as before (an update note when it is awake). A guest stage that FAILED (no note) leaves the guest to `redeploy_router.sh`, recreated
  and checked as before, never recorded as booted. Asked for alone (`deploy TAR guest-prueba`) it is recreated as asked.
- **Canary stage**: one real stack on a new image while every other stack and `latest` stay where they are (the guest stage's idea,
  on a person's data; use it for a change that needs real history, such as a Hermes upgrade). In order:
  1. Refusals before the stack is touched: bad name (`user50` has no per-stack compose and cannot be a canary), an earlier canary of
     the stack, a Docker host whose `recreate_hermes.sh` / `waker.py` do not know canaries yet or whose waker started before its
     `waker.py` was updated (`CANARY_SKIP_WAKER_CHECK=1` skips only that last check), and too little disk (`MIN_FREE_GB` plus the
     size of the stack's persist dir).
  2. The tar is loaded (tag `aibridge-hermes-agent:build-<rev>`) and `latest` is put back on the image it had.
  3. The marker `ops/wake/<stack>.canary` (JSON: image, rev, time, backup path) and the override
     `stacks/<stack>/canary.override.yml` (the pinned image and `hostname: <stack>`) are written first, then the stack is stopped
     gracefully (it flushes its state), then its persist dir is tarred into
     `~/backups/keep/<stack>-pre-canary-<rev>-<date>.tar.gz` by a throwaway container (the files are root-owned); the archive is
     verified to list `state.db`, otherwise the stage aborts and removes marker and override.
  4. `ops/recreate_hermes.sh <stack>` recreates it on the override and waits for `/health`; the stage then checks image and
     hostname and prints the undo commands. A failed recreate keeps the marker (the stack stays pinned) and says how to retry or abandon.
  A fixed hostname matters because the v0.23.1 lease patch needs the same hostname across recreates.
  While the marker exists: the waker plans, announces and applies no update to `latest` for that stack and logs once that it is
  pinned (`updates.py`, `Stack.canary_pinned`); it only ever `docker start`s the existing container, which keeps its image across
  sleep and wake; `recreate_hermes.sh` adds the override to **every** recreate of the stack (a Telegram token change, the
  deploy, a manual run) and verifies the pinned image instead of `latest`; `redeploy_router.sh` refuses to touch a stack that has
  a marker.
- **Canary-undo**: stops the stack, removes marker and override, recreates it on `latest`. With `--restore` the backup is extracted
  first (checked before anything is stopped): the stack's persist dir is renamed `persist.canary-<time>` (root-owned, kept for
  you to inspect or delete) and the pre-canary archive becomes the new `persist`. Without it the data the canary wrote is kept,
  which a newer Hermes may have migrated: restore when going back to an older image.
- **Deploy stage**: `ops/deploy_ops.sh --apply` (ops files, user units and the language packs; a language or a file the repository no longer
  has is removed from the Docker host's `locales/`, kept in the backup first), then `ops/redeploy_router.sh` with `IMAGE_DIGEST` (a pushed
  build; its tar, when there is one, as `IMAGE_TAR` for the fallback) or `IMAGE_TAR`:
  every sleeping stack is recreated and verified; an awake one gets `ops/wake/<name>.update_pending` and the waker applies it
  when the stack is idle (exit code 3 means some were left to the waker). Restart the waker only when `deploy_ops.sh` says
  its unit or code changed, and never while an update is running. It starts only after the battery gate (see "Prepare"). The image
  prune (old `build-*` and `prev-*` tags, unused build cache) runs after the last recreate (it took 6-21 s on the way to the first one;
  the disk guard still prunes before the pull when the host is short of space), and `recreate_hermes.sh` compares the persisted copy with
  the container at once and then every second, still up to 120 s (it slept 5 s first, and nearly every stack agreed at the first look).
- **Never older than production**: both deploys (image and hosts-only) refuse when HEAD does not contain the commit in `BUILD_DIR/out/DEPLOYED`
  (`git merge-base --is-ancestor`), right after the check that HEAD is in the deploy remote's `main`, before the battery gate and before any `deploys.log` line.
  Being in that `main` is not enough: a stale checkout is in it too. No `DEPLOYED` (a first deploy) passes; a `DEPLOYED` commit the repository
  does not know cannot be compared and refuses. A rollback on purpose: `ALLOW_OLDER_THAN_DEPLOYED=1 ops/pipeline.sh deploy ...` (it says so on stderr).
- **One ssh connection**: the stages that reach the Docker host (guest, canary, canary-undo, deploy) open one ssh connection once the host
  answers and share it with every `ssh` and `scp` they run, also inside `deploy_ops.sh`, `redeploy_router.sh` and `deploy_sched.py`'s host reads
  (`ops/lib/ssh_mux.sh`: a private folder under `XDG_RUNTIME_DIR` holds the socket and two wrappers first on `PATH`; the socket is named
  by ssh's `%C` hash of the destination, so only an ssh to the Docker host rides on it and `git fetch` to an ssh remote or another machine
  connects on its own; ended and removed when
  the stage exits; the master ends by itself after 2 idle minutes, so one left behind never keeps the host awake for long, and after ~60 s
  without an answer from the host, so a cut link fails the sessions on it instead of hanging every later ssh). A deploy opened ~120 connections, each with its own key exchange.
  Each recreate (minutes long) keeps its own connection, so the shared one carries only a few sessions at once (sshd's `MaxSessions`). No
  master (the host asleep, no `XDG_RUNTIME_DIR`, `SSH_MUX=0`): every ssh connects on its own as before.
- **Changelog**: when the deploy went through (exit 0 or 3), the stage records the build. `ops/changelog.py add` puts an entry at the top
  of `aibridge/CHANGELOG.md` (the commit subjects since the revision it replaced, the image id, a note when some stacks were left to
  the waker); `ops/changelog.py show [N]` prints the newest entries. The file is left changed in the tree: commit it with the next
  change (the next `deploy` refuses a dirty tree until then). One more line per deploy goes to the private `BUILD_DIR/out/deploys.log`
  (time, revision, replaced revision, image, host, the stacks still pending): per-stack and host details never go in the repo.

## Registry

The build goes to a private registry instead of a 2.4 GB tar: BuildKit pushes only the layers the registry lacks, and the hosts pull only
the layers they lack. Measured on 2026-11-27 for a change to one text file the image copies: build 15 s with the push (1.5 s of it) against
23 s with the tar export (10.8 s of it); the Docker host's pull 4.0 s (the tar path sent and loaded all 2.4 GB); staging's pull 7.3 s against
17.5 s for loading the tar.

- **Settings** (never in git): `REGISTRY=host:port` and, when they differ from the defaults, `REGISTRY_CA`, `REGISTRY_PUSH_USER`,
  `REGISTRY_PUSH_PASS_FILE`, `REGISTRY_PULL_USER`, `REGISTRY_PULL_PASS_FILE`, `IMAGE_DELIVERY`, from the environment or the untracked
  `BUILD_DIR/pipeline.env` (KEY=VALUE lines, read, not run; `AIBRIDGE_HOST` may live there too). `ops/lib/pipeline_env.sh` has the
  defaults (the CA and password files under `BUILD_DIR/registry/`). Passwords are read from their files into a throwaway client
  config for the one command that needs them; they are never printed, never in argv and never left in `~/.docker`.
- **Modes** (`IMAGE_DELIVERY`): `registry` (the default once `REGISTRY` is set) writes `BUILD_DIR/out/aibridge-hermes-agent-<rev>.digest`
  (the pushed image's `sha256:` digest, tag `<registry>/aibridge-hermes-agent:build-<rev>`); `tar` is the old docker-archive export,
  kept as the fallback for a few weeks; `both` does the two. Without `REGISTRY` everything works as before.
- **By digest**: the registry has no per-account rights, so the hosts never trust a tag: the deploy, guest and canary stages pull
  `<registry>/aibridge-hermes-agent@sha256:<digest>` (Docker checks every layer against it), name it (`latest` and `build-<rev>` on deploy,
  only `build-<rev>` for guest and canary) and drop the digest name. The image stays local: a wake never needs the registry, which lives
  on the operator's machine and is not always on.
- **Fallback**: a pull that fails puts `latest` back and uses the tar of the same revision when there is one, saying so in capitals
  (`REGISTRY PULL FAILED ... falling back to the tar`); with no tar nothing is recreated and the message says to check the registry or
  rebuild with `IMAGE_DELIVERY=tar`. Smoke falls back the same way.
- **BuildKit** verifies the registry with its CA through `BUILD_DIR/buildkitd.toml` (written by `build_local.sh`). The BuildKit container
  reads it at start, so `build_local.sh` recreates it once when it was started without it (its cache is in the ext4 image and stays);
  builds hold `BUILD_DIR/buildkit.lock` shared, the recreate needs it exclusive, so it never happens under a running build.
- **One-time setup of a host** that pulls: the CA in `/etc/docker/certs.d/<registry>/ca.crt` and
  `docker login <registry> -u <read account> --password-stdin < <its password file>`. Staging gets both per pull (`staging_local.sh pull`).
- **Retention**: the registry keeps every pushed build. Delete old manifests by digest (the registry runs with deletes enabled) and
  run its garbage collection now and then; not automated yet.

## Parallel recreates

`redeploy_router.sh` hands the stack list to `ops/deploy_sched.py`, which runs `ops/recreate_hermes.sh <stack>` for as many stacks at once
as the Docker host can take. The next one starts when the 1-minute load per CPU is under `DEPLOY_LOAD_PER_CPU` (0.75), MemAvailable minus
what the recreates in flight still have to take minus this stack's need stays at or above the waker's `reserve_mb`, and the awake
on-demand brains (people's + recreates in flight; always-on brains do not count, as in the waker) stay within the waker's `max_awake`
(both read from the host's `ops/wake/stacks.json`). A stack's need is its largest brain `peak_mb` in the host's telemetry
(`~/.local/state/telemetry.db`, 14 days), never below its `est_brain_mb`, `DEPLOY_DEFAULT_NEED_MB` (1000) without a row. Starts are at
least `DEPLOY_LAUNCH_GAP_S` (3) apart so the load and memory show the previous boot; a stack found awake is started at once and takes no
gap (its recreate only refuses it); with nothing in flight one starts anyway (the deploy always moves on). `DEPLOY_MAX_INFLIGHT=1` gives the old one-by-one order. A failed recreate never stops the others: each stack's lines are
printed (prefixed with its name) when it ends, then a table of every stack's result. The skip of awake stacks and their
`update_pending` notes are unchanged; `redeploy_router.sh` exits 1 when any recreate failed, else 3 when any stack was left to the waker.
The limits in use, `max_inflight` (0: no cap) and `load_per_cpu`, are printed by `deploy_sched.py` and the pipeline (`deploy: recreate
limits ...`) and written on the `recreates` phase line and on the deploy's start and end lines in `deploys.log`, so a trial such as
`DEPLOY_MAX_INFLIGHT=3` shows in the log next to its times. Their defaults are unchanged.

A recreated stack nobody used goes back to sleep at the waker's first tick after `recreate_hermes.sh` released its lock and nothing runs
in it (`waker.py`, `sleep_after_recreate`); before, the boot counted as activity and the idle rule kept it up ~10 minutes. The scheduler
times that stop while other recreates still run; a stack it is watching takes no `max_awake` slot (it is idle and about to stop; its memory
still counts through MemAvailable). The deploy ends with the last recreate: stops not seen by then are logged `pending` (the waker stops them
and logs when). `DEPLOY_WAIT_STOPS=1` waits for every stop, up to `DEPLOY_STOP_WAIT_S` (150 s) each, as before. Always-on and warm stacks stay
up as before.

## Hosts-only deploys and what reaches the bots

`ops/change_kind.py` tells, from the files a commit touched, whether it reaches the bots (a COPY/ADD source of `Dockerfile.hermes-agent`, or
the Dockerfiles themselves) or is the hosts' (waker, deploy, timers, GPU host), docs, or tests. When nothing that reaches the bots changed
since the build production runs (`BUILD_DIR/out/DEPLOYED`), `build` and `smoke` skip the image (the selftests still run) and `deploy` only
ships the ops files (`deploy_ops.sh --apply`), writes the deploy log (`delivery=hosts-only`) and a changelog entry: no stack is recreated and
DEPLOYED keeps naming the image in production. `IMAGE_FORCE=1` builds and deploys the image anyway. Before its first ssh the deploy (hosts-only included) probes the Docker host; only if it does not answer it asks the wake service once (`WAKE_URL` from the environment or `BUILD_DIR/after_batch.env`, motive `pipeline-deploy`) and waits up to `HOST_WAKE_WAIT` s (180), saying so when the service answers "en espera por consumo"; if the host never comes up it exits non-zero naming the cause (asleep, still queued, wake service unreachable, no `WAKE_URL`) with nothing changed. Each changelog entry groups its commits
under "For the bots", "Hosts" and "Docs and tests", so what people may notice is read first.

## Deploy log

`BUILD_DIR/out/deploys.log` gets, per deploy: a `deploy-start` line, one `phase` line per phase (`build`, `export`, `push` or `tar` from
the build's own `BUILD_DIR/out/<name>.phases`, `smoke`, `deploy_ops`, `selftests`, `ship`, `pull` or `load`, `prune`, per stack
`recreate` (result ok / awake / failed), `health` and `stop`, `recreates` (wall time), `guest`, `total`), then the end: the classic
`<iso> rev=... prev=... image=... host=... rc=...` line for a deploy that went through, with `delivery`, `recreated`, `skipped_awake`,
`failed`, `results` (stack:result), `total_s`, `max_inflight` and `load_per_cpu` added before `pending=` (still the rest of the line), or a `deploy-end` line for one
that did not. New lines never carry a `rev=` key, so a reader of the classic lines sees what it saw before. The counts are what the deploy
itself did; `pending=` stays the notes left on the host at the end. `python3 ops/deploy_log.py show [N]` prints the last deploys with
their phases (it reads the older line shapes too).

## The test battery and the lanes

`ops/run_selftests.sh` (the pre-push hook, `smoke`, `deploy_ops.sh`, `redeploy_router.sh`) remembers a pass per clean tree. It reads that
cached pass BEFORE it takes the `selftests` lane lock (`ops/lib/lane_lock.sh`): a caller whose exact code already passed answers at once
instead of waiting for a battery that runs for another session (`smoke` and `deploy_ops` waited up to 4.4 and 3 min that way). Under the
lock it computes the key again from the tree as it is then and checks once more, so a caller that waited for a battery of the same code
reads its pass instead of running it twice, and a pass is only ever recorded for the tree the tests ran on. The tests start longest first:
the last run's time per test is kept in `<git common dir>/selftest-times` and `ops/selftest_order.py` orders by it (a test with no time yet
starts first); the results still print in the list's order. `ops/selftest_order_selftest.py` checks all of this in a throwaway repo.

## After every batch: checks, and telling people what is known broken

`python3 ops/after_batch.py [--wake [--place NAME]] [--chat]` (from the build machine, host details in the untracked
`BUILD_DIR/after_batch.env`) runs one pass over what people use: every stack's brain on latest (or its update pending a few hours at most),
the waker active and without tracebacks, failed user units, disk, the guest, the wake service, the registry, and the GPU host when awake
(gate, failed units, root disk under 80 %, its sleep timer, the card), and the design guide: `design_guide.sites` fails when the sites guide
(`DESIGN_TOOLS_DIR`) changed after the `guia-sitios@SHA` that `SKILL_design_guide.md` was derived from, `design_guide.plugin` when the
installed frontend-design plugin differs from `skills_vendor/frontend-design`, and `docker_host.design_suggestions` counts what the bots
suggested for the guide (`ops/design_suggestions.py` on the Docker host lists them; `done STACK` once folded in). `--wake` adds the wake drill (wake service → ssh, timed), `--place`
opens and closes a place through the gate with its own token (desktop answering, no restart, timed; a place already open is not touched),
`--chat` one short message to the guest. Every pass also reads the unlocks (`gpu-host/unlocks.py`, read-only, no root): `unlock.pc.*` on
the build machine when it runs the home model, `unlock.<docker host>.*` (zram, governor, memory) and `unlock.<gpu host>.*` (persistence, power
caps, CPU driver and EPP, the services' flags as `run_services.sh` creates them with the host's `host.env`, known only with `GPU_REPO`, the
ComfyUI version) when awake; expected values in
`BUILD_DIR/unlocks.json` (shape: `ops/unlocks.json.example`), only a drift fails. `--battery chat|full|auto` runs the guest test battery
(`ops/ask_guest.py --battery`, tasks in `ops/guest_battery.json`): each task timed and judged pass/slow (a slow one runs once more first, unless it continues an earlier task's session),
`guest.battery.<task>` checks; `auto` with `--battery-since REV` is full when code of media, the gateway, the gate or the router changed (not docs or selftests), else chat;
not run while the Docker host sleeps;
`--battery-if-gpu-awake` never wakes the GPU host for it. A task is skipped, not failed, while something else would spoil its time (a lane
lock, the stacks host short of memory, the GPU busy). Each check is compared with the previous pass (`BUILD_DIR/out/after-batch.json`): NEW failures
(the batch probably broke them; exit 1), STILL failing, FIXED. Run it after every deploy and after every batch of host changes.
Its build alerts (age, behind, review) also run on their own every 6 h on the always-on machine, from the rows the Docker host pushes
while it is awake, with no machine woken: `ops/build_watch.py`, [BUILD_WATCH.md](BUILD_WATCH.md) (`BUILD_ALERTS=watch` here then).

Each bot's inventory (`ops/bot_inventory.py`) compares its skills with the list of the image the bot's own container runs: a stack still
waiting for an update has the previous image's skills, which are not changes the bot made. The detector is always the newest image's. The
telemetry check counts a run in progress from its start, and reads from the journal whether the run before it failed.

What each feature is and how it is validated after a deploy (scripts and a validating bot): [FEATURE_MAP.md](FEATURE_MAP.md).

A problem whose fix has to wait is told to people when they use the feature, never hidden: `ops/feature_status.py set KEY --state off|degraded
--es TEXT [--ru ..] [--en ..] [--subs ..] [--stacks ..] [--hours N]` on the Docker host writes `feature-status.json` next to every stack's
`gateways.json`. `gateway.py` says the entry first for that verb (`off`: not tried, exit 3; `degraded`: said, then run) and `/estado` lists
them; the router reads the `llm_local` entry for the home model, so a known outage of the home model is told the same way. `clear KEY`
when fixed. `after_batch.py` prints the `set` line for a failing check that maps to a feature.

### The close, by itself
At the end of every deploy (full or hosts-only) `ops/closing.py` prints one block: each repo's uncommitted files and commits not pushed
(this one plus `CLOSE_REPOS`), the deploy's rc, `after_batch.py` with NEW failures apart from the known ones, and a wait (up to
`CLOSE_WAIT_MIN`, 25) until the machines in `CLOSE_MACHINES` sleep, read from the wake service's `/estado` (never by ssh: a login keeps a
host up). It ends with `CLOSE OK` or what is pending; with NEW failures the block also goes to `CLOSE_NOTIFY_CMD` (the operator's ops bot).
`CLOSE=0` skips it; it never changes the deploy's rc. Settings live in BUILD_DIR/after_batch.env.

## Rules


- Commit before building what you mean to deploy; push before the deploy stage. `prepare` may run before the push: the deploy waits for
  the battery's pass of the tree either way.
- No redeploy while other work is editing the tree: `redeploy_router.sh` ships the working tree's files.
- When the main checkout holds someone else's uncommitted work, build, push and deploy from a clean worktree of main
  (`git fetch origin && git worktree add --detach ../bridgeai-wt-deploy origin/main`: a local `main` can be hundreds of commits behind); `ops/run_selftests.sh` drops git's hook variables, so the pre-push
  hook is safe there.
- Staging never holds live keys or a live Telegram token, and its crons stay off.
- Keep at least 25 GB free on the Docker host (`redeploy_router.sh` checks, and prunes every `build-*` tag that is not
  latest plus all but the newest two `prev-*` rollback tags).
  `MIN_FREE_GB` (default 25) sets that limit for the pipeline's guest and canary stages and for `redeploy_router.sh`. It can be lowered
  for a deploy when the new image shares almost all its layers with the running one, because then it adds little disk. Lower it
  only after checking that; a base rebuild writes about 10 GB of new layers.
- The deploy stage always puts guest `prueba` back on latest.
- A canary needs the canary-aware `recreate_hermes.sh` and `waker.py` on the host first: commit, `ops/deploy_ops.sh --apply`, restart
  the waker (when no stack is waking), then run the canary. `deploy` does not refuse while a canary exists: it deploys to every stack
  except the canary stacks (the stacks named after the tar, else every stack in the host's `ops/wake/stacks.json`, minus the canaries) and
  prints one line per skipped canary, `<stack>: canary on <image>, left pinned; end it with ops/pipeline.sh canary-undo <stack> [--restore]`.
  The canaries stay on their test build; `latest` moves as usual and the guest follows it. It exits 1 when no stack is left. Only
  `deploy --include-canary` ends every canary marker on the host (marker and override removed, also for stacks that are not in the deploy list), after its other checks and `deploy_ops.sh` have passed and
  right before `redeploy_router.sh`, which then gets the original stack list (the pre-canary backup stays in `~/backups/keep`).
  `redeploy_router.sh` itself still refuses a stack with a marker.
- A tar must be rebuilt after committing (`<rev>` is the commit it was built from) before it is used for a canary or a deploy.
