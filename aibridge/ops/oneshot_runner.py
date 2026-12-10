#!/usr/bin/env python3
"""Ephemeral task workers: a folder queue and a runner that gives each task to a fresh `hermes -z` (one-shot) inside a GUEST container.

A task is one prompt. The runner starts one short-lived Hermes process per task, at most N at a time, and keeps the answer. Nobody
types: a task goes in, a result comes out. It never touches a person's stack: the container must be a guest (name starts with "guest-").

  ops/oneshot_runner.py submit --prompt "..." [--timeout 300] [--id NAME]     queue one task (prints its id); --file F reads the prompt from F
  ops/oneshot_runner.py run [--max 4] [--once] [--poll 2]                     take tasks and run them; --once: stop when the queue is empty
  ops/oneshot_runner.py status                                                counts: waiting, running, done
  ops/oneshot_runner.py result ID                                             the saved result of a task, as JSON

Spool (default ~/aibridge/tasks, or ONESHOT_SPOOL), private (0700, files 0600):
  inbox/ID.json    waiting          running/ID.json   claimed by the runner          done/ID.json   {status ok|failed|timeout, rc, secs, output}
A task is claimed by renaming its file from inbox/ to running/ (atomic: two runners never take the same one, and only one runner runs per
spool anyway: a lock file). A task left in running/ by a runner that died goes back to inbox/ when the next runner starts.

Why a process per task and not the stack's gateway: nothing of a person's chat or memory is involved, a task cannot see another one, and
what it does dies with it. Measured on the test guest (local-notes/medicion/oneshot-paralelo-2026-12-10.md): ~10 s a task, 4 at a time cost
the same as one, beyond that the CPU is the limit (~25 tasks a minute on the FX-8320E VM).

Environment: ONESHOT_SPOOL, ONESHOT_CONTAINER (default guest-prueba; must start with "guest-"), ONESHOT_DOCKER (the docker command, tests).
The prompt is passed as one argument (no shell). The prompt and the output are never written to the log (stderr only says ids and counts).
"""
import argparse
import fcntl
import json
import os
import secrets
import subprocess
import sys
import threading
import time

MAX_PROMPT = 8000          # characters per task
MAX_OUTPUT = 20000         # characters of output kept per task
HARD_MAX = 8               # whatever --max says: more than this on the guest's CPU only slows everyone down
DEFAULT_MAX = 4            # measured: up to 4 at once cost the same as one
DEFAULT_TIMEOUT = 300      # seconds per task
MAX_TIMEOUT = 1800
KILL_AFTER = 10            # seconds between TERM and KILL inside the container
GRACE = 30                 # seconds the docker client waits beyond the task's own timeout before it gives up on it


def spool_dir():
    return os.environ.get("ONESHOT_SPOOL") or os.path.join(os.path.expanduser("~"), "aibridge", "tasks")


def container():
    c = os.environ.get("ONESHOT_CONTAINER", "guest-prueba")
    if not c.startswith("guest-") or not all(ch.isalnum() or ch in "-_." for ch in c):
        raise SystemExit(f"refused: the container must be a guest (name starting with guest-), not {c!r}")
    return c


def docker_cmd():
    return os.environ.get("ONESHOT_DOCKER", "docker")


def folders(root):
    out = {}
    for n in ("inbox", "running", "done"):
        p = os.path.join(root, n)
        os.makedirs(p, mode=0o700, exist_ok=True)
        os.chmod(p, 0o700)
        out[n] = p
    os.chmod(root, 0o700)
    return out


def write_private(path, data):
    """Atomic and private: a temp file in the same folder, mode 0600, renamed into place."""
    tmp = f"{path}.tmp{secrets.token_hex(3)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def valid_id(s):
    return bool(s) and len(s) <= 64 and all(ch.isalnum() or ch in "-_" for ch in s)


