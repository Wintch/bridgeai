---
title: Always-on workers - scheduled jobs away from the sleeping Docker host
scope: the worker runner (workers/worker.py), the host-side apply step (workers/apply.py), the job types (subs, jobnight, revista), who owns which file, the pull/push rules, local data (local_workdir), the events, installing it on an always-on host, moving a job off a stack, and the agenda runner (agenda-tick, recordatorio, moving a fixed timer into the person's agenda), the send-only route (bot_token_file, workers/bot_token_file.py), notice hours and push per type (avisos.py, the held notices' queue)
when_to_use: a scheduled or always-running job wakes a person's stack; adding a job type to the worker; a file the worker pushed looks wrong; moving a cron off a stack or back; planning the broker's WORK_<type> queues
related: [BACKGROUND_TASKS.md (worker.py bg-tick), workers/worker.py, workers/revista_job.py, workers/agenda_file.py, workers/bot_token_file.py, avisos.py, avisos_selftest.py, worker_avisos_selftest.py, worker_agenda_selftest.py, worker_botfile_selftest.py, AGENDA.md, trabajos.py (registrar), workers/apply.py, workers/install.sh, workers/workers.json.example, workers_selftest.py, worker_revista_selftest.py, subs_new.py, subs_fetch.py, jobnight.py, jobpush.py, ops/wake/on_wake.d/50-job-summary, ops/job_summary.py, ops/project_publish.py (host_awake), ops/project_sync.py, ops/lib/bus.py, start_hermes.sh (jobnight), hub/hub_client.py (hub digest), SKILL_revista.md, gateway.py (avisos_cron), NOTICES.md, hub/HUB.md, worker_s7_selftest.py, ops/stack_nonroot.sh]
---
# Always-on workers

**Rule (operator, 2026-11-27): a person's bot wakes only because a person talks to it.** Scheduled or always-running work moves to an
always-on machine: one of the Proxmox hosts that never sleep, a Debian VM with Docker. The Docker host that holds the stacks suspends
itself when idle; until now two Hermes crons woke it (and a stack) on their own:

