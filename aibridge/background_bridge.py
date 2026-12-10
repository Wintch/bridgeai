#!/usr/bin/env python3
"""The bridge between the people's queues of background tasks and the isolated task worker (operator 2026-12-10). Standard library only.

Runs on the always-on machine, once a minute, beside workers/worker.py (`worker.py bg-tick`); it never wakes a stack. For every person it:
  1. says it is alive (background.beat; `gateway background add` refuses when this is older than 10 minutes, so nobody is promised a
     notice nobody carries; no beat when the worker VM does not answer);
  2. brings back the results of what it sent (a finished task: res/ID.md in the person's workdir, then the worker forgets it);
  3. sends new tasks, fairly: at most INFLIGHT_PERSON in flight per person and INFLIGHT_TOTAL in all, one person after the other, oldest
     first, so one person with 50 tasks does not make the others wait;
  4. asks background.py which notices are due and hands each to `notify` (the worker.py hook: the person's notice hours and push decide
     whether it goes out now or waits for the morning; the same text is never sent twice: its `src` is the group's key).
The worker VM never calls the LAN: this bridge pulls. The only door is the forced command of one ssh key (ops/workers_task_cmd.py): ping,
submit, results, forget. The worker sees an opaque id and the text of the task, never who it belongs to.

Pieces, all injected so the logic is tested without ssh or docker:
  store(workdir, op, **args) -> dict   the person's files (background.run_op in this process, or in a one-shot container)
  transport                            SshTransport (below), or a fake: ping(), submit(remote, prompt, timeout), results(remotes), forget(remotes)
  notify(person, group) -> bool        True when the notice was sent or held (then the tasks are marked told)
A crash anywhere is repeated safely: a task is marked sent with its opaque id BEFORE the submit, and the worker answers "existing" to the
same id; a notice is idempotent through its `src`.
"""
import json
import os
import secrets
import subprocess
import time

INFLIGHT_TOTAL = 8              # tasks at the worker at once (the runner runs 4; the rest wait there, ready)
INFLIGHT_PERSON = 4
LOST_UNKNOWN_S = 600            # the worker says it does not know a task we sent: after this long we give it up as lost
LOST_MAX_S = 2 * 3600 + 600     # a task still not finished this long after it was sent (the runner's longest is 30 min): lost
BATCH = 16                      # ids per `results` call (the forced command's limit)


class TransportError(Exception):
    """The worker VM cannot be reached or answered nonsense: try again next tick, change nothing."""


