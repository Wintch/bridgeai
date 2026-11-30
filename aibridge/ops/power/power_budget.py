#!/usr/bin/env python3
"""Power budget of the machines on one supply (the operator's 1200 VA stabilizer, 2026-11-30): add up what each machine draws, keep the
sum under a budget, and let machines in only when there is room.

  power_budget.py serve [--config power.json]     the service: 127.0.0.1:PORT, a tick every interval_s
  power_budget.py check [--config power.json]     one reading, printed (and machines the wake service does not know); changes nothing
  power_budget.py selftest-config power.json       is the config usable

HTTP (127.0.0.1 only; the wake service on the same VM is the only caller):
  GET  /power   {"total_w", "budget_w", "limit_w", "release_w", "hold", "machines": {name: {state, est_w, source}}, "queue", "maintenance"}
  POST /admit   {"machine": "aishur", "wait": true} -> 200 {"ok": true} | 409 {"why": "power", "total_w", "limit_w", "need_w", "position"}
       asked by the wake service before it wakes a machine. With "wait" a refused machine joins the queue (kept on disk, expires after
       queue_ttl_s): when there is room again this service reserves it and asks the wake service to wake it, in arrival order, so a
       person's request is served late, not lost.

How the sum is made (no wall meter yet: a stabilizer has no battery and reports nothing):
  - a machine that is always on counts its idle_w;
  - a machine that sleeps counts asleep_w while the wake service says it sleeps, else idle_w; one it does not know counts load_w;
  - a GPU host adds what its card draws over its idle (the gate's /power/state gpu.draw_w, nvidia-smi) and busy_w for the CPU and the
    rest while the card works; a silent gate on an awake host counts load_w (pessimistic);
  - extra_w for what else hangs on the supply (network);
  - a machine admitted for a wake counts at least its wake_w for reserve_s (default load_w for a GPU host, which is woken to work, idle_w
    otherwise), even before the wake service sees it awake and while its card has not started yet: two wakes never take the same room.
Every number is configuration: the operator's table (local-notes/tope-potencia-2026-11-30.md) until a meter replaces it.

Over limit_w (= budget_w x margin) the service HOLDS:
  - nothing new is admitted;
  - each awake GPU host is put in maintenance of owner "power" through its gate (/power/maintenance, the gate's GATE_POWER_TOKEN, which
    can do nothing else): no new GPU service and no new desktop there; what runs ends at its own pace. The maintenance always has an end
    (maint_minutes) and is renewed while the hold lasts, so a power service that dies leaves nothing on for long; the gate never lets it
    replace or lift the operator's own maintenance.
Under release_w (= budget_w x release, lower: no flapping) it lets go: its maintenance is lifted (also at start, from a run that died),
and the queue is served one machine per tick while there is room. Decisions (admit, publishing a reading) are taken under one lock.
Stdlib only. Tested by power_budget_selftest.py with a fake wake service and fake gates.
"""
import argparse
import http.server
import json
import os
import socketserver
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULTS = {"budget_w": 720, "margin": 0.85, "release": 0.75, "interval_s": 20, "reserve_s": 240, "port": 8795, "extra_w": 0,
            "maint_minutes": 10, "queue_ttl_s": 1800, "queue_tries": 5, "retry_s": 60, "state_file": "",
            "estado_url": "http://127.0.0.1:8090/estado", "despertar_url": "http://127.0.0.1:8090/despertar", "machines": {}}


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + msg, flush=True)