| Type | The cron it replaces | What it runs (already in the stacks' image) | Default schedule | What goes back to the person |
|---|---|---|---|---|
| `subs` | `subs-nuevos`, every 3 h, `--no-agent --script subs_new.py --deliver telegram` | `/root/.hermes/scripts/subs_new.py` (calls `/usr/local/bin/subs-fetch`) | `*-*-* 00/3:00:00` | new subtitle files, the scan state, notice files |
| `jobnight` | `jobnight`, 04:30, `--no-agent --script jobnight.py --deliver local` | `/root/.hermes/scripts/jobnight.py` (= `jobpush.py --night`) | `*-*-* 04:30:00 <person's zone>` | the night summary (merged), early-alert lines |
| `revista` | `revista`, 07:30, an AGENT job (`hub digest` + the model), `--deliver telegram` | `/usr/local/bin/hub revista` (the older name of `hub digest`, which every image knows), then one model call made by the worker itself (section 10; local data only) | `*-*-* 07:30:00 <person's zone>` | the magazine on Telegram (the stack's own bot, through the always-on Bot API server), `revista/<date>.md` |

A **worker** is one run of one job type for one person: a one-shot container of the stacks' own image on the always-on machine, fed
with a local copy of exactly the files the script reads, and whose results go back to the person's workdir on the Docker host by fixed
ownership rules. The job names only its TYPE and the person's paths (workers.json); the method (what to copy, how to run, what goes
back) lives in worker.py. No broker yet: files.

```
 always-on host (systemd --user timers)                                Docker host (asleep most of the time)
 worker.py run <type>  ──ssh true? ── no ──► use the last copy (or skip)
        │ yes                                                          aibridge/stacks/<stack>/workdir/  (the person's)
        ├─ pull: rsync ◄─────────────── only the files the job reads ── descargas/ (registered channels) | jobfinder/ + .prefs.json
        ├─ docker run --rm <image> (no keys, caps, timeout) on copy/
        ├─ outputs -> outgoing/   (wait there while the host sleeps)
        └─ push (and every few min: worker.py sync, when awake):
             rsync outgoing/ ─────────────────────────────────────────► aibridge/worker-inbox/<stack>/<type>/ (the worker's)
             ssh: apply.py (one-shot container of the image, as root) ─► by the ownership rules into the workdir
```

## 1. Who owns which file

The worker never writes a file the person or their bot owns. A file it owns goes back; a file both sides write goes back only when the
host's copy is not newer; anything else stays on the worker. Nothing is ever deleted on the Docker host (no `--delete` towards it).

**subs** (the person's `/workdir/descargas`; only `channels.json`, the folders it registers and `.subs-cooldown` are copied: the rest of
their downloads never leaves the host)

| File | Owner | Pull (host -> worker) | Push (worker -> host) |
|---|---|---|---|
| `channels.json` (the registry: the person adds channels through their bot) | person | always, the host's wins | never |
| `<channel>/*.srt` already on the host | person | when the worker lacks it (`--ignore-existing`) | never |
| `<channel>/*.srt` the worker's run created | worker | - | only when that name does not exist on the host; never replaced; a file the person deleted after a push is not sent again |
| `<channel>/.nocaps.tsv .unavailable.tsv .ids.cache .subs-progress.json`, `.subs-cooldown` (scan state, the pause) | shared | when the host's is newer (`--update`) | when the host's is not newer |
| `.subs-metrics.jsonl .subs-stall.json .subs-slot-* .subs-list-*` (the schedule's own bookkeeping) | worker | never | never |
| `.subs.lock .todo.txt *.vtt *.part` (transient) | - | never | never |
| `/workdir/.worker-notices/subs-<time>.txt` | worker | - | new files only |

The shared scan state is "last writer wins by time": if the person's bot runs `subs-fetch` by hand on the stack while the worker also
works, a line of `.nocaps.tsv` can be lost; the cost is asking a few videos again, never a lost subtitle. Two places downloading at once
also share one address's rate limit (`.subs-cooldown` travels both ways, the newer wins), so keep the hand runs on the stack rare.

**jobnight** (the person's `/workdir/jobfinder`, without `.git/ output/ reports/ interview-prep/ batch/logs/`, plus `/workdir/.prefs.json`)

| File | Owner | Pull | Push |
|---|---|---|---|
| code, `node_modules/`, `portals.yml`, `config/`, `cv.md`, `jds/`, tracker (`data/applications.md`), `data/pipeline.md` | person (and project_sync for the code) | always, the host's wins (`--delete` on the LOCAL copy only, the worker's files excluded) | **never** |
| `/workdir/.prefs.json` (`avisos`, `lang`) | person | always (mounted read-only) | never |
| `data/.jobpush-pending.json` (the night summary) | worker -> person | never | **merged** into the host's file under jobpush.py's own lock (`data/.jobpush-pending.lock`), with jobpush.py's merge rules, so a summary still waiting there is kept and added to |
| `data/.jobpush-state.json` | split | only `closing_told`, `expired_told`, `last_message`, `night_done` (what the hand-over and an old stack run write) are merged in | never |
| `data/scan-history.tsv jobpush.log .jobpush-carry.json scan-runs.tsv run-timings.tsv` | worker (seeded once from the host) | only when the worker has none | never |
| `data/.jobpush-prescan.json .jobpush-running .jobpush-chain.out jobpush-scan.log *.lock` | worker | never | never |
| `/workdir/.early-signals.jsonl` (ops/early_alert.py's sink) | append-only | - | lines appended (known keys only) |

**jobpush --night writes person-owned files**: the scan (`scan.mjs`, through `scheduled-chain.mjs`) appends the new offers to
`data/pipeline.md`, which the person's bot also edits. Copying it back would undo whatever the bot did there since the pull. So only the
summary goes back (the safe option). It carries every offer with its link, title and company; when the person gets it (waker hook
`50-job-summary` on Telegram, the router on the web chat, or the bot's own `--pending peek/ack`), `--pending ack` writes `push-last.md`
on the host, and "evaluá" works on those offers as before. What changes: the host's `pipeline.md` no longer receives the night's
offers. On the worker, the offers its runs added are remembered (`pipeline-added.jsonl`, 14 days) and added again to the LOCAL
`pipeline.md` after each pull, so an offer carried to the next night (more than 40 new, or the time budget) is not lost. If the operator
wants them in the host's `pipeline.md` too, the safe way is a person-side merge (the bot or a stack hook appends under scan.mjs's
pipeline lock), not the worker.

## 2. Pull and push

- **Awake?** `ssh -o BatchMode=yes -o ConnectTimeout=8 aibridge@<host> true` (ops/project_publish.py `host_awake`). Asleep means
  "later": no pull, no push, never a wake, never an alert.
- **Pull** only when awake, right before a run. Asleep: the run uses the last copy; with no copy yet, it is skipped
  (`skipped_host_asleep` with `has_copy=false`). A pull that fails with a copy present runs on the copy.
- **Push** right after a run when awake, else the outputs wait in `<state_dir>/<stack>/<type>/outgoing/` and `worker.py sync` (timer,
  every `sync_every_min`, default 2) sends them once the host is up for any reason. The worker writes only into its inbox
  (`aibridge/worker-inbox/<stack>/<type>/`, the aibridge user's), then runs apply.py on the host: by default in a one-shot container of
  the image as root with `--network none` (the workdir's files belong to the stack's root, as for ops/project_sync.py's node_modules);
  `"apply": "direct"` uses the host's python3 as aibridge. Applied files leave the inbox; a failed one stays and is retried.
- **Timing of the summary**: the Docker host sleeps at 04:30, so the summary usually reaches the host when someone next uses it. If the
  person's own Telegram message is what wakes it, the `50-job-summary` hook may run before the sync lands (sync every 2 min, a stack boot
  takes 80-145 s): then the summary waits for their next wake. On the web chat the router reads it on every answer, so there it is never late.

## 2b. Local data (`local_workdir`)

When the operator has moved a person's workdir to the always-on machine itself (it lives there, and the Docker host mounts it back over
NFS), copying it back and forth is pointless: the data is already where the worker runs. A person with
`"local_workdir": "/abs/path/to/their/workdir"` (instead of `remote_workdir`) runs in **local mode**:

- no pull, no push, no ssh, no "is the host awake?" (an asleep Docker host does not matter); `host` may be left out of the config when
  every person is local;
- the container mounts the **real** folders: jobnight `<local_workdir>/<jobfinder_dir>` (rw) and `<local_workdir>/.prefs.json` (ro);
  subs `<local_workdir>/<subs_dir>` (rw). Same image, caps, limits, no keys, no gateways.json, no shared store;
- jobnight works **in place, exactly as the stack's own cron did**: jobpush writes the night summary (merged under its own lock with
  one still waiting), its state and the pipeline in the person's jobfinder. So the ownership table of section 1 does not apply to
  those files in this mode; the person's bot and the night run share them as they did when both ran in the stack;
- only what the cron printed or sent elsewhere goes through apply.py, run on this machine with the same rules (`apply`: `docker` = a
  one-shot container of `host_image` as root with no network; `direct` = this python3): the early-alert lines (appended, known keys)
  and the subs notices (`.worker-notices/`, never replaced);
- the files the job wrote are **not** chowned to the worker's user (they stay the stack's, as its own cron left them).
- in an **S7 space** (section 4b) every container that writes there runs as the person's agent, so what it leaves is the agent's.

Move the job off the stack the same way (section 7). The Docker host still delivers the summary (waker hook `50-job-summary`, the web
router): it reads the same file through its NFS mount.

## 3. Notices (what the cron delivered to Telegram)

`subs_new.py` prints only when a human must know (a rate limit, a failure, a backlog stalled for 24 h); Hermes delivered that to
Telegram. The worker never sends Telegram messages. **Choice:** each printed block becomes a file
`/workdir/.worker-notices/subs-<UTC time>.txt` in the person's workdir (never replaced), plus a `notice` event (a count) for the
operator. The bot is told in SKILL_downloads.md where they are. At the person's next Telegram message, the wake hook
`ops/wake/on_wake.d/60-worker-notices` (`ops/worker_notices.py`) sends them through the stack's own bot and moves each to
`.worker-notices/sent/`; a person at verbosity "critical" is not sent these machinery notices (moved to `skipped/`, NOTICES.md).

## 4. The container

`docker run --rm --restart=no --network bridge` (the default bridge, never the host network) of `image` (the stacks' image, the same
build), `--memory/--memory-swap`, `--cpus`, `--pids-limit` and a hard timeout from `types.<type>` (on timeout: `docker kill`, event
`failed` reason `timeout`). The stacks' hardening profile: `no-new-privileges`, `--cap-drop ALL` plus CHOWN DAC_OVERRIDE FOWNER KILL
SETGID SETUID NET_RAW (ops/container_hardening.py). Root inside, because the scripts live in `/root/.hermes/scripts`; the files the job
wrote are given back to the worker's user at the end (`chown -R`). Mounted: only the local copy (and for jobnight the prefs read-only,
a two-line `timezone:` file and an out folder). No `.env`, no keys, no `gateways.json`: `job_decide` (the person's Gemini key) is off
in the worker, and the scan reads the boards itself (no hub store). Container output stays on the worker in `last-run.log` (mode 600).

## 4b. S7 spaces: written as the person's agent

A stack whose agent runs unprivileged (S7, `ops/stack_nonroot.sh on`, shared group B28) has its folders owned by the agent's uid 10001,
with the stack's shared group (`STACK_SHARED_GID`, 10002), setgid, group rw. A worker container running as root there would leave root
files (0644 or 0600) the agent can read at best but never edit (a root jobnight leaves root:root 0600 files in the jobfinder's data/, a
root revista leaves root:<group> 0644 magazines). So the worker reads the space's own folder before each run (`space_user()`): when
`local_workdir` belongs to uid 10001, is setgid and its group is not root, **every container that writes into the space runs as
`10001:<that group>`, with umask 007 and no capabilities**, exactly as the agent's own cron would have run:

| Writer | Root stack (as before) | S7 space |
|---|---|---|
| subs, jobnight (local data) | root + the stacks' capabilities | `--user 10001:<gid>`, `umask 007`, no capabilities |
| `hub digest` (writes `.revista.json`, `.hub-read.json`) | root + CHOWN/DAC_OVERRIDE/FOWNER | the same as subs |
| agenda one-shots (`agenda_file.py`: the lock, the heartbeat, the replaced agenda) and the work ledger (`trabajos`) | root + the same three | the same as subs |
| apply.py (notices, early-alert lines, the magazine, the merged night summary) | root one-shot, files 0644, folders 0755 | still a root one-shot (it serves root stacks and the remote mode too): in a folder that is the agent's, setgid, what it creates is 0660 / 2770 and given to `10001:<the folder's group>`; with `apply: direct` (no root) setgid gives the group and the mode gives it rw |
| the space reader of the revista (persist, read-only) | root + DAC_OVERRIDE | unchanged: it writes nothing |
| subs, jobnight in **remote** mode (a copy on this machine) | root, then `chown -R` to this user | unchanged: the outputs reach the person's workdir only through apply.py |

Why root is kept where it is: the copy mode works on this machine's own folders, which are this user's; the space reader only reads (the
person's `persist/.env` is 0600); apply.py must also serve root stacks and the Docker host's inbox, and it adopts the folder's owner
itself, so one rule covers every mode. Its one-shot has no CAP_FSETID, so a chmod there would clear the setgid bit of a folder whose
group root is not in: a folder apply.py makes in an S7 space is created 2770 by mkdir itself (umask 007, setgid inherited) and is never
chmodded after its chown.

**The early-alert folder.** jobnight writes its early-alert lines into this machine's `<state_dir>/<stack>/jobnight/copy/out/`. In an S7
space that folder becomes this user's with the space's group, setgid, 2770, so the container (uid 10001, in that group) can write and
this user can take the lines afterwards. **This user must be in the space's group** (the S7 shared group: the always-on machine's worker
user is in it by design). When it is not, jobnight fails with `failed reason=space_group` before any container starts, and
`worker.py check` prints, per local person, `space <stack>: root stack` or `space <stack>: S7, its containers run as 10001:<gid> with
umask 007` (and says when this user is not in that group).

Nothing to configure: the worker follows the space. `ops/stack_nonroot.sh on <stack>` (or `off`) on the Docker host changes the folder's
owner, and the next run picks it up. Selftest: `worker_s7_selftest.py` (`WORKER_S7_DOCKER=1` also runs a real container as 10001).

## 5. Events

Every step is one line in `<state_dir>/events.jsonl` (mode 600, append-only) and, when ops/lib/bus.py finds its config
(`$BUS_CONFIG` or `~/.config/aibridge-bus/bus.json`, the same switch the waker uses for BUS_ON), the same event on the bus, sent
synchronously (a one-shot command cannot wait for a background queue). Subjects `ev.worker.<type>.<event>`:

| Event | When | Payload (besides `stack`, `run`) |
|---|---|---|
| `skipped_host_asleep` | a run found the host asleep (`step` pull or push) | `has_copy`, `waiting` |
| `skipped` | another run holds the lock, or nothing to run | `reason` |
| `pulled` | the copy was refreshed | `files`, `channels` (subs), `secs` |
| `started` | the container starts | `copy_age_s` |
| `done` / `failed` | the run ended (`failed`: `reason` timeout, exit, docker, pull, pull_no_channels, pull_no_jobfinder, push_rsync, push_apply, data_root_elsewhere; revista: section 10) | `secs`, `rc`, `new_files`, `state_files`, `notices` / `pipeline_new`, `pending`, `signals` / revista: section 10 |
| `notice` | the job printed something for a human | `count` |
| `pushed` | outputs applied on the host | `files`, `secs`, `applied`, `kept_host`, `merged`, `appended`, `errors` |

Ids, counts, durations and short enums only: the emitter drops any other value. Never text, paths, channel names or offers.

## 6. Install on an always-on host

1. A Debian VM with Docker, rsync, python3; a user in the docker group (that is root-equivalent on that VM: keep the VM for this).
2. This user's ssh key in the Docker host's `aibridge` `authorized_keys`; first connection by hand once to accept the host key.
3. The image: copy the tar the build machine made (`ops/build_local.sh`, the same `IMAGE_TAR` ops/redeploy_router.sh takes, with its
   `.sha256`) to this host.
4. A checkout of the repo (or just `aibridge/workers/` and `aibridge/ops/lib/bus.py`), then
   `aibridge/workers/install.sh --dry-run` (prints every step and the units), then `IMAGE_TAR=<tar> aibridge/workers/install.sh`.
   The first run writes `~/.config/aibridge-workers/workers.json` from the example and stops: fill in `host`, the people (stack,
   `remote_workdir`, `timezone` for jobnight) and the schedules, run it again. It installs `~/.local/lib/aibridge-workers/`, one timer
   per type plus `aibridge-worker-sync.timer`, and says when `sudo loginctl enable-linger <user>` is still needed.
5. Optional: the bus config, `~/.config/aibridge-bus/bus.json` (mode 600), as on the Docker host.
6. Try it: `systemctl --user start aibridge-worker-subs.service`, `journalctl --user -u aibridge-worker-subs`,
   `python3 ~/.local/lib/aibridge-workers/worker.py status`, `tail ~/.local/share/aibridge-workers/events.jsonl`.

A new image of the stacks: load its tar here too (`IMAGE_TAR=... install.sh`), so the worker runs the same scripts as the stacks.

## 7. Moving a job off a stack (and back)

The operator does this on the Docker host, while the stack is awake (`docker ps --format '{{.Names}}' | grep <stack>` gives the Hermes
container, `stack-<stack>-hermes` or the operator stack's own name). Only after the worker's first run of that type succeeded
(`worker.py status`, event `done` then `pushed`):

```
C=<the stack's Hermes container>
# subs
docker exec $C sh -c 'grep -qsx subs-nuevos /workdir/.worker-jobs || echo subs-nuevos >> /workdir/.worker-jobs'
docker exec $C hermes cron pause subs-nuevos
# jobnight
docker exec $C sh -c 'grep -qsx jobnight /workdir/.worker-jobs || echo jobnight >> /workdir/.worker-jobs'
docker exec $C hermes cron pause jobnight
# revista (section 10)
docker exec $C sh -c 'grep -qsx revista /workdir/.worker-jobs || echo revista >> /workdir/.worker-jobs'
docker exec $C hermes cron pause revista
docker exec $C hermes cron list        # each moved job shows as paused
```

Paused, not removed: a paused job is skipped by the waker (no wake), stays in the list (nothing recreates it), and is one command from
coming back. `/workdir/.worker-jobs` (one job name a line) is what keeps it paused: start_hermes.sh resumes `jobnight` at every boot
when `/avisos` is noche, and `gateway pref alerts noche` resumes it too, unless the file names it (both read it since this change:
**the image with it must be deployed first**, or the next boot resumes `jobnight`). The bot's skills say not to resume or recreate a
job named there. `ops/install_subs_tools.sh` with CRON=1 only creates `subs-nuevos` when it is missing, so a paused one stays.

Back to the stack: remove the line from `/workdir/.worker-jobs`, `docker exec $C hermes cron resume <job>`, and take the person's job
out of workers.json (or the whole type's timer: `systemctl --user disable --now aibridge-worker-<type>.timer`).

## 8. Adding a type

A subclass of `Job` in worker.py: `pull()` (what the script reads, and who owns it), `container()` (mounts and env, never a key),
`before_run()/after_run()` (what goes to outgoing/), `apply_args()`, and its section in apply.py. Then its ownership table here,
a test in workers_selftest.py and a `types.<name>` entry in the example.

## 9. Next: the broker

Today the "ticket" is a workers.json entry (type + stack + paths) fired by a timer, and the queue is a folder: `outgoing/` on the
worker, the inbox on the host. With the broker (local notes: broker phase 3, job distributor): a `WORK_<type>` JetStream stream
(workqueue, `discard new`), ONE durable pull consumer per type shared by every worker that can run it (an asleep host simply does not
pull), explicit ack after the push is applied, `MaxDeliver` with explicit `nak` delays. The ticket keeps the same fields, as references
only: `id`, `type` (the capability), `stack`/`owner`, `inputs` (the remote paths), `budget` (timeout, memory, cpus), `ttl`,
`privacy_class`. The timers become producers of tickets; `run` becomes "pull one ticket"; the `ev.worker.*` events already published
in shadow mode are the trace to compare against before anything acts on the bus.

The GPU gate's shared line (`gpu-host/gate/README.md`, "Shared line") is the step before `WORK_<capability>` for the GPU services: one
arrival-order line per card with a ticket, a position and an ETA. On the broker the ticket becomes the message (job, capability, stack,
units), "only the head is granted" becomes "the gate pulls one when a slot is free", and position and ETA come from the stream's pending count.

## Locks across NFS (2026-11-27)

In local data mode the worker writes the person's files on the always-on machine while their stack reaches the same files over NFS. A
BSD `flock` taken on one side and the NFS client's lock on the other do not exclude each other on Linux, so the files both sides write
(`.jobpush.lock`, `.jobpush-pending.lock`, and apply.py's merge of the night summary) are locked with `fcntl.lockf` (POSIX), which nfsd
and a local process both honour. A new shared file needs the same: lockf, opened for writing.

## 10. The revista type (2026-11-27)

The stack `novedades` (and anyone with the hub's morning magazine) has a Hermes cron `revista` (`30 7 * * *`, `--deliver telegram`), an
AGENT job: one turn of the stack's own model that runs `hub digest` and writes the magazine from its output. It woke the Docker host
every morning. The `revista` type does the same turn on the always-on machine, without a Hermes, so the Docker host stays asleep. **Local
data only** (section 2b): the person's space (workdir, persist) and their hub folder live on this machine. The pieces are in
`workers/revista_job.py`; `RevistaJob` in worker.py runs them in this order, under the run's hard deadline (`types.revista.timeout_s`):

1. **Read the space, read-only.** A small script (`revista_job.READER`) reads `<local_persist>/cron/jobs.json` (the job named `job`,
   default `revista`: its CURRENT prompt, its schedule, paused or not), `<local_workdir>/.worker-jobs`, and from `<local_persist>/.env`
   and `<local_persist>/auth.json` (the credential pool, where `hermes auth add`, the keys page and ops/stack_keys.py keep a person's
   key) only the provider keys of router.py's CLOUD (`NVIDIA_API_KEY`, `TOKENHARBOR_API_KEY`, `GEMINI_API_KEY` or its .env name
   `GOOGLE_API_KEY`, `OPENROUTER_API_KEY`) and the bot's `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USERS` (start_hermes.sh writes both
   into `~/.hermes/.env`, which is persisted as `persist/.env`). The pool wins over .env, as in the router. Optional, same variables
   only: `local_stack_env` (the stack's compose `.env`, for a key given there) and `local_gateways` (the stack's gateways.json:
   `cloud_order`, and `local_only`, submarine mode, which skips the run). `local_persist` defaults to `<local_workdir>/../persist` (the
   stack folder's layout). persist/.env is the stack root's, mode 600, so with `apply: docker` the script runs as root in a one-shot
   container of the image (`--network none`, persist and workdir mounted read-only, DAC_OVERRIDE only); with `apply: direct` this
   python3 runs it (the worker's user must be able to read those files). Its one JSON line stays in memory.
2. **The rules before any work.** Skipped (`skipped`, `reason`): `already_sent` (a magazine already went out today, in `timezone`, else
   this machine's zone), `no_job` (the job is gone from jobs.json: the person or the operator removed it), `not_moved` (`.worker-jobs`
   does not name it: the stack still owns the job, and two magazines a day would be wrong), `job_active` (named there but still enabled
   in the stack: its own cron would send one too), `local_only`. Failed (`failed`, `reason`): `local_missing`, `persist_missing`,
   `hub_missing`, `read_<code>`, `no_prompt`, `no_bot` (no `bot_api` in workers.json, no token, or no allowed user: nothing is sent and
   the model is not called), `no_key` (no key for any CLOUD provider).
3. **`hub digest`** (run as `hub revista`, its older name, so an older image works too) in a one-shot container of the stacks' image: `--network none`, no `-e`, no keys, the caps and limits of
   `types.revista`, the person's hub folder (`local_hub` = `<hubdata>/people/<stack>`, what the stack sees at `/hub`) read-only at
   `/hub` and the workdir at `/workdir` (the hub client keeps its window there: `.revista.json`, `.hub-read.json`, exactly as in the
   stack). A non-zero exit with its own plain message ("not attached", "no feed yet") is passed on to the model, so the person is told;
   a docker error, an empty output or a hang (`docker kill`) fails the run (`hub_docker`, `hub_empty`, `hub_timeout`).
4. **The model.** One OpenAI-compatible chat request (not streamed): system = a short note that this is the scheduled magazine run, made
   without tools; user = the job's prompt with the sentence that says to run `hub digest` replaced by a pointer, then "Here is the
   output of `hub digest`:" and the output. **NOTHING NEW still goes to the model**: the job's own prompt says what to answer then (one
   short line), and a person who edited the prompt gets their own rule. Providers in router.py's CLOUD order (the copy in
   revista_job.py is checked against router.py by the selftest), the stack's `cloud_order` names first (`cloud_order` in workers.json,
   else gateways.json's); the first with a key, the next on an HTTP error, an empty answer or a timeout (`model_timeout_s` per call,
   default 180); OpenRouter requests carry the router's zero-data-retention preferences. All fail: `failed reason=model`.
5. **Delivery.** `sendMessage` through the stack's own bot, at the Bot API server named in workers.json (`bot_api`, the always-on
   machine that serves this stack's bot; the base URL only), to each allowed user, plain text, in pieces of at most 4096 (UTF-16 units,
   cut at a blank line or a line end), link previews off. A person whose first piece fails gets no further pieces (no half magazine).
   Nothing sent at all: `failed reason=send`, and the next run is not counted as "already sent".
6. **The file.** The text is saved as `<workdir>/revista/<YYYY-MM-DD>.md` through apply.py (`--type revista`; `apply` docker or
   direct as for the other types): a new file only, `<date>-2.md`, `-3`, ... when that name exists; never replaced. The bot knows it
   (SKILL_revista.md). Saved also when the send failed, so the bot can give it on request.
7. `done` (or `failed`) with counts only: `secs`, `hub_rc`, `digest_chars`, `tries`, `model_secs`, `last_code` (`200`, `http_500`,
   `timeout`, `empty`, ...), `provider` (nvidia, tokenharbor, gemini, openrouter), `answer_chars`, `pieces`, `users`, `sent`,
   `send_failed`; `started` adds `prompt_chars`, `keys` (how many) and `schedule_differs` (the job's cron is not the timer's time).

**Never logged**: a key, the bot token (it is part of the Bot API URL: an error is reduced to a code), the prompt, the digest or the
answer. There is no `last-run.log` for this type.

**Ownership.** The revista run only CREATES `<workdir>/revista/<date>.md` (apply.py, as root through the one-shot container; in an S7
space the new file is the agent's, 0660, section 4b). It reads
`persist/.env`, `persist/auth.json` and `persist/cron/jobs.json` read-only and never writes anything in persist: not `state.db`, not
`jobs.json` (the job's `last_run_at` stays as the pause left it), not the memories. `hub digest` updates `/workdir/.revista.json` and
`/workdir/.hub-read.json` as it does in the stack. **Never start a second Hermes (or any other SQLite writer) on the same `state.db`
over NFS**: the stack's Hermes owns it, SQLite locking over NFS is not reliable, and two writers corrupt it. This is why the revista is a
one-shot with its own model call and not "a Hermes on the always-on machine".

**The schedule** is the timer (`types.revista.schedule`, `*-*-* 07:30:00 <zone>`, `Persistent=true`: a machine that was off at 07:30
runs it at boot, and `already_sent` keeps it to one a day). If the person moves the job (`hermes cron edit revista --schedule ...`), the
`started` event says `schedule_differs=true`: change `types.revista.schedule` and rerun install.sh. After a failed model call or send, a
rerun by hand within 30 minutes gets the same digest back (hub_client's repeat rule), so nothing is lost:
`systemctl --user start aibridge-worker-revista.service`.

**Enable it (operator).**
1. On the always-on machine: the person's hub folder must be there (hub/HUB.md, the hub on the always-on machine). In workers.json add
   `types.revista` (the schedule with the person's zone) and under the person (`local_workdir` already set):
   `"jobs": {"revista": {"local_hub": "<hubdata>/people/<stack>", "bot_api": "http://<bot api host>:<port>", "timezone": "<zone>"}}`
   (`local_persist` only when persist is not `<local_workdir>/../persist`). Then `aibridge/workers/install.sh` (it installs
   revista_job.py and the `aibridge-worker-revista` timer) and `python3 ~/.local/lib/aibridge-workers/worker.py check`.
2. Retire the Hermes job in the evening, after that day's magazine went out (a hand-over in the morning gives two that day), while the
   stack is awake, on the Docker host (section 7):
   ```
   C=stack-novedades-hermes
   docker exec $C sh -c 'grep -qsx revista /workdir/.worker-jobs || echo revista >> /workdir/.worker-jobs'
   docker exec $C hermes cron pause revista
   docker exec $C hermes cron list        # revista: paused
   ```
   Paused, not removed: the worker reads its prompt from it every morning. Until both steps are done the worker skips (`not_moved`,
   `job_active`). `ops/revista_enable.sh --resume` would turn the stack's job back on: not while the worker has it.
3. The next morning: `tail ~/.local/share/aibridge-workers/events.jsonl` shows `started`, `pushed`, `done` with `sent` > 0.

Back to the stack: remove `revista` from `/workdir/.worker-jobs`, `docker exec $C hermes cron resume revista`, take the job out of
workers.json.

## 11. The agenda runner (2026-11-27)

The person's repeating work is an entry in their agenda, `/workdir/.agenda.json`, which their bot writes with `gateway agenda`
(AGENDA.md has the format, the lock and the contract). `worker.py agenda-tick` runs those entries here, **local data mode only**
(section 2b: the person's space lives on this machine), so nothing wakes the Docker host. Its timer, `aibridge-worker-agenda.timer`,
fires every `agenda_every_min` (top level of workers.json, default 1; `AccuracySec=1s`, a 5 s spread) and is installed by install.sh
with the others. A tick reads an agenda only when its file changed (inode, mtime, size), an entry is due, or the last read is 10 min
old (`READ_EVERY_S`, which also renews `.agenda-runner`): with `apply: docker` a read of the stack's root file is a container, and a
1-min tick would otherwise start one per person per minute. The cache is `<state_dir>/agenda-cache-<stack>.json`.

**One tick.** For each person with `local_workdir`: read the agenda (no lock: the gateway replaces it atomically) and the person's
`lang` (`/workdir/.prefs.json`); for each entry not paused, its due time (workers/agenda_file.py `due_at`: a cron at its next match in
the entry's `tz` after `last_run`, else after `created`; `every N` N after `last_run`, else at once). A due entry is started under the
lock (`agenda_file.start`: re-read, still there, not paused, still due, then `last_run` = now and `last_state` = `corriendo`), so two
ticks never run one due time twice, and a time missed while this machine was off runs once, not once per missed time. Then:

| Agenda type | How it runs | `listo` / `fallo` / `omitido` |
|---|---|---|
| `recordatorio` | in the tick: `params.text` (one line, at most 300 chars) with `revista_job.scheduled_header(label, HH:MM, lang)` first, through the stack's own bot (`sendMessage` at `bot_api`, to each of `TELEGRAM_ALLOWED_USERS`); no model call | sent to all / `no_bot` (no `bot_api`, no persist, no token or allowed user), `no_text`, `send`, `read_<code>` / - |
| `subs`, `jobnight`, `revista` | detached (`worker.py agenda-run`, its own process, so a reminder due meanwhile is not held up; the unit has `KillMode=process`), through the worker type of the same name, with that type's caps, timeout and lock | `done` / its `failed` reason / `not_configured` (no `types.<type>` or no `people.<stack>.jobs.<type>`), `job_active` (subs, jobnight: the stack's own cron `subs-nuevos` / `jobnight` is still on in `persist/cron/jobs.json`), `busy` (another run of the type holds its lock), the revista's own skips (`already_sent`, `not_moved`, `job_active`, `no_job`, `local_only`) |

Before a reminder is sent, the person's notice hours decide (section 13): a follow-up the bot decided, or one with its own `push`,
may wait in the person's notice queue instead (`last_state` `esperando_horario`, `resumen` or `proximo_mensaje`) and go out at the
window start, grouped. At the end, under the lock: `last_state` (only for the run that started at that `last_run`; a removed entry changes nothing) and
`paused: true` after a `once` entry; a failed reminder first gets its tries (AGENDA.md section 4: 1, 5, 15 min; then given up, the
operator told through ops/lib/notify.py, installed beside bus.py). A reminder sent 5 min or more late carries both times in its header,
one more than 24 h late is not sent (`omitido too_late`, a FAILED ledger line for the bot). Every 30 min (5 min after a failed check)
the runner checks it can deliver through each stack with `bot_api` (persist read + `getMe`; `no_route` only after two failed
checks in a row) and writes `.agenda-send` in the workdir for `gateway notice`. A given-up reminder is one `notify.send` message,
never an open alert. A `listo` or `fallo` run (the last try of a reminder) is recorded in the person's ledger, `trabajos record --origin
scheduled --agenda ID --label LABEL --state done|failed --start START --end END --kind subs|other [--reason REASON]` (the runner
still sends the older Spanish spelling, which every image accepts; AGENDA.md section 4), as a
one-shot of `host_image` (root, `--network none`, the workdir at `/workdir`, the caps of apply.py; in an S7 space as the agent, section
4b); with `apply: direct`, the
`trabajos.py` install.sh puts next to worker.py, with `TRABAJOS_DIR=<local_workdir>/.trabajos`. An `omitido` run did nothing and is not
recorded (the ledger takes only listo and fallo). An entry this runner cannot read (an unknown type, a bad schedule) is marked
`omitido` once (`bad_entry`), never retried every tick.

**What a scheduled run sends or leaves** starts with `🕖 Programado · <label> <HH:MM>` (ru, en: NOTICES.md), the entry's label and its
due time in its zone: the reminder, the revista, the subs notices (`.worker-notices/`). The jobnight summary is jobpush's own file,
delivered as before.

**Who touches the agenda file.** This process when `apply` is `direct`, or for a read when this user can read it, or for a write when
this user owns it; otherwise `workers/agenda_file.py` runs as root in a one-shot container of `host_image` (no network, the workdir
mounted, the script on stdin, the file's owner and mode kept, never wider than 0660; in an S7 space as the agent, section 4b; the lock
is created 0660 less the umask, so the bot and the runner both open it). The stack's bot writes the file over NFS as the stack's root, so with `apply:
docker` a due entry costs two or three such containers (start, end, and the read when the file is not readable here). The persist
read (the bot's token and allowed users, the stack's cron state) is revista_job's READER with `nokeys`: no provider key leaves it.

**Config.** Per person, besides `local_workdir`: `bot_api` (the Bot API server that serves this stack's bot, base URL only; else
`jobs.revista.bot_api`), `bot_token_file` (section 12: the bot's token and allowed users in their own file; then the reminders never
read persist) and `local_persist` (else `jobs.revista.local_persist`, else `<local_workdir>/../persist`). A person with only
reminders needs no `jobs` (and `types` may be `{}` when every person is local).

**Events** `ev.worker.agenda.<event>`: `due` (`entry`, `type`, `late_s`), `started` (`late_s`), `done` / `failed` / `skipped`
(`reason`, `secs`, `written`, `ledger_rc`, `once`; a reminder adds `users`, `sent`, `send_failed`, `pieces`); `skipped` with only
`stack` and `reason` (`local_missing`, `agenda_unreadable`) once when a person's agenda cannot be read. Never the text, the label or the
token. `worker.py status` adds one line per agenda: entries, paused, last states, the next due.

**The fixed timers give way.** `worker.py run <type>` (the type's own timer) skips a person whose agenda has an active entry (valid, not
paused) of that type: event `ev.worker.<type>.skipped reason=agenda`. One of the two runs, never both.

**Enable it (operator, on the always-on machine).**
1. `aibridge/workers/install.sh --dry-run`, then `aibridge/workers/install.sh`: it installs agenda_file.py and trabajos.py and the
   `aibridge-worker-agenda` timer. The image with `gateway agenda` and `trabajos record` must be the one here (`IMAGE_TAR=...`).
2. For reminders: `bot_api` under each person (or already in `jobs.revista`), then `python3 ~/.local/lib/aibridge-workers/worker.py check`.
3. Watch: `python3 ~/.local/lib/aibridge-workers/worker.py status`, `tail ~/.local/share/aibridge-workers/events.jsonl`.

**Moving subs, jobnight or revista from the fixed timer into the agenda** (per person, the stack awake, `C` its Hermes container):
1. Create the entry as the bot would: `docker exec $C gateway agenda add subs "every 3h"` (or `jobnight "30 4 * * *"`, `digest
   "30 7 * * *"`; the zone is the stack's `HERMES_TZ`).
2. Nothing else: from its next run the type's fixed timer skips that person (`skipped reason=agenda`) and the agenda runs the type.
   The stack's own Hermes cron stays paused as section 7 left it (else `job_active`); the revista still reads its prompt from the
   paused Hermes job (`no_job` without it). The fixed timer may stay installed: install.sh turns it back on anyway, and for a person
   with the agenda entry it only reads the agenda.
3. Back to the fixed timer: `docker exec $C gateway agenda remove ID` (or `pause ID`).

## 12. The send-only route: one bot token file per stack (2026-12-01)

**Why.** A reminder or a follow-up goes out through the person's own bot without waking the Docker host only when the runner here
can reach that bot's Bot API server (`bot_api`) and holds its token. Without `bot_token_file` the runner reads the token and the
allowed users from the stack's persist (READER `nokeys`, a root one-shot container when the file is root's). With it:

- `people.<stack>.bot_token_file`: a file on this machine with two lines, `TELEGRAM_BOT_TOKEN=` and `TELEGRAM_ALLOWED_USERS=` (the
  same names as the stack's `.env`). The runner reads only this file for that stack's reminders and its delivery check: no persist
  read, no container. A file it cannot trust is never replaced by the persist read: the stack is `no_bot` and `gateway notice`
  refuses at once.
- The runner uses the file only when it is a regular file (not a link) owned by the worker user, with no group or other bits (600),
  at most 4 KB, in a folder only its owner or root can write, with a token of a bot token's shape and at least one numeric user
  (worker.py `read_bot_file`; the refusal reasons `bot_file_missing|unreadable|type|owner|mode|size|dir|token|users` go in the
  reminder's event and in `worker.py check`). Two stacks' files holding the same bot are both refused (`bot_file_shared`): each
  stack polls its own bot, so one of them was made from the wrong `.env` and its reminders would reach the other stack's people.
- workers.json refuses a `bot_token_file` inside any person's space (the folder that holds their workdir and persist: the stacks see
  those over NFS), their persist or hub folder, the worker's `state_dir` (its containers mount parts of it), the repo checkout or the
  installed worker (each compared as written and with links resolved), a relative path or `..`, one without `local_workdir` and a
  `bot_api`, and one file for two stacks.
- **What the runner may do with a person's token is a list in the code**, `revista_job.BOT_METHODS` = `getMe`, `sendMessage`.
  `revista_job.bot_call` is the only place the workers build a Bot API URL, and it raises before any request for any other method
  (`logOut`, `close`, `setWebhook`, `getUpdates`, `sendDocument`, ...). It sends nothing for a token with a character no token has
  (`/`, `?`, `#`: a token read from a persist the stack writes could otherwise point the path at another method), and never through
  a proxy from the environment. Adding a method is a reviewed code change, never a config value. worker_botfile_selftest.py fails
  when another file builds a Bot API URL.
- **The honest limit.** A Telegram bot token is full power over that bot: Telegram has no send-only token. The restriction is our
  code (the list above) plus the file's permissions; anyone who reads the file can do anything the bot can. The worker user is in the
  docker group, which is root on this machine, so the file protects against the stacks (they never see it) and other users, not
  against root or this user. Keep the machine for this.
- `getMe` answered 401 or 404 means the token is no bot's (revoked, or the file is stale): `no_bot` at the first check, not
  `no_route`.

**Make a file** (operator, as root on this machine; the token never travels and is never printed). From the operator's checkout:

```
ssh ADMIN@ALWAYS_ON 'sudo python3 -I - create --env <persist of STACK>/.env --to /etc/aibridge-workers/bots/STACK.env --owner aibridge' \
    < aibridge/workers/bot_token_file.py
```

It reads the two variables from the stack's `.env` (a link is refused; a `.env` without a token, a web-only stack, is refused and
needs no file), creates the folder 0750 root:<owner's group> when missing (root's, so the worker user can read its file but not swap
it), writes the file 600 owned by `--owner` (umask 077, temp file, rename, fsync), reads it back and prints the first 12 hex of the
token's sha256 from both sides and the number of users. Then add `bot_token_file` (and `bot_api`) to the stack in workers.json and run
`python3 ~/.local/lib/aibridge-workers/worker.py check --send` as the worker user: `bot file STACK: ok (N allowed user(s)); getMe ok`.
The tool is not installed by install.sh on purpose: a script root runs must not live in a folder the worker user can write.

