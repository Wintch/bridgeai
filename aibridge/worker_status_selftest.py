#!/usr/bin/env python3
"""Offline test of workers/status_push.py (the always-on machines' status for the operator's overview) and of the counts worker.py's
agenda tick keeps for it (agenda_counts). No systemd, no network beyond a fake drop server on 127.0.0.1: a fake `systemctl` answer, a
fake worker state folder, people's workdirs with notices and a job ledger. Checks: one `systemctl show` per scope with unix times; a timer
brings its service; "*" patterns from the user's unit folder; the last error is remembered across runs; NFS counts only; last runs,
agenda counts, held notices and job ledger counts per stack; an unreadable workdir is said, never worked around; no path, label, command,
token or text of a person in the payload; the push sends the token only as Bearer, refuses a URL of another label, follows no redirect
and says a fixed word on failure.
Run: python3 -I worker_status_selftest.py"""
import http.server
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FAILS = []


def ok(cond, what, detail=""):
    print(("ok   " if cond else "FAIL ") + what + ("" if cond else f"  {detail}"))
    if not cond:
        FAILS.append(what)


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, "workers", name + ".py"))
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


tmp = tempfile.mkdtemp(prefix="status-selftest-")
os.environ.update(HOME=os.path.join(tmp, "home"), BUS_CONFIG=os.path.join(tmp, "no-bus.json"))
sp = load("status_push")
sp.STATE_DIR = os.path.join(tmp, "state-status")
worker = load("worker")
agenda_file = sys.modules["agenda_file"]
NOW = int(time.time())
SECRET = "PERSON-TEXT-never-leaves"
TOKEN = "drop-token-for-tests-0123456789"

# ---- agenda_counts (worker.py): counts only
es = [{"id": "a1", "type": "recordatorio", "schedule": "0 9 * * *", "text": SECRET, "label": SECRET, "created": NOW - 100},
      {"id": "a2", "type": "recordatorio", "schedule": "0 9 * * *", "paused": True, "text": SECRET},
      {"id": "a3", "type": "subs", "schedule": "every 180m", "last_state": "corriendo", "last_run": NOW - 60},
      {"id": "a4", "type": "recordatorio", "schedule": "every 5m", "retry": {"n": 1, "at": NOW + 60, "due": NOW - 240, "done": []}},
      {"id": "a5", "type": "nope", "schedule": "x"}]
c = worker.agenda_counts(es, NOW)
ok(c == {"entries": 5, "paused": 1, "reminders": 2, "retrying": 1, "running": 1}, "agenda_counts: entries, paused, reminders to send, retrying, running", c)
ok(SECRET not in json.dumps(c), "agenda_counts: no label or text")

# ---- systemctl show, parsed from one call per scope
CALLS = []
SHOW = {"bridgeai-wakeup.service": {"LoadState": "loaded", "ActiveState": "active", "SubState": "running", "Result": "success",
                                "StateChangeTimestamp": f"@{NOW - 3600}", "ExecMainStatus": "0", "NRestarts": "2"},
        "jobnight.timer": {"LoadState": "loaded", "ActiveState": "active", "SubState": "waiting", "Result": "success",
                           "StateChangeTimestamp": f"@{NOW - 9000}", "LastTriggerUSec": f"@{NOW - 600}", "NextElapseUSecRealtime": f"@{NOW + 3000}"},
        "jobnight.service": {"LoadState": "loaded", "ActiveState": "inactive", "SubState": "dead", "Result": "exit-code",
                             "StateChangeTimestamp": f"@{NOW - 500}", "ExecMainStatus": "3", "NRestarts": "0"},
        "agenda.timer": {"LoadState": "loaded", "ActiveState": "active", "SubState": "waiting", "Result": "success",
                         "LastTriggerUSec": "n/a", "NextElapseUSecRealtime": "0"},
        "agenda.service": {"LoadState": "loaded", "ActiveState": "activating", "SubState": "start", "Result": "success",
                           "StateChangeTimestamp": f"@{NOW - 5}"}}