class SshTransport:
    """The forced command of the bridge's key on the worker VM, over ssh (no shell on the other side, `restrict` in authorized_keys)."""

    def __init__(self, host, user="bridge", key=None, port=22, ssh="ssh", known_hosts=None, timeout=30):
        self.host, self.user, self.key, self.port, self.ssh, self.known_hosts, self.timeout = host, user, key, int(port), ssh, known_hosts, timeout

    def _run(self, command, stdin=b""):
        cmd = [self.ssh, "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10", "-o", "IdentitiesOnly=yes",
               "-p", str(self.port)]
        if self.key:
            cmd += ["-i", self.key]
        if self.known_hosts:
            cmd += ["-o", f"UserKnownHostsFile={self.known_hosts}"]
        cmd += [f"{self.user}@{self.host}", command]
        try:
            r = subprocess.run(cmd, input=stdin, capture_output=True, timeout=self.timeout)
        except (OSError, subprocess.SubprocessError) as e:
            raise TransportError(f"ssh: {type(e).__name__}")
        try:
            out = json.loads(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise TransportError(f"ssh answered rc={r.returncode} with no JSON")
        if not isinstance(out, dict):
            raise TransportError("ssh answered something that is not an object")
        return out

    def ping(self):
        return bool(self._run("ping").get("ok"))

    def submit(self, remote, prompt, timeout):
        """-> "ok" | "refused: WHY"; "busy" and a failed ssh raise TransportError (try again later)."""
        out = self._run(f"submit {remote} {int(timeout)}", prompt.encode("utf-8"))
        if out.get("ok"):
            return "ok"
        if out.get("busy"):
            raise TransportError("the worker is busy")
        if out.get("refused"):
            return "refused: " + str(out["refused"])[:120]
        raise TransportError("submit: unexpected answer")

    def results(self, remotes):
        got = {}
        for i in range(0, len(remotes), BATCH):
            part = self._run("results " + " ".join(remotes[i:i + BATCH])).get("results")
            if not isinstance(part, dict):
                raise TransportError("results: unexpected answer")
            got.update(part)
        return got

    def forget(self, remotes):
        for i in range(0, len(remotes), BATCH):
            self._run("forget " + " ".join(remotes[i:i + BATCH]))


def make_store(background):
    """store() for a person whose workdir is a folder this process can use: background.py's own operations, in this process."""
    def store(wd, op, **args):
        return background.run_op(op, wd, [json.dumps(args)] if args else [])
    return store


def tick(people, store, transport, notify, now=None, log=None):
    """One pass over every person. `people`: [{"stack": name, "workdir": path}]. -> counts, for the log. Never raises for one person's
    trouble: a person whose files cannot be used is skipped and counted, the others go on."""
    now = int(now or time.time())
    log = log or (lambda *_: None)
    n = {"people": len(people), "beat": 0, "submitted": 0, "finished": 0, "lost": 0, "notices": 0, "skipped": 0, "worker_down": 0}
    try:
        reachable = bool(transport.ping())
    except TransportError as e:
        log("worker unreachable", str(e))
        reachable = False
    views = {}
    for p in people:
        try:
            views[p["stack"]] = store(p["workdir"], "view")      # first: a person whose queue cannot be read gets no heartbeat
            if reachable:
                store(p["workdir"], "beat", now=now)
                n["beat"] += 1
        except (OSError, ValueError, KeyError) as e:
            n["skipped"] += 1
            log("person skipped", p.get("stack"), type(e).__name__)
    if reachable:
        try:
            _carry([p for p in people if p["stack"] in views], views, store, transport, now, n, log)
        except TransportError as e:
            log("worker error", str(e))
            n["worker_down"] = 1
    else:
        n["worker_down"] = 1
    for p in people:                      # results already here are told even when the worker is down now
        if p["stack"] not in views:
            continue
        try:
            for g in store(p["workdir"], "notices", now=now)["notices"]:
                if notify(p, g):
                    store(p["workdir"], "notified", ids=g["ids"])
                    n["notices"] += 1
        except (OSError, ValueError, KeyError) as e:
            n["skipped"] += 1
            log("notice skipped", p.get("stack"), type(e).__name__)
    return n


def _carry(people, views, store, transport, now, n, log):
    by_remote = {}                                       # remote id -> (person, task), everything the worker may hold
    for p in people:
        v = views[p["stack"]]
        gone = v.get("drop") or []
        if gone:                                         # cancelled tasks the worker may still hold
            transport.forget(gone)
            store(p["workdir"], "dropped", remotes=gone)
        for t in v["tasks"]:
            if t["state"] == "sent" and t.get("remote"):
                by_remote[t["remote"]] = (p, t)
    # claimed but never confirmed submitted (a crash, an ssh that failed): send again with the same id; the worker says "existing"
    for remote, (p, t) in list(by_remote.items()):
        if not t.get("submitted"):
            r = transport.submit(remote, t["prompt"], t["timeout"])
            if r == "ok":
                store(p["workdir"], "submitted", id=t["id"])
                t["submitted"] = True
                n["submitted"] += 1
            else:
                _refuse(store, p, t, r, now, n)
                del by_remote[remote]
    done = set()
    sent = [r for r, (_, t) in by_remote.items() if t.get("submitted")]
    got = transport.results(sent) if sent else {}
    for remote in sent:
        p, t = by_remote[remote]
        r = got.get(remote) or {"state": "unknown"}
        age = now - int(t.get("sent_at") or now)
        if r.get("state") == "done":
            store(p["workdir"], "finish", id=t["id"], status=r.get("status") or "failed", secs=r.get("secs"), output=r.get("output") or "", now=now)
            done.add(remote)
            n["finished"] += 1
        elif (r.get("state") == "unknown" and age >= LOST_UNKNOWN_S) or age >= LOST_MAX_S:
            store(p["workdir"], "finish", id=t["id"], status="lost", secs=age, output="the worker no longer knows this task", now=now)
            done.add(remote)
            n["lost"] += 1
            n["finished"] += 1
    if done:
        transport.forget(sorted(done))
    # new tasks, one person after the other (the oldest of each first), until a cap is reached
    inflight = {p["stack"]: 0 for p in people}
    for remote, (p, t) in by_remote.items():
        if remote not in done:
            inflight[p["stack"]] += 1
    total = sum(inflight.values())
    queues = {p["stack"]: (p, [t for t in views[p["stack"]]["tasks"] if t["state"] == "queued"]) for p in people}
    progress = True
    while progress and total < INFLIGHT_TOTAL:
        progress = False
        for stack, (p, q) in queues.items():
            if total >= INFLIGHT_TOTAL:
                break
            if not q or inflight[stack] >= INFLIGHT_PERSON:
                continue
            t = q.pop(0)
            progress = True
            remote = "w" + secrets.token_hex(8)
            if not store(p["workdir"], "claim", id=t["id"], remote=remote, now=now).get("ok"):
                continue                                 # the person cancelled it meanwhile
            r = transport.submit(remote, t["prompt"], t["timeout"])
            if r == "ok":
                store(p["workdir"], "submitted", id=t["id"])
                n["submitted"] += 1
                inflight[stack] += 1
                total += 1
            else:
                _refuse(store, p, t, r, now, n)


def _refuse(store, p, t, why, now, n):
    store(p["workdir"], "finish", id=t["id"], status="refused", secs=0, output=why, now=now)
    n["finished"] += 1