**Keep it current.** After the person's bot token or allowed users change: `... check --env ... --to ...` (same tool, stdin) says
`same` or `differs (token, users)`; run `create` again when it differs.

**Remove or revoke.** `... remove --to FILE` (it removes only a file that holds a bot token), or drop both `bot_token_file` and
`bot_api` from the stack in workers.json (dropping only `bot_token_file` sends the stack back to the persist read, not to `no_bot`):
the next reminder fails `no_bot` and, at its next delivery check, `gateway notice` refuses. Closing the network route to the stack's Bot API server stops the sends too. If the file
may have been read by someone else, the token itself must change: BotFather `/revoke` for that bot, the new token in the stack's
`.env` (the stack restarted as usual), then `create` again. Removing the file never revokes a token that already leaked.

**A filter in front of the Bot API server** (optional): allow only `POST /bot<token>/getMe` and `/sendMessage` from this machine and
refuse everything else (by default, so `/file/...` and other spellings of a method are refused too), with no access log or one that
leaves out the path: the token is in the path, and a default access log would write it to disk.

**Watching the files.** File integrity monitoring on the folder (changes, no content diffs: it holds secrets), and, where the machine
has auditd, a read watch on it whose only expected reader is the worker user's python3; anything else is an alert. Rule texts and ids
are the operator's (private notes).