def fake_run(argv, timeout=20):
    CALLS.append(argv)
    if argv[:3] == ["systemctl", "show", "-p"] and argv[-1] == "nfs-server.service":
        return 0, "active\n"
    if "show" in argv:
        units = argv[argv.index("--") + 1:]
        blocks = []
        for u in units:
            p = dict(SHOW.get(u, {"LoadState": "not-found", "ActiveState": "inactive", "SubState": "dead", "Result": "success"}), Id=u,
                     Description="text that must not travel " + SECRET)
            blocks.append("\n".join(f"{k}={v}" for k, v in p.items()))
        return 0, "\n\n".join(blocks) + "\n"
    return 1, ""


udir = os.path.join(tmp, "units"); os.makedirs(udir)
for n in ("agenda.timer", "agenda.service", "jobnight.timer", "other.timer", "bad name.timer"):
    open(os.path.join(udir, n), "w").write("[Unit]\n")
ok(sp.expand_units(["*.timer"], True, udir) == ["agenda.timer", "jobnight.timer", "other.timer", "agenda.service", "jobnight.service", "other.service"],
   "units: '*' from the user's unit folder (a bad name left out), each timer brings its service", sp.expand_units(["*.timer"], True, udir))
ok(sp.expand_units(["x*.service", "bridgeai-wakeup.service"], False, udir) == ["bridgeai-wakeup.service"], "units: no pattern for system units (taken as a name, refused)")
cfg = {"label": "data", "system_units": ["bridgeai-wakeup.service"], "user_units": ["jobnight.timer", "agenda.timer"], "nfs": True}
etab = os.path.join(tmp, "etab")
open(etab, "w").write("/spaces/ana/data\t192.0.2.64(rw,sync)\n/spaces/bob/data\t192.0.2.64(rw)\n/srv/x\t192.0.2.70(ro)\n")
orig_nfs = sp.nfs_state
sp.nfs_state = lambda runner=None: orig_nfs(fake_run, etab)
snap = sp.snapshot(cfg, NOW, fake_run, udir)
shows = [a for a in CALLS if "show" in a and "--timestamp=unix" in a]
ok(len(shows) == 2 and shows[0][:2] == ["systemctl", "show"] and shows[1][:3] == ["systemctl", "--user", "show"], "systemctl: one show per scope, unix times",
   shows)
u = {r["name"]: r for r in snap["units"]}
ok((u["bridgeai-wakeup.service"]["active"], u["bridgeai-wakeup.service"]["since"], u["bridgeai-wakeup.service"]["restarts"]) == ("active", NOW - 3600, 2),
   "units: active, since, restarts", u["bridgeai-wakeup.service"])
ok((u["jobnight.timer"]["last_trigger"], u["jobnight.timer"]["next"]) == (NOW - 600, NOW + 3000), "timer: last and next trigger")
ok(u["jobnight.service"]["last_error"] == {"t": NOW - 500, "result": "exit-code", "status": 3}, "service: a failed run is the last error",
   u["jobnight.service"])
ok((u["agenda.timer"]["last_trigger"], u["agenda.timer"]["next"], u["agenda.service"]["active"]) == (None, None, "activating"),
   "timer: n/a and 0 are no time; a running service is 'activating'")
ok(snap["nfs"] == {"active": True, "exports": 3, "clients": 2}, "nfs: active and counts only (no export path, no address)", snap["nfs"])
SHOW["jobnight.service"].update(Result="success", StateChangeTimestamp=f"@{NOW - 10}", ExecMainStatus="0")
snap2 = sp.snapshot(cfg, NOW + 60, fake_run, udir)
ok({r["name"]: r for r in snap2["units"]}["jobnight.service"]["last_error"] == {"t": NOW - 500, "result": "exit-code", "status": 3},
   "the last error is remembered after a good run")
ok(SECRET not in json.dumps(snap2) and "/spaces" not in json.dumps(snap2) and "192.0.2" not in json.dumps(snap2),
   "no description, path or address travels")

# ---- the worker's state: last runs, agendas, notices held, job ledgers
spaces, state = os.path.join(tmp, "spaces"), os.path.join(tmp, "wstate")
wd = {s: os.path.join(spaces, s, "workdir") for s in ("ana", "bob", "cat")}
for d in wd.values():
    os.makedirs(d)
os.makedirs(os.path.join(wd["ana"], ".worker-notices", "sent"))
for n in ("1.txt", "2.txt", ".tmp"):
    open(os.path.join(wd["ana"], ".worker-notices", n), "w").write(SECRET)
