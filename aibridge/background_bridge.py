#!/usr/bin/env python3
"""The bridge between the people's queues of background tasks and the isolated task worker (operator 2026-12-10). Standard library only.

Runs on the always-on machine, once a minute, beside workers/worker.py (`worker.py bg-tick`); it never wakes a stack. For every person it:
  1. says it is alive (background.beat; `gateway background add` refuses when this is older than 10 minutes, so nobody is promised a
     notice nobody carries; no beat when the worker VM does not answer);
  2. brings back the results of what it sent (a finished task: res/ID.md in the person's workdir, then the worker forgets it);
  3. sends new tasks, fairly: at most INFLIGHT_PERSON in flight per person and INFLIGHT_TOTAL in all; a freed slot goes to the person
     with the fewest in flight (oldest task of each first), so one person with 50 tasks does not keep the others waiting;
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
OUTAGE_S = 180                  # no answer from the worker for longer than this between two ticks: an outage; lost verdicts by age wait
DAY_BACKSTOP = 600              # tasks carried per person per UTC day, counted HERE (the person's own cap of 300 a local day is in their file)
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
        try:
            body = prompt.encode("utf-8")
        except UnicodeError:                                         # e.g. a lone surrogate in a hand-edited queue file
            return "refused: the text is not valid"
        out = self._run(f"submit {remote} {int(timeout)}", body)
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


def tick(people, store, transport, notify, now=None, log=None, memo=None):
    """One pass over every person. `people`: [{"stack": name, "workdir": path}]. -> counts, for the log. Never raises for one person's
    trouble: a person whose files cannot be used is skipped and counted, the others go on (the person's bot owns those files: it can
    break them on purpose). `memo`: a dict the caller keeps between ticks (bridge-owned state outside the people's folders): the last time
    the worker answered, and how many tasks were carried per person today (the bridge's own cap, whatever the person's queue file says)."""
    now = int(now or time.time())
    log = log or (lambda *_: None)
    memo = memo if isinstance(memo, dict) else {}
    n = {"people": len(people), "beat": 0, "submitted": 0, "finished": 0, "lost": 0, "notices": 0, "skipped": 0, "worker_down": 0}
    try:
        reachable = bool(transport.ping())
    except TransportError as e:
        log("worker unreachable", str(e))
        reachable = False
    if reachable:
        last = memo.get("last_ok")
        if isinstance(last, int) and now - last > OUTAGE_S:       # the worker was out of reach: what it held was not stuck, we could not see it
            memo["grace_until"] = now + LOST_MAX_S
        memo["last_ok"] = now
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    if memo.get("day") != day or not isinstance(memo.get("carried"), dict):
        memo["day"], memo["carried"] = day, {}
    views = {}
    for p in people:
        try:
            v = store(p["workdir"], "view")      # first: a person whose queue cannot be read gets no heartbeat
            if reachable:
                store(p["workdir"], "beat", now=now)
                n["beat"] += 1
            views[p["stack"]] = v                # only a person whose view AND beat worked is carried
        except (OSError, ValueError, KeyError, TypeError) as e:
            n["skipped"] += 1
            log("person skipped", p.get("stack"), type(e).__name__)
    if reachable:
        try:
            bad = _carry([p for p in people if p["stack"] in views], views, store, transport, now, n, log, memo)
            for stack in bad:
                views.pop(stack, None)           # already counted: no notices attempted on files that just failed
        except TransportError as e:
            log("worker error", str(e))
            n["worker_down"] = 1
        except (OSError, ValueError, KeyError, TypeError) as e:     # a last net: whatever happened, the notices below still go out
            n["skipped"] += 1
            log("carry stopped", type(e).__name__)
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
        except (OSError, ValueError, KeyError, TypeError) as e:
            n["skipped"] += 1
            log("notice skipped", p.get("stack"), type(e).__name__)
    return n


def _carry(people, views, store, transport, now, n, log, memo):
    """Carry tasks to the worker and results back. -> the set of stacks whose files failed (skipped: the others went on)."""
    bad = set()

    def S(p, op, **a):
        """store() for one person; a failure marks the person bad for the rest of this tick and returns None."""
        if p["stack"] in bad:
            return None
        try:
            return store(p["workdir"], op, **a)
        except (OSError, ValueError, KeyError, TypeError) as e:
            bad.add(p["stack"])
            n["skipped"] += 1
            log("person skipped", p["stack"], type(e).__name__)
            return None

    by_remote = {}                                       # remote id -> (person, task), everything the worker may hold
    for p in people:
        v = views[p["stack"]]
        gone = v.get("drop") or []
        if gone:                                         # cancelled tasks the worker may still hold
            transport.forget(gone)
            left = transport.results(gone)               # a running one is never forgotten: it stays in `drop` until the worker lets go of it
            S(p, "dropped", remotes=[r for r in gone if (left.get(r) or {}).get("state", "unknown") == "unknown"])
        for t in v["tasks"]:
            if t["state"] == "sent" and t.get("remote"):
                by_remote[t["remote"]] = (p, t)
    # claimed but never confirmed submitted (a crash, an ssh that failed): send again with the same id; the worker says "existing"
    for remote, (p, t) in list(by_remote.items()):
        if p["stack"] in bad:
            del by_remote[remote]
        elif not t.get("submitted"):
            r = transport.submit(remote, t["prompt"], t["timeout"])
            if r == "ok":
                S(p, "submitted", id=t["id"])
                t["submitted"] = True
                n["submitted"] += 1
            else:
                _refuse(S, p, t, r, now, n)
                del by_remote[remote]
    done = set()
    sent = [r for r, (_, t) in by_remote.items() if t.get("submitted")]
    got = transport.results(sent) if sent else {}
    grace = now < int(memo.get("grace_until") or 0)
    for remote in sent:
        p, t = by_remote[remote]
        r = got.get(remote) or {"state": "unknown"}
        age = now - int(t.get("sent_at") or now)
        if r.get("state") == "done":
            if S(p, "finish", id=t["id"], status=r.get("status") or "failed", secs=r.get("secs"), output=r.get("output") or "", now=now) is not None:
                done.add(remote)
                n["finished"] += 1
        elif (r.get("state") == "unknown" and age >= LOST_UNKNOWN_S) or (age >= LOST_MAX_S and not grace):
            if S(p, "finish", id=t["id"], status="lost", secs=age, output="the worker no longer knows this task", now=now) is not None:
                done.add(remote)
                n["lost"] += 1
                n["finished"] += 1
    if done:
        transport.forget(sorted(done))
    # new tasks: the person with the fewest in flight first (oldest task of each first), until a cap is reached
    inflight = {p["stack"]: 0 for p in people}
    for remote, (p, t) in by_remote.items():
        if remote not in done:
            inflight[p["stack"]] += 1
    total = sum(inflight.values())
    carried = memo["carried"]
    queues = {p["stack"]: (p, [t for t in views[p["stack"]]["tasks"] if t["state"] == "queued"]) for p in people}
    progress = True
    while progress and total < INFLIGHT_TOTAL:
        progress = False
        for stack in sorted(queues, key=lambda k: (inflight[k], k)):
            p, q = queues[stack]
            if total >= INFLIGHT_TOTAL:
                break
            if not q or inflight[stack] >= INFLIGHT_PERSON or stack in bad:
                continue
            if int(carried.get(stack) or 0) >= DAY_BACKSTOP:
                if q:
                    log("daily cap reached", stack)
                    q.clear()
                continue
            t = q.pop(0)
            progress = True
            remote = "w" + secrets.token_hex(8)
            got_it = S(p, "claim", id=t["id"], remote=remote, now=now)
            if not got_it or not got_it.get("ok"):
                continue                                 # the person cancelled it meanwhile (or their files failed)
            carried[stack] = int(carried.get(stack) or 0) + 1
            r = transport.submit(remote, t["prompt"], t["timeout"])
            if r == "ok":
                S(p, "submitted", id=t["id"])
                n["submitted"] += 1
                inflight[stack] += 1
                total += 1
            else:
                _refuse(S, p, t, r, now, n)
    return bad


def _refuse(S, p, t, why, now, n):
    if S(p, "finish", id=t["id"], status="refused", secs=0, output=why, now=now) is not None:
        n["finished"] += 1