## 13. Notice hours and push per type (2026-12-01)

**Why.** Operator: "working hours o activate push, ambas, y push para algunas tareas y no para otras". A person's bot must not write
at 03:00 about something that can wait, and a reminder the person asked for must still arrive at its time. The rules are in ONE
module, `aibridge/avisos.py` (its docstring has the table), used by this runner (installed beside worker.py), by the image
(`/usr/local/lib/aibridge/avisos.py`: `gateway notices`, `gateway notice`, jobwatch, the aibridge-jobs plugin).

| Notice type (stored as) | Default push | Outside the hours |
|---|---|---|
| `reminder` (`recordatorio`): a time the person asked for (`gateway notice at|in`) | `always` | goes out anyway |
| `follow-up` (`seguimiento`): a follow-up the bot decided (`--follow-up`) | `hours` | checked at its time, sent at the window start |
| `job` (`trabajo`): a long job finished (jobwatch) | `hours` | sent at the window start |
| `news` (`novedades`): periodic news (the revista; jobs found) | `digest` | no push: one daily digest inside the window, or the person's next message, whichever first |
| `problem` (`problema`): a failed send or job the person asked for | `always` | goes out anyway |

Values: `always`, `hours`, `digest`, `never` (only with the next message). A task may carry its own `push` (`always`, `hours`,
`never`; the agenda entry's `push`, a jobwatch file's `push`); it wins over the type's value, except on a `problem`: there only
`always` counts (a task's "hours"/"never" is about its result, not its failure; the person's own setting for problems still applies).
`gateway notices` shows and takes the English names; the files (`.avisos.json`, the queue, agenda entries, jobwatch files) and the
operator's `people.<stack>.avisos` in workers.json keep the stored Spanish ones: `siempre`, `horario`, `resumen`, `nunca` and the
kinds in parentheses above (avisos.py maps the words, so both are accepted).