def load_config(path):
    with open(path) as f:
        c = json.load(f)
    if not isinstance(c, dict):
        raise ValueError("the config is not a JSON object")
    conf = dict(DEFAULTS, **c)
    for k in ("budget_w", "margin", "release", "interval_s", "reserve_s", "extra_w", "maint_minutes", "queue_ttl_s", "queue_tries", "retry_s"):
        if not isinstance(conf[k], (int, float)) or isinstance(conf[k], bool) or conf[k] < 0:
            raise ValueError(f"{k} must be a number >= 0")
    if not 0 < conf["release"] < conf["margin"] <= 1:
        raise ValueError("needs 0 < release < margin <= 1")
    if not 1 <= conf["maint_minutes"] <= 60:
        raise ValueError("maint_minutes between 1 and 60 (the gate's limit)")
    if not isinstance(conf["machines"], dict) or not conf["machines"]:
        raise ValueError("machines: at least one")
    for name, m in conf["machines"].items():
        if not isinstance(m, dict) or not isinstance(m.get("idle_w"), (int, float)):
            raise ValueError(f"machine {name}: idle_w is required")
        m.setdefault("asleep_w", 0)
        m.setdefault("load_w", m["idle_w"])
        m.setdefault("busy_w", 0)
        m.setdefault("gpu_idle_w", 0)
        g = m.get("gate")
        if g is not None and not (isinstance(g, dict) and isinstance(g.get("url"), str) and g["url"].startswith("http")):
            raise ValueError(f"machine {name}: gate needs a url")
        m.setdefault("wake_w", m["load_w"] if g else m["idle_w"])
    if not conf["state_file"]:
        sd = os.environ.get("STATE_DIRECTORY")
        conf["state_file"] = os.path.join(sd, "power-state.json") if sd else ""
    return conf


def read_secret(path):
    """A token file; a bare name is looked up in systemd's credentials folder (LoadCredential=, the unit runs as a DynamicUser)."""
    if isinstance(path, str) and not os.path.isabs(path) and os.environ.get("CREDENTIALS_DIRECTORY"):
        path = os.path.join(os.environ["CREDENTIALS_DIRECTORY"], path)
    try:
        with open(path) as f:
            return f.read().strip()
    except (OSError, TypeError):
        return ""


def http_json(method, url, token=None, body=None, timeout=4):
    """(code, dict); code 0 when the other side does not answer. Never raises."""
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"} if data is not None else {}
    if token:
        h["Authorization"] = "Bearer " + token
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h, method=method), timeout=timeout) as r:
            d = json.loads(r.read(1 << 20) or b"{}")
            return r.status, d if isinstance(d, dict) else {}
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read(1 << 16) or b"{}")
        except ValueError:
            d = {}
        return e.code, d if isinstance(d, dict) else {}
    except (OSError, ValueError, OverflowError):
        return 0, {}


