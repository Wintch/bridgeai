# Ephemeral task workers (`ops/oneshot_runner.py`)

One prompt in, one answer out, no person and no chat in between. The runner gives each task to a fresh `hermes -z` process inside a
**guest** container (name starting with `guest-`; any other container is refused), so what a task does dies with it and a task never sees
another one or a person's memory.

```
ops/oneshot_runner.py submit --prompt "..." [--timeout 300] [--id NAME]
ops/oneshot_runner.py run [--max 4] [--once]       # --once: stop when the queue is empty
ops/oneshot_runner.py status | result ID
```

- **Queue:** a private folder (`~/aibridge/tasks`, or `ONESHOT_SPOOL`): `inbox/` waiting, `running/` claimed, `done/` results (JSON: status
  `ok|failed|timeout`, rc, seconds, output capped at 20000 characters). A claim is an atomic rename; one runner per spool (a lock file);
  a task a dead runner left running goes back to the queue.
- **Limits:** 4 at a time by default, 8 at most, 8000 characters per prompt, 300 s per task by default (1800 at most). The timeout runs
  inside the container (`timeout --kill-after=10`), so a hung task is really killed.
- **Why 4:** measured on the test guest (VM with 6 vCPU): up to 4 at once cost the same as one (~10 s a task, ~6 s of it process start),
  beyond that the CPU is the limit (~25 tasks a minute). Tasks that mostly wait for the model use the CPU only at start, so more fit.
- **Image prerequisite:** `docker exec <guest> hermes -z ...` runs as root, and the Hermes CLI refuses a `~/.hermes` that its caller does not own
  (`unsafe_control_path ... expected uid 0`). The upstream installer leaves that directory to its own user (uid 10001), so `start_hermes.sh` gives it
  to root on every start (`hermes_home_owner_selftest.py`). A guest started from an image without this fails every task in about two seconds with that
  message in the result; until the image is rebuilt, `docker exec <guest> chown root:root /root/.hermes` is the same fix by hand (lost when the container is recreated).
- **Privacy:** the prompt is one argument (never a shell); the log (stderr) names task ids and counts only; the folders are 0700, files 0600.
- **Door for the people's background tasks:** `ops/workers_task_cmd.py` is the forced command of one ssh key on the task worker VM (submit, results, forget; no shell); the bridge on the always-on machine uses it (see ../BACKGROUND_TASKS.md).
- **Limitations:** the queue is a local folder, no service unit is shipped (run `run` under your own supervisor), a task gets no repository or
  branch access of its own, and only guest containers are accepted.

Selftest: `ops/oneshot_runner_selftest.py` (a fake `docker`; no Docker needed).