open(os.path.join(wd["ana"], ".worker-notices", "sent", "0.txt"), "w").write(SECRET)
os.makedirs(os.path.join(wd["ana"], ".trabajos"))
json.dump({"v": 1, "next": 9, "entries": [
    {"id": "t1", "state": "corriendo", "label": SECRET, "command": "gateway image " + SECRET, "started": NOW - 50},
    {"id": "t2", "state": "pendiente", "label": SECRET},
    {"id": "t3", "state": "cortado", "ended": NOW - 3600}, {"id": "t4", "state": "fallo", "ended": NOW - 2 * 86400},
    {"id": "t5", "state": "fallo", "ended": NOW - 60}, {"id": "t6", "state": "listo", "ended": NOW - 60}]},
    open(os.path.join(wd["ana"], ".trabajos", "ledger.json"), "w"))
cfg_raw = {"image": "img:t", "apply": "direct", "state_dir": state, "types": {"subs": {"schedule": "*-*-* 00/3:00:00"}},
           "people": {"ana": {"local_workdir": wd["ana"], "jobs": {"subs": {}}}, "bob": {"local_workdir": wd["bob"]},
                      "cat": {"local_workdir": wd["cat"]}}}
wcfg = os.path.join(tmp, "workers.json"); json.dump(cfg_raw, open(wcfg, "w")); os.environ["WORKERS_CONFIG"] = wcfg
os.makedirs(os.path.join(state, "ana", "subs", "outgoing", "notices"))
open(os.path.join(state, "ana", "subs", "outgoing", "notices", "x.txt"), "w").write(SECRET)
json.dump({"last_run": {"ts": NOW - 900, "result": "ok", "rc": 0, "secs": 55.2}, "last_pull": NOW - 950},
          open(os.path.join(state, "ana", "subs", "meta.json"), "w"))
json.dump({"sig": [1, 2, 3], "next": NOW + 300, "read": NOW - 40, "send": "ok", "counts": c}, open(os.path.join(state, "agenda-cache-ana.json"), "w"))
json.dump({"send": "no_route", "ts": NOW, "fails": 3}, open(os.path.join(state, "agenda-send-ana.json"), "w"))
json.dump({"problem": "agenda_unreadable"}, open(os.path.join(state, "agenda-bob.json"), "w"))
os.chmod(wd["cat"], 0o000)
wst = sp.worker_state(NOW)
os.chmod(wd["cat"], 0o755)
ok(wst["runs"] == [{"type": "subs", "stack": "ana", "last_run": NOW - 900, "result": "ok", "rc": 0, "secs": 55, "waiting": 1}],
   "workers: the last run per type and stack, what waits to be pushed", wst["runs"])
ag = {a["stack"]: a for a in wst["agenda"]}
ok((ag["ana"]["reminders"], ag["ana"]["retrying"], ag["ana"]["next"], ag["ana"]["send"], ag["ana"]["notices"]) == (2, 1, NOW + 300, "no_route", 2),
   "agenda: counts from the tick's cache, the delivery state, the notices held for the next wake (sent/ and hidden files not counted)", ag["ana"])
ok((ag["bob"]["problem"], ag["bob"]["entries"], ag["bob"]["notices"]) == ("agenda_unreadable", None, 0), "agenda: a problem word, no counts yet, no notices")
jb = {j["stack"]: j for j in wst["jobs"]}
ok(jb["ana"] == {"stack": "ana", "running": 1, "queued": 1, "cut_24h": 1, "failed_24h": 1}, "jobs: running, queued, cut and failed in 24 h", jb["ana"])
ok(jb["bob"] == {"stack": "bob", "running": 0, "queued": 0, "cut_24h": 0, "failed_24h": 0}, "jobs: no ledger yet is zero")
if os.geteuid() != 0:
    ok(jb["cat"] == {"stack": "cat", "unreadable": True} and ag["cat"]["notices"] is None, "a workdir this user cannot read: said, never worked around",
       (jb["cat"], ag["cat"]))
full = sp.snapshot(dict(cfg, workers=True), NOW, fake_run, udir)
txt = json.dumps(full)
ok(SECRET not in txt and spaces not in txt and state not in txt and "gateway image" not in txt, "the payload holds no path, label, command or text")