class Budget:
    def __init__(self, conf, now=time.time, http=http_json):
        self.c, self.now, self.http = conf, now, http
        self.lock = threading.Lock()
        self.hold = False
        self.queue = []                 # [{"name", "t", "tries", "next"}] waiting for room, in arrival order
        self.reserved = {}              # machine -> until: admitted for a wake, counted at least at wake_w
        self.maint = {}                 # GPU host -> until (epoch) of the maintenance this service holds there
        self.started = False
        self.last = {"total_w": None, "machines": {}, "base": {}}
        self._load_state()

    @property
    def limit_w(self):
        return round(self.c["budget_w"] * self.c["margin"])

    @property
    def release_w(self):
        return round(self.c["budget_w"] * self.c["release"])

    # ---- state across restarts: the queue and the hold (a person told "waiting" is not forgotten) ----
    def _load_state(self):
        p = self.c.get("state_file")
        if not p:
            return
        try:
            with open(p) as f:
                d = json.load(f)
            num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
            q = [e for e in d.get("queue", []) if isinstance(e, dict) and e.get("name") in self.c["machines"] and num(e.get("t")) and num(e.get("tries"))]
            self.queue = [dict(e, next=0) for e in q]
            self.hold = bool(d.get("hold"))
        except (OSError, ValueError, AttributeError):
            pass

    def _save_state(self):
        p = self.c.get("state_file")
        if not p:
            return
        try:
            tmp = p + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"queue": [{k: e[k] for k in ("name", "t", "tries")} for e in self.queue], "hold": self.hold}, f)
            os.replace(tmp, p)
        except OSError as e:
            log(f"state file: {type(e).__name__}")

    # ---- reading (outside the lock: HTTP) ----
    def awake_map(self):
        """{machine: True/False/None} from the wake service's /estado (None: unknown, or it did not answer)."""
        code, d = self.http("GET", self.c["estado_url"])
        out = {}
        for name in self.c["machines"]:
            e = d.get(name) if code == 200 else None
            out[name] = e.get("despierta") if isinstance(e, dict) and isinstance(e.get("despierta"), bool) else None
        return out

    def estimate(self, name, m, awake):
        """(state, watts, source) of one machine, before reservations."""
        if m.get("always"):
            awake = True
        if awake is False:
            return "asleep", m["asleep_w"], "table"
        if awake is None:
            return "unknown", m["load_w"], "unknown: counted at load"
        g = m.get("gate")
        if not g:
            return "awake", m["idle_w"], "table"
        code, st = self.http("GET", g["url"].rstrip("/") + "/power/state", read_secret(g.get("power_token_file")))
        draw = (st.get("gpu") or {}).get("draw_w") if code == 200 else None
        if not isinstance(draw, (int, float)) or isinstance(draw, bool):
            return "awake", m["load_w"], "gate silent: counted at load"
        extra = max(0.0, float(draw) - m["gpu_idle_w"])
        busy = m["busy_w"] if extra > 30 else 0
        return ("working" if busy else "awake"), round(m["idle_w"] + extra + busy), f"gpu {round(draw)} W"

    def read(self):
        """The machines' own estimates (no reservation): {name: {state, est_w, source}}."""
        awake = self.awake_map()
        return {name: dict(zip(("state", "est_w", "source"), self.estimate(name, m, awake[name])))
                for name, m in self.c["machines"].items()}

    def _publish(self, base):
        """Lock held. The total with the CURRENT reservations applied (an admit during the reading is never lost)."""
        now = self.now()
        self.reserved = {k: v for k, v in self.reserved.items() if v > now}
        per = {}
        for name, b in base.items():
            w = self.c["machines"][name]["wake_w"]
            if name in self.reserved and b["est_w"] < w:
                per[name] = {"state": "admitted" if b["state"] in ("asleep", "unknown") else b["state"], "est_w": w,
                             "source": f"reserved for its wake ({b['source']})"}
            else:
                per[name] = b
        total = round(self.c["extra_w"] + sum(v["est_w"] for v in per.values()))
        self.last = {"total_w": total, "machines": per, "base": base, "at": int(now)}
        return total, per

    # ---- deciding ----
    def tick(self):
        base = self.read()
        now = self.now()
        with self.lock:
            total, per = self._publish(base)
            was = self.hold
            if not self.hold and total > self.limit_w:
                self.hold = True
            elif self.hold and total < self.release_w:
                self.hold = False
            hold = self.hold
            # a queued machine that is awake now (woken by other means) or waited too long leaves the queue
            before = len(self.queue)
            self.queue = [e for e in self.queue if base[e["name"]]["state"] not in ("awake", "working")
                          and now - e["t"] < self.c["queue_ttl_s"]]
            if len(self.queue) != before or hold != was:
                self._save_state()
            first = not self.started
            self.started = True
        if hold and not was:
            log(f"HOLD: {total} W over the limit of {self.limit_w} W (budget {self.c['budget_w']} W): nothing new is admitted; "
                + ", ".join(f"{n} {v['est_w']} W ({v['source']})" for n, v in per.items()))
        if not hold and was:
            log(f"RELEASE: {total} W, under {self.release_w} W: new machines and GPU work allowed again")
        for name, m in self.c["machines"].items():
            if not m.get("gate") or base[name]["state"] not in ("awake", "working"):
                continue
            with self.lock:
                until = self.maint.get(name, 0)
            if hold and until - now < 240:                  # on, or about to end: (re)assert it, with an end
                self.set_maint(name, m, True, total)
            elif not hold and (until or first):             # ours to lift (also a leftover from a run that died: lifted at start)
                self.set_maint(name, m, False, total)
        if not hold:
            self.serve_queue()
        return total, per

    def set_maint(self, name, m, on, total):
        g = m["gate"]
        body = {"on": on}
        if on:
            body.update(minutes=int(self.c["maint_minutes"]), why=f"power: {total}/{self.limit_w} W")
        code, d = self.http("POST", g["url"].rstrip("/") + "/power/maintenance", read_secret(g.get("power_token_file")), body)
        with self.lock:
            if on and code == 200 and d.get("mine") is True:
                self.maint[name] = (d.get("maintenance") or {}).get("until") or self.now() + 60 * self.c["maint_minutes"]
            elif on and code == 200:
                self.maint[name] = self.now() + 300         # the operator's is on: ask again in about a minute (renewal at 240 s left)
            elif not on and code == 200:
                self.maint.pop(name, None)
        if code != 200 or on != (name in self.maint) or not on:
            log(f"{name}: maintenance {'on' if on else 'off'} (power) -> {code or 'no answer'}"
                + ("" if not on or d.get("mine") is not False else " (the operator's is on; asked again in a minute)"))
        return code == 200

    def _need(self, name):
        """Lock held: what waking NAME adds, from the last reading."""
        m = self.c["machines"][name]
        cur = self.last["machines"].get(name, {}).get("est_w", m["asleep_w"])
        return max(0, m["wake_w"] - cur)

    def admit(self, name, wait=False):
        if name not in self.c["machines"]:
            return 404, {"why": "unknown_machine"}
        with self.lock:
            fresh = self.last["total_w"] is not None
        base = None if fresh else self.read()
        with self.lock:
            if base is not None and self.last["total_w"] is None:
                self._publish(base)
            per, total = self.last["machines"], self.last["total_w"]
            if per.get(name, {}).get("state") in ("awake", "working", "admitted"):
                return 200, {"ok": True, "already": True}
            need = self._need(name)
            ahead = [e["name"] for e in self.queue if e["name"] != name]
            head_ok = not ahead or (self.queue and self.queue[0]["name"] == name)
            if not self.hold and total + need <= self.limit_w and head_ok:
                self.queue = [e for e in self.queue if e["name"] != name]
                self.reserved[name] = self.now() + self.c["reserve_s"]
                total, _ = self._publish(self.last["base"])
                self._save_state()
                return 200, {"ok": True, "total_w": total, "limit_w": self.limit_w}
            if wait and name not in [e["name"] for e in self.queue]:
                self.queue.append({"name": name, "t": self.now(), "tries": 0, "next": 0})
                self._save_state()
            names = [e["name"] for e in self.queue]
            pos = names.index(name) + 1 if name in names else None
            hold = self.hold
        log(f"refused {name}: {total} + {need} W over {self.limit_w} W" + (f" (queued, #{pos})" if pos else "") + (" [hold]" if hold else ""))
        return 409, {"why": "power", "total_w": total, "limit_w": self.limit_w, "need_w": need, "position": pos, "hold": hold}

    def serve_queue(self):
        """One queued machine per tick: reserve its room first (so the wake service's own /admit finds it admitted), then ask the wake
        service to wake it. A failed ask is retried every retry_s, at most queue_tries times."""
        now = self.now()
        with self.lock:
            if self.hold or not self.queue:
                return
            e = self.queue[0]
            if e["next"] > now or self.last["total_w"] + self._need(e["name"]) > self.limit_w:
                return
            self.queue.pop(0)
            self.reserved[e["name"]] = now + self.c["reserve_s"]
            self._publish(self.last["base"])
        q = urllib.parse.urlencode({"maquina": e["name"], "motivo": "potencia: había lugar"})
        code, _ = self.http("GET", self.c["despertar_url"] + "?" + q)
        log(f"queue: asked the wake service to wake {e['name']} -> {code or 'no answer'}")
        with self.lock:
            if code != 200:
                self.reserved.pop(e["name"], None)
                e["tries"] += 1
                if e["tries"] < self.c["queue_tries"]:
                    e["next"] = now + self.c["retry_s"]
                    self.queue.insert(0, e)
                else:
                    log(f"queue: {e['name']} dropped after {e['tries']} failed asks to the wake service")
            self._publish(self.last["base"])
            self._save_state()

    def view(self):
        with self.lock:
            return dict({k: v for k, v in self.last.items() if k != "base"}, budget_w=self.c["budget_w"], limit_w=self.limit_w,
                        release_w=self.release_w, hold=self.hold, queue=[e["name"] for e in self.queue],
                        maintenance={k: int(v) for k, v in self.maint.items()})