def submit(root, prompt, timeout=DEFAULT_TIMEOUT, tid=None):
    """Queue one task; returns its id. Refuses an empty or oversized prompt, a silly timeout or an id that is already used."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("empty prompt")
    if len(prompt) > MAX_PROMPT:
        raise ValueError(f"prompt too long ({len(prompt)} > {MAX_PROMPT} characters)")
    if not (1 <= int(timeout) <= MAX_TIMEOUT):
        raise ValueError(f"timeout must be 1..{MAX_TIMEOUT} seconds")
    f = folders(root)
    tid = tid or f"{time.strftime('%Y%m%d-%H%M%S')}{int(time.time() * 1000) % 1000:03d}-{secrets.token_hex(2)}"
    if not valid_id(tid):
        raise ValueError("id: letters, digits, - and _ only (64 characters at most)")
    if any(os.path.exists(os.path.join(f[d], tid + ".json")) for d in f):
        raise ValueError(f"id {tid} already exists")
    write_private(os.path.join(f["inbox"], tid + ".json"), {"id": tid, "prompt": prompt, "timeout": int(timeout), "created": time.time()})
    return tid


def claim(f):
    """The oldest waiting task, moved to running/ (the rename is the claim); None when there is none or another runner got it."""
    for name in sorted(os.listdir(f["inbox"])):
        if not name.endswith(".json"):
            continue
        src, dst = os.path.join(f["inbox"], name), os.path.join(f["running"], name)
        try:
            os.rename(src, dst)
        except OSError:
            continue
        try:
            task = json.load(open(dst))
            if not isinstance(task, dict) or not isinstance(task.get("prompt"), str) or not valid_id(task.get("id", "")):
                raise ValueError("bad task file")
            return task
        except (OSError, ValueError):
            finish(f, {"id": name[:-5]}, "failed", None, 0.0, "the task file could not be read")
            continue
    return None


def finish(f, task, status, rc, secs, output):
    tid = task["id"]
    write_private(os.path.join(f["done"], tid + ".json"),
                  {"id": tid, "status": status, "rc": rc, "secs": round(secs, 1), "output": (output or "")[-MAX_OUTPUT:], "finished": time.time()})
    try:
        os.unlink(os.path.join(f["running"], tid + ".json"))
    except OSError:
        pass


def run_task(f, task, cont):
    """One task: `docker exec <guest> timeout ... hermes -z <prompt>`. The timeout runs INSIDE the container (killing the docker client alone
    would leave the process there); the client has its own limit a little later in case the container itself hangs."""
    t = int(task.get("timeout") or DEFAULT_TIMEOUT)
    cmd = [docker_cmd(), "exec", cont, "timeout", "--signal=TERM", f"--kill-after={KILL_AFTER}", str(t), "hermes", "-z", task["prompt"]]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=t + KILL_AFTER + GRACE, stdin=subprocess.DEVNULL)
        secs = time.time() - t0
        out = (p.stdout or "").strip() or (p.stderr or "").strip()
        status = "ok" if p.returncode == 0 else ("timeout" if p.returncode in (124, 137) else "failed")
        finish(f, task, status, p.returncode, secs, out)
    except subprocess.TimeoutExpired:
        finish(f, task, "timeout", None, time.time() - t0, "the container did not answer in time")
    except OSError as e:
        finish(f, task, "failed", None, time.time() - t0, f"could not start docker: {e}")


def recover(f):
    """Tasks a dead runner left in running/ go back to the queue (they have no result)."""
    n = 0
    for name in os.listdir(f["running"]):
        if name.endswith(".json") and not os.path.exists(os.path.join(f["done"], name)):
            try:
                os.rename(os.path.join(f["running"], name), os.path.join(f["inbox"], name)); n += 1
            except OSError:
                pass
    return n


def run(root, maxn=DEFAULT_MAX, once=False, poll=2.0, stop=None):
    """Take tasks and run them, at most `maxn` at a time. Returns how many it ran. One runner per spool (a lock file)."""
    cont = container()
    maxn = max(1, min(int(maxn), HARD_MAX))
    f = folders(root)
    lock = open(os.path.join(root, ".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit("another runner already works on this spool")
    back = recover(f)
    if back:
        print(f"oneshot: {back} task(s) a dead runner left running go back to the queue", file=sys.stderr)
    active, ran = [], 0
    while not (stop and stop.is_set()):
        active = [t for t in active if t.is_alive()]
        task = claim(f) if len(active) < maxn else None
        if task:
            th = threading.Thread(target=run_task, args=(f, task, cont), daemon=False)
            th.start(); active.append(th); ran += 1
            print(f"oneshot: started {task['id']} ({len(active)}/{maxn} running)", file=sys.stderr)
            continue
        if once and not active and not any(n.endswith(".json") for n in os.listdir(f["inbox"])):
            break
        time.sleep(poll)
    for th in active:
        th.join()
    return ran


def counts(root):
    f = folders(root)
    return {k: len([n for n in os.listdir(p) if n.endswith(".json")]) for k, p in f.items()}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit"); s.add_argument("--prompt"); s.add_argument("--file"); s.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT); s.add_argument("--id")
    r = sub.add_parser("run"); r.add_argument("--max", type=int, default=DEFAULT_MAX); r.add_argument("--once", action="store_true"); r.add_argument("--poll", type=float, default=2.0)
    sub.add_parser("status")
    g = sub.add_parser("result"); g.add_argument("id")
    a = ap.parse_args(argv)
    root = spool_dir()
    if a.cmd == "submit":
        text = a.prompt if a.prompt is not None else (open(a.file).read() if a.file else sys.stdin.read())
        try:
            print(submit(root, text, a.timeout, a.id))
        except ValueError as e:
            print(f"refused: {e}", file=sys.stderr); return 2
    elif a.cmd == "run":
        run(root, a.max, a.once, a.poll)
    elif a.cmd == "status":
        print(json.dumps(counts(root)))
    elif a.cmd == "result":
        if not valid_id(a.id):
            print("refused: bad id", file=sys.stderr); return 2
        p = os.path.join(folders(root)["done"], a.id + ".json")
        if not os.path.exists(p):
            print("no result yet", file=sys.stderr); return 1
        print(open(p).read())
    return 0


if __name__ == "__main__":
    sys.exit(main())
