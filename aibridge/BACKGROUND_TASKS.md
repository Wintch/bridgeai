---
title: Background tasks - a long task left for later, a quick answer now, a notice when it is done
scope: the person's queue (background.py, `gateway background`), the bridge on the always-on machine (background_bridge.py, `worker.py bg-tick`), the forced command on the isolated task worker VM (ops/workers_task_cmd.py), the notice setting `tareas`, limits, failure behaviour
when_to_use: a person leaves a long task and goes on talking; a "done" notice did not arrive; a task is stuck; installing or moving the bridge or the task worker; changing the limits or the notice default
related: [background.py, background_bridge.py, ops/workers_task_cmd.py, ops/oneshot_runner.py, ops/ONESHOT_RUNNER.md, workers/worker.py, workers/WORKERS.md, avisos.py, NOTICES.md, SKILL_job_notify.md, background_selftest.py, background_bridge_selftest.py, gateway_background_selftest.py, worker_background_selftest.py]
---
# Background tasks

The person talks to the bot for a while, leaves "for a long time" a few tasks that need only thinking and the open internet, and goes on
with their day. The bot answers at once ("queued, b7"), the task runs elsewhere, and the person is told when it is done, once for all of
them or one by one, inside their notice hours. More tasks can be piled on meanwhile. Operator decision 2026-12-10.

```
 person -- chat --> their bot --> gateway background add "..."          background/queue.json in the person's workdir
                      |  answers at once: "queued (b7), I tell you when all are done"
 always-on machine    v
   worker.py bg-tick  (a timer, every minute, never wakes a stack)
     1. heartbeat -> background/bridge.json   (`add` refuses to promise anything when it is older than 10 minutes)
     2. results back  <---- ssh, one forced command ----  task worker VM:  ops/workers_task_cmd.py -> ops/oneshot_runner.py
     3. new tasks out ----> (fair: 4 per person, 8 in all; a freed slot goes to whoever has the fewest in flight)   hermes -z in a guest container
     4. due notices -> avisos.py (hours and push) -> the person's own bot, or held for the morning / the next message
```

## What the person gets
- `gateway background add "PROMPT" [--lote NAME] [--push always|hours|never] [--timeout S] [--title T]`: the answer is immediate
  (the id, the place in line, when they will be told). `list`, `show ID [--from N]`, `cancel ID`.
- **When they are told** (`gateway notices tasks each|at_end`, stored as `tareas: cada|al_final` in `.avisos.json`, the operator's default in
  workers.json `people.<stack>.avisos.tareas`; default **al_final**): `al_final` = once, when nothing without a lote is waiting or running
  any more (or after 6 hours, if tasks keep arriving: what is done is told anyway); `cada` = one notice per finished task. A `--lote` is
  told whole, once all of it finished, in both modes.
- The notice goes through the person's notice hours and push (kind `trabajo`, NOTICES.md): inside the hours it goes out at once through their
  own bot; outside it waits for the morning; `--push always` on a task makes it go out at night; a web-only person has no bot, so it is kept
  and shown with their next message. The notice carries ids and titles (and the start of the answer for one task), never the whole result:
  the bot reads it with `show` when they ask.
- Limits per person: **50** tasks waiting or running, **300** new tasks a day (their local day), 8000 characters a prompt, 30 s to 30 min
  per task (default 10 min). A task that did not finish in time is told as a problem.

## What the task worker sees
Only the text of the task, under an opaque id (`w` and 16 hex digits). Not the person, not the chat, not their files, memory or keys, and
it has no route to the LAN (its firewall is closed in, open to the Internet). So the bot must write each prompt so it stands alone
(SKILL_job_notify.md says so). Code a task runs lives and dies in a guest container on that VM.

## The door
The bridge connects to the task worker over ssh with ONE key whose `authorized_keys` line forces a command and restricts everything else:

    command="/usr/local/bin/workers-task",restrict ssh-ed25519 AAAA... bridge

`workers-task` is ops/workers_task_cmd.py: it parses SSH_ORIGINAL_COMMAND with a strict grammar (`ping`, `submit ID TIMEOUT` with the prompt on
stdin, `results ID...` up to 16, `forget ID...`), never starts a process or a shell, and refuses more than 100 waiting tasks (answers "busy").
The task worker never calls the LAN: the bridge pulls results; nothing is pushed.

## Installing
1. Task worker VM (isolated, see the operator's private notes for the network rules): the runner as a service (ops/ONESHOT_RUNNER.md), a `bridge`
   user with the forced-command key above, `workers-task` linked to ops/workers_task_cmd.py (same `ONESHOT_SPOOL` as the runner).
2. Always-on machine, in workers.json (and `workers/install.sh` makes the `aibridge-worker-bg` timer when the block exists):

       "background": {"host": "<task worker name or address>", "key": "~/.ssh/<bridge key>", "known_hosts": "~/.ssh/<its known_hosts file>"}

   Optional: `user` (default `bridge`), `port` (22), `every_min` (1). The host key must already be in that known_hosts file (the bridge never
   accepts an unknown host). Only people with `local_workdir` are served.
3. The stacks' image carries background.py (Dockerfile); install.sh copies it, background_bridge.py and avisos.py beside worker.py.

## When something is wrong
| Symptom | Reading it |
|---|---|
| `gateway background add` says it cannot carry tasks | no heartbeat for 10 min: the timer is off, the machine is down, or this person's queue file is unreadable (the events say `person skipped`) |
| tasks stay "en cola" | the worker VM does not answer (`worker_down` in `background_tick` events), 8 tasks are already in flight, or this person reached the bridge's own cap (600 carried per UTC day, `daily cap reached` in the log) |
| a task shows "con problemas" | status in `res/ID.md`: `failed`, `timeout`, `refused` (the worker's rules), `lost` (the worker no longer knew it for 10 min: a rebuilt VM) |
| a notice came twice | it should not: the queue item's `src` is the group; look at the events for `background_notice` with `send_failed` |

One person's broken files never stop the others: the bridge skips that person (`person skipped`, with the exception class only) and goes on. After an
outage of the worker VM (no answer for 3 minutes or more) a task is not declared lost by age for 2 h 10 min, because the worker kept running it unseen.
The bridge keeps its own memory (`background-bridge.json` in the worker's state folder: last answer, tasks carried per person today).
The worker VM sweeps finished results nobody fetched after 3 days.

Events (ops bot / events.jsonl) carry counts only: `background_tick` (people, beat, submitted, finished, lost, notices, skipped, worker_down)
and `background_notice` (tasks, sent, send_failed). Never a task text.

## Not built yet
Files for a task (the worker sees text only), a per-task container with a repository or branch, cancelling a task the runner already started
(its result is dropped; the worker forgets it once it finishes, `drop` stays on the person's task until then; the compute is spent), per-person fairness inside the runner itself (the bridge shares what it
sends instead).