def make_handler(b):
    class H(http.server.BaseHTTPRequestHandler):
        def _send(self, code, d):
            data = json.dumps(d).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/power":
                return self._send(200, b.view())
            return self._send(404, {"why": "not_found"})

        def do_POST(self):
            if self.path != "/admit":
                return self._send(404, {"why": "not_found"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
                d = json.loads(self.rfile.read(n)) if 0 < n <= 4096 else None
                if not isinstance(d, dict) or not isinstance(d.get("machine"), str):
                    raise ValueError
            except (ValueError, UnicodeError):
                return self._send(400, {"why": "bad_request"})
            return self._send(*b.admit(d["machine"], bool(d.get("wait"))))

        def log_message(self, *a):
            pass
    return H


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def serve(conf):
    b = Budget(conf)
    srv = Server(("127.0.0.1", int(conf["port"])), make_handler(b))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"power budget: {conf['budget_w']} W, limit {b.limit_w} W, release {b.release_w} W, {len(conf['machines'])} machines, port {conf['port']}"
        + (f", {len(b.queue)} queued from the last run" if b.queue else ""))
    while True:
        try:
            b.tick()
        except Exception as e:        # keep ticking; the next one retries
            log(f"tick error: {type(e).__name__}: {e}")
        time.sleep(conf["interval_s"])


def main(argv):
    ap = argparse.ArgumentParser(prog="power_budget.py")
    ap.add_argument("cmd", choices=("serve", "check", "selftest-config"))
    ap.add_argument("config", nargs="?")
    ap.add_argument("--config", dest="config_opt")
    a = ap.parse_args(argv)
    cred = os.environ.get("CREDENTIALS_DIRECTORY")
    path = a.config or a.config_opt or os.environ.get("POWER_CONFIG") or (os.path.join(cred, "power.json") if cred else "/etc/bridgeai-power/power.json")
    try:
        conf = load_config(path)
    except (OSError, ValueError) as e:
        print(f"config {path}: {e}", file=sys.stderr)
        return 2
    if a.cmd == "selftest-config":
        print(f"config ok: budget {conf['budget_w']} W, {len(conf['machines'])} machines")
        return 0
    if a.cmd == "check":
        b = Budget(dict(conf, state_file=""))
        awake = b.awake_map()
        with b.lock:
            total, per = b._publish(b.read())
        missing = [n for n, m in conf["machines"].items() if not m.get("always") and awake[n] is None]
        print(json.dumps({"total_w": total, "limit_w": b.limit_w, "release_w": b.release_w, "machines": per,
                          "unknown_to_the_wake_service": missing}, indent=1))
        for n, m in conf["machines"].items():
            if m.get("gate") and not read_secret(m["gate"].get("power_token_file")):
                print(f"warning: {n}: its gate's power token file cannot be read", file=sys.stderr)
        return 0
    serve(conf)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