**Where the settings live.** Defaults in avisos.py (08:00-22:00); the operator's default per stack in workers.json,
`people.<stack>.avisos` (`desde`, `hasta`, `resumen`, `push: {type: value}`, `tareas`: `cada` | `al_final`, how background tasks are told; the person's `gateway notices tasks each|at_end` wins) and `people.<stack>.timezone` (else the zone of the
person's jobnight or revista job); the person's own in `/workdir/.avisos.json`, written only by `gateway notices` (the bot runs it when
the person says "no me escribas después de las 21"). The person's wins. The runner writes its base to `/workdir/.avisos-base.json`
with its heartbeat, so the stack side (jobwatch, `gateway notice`'s note) decides the same. The window is wall clock in the person's
zone: a DST change moves nothing (a start inside a skipped hour is the first moment after the jump).

**What the runner does.** A reminder due now: `avisos.decide` by its `tipo_aviso` and `push`. Send = as before. Else the text goes to
the person's queue, `/workdir/.avisos-cola.json` (locked like the agenda: lockf, temp file, fsync, 0600, owner kept; a one-shot
container when the file is the stack's root's), with the time it was checked and the time it goes out; the entry ends with
`last_state` `esperando_horario`, `resumen` or `proximo_mensaje` (event `held`). Every tick then looks at the queue (read only when the
file changed or its earliest time came; cache `<state_dir>/avisos-cache-<stack>.json`): what is due goes out as ONE message per chat
(avisos.render: one item = `🕖 Programado · <label> · chequeado 03:10 · enviado 08:00`; several = a count and the send time on top,
each item with its own mark), the items leave the queue, a reminder's agenda entry becomes `listo` and gets its ledger line (event
`released`). A failed send keeps them (retry after 5 min, a lease so no second tick sends them meanwhile); after 12 failures they
wait only for the person's next message and the operator is told once. Nothing held goes out outside the person's hours as they are
at that tick (this runner was down until the night, retries ran past the end, the hours or the zone changed): the due items move to
the next window start instead. When workers.json names no zone, the notice's own (the agenda entry's, the held items') decides, never
the built-in default. A queue that cannot be written: the notice is pushed at once (better at night than lost). A queue file that
exists but cannot be read (damaged, a link, too big) is never replaced: nothing more is added to it (notices go out at once), what
it holds waits, and `worker.py status` says so. Odd field values in it (the stack's side can write it) are coerced, and one person's
queue failing never stops the tick for the others. The revista goes through the same decision as `novedades`: queued for the digest by default, saved and
counted as the day's magazine.

**Next message.** Everything in the queue (held, digest, `nunca`), except what a tick is sending right now, goes in front of the
person's next answer through the aibridge-jobs plugin's output step, and leaves the queue in the same locked step: they are here,
nothing to hold back. This works on the web chat too, so `gateway notice ... --push never` is accepted on a web-only stack.

**Not changed (yet).** The jobnight summary is still delivered by the waker hook and the router on the person's next message (that
already matches "no push"); the subs notices (`.worker-notices/`) still go at the next cold Telegram wake. Both could move into
this queue later.