# ---- the push: Bearer only, the right label, no redirect, fixed words
GOT = []


class Drop(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        GOT.append((self.path, self.headers.get("Authorization"), json.loads(self.rfile.read(n))))
        if self.path == "/drop/redirect":
            self.send_response(302); self.send_header("Location", "http://127.0.0.1:9/steal"); self.end_headers(); return
        self.send_response(401 if self.headers.get("Authorization") != "Bearer " + TOKEN else 200); self.end_headers()


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Drop); srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]
tokf = os.path.join(tmp, "drop.token"); open(tokf, "w").write(TOKEN + "\n")
pcfg = dict(cfg, push_url=f"http://127.0.0.1:{port}/drop/data", token_file=tokf)
ok(sp.push(pcfg, snap) == (True, "ok") and GOT[-1][:2] == ("/drop/data", "Bearer " + TOKEN) and GOT[-1][2]["label"] == "data",
   "push: POST to /drop/<label> with the token as Bearer", GOT[-1][:2] if GOT else None)
ok(TOKEN not in json.dumps(GOT[-1][2]), "push: the token is never in the body")
ok(sp.push(dict(pcfg, push_url=f"http://127.0.0.1:{port}/drop/waker"), snap) == (False, "bad_url"), "push: a URL of another label is refused")
ok(sp.push(dict(pcfg, push_url=f"http://127.0.0.1:{port}/drop/data?x=1"), snap) == (False, "bad_url"), "push: a URL with a query is refused")
open(tokf, "w").write("wrong-token")
ok(sp.push(pcfg, snap) == (False, "token"), "push: a refused token is the word 'token'")
ok(sp.push(dict(pcfg, token_file=os.path.join(tmp, "absent")), snap) == (False, "no_token"), "push: no token file, nothing sent")
n = len(GOT)
open(tokf, "w").write(TOKEN)
sp.LABELS = sp.LABELS + ("redirect",)
r = sp.push(dict(pcfg, label="redirect", push_url=f"http://127.0.0.1:{port}/drop/redirect"), dict(snap, label="redirect"))
ok(r == (False, "http") and len(GOT) == n + 1, "push: a redirect is not followed (the token never goes elsewhere)", r)
ok(sp.push(pcfg, {"big": "x" * 70_000}) == (False, "too_big"), "push: a payload over 64 KB is not sent")
for bad in ({"label": "x"}, {"label": "data", "system_units": "a"}):
    p = os.path.join(tmp, "bad.json"); json.dump(bad, open(p, "w"))
    try:
        sp.load_config(p); ok(False, f"config refused: {bad}")
    except ValueError:
        ok(True, f"config refused: {bad}")
# a bot writes its own workdir: a link or a special file at the ledger's place must neither hang the push nor fill its memory
hw = os.path.join(tmp, "hostile"); os.makedirs(os.path.join(hw, ".trabajos"))
lp = os.path.join(hw, ".trabajos", "ledger.json")
for what, make in (("a FIFO", lambda: os.mkfifo(lp)), ("a link to /dev/zero", lambda: os.symlink("/dev/zero", lp)),
                   ("a link to a readable regular file", lambda: os.symlink(tokf, lp)),
                   ("a file nested too deep", lambda: open(lp, "w").write("[" * 200000 + "]" * 200000))):
    if os.path.lexists(lp):
        os.remove(lp)
    make()
    res = {}
    th = threading.Thread(target=lambda: res.update(r=sp.ledger_counts(hw, int(time.time()))), daemon=True)
    th.start(); th.join(5)
    ok(res.get("r") == {"unreadable": True}, f"ledger: {what} is unreadable, at once", res)
os.makedirs(os.path.join(hw, ".worker-notices"))
for i in range(sp.MAX_SCAN + 50):
    open(os.path.join(hw, ".worker-notices", f"n{i}"), "w").close()
ok(sp.notices_waiting(hw) == sp.MAX_SCAN, "notices: a folder the bot filled is counted up to MAX_SCAN only", sp.notices_waiting(hw))
srv.shutdown()
shutil.rmtree(tmp, ignore_errors=True)
print("all status push checks passed" if not FAILS else f"{len(FAILS)} FAILED")
sys.exit(1 if FAILS else 0)
