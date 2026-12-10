#!/usr/bin/env python3
"""The only thing the stacks' bridge may ask of the isolated task worker VM: the forced command of its ssh key (operator 2026-12-10).

  authorized_keys:  command="/usr/local/bin/workers-task",restrict ssh-ed25519 AAAA... bridge

The client's words arrive in SSH_ORIGINAL_COMMAND and are parsed here with a strict grammar; nothing is ever given to a shell. Commands (one
JSON line back):
  ping                      -> {"ok": true, "inbox": N, "running": N, "done": N}
  submit ID TIMEOUT         -> the prompt is on stdin (at most 8000 characters). {"ok": true} | {"ok": true, "existing": true} |
                               {"ok": false, "refused": "why"} (a rule of the runner) | {"ok": false, "busy": true} (too many waiting)
  results ID [ID ...]       -> up to 16 ids. {"results": {ID: {"state": "waiting" | "running" | "unknown"} or
                               {"state": "done", "status": ok|failed|timeout, "secs": S, "output": "..."}}}
  forget ID [ID ...]        -> drop finished or waiting tasks (never a running one). {"forgot": N}
IDs are `w` and 16 hex digits (opaque: the worker never learns who or what a task belongs to). The spool is the runner's own
(ops/oneshot_runner.py; ONESHOT_SPOOL), so this file only submits, reads and forgets. The check order of `results` (inbox, running, done) is
the order a task moves in, reversed, so a task caught between two folders is still found. Run as a script it reads SSH_ORIGINAL_COMMAND.
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oneshot_runner as R   # noqa: E402

ID = re.compile(r"w[0-9a-f]{16}")
MAX_IDS = 16
DONE_KEEP_S = 3 * 86400       # a finished task nobody asked for (cancelled while it ran, a bridge that never came back) is swept after this
MAX_WAITING = 100             # tasks in inbox/: a bridge that floods the worker is told "busy"
STDIN_MAX = R.MAX_PROMPT * 4 + 16   # bytes: 8000 characters of UTF-8 at most


def _spool():
    return R.spool_dir()


def _path(root, folder, tid):
    return os.path.join(root, folder, tid + ".json")


def _sweep(root, now=None):
    """Remove finished results older than DONE_KEEP_S: the bridge forgets what it fetched, but a task cancelled while it ran leaves one."""
    now = now or time.time()
    d = os.path.join(root, "done")
    try:
        names = os.listdir(d)
    except OSError:
        return
    for name in names:
        try:
            if name.endswith(".json") and now - os.stat(os.path.join(d, name)).st_mtime > DONE_KEEP_S:
                os.unlink(os.path.join(d, name))
        except OSError:
            pass


def handle(cmd, stdin_bytes=b"", root=None):
    """(exit code, dict) for one command string. Never raises for a bad command: it answers {"ok": false, "error": ...} and exit 2."""
    root = root or _spool()
    words = (cmd or "").split(" ")
    verb, args = (words[0], words[1:]) if words else ("", [])
    if not all(re.fullmatch(r"[A-Za-z0-9]+", w) for w in words if w) or "" in args:
        return 2, {"ok": False, "error": "bad command"}
    f = R.folders(root)
    if verb == "ping" and not args:
        _sweep(root)
        return 0, dict(R.counts(root), ok=True)
    if verb == "submit" and len(args) == 2 and ID.fullmatch(args[0]) and args[1].isdigit():
        if len(stdin_bytes) > STDIN_MAX:
            return 0, {"ok": False, "refused": "prompt too long"}
        try:
            prompt = stdin_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return 0, {"ok": False, "refused": "prompt is not UTF-8"}
        if any(os.path.exists(_path(root, d, args[0])) for d in f):
            return 0, {"ok": True, "existing": True}
        if len([n for n in os.listdir(f["inbox"]) if n.endswith(".json")]) >= MAX_WAITING:
            return 0, {"ok": False, "busy": True}
        try:
            R.submit(root, prompt, int(args[1]), args[0])
        except ValueError as e:
            return 0, {"ok": False, "refused": str(e)[:120]}
        return 0, {"ok": True}
    if verb == "results" and 1 <= len(args) <= MAX_IDS and all(ID.fullmatch(a) for a in args):
        out = {}
        for tid in args:
            if os.path.exists(_path(root, "inbox", tid)):
                out[tid] = {"state": "waiting"}
            elif os.path.exists(_path(root, "running", tid)):
                out[tid] = {"state": "running"}
            else:
                try:
                    with open(_path(root, "done", tid), encoding="utf-8") as fh:
                        d = json.load(fh)
                    out[tid] = {"state": "done", "status": d.get("status") if d.get("status") in ("ok", "failed", "timeout") else "failed",
                                "secs": d.get("secs"), "output": str(d.get("output") or "")[-R.MAX_OUTPUT:]}
                except (OSError, ValueError):
                    out[tid] = {"state": "unknown"}
        return 0, {"results": out}
    if verb == "forget" and 1 <= len(args) <= MAX_IDS and all(ID.fullmatch(a) for a in args):
        n = 0
        for tid in args:
            for d in ("done", "inbox"):                 # a running task is left alone: the runner is working on it
                try:
                    os.unlink(_path(root, d, tid))
                    n += 1
                except OSError:
                    pass
        return 0, {"forgot": n}
    return 2, {"ok": False, "error": "bad command"}


def main():
    cmd = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    data = b""
    if cmd.startswith("submit "):
        data = sys.stdin.buffer.read(STDIN_MAX + 1)
    rc, out = handle(cmd, data)
    print(json.dumps(out, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