**Enable it (operator, on the always-on machine).** `aibridge/workers/install.sh` (it now installs avisos.py beside worker.py), then
optionally `timezone` and `avisos` per person in workers.json and `worker.py check`. For a stack whose product IS the news (the
revista bot), keep the old push with `"avisos": {"push": {"novedades": "siempre"}}` (or `"horario"`, to wait for 08:00). The stack
side needs the image with avisos.py (`gateway notices`, the plugin step, jobwatch).

## 14. Status push to the operator's overview (2026-12-01)

`status_push.py` (same folder, installed by `install.sh` step 8 when `~/.config/aibridge-status/status.json` exists) sends this
machine's state to the overview page once a minute (`aibridge-status.timer`): the watched systemd units, NFS counts and, with
`"workers": true`, per type and stack the last run (`meta.json`), per person the agenda counts the agenda tick keeps in its cache
(`agenda_counts`: entries, paused, reminders still to send, retrying, running), the delivery state, the notices waiting in
`.worker-notices/` and the job ledger's counts. Names, fixed words, times and counts only. The files it reads in a person's workdir (which the bot can write) are opened without following a final link and without blocking, and only a regular file of at most 2 MB is read: a FIFO or a link to a device is "unreadable", never a hung or swollen push; a notices folder is counted up to 5000 entries. Step 8 needs the drop token file (`token_file`, made 600) and writes `WORKERS_CONFIG`/`STATUS_CONFIG` into the unit. Why a push and how it is installed:
`gpu-host/overview/README.md`, "How the always-on machines' state reaches the page". Test: `python3 -I aibridge/worker_status_selftest.py`.
