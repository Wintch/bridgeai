#!/usr/bin/env python3
"""
gate -- on-demand GPU services with per-GPU power presets, on the GPU host (stdlib only, no container).

Every service container of this host (run_services.sh create) stays stopped. A stack asks the gate before a job; the gate
starts the container when the machine is free, keeps it while it is used, stops it when it is not, and moves the GPU power
limit to the measured value for the services that run. The gate only runs `docker start` / `docker stop` on EXISTING
containers of the table below and one fixed `sudo -n /usr/bin/nvidia-smi -pl W`, besides read-only docker and nvidia-smi queries; the only
request value of these service calls that reaches a command is the bench's wattage, clamped to the card's range.

The same port serves other APIs too, each under its own token and off until configured. They do more, and they do take data from the
request (checked against fixed lists or narrow shapes); gpu-host/gate/README.md describes them:
  /host/*   (GATE_HOST_TOKEN, host_control.py): start a Steam game of the library, screenshot, clip and long recording of the screen,
            heat log, suspend or power off the machine, maintenance, the places' night prep.
  /place/*  (the token of one desktop place, place_control.py): open, close and read that one place, move its files in and out,
            convert them, pair streaming clients.
  /power/*  (GATE_POWER_TOKEN): read the state and put the host in maintenance for a few minutes.

  GET  /healthz     "ok gate" (no token)
  GET  /state       {"gpu": {name, limit_w, default_w, min_w, max_w, free_mb}, "blocked": null|"vr"|"busy"|"maintenance", "maintenance": null|{until, why},
                     "services": {name: {port, running, leases, mode, idle_left_s, last_ready_s}}, "bench": null|{id, watts, started},
                     "queue": {waiting, services: {name: n}, oldest_s}  (the shared line, counts only; each QUEUED service also has jobs, slots),
                     "up_s": seconds the host has been up (the gate's own age when /proc/uptime is unreadable),
                     "selfcheck": null|{verdict, reasons, age_s, driver, extra_cost_pct, unlock_drift},
                     "driver_watch": null|{age_s, updates, newest, security, update_class, security_fix, unlock_upstream, kernel_pending,
                                           dkms_gap, boot_low, unlock_mismatch, apt_stale},
                     "outside": null|{status, count, vram_mib, kinds, age_s}}
                    an external service (resolve) also has "close": null|"idle"|"evicted"|"off"|"released"
                    security: current|fix_available|fix_not_in_repo|unknown (the installed driver against NVIDIA's security bulletins),
                    update_class: none|security|performance|unknown (an available update: urgent, or measure before adopting),
                    unlock_upstream: none|stable_newer|beta_only|unknown, security_fix: the version a bulletin fixes (or null)
                    selfcheck / driver_watch are the last results of gpu_selfcheck.py and driver_watch.py (gpu-host/GPU_WATCH.md), read
                    from the state dir and cut down to fixed words and numbers; null when never run or not readable
                    unlock_drift: null (no unlocks section) | the names of UNLOCK_ITEMS in drift (gpu-host/unlocks.py), [] when none
                    last_ready_s: seconds from the gate's last start of that service to its first /healthz 200 (null when never timed)
                    outside: the last look of gpu_outside.py at GPU use that did not go through the gate. status ok|pending|outside|no_tool|error,
                    kinds from host_process|unknown_container|service_not_leased; process and container names stay in its file
  POST /wake        {"port", "stack", "mode": "interactive"|"batch", "batch": str|null, "jobs": int|null, "bench": str|null,
                     "queue": bool?, "job": str?, "units": 1-10?, "ticket": str?, "try": bool?}
                    200 {lease, running: true, eta_s: 0} | 202 {lease, running: false, eta_s} (started, wait for /healthz)
                    202 {lease, running: false, eta_s, go: true}: an EXTERNAL service was granted, the client starts it now
                    404 unknown | 503 not_installed / start_failed | 409 {"why": "vr"|"busy"|"vram"|"exclusive"|"bench"}
                    The shared line (QUEUED services, only with "queue": true; "job" (8-64 chars, one per client command) is then required):
                    202 {queued: true, ticket, position, eta_s, poll_s}: wait, then send the same body plus "ticket" every poll_s seconds;
                    the turn answers as above (200/202 with a lease). 409 {"why": "queue_full"|"queue_timeout"|"queue_off"} | 404 {"why":
                    "unknown_ticket"} (the ticket expired or the gate restarted: wake again without it). vr, busy, maintenance and bench are
                    never queued, nor a refusal for room the line cannot free (today's 409 vram/exclusive). "try": true (a client with another
                    host to try): a slot only when the line is empty, else 409 {"why": "queue_busy"} and no ticket.
  POST /done        {"lease", "wakes"?, "job"?}   one job finished (activity); a batch lease with jobs N closes itself after N dones.
                    "wakes" (1-1000, default 1): how many /wake calls this one job made (a chained video asks once per segment);
                    all of them leave the in-flight count, the job counts once. "job": the id it woke the shared line with: its slot is free
  POST /cancel      {"ticket"}   the client leaves the shared line; 200 {"ok": true}, also for an unknown ticket
  POST /beat        {"lease"}   the client is alive: every beat resets the idle clock, a call in flight stays in flight; 200 {"close": null|"idle"|"evicted"|"off"|"released"}
  POST /down        {"lease"}   the client closed its external service (the gate also notices by /proc); 200 {"ok": true}
  POST /release     {"lease", "close": bool}   close=true stops the service now when no other lease holds it
  POST /off         {"stack", "port": int|null, "keep_queue": bool?}   the person turns the GPU off: ends that stack's interactive leases,
                    and its tickets in the shared line (their next poll: 409 queue_off) unless keep_queue
  POST /bench/start {"stack", "watts"}  200 {"bench": id} | 409 {"why": "busy_jobs"|"bench"|"vr"|"busy"} | 503 power_failed
  POST /bench/watts {"bench", "watts"}  change the cap of the running bench; /bench/end {"bench"} restores the old limit
  GET  /host/inventory  (view or host token) {"at", "ok", "containers": [{name, kind service|place|other, state, image, tag, created,
                    current, started, finished, exit_code, oom, place/person/type for a place, llm: {model, mmproj} for llm}],
                    "services": {name: {state stopped|starting|ready|busy|stopping|evicted, since, leases, last_stop: {reason, t}, comfy}},
                    "models": [{name, bytes, services, loaded true|false|null, llm_pick}], "models_at", "skipped", "truncated"}
                    from the gate's own background reads (inventory.py: every GATE_INVENTORY_S, models every GATE_MODELS_SCAN_S) and
                    its memory: a request never runs docker or reads a disk. {"at": null} until the first read.
  The service calls (all of the above but /host/inventory) take Bearer GATE_TOKEN, except /healthz (no token) and /bench/*; /host/*,
  /place/* and /power/* never accept it. /bench/* takes ONLY Bearer GATE_BENCH_TOKEN (a different value; never the stacks' token):
  403 {"why": "bench_disabled"} while GATE_BENCH_TOKEN is unset or equals GATE_TOKEN. GATE_VIEW_TOKEN (the operator's overview page)
  reads GET /state, /host/overview, /host/thermal, /host/maintenance and /host/inventory and nothing else: 403 {"why": "view_only"} on
  any other path or any POST; off while unset or equal to any other token (the stacks', host, bench, power or a place token).
  400 bad body, 401 bad token, 413 body over 4 KB. The answers of the service calls carry no process names and no paths; the one free
  text in them is the maintenance note.

A wake on a service that was started a moment ago answers 202 with the time left of its ready budget until its own /healthz
answers. Slow docker calls never run under the state lock, so one slow start or stop does not stall other requests. When a
wake would be refused for "exclusive" or "vram" only because other services sit idle under interactive leases, the gate stops
those first (stop_reason "evicted"); a service with a job in flight, a batch lease or an unleased start is never evicted.

The shared line (QUEUED: imggen, vidgen, vidpost, one job at a time each, GATE_SLOTS_<SERVICE>): the services themselves take one job and
answer 429 to a second one, so a gate that only started containers let two bots collide inside a running service. A client that sends
"queue" and a job id gets a slot or a ticket. One line per gate (one card), so a picture and a video are ordered against each other; only
the next ticket is granted, on its own poll, through the normal wake path; order = (rank within its stack, arrival): round-robin between
bots, first come first served within a bot, nobody starves. A ticket not polled for more than twice its poll_s keeps its place but is
passed over meanwhile (a dead client). A slot is held by each job id with no /done (all its wakes are one job: chain segments, retries,
a poll whose grant answer was lost) and by each lease of an older client with wakes in flight; either stops counting GATE_HOLD_GRACE_S
after the service went idle (the later of its last wake and the last /status that said busy; a killed client). A head refused for room
(vram or exclusive) keeps its place and is tried again at most every GATE_HEAD_EVAL_S, or at once after a /done or a start/stop; a
refusal for room the line cannot free by waiting (a batch lease holds the service in the way, or the memory missing is not the gate's)
is today's immediate 409, with no ticket. eta_s = what is left of the jobs in flight (the service's /status eta_s, else the estimate) +
the jobs ahead (estimate x units) + a model load where the line moves to a service that is not up, rounded up to 10 s; the estimate is
the service's /status avg_s, else the time measured here from grant to the service's last busy /status (or the /done; also written to the
ledger as job_s, job_n, the seed of the next start), else a default. A ticket not polled for GATE_TICKET_TTL_S is dropped; /off drops the
stack's tickets; waiting tickets keep sleep_ok false, refuse a bench and the gate's own tasks. A client without "queue" gets today's
answers, so older clients still go straight to a running service; a client with "queue" and "try" (a host that is not its last choice)
gets a slot only when the line is empty.

EXTERNAL services (resolve: pseudo-port 8695, nothing listens there) are not containers: the client starts and closes them. The
gate grants the start (202 with go: true, power profile already applied) and tells the truth from /proc: a process
^/opt/resolve/bin/resolve$ whose environ has DISPLAY=:99 (the private Xvfb of the MCP session) is "running"; a Resolve on any
other display is a person's session and blocks with "vr". When the MCP session runs as its own user (GATE_RESOLVE_UID, the uid of the
resolve-mcp account) the gate cannot read that process's environ; then a Resolve whose real uid (/proc/<pid>/status) is GATE_RESOLVE_UID
is the MCP session's (that account has no desktop), and with the key unset an unreadable environ keeps blocking. The gate never kills: idle, evict, off and release only set a close
request (GET /state services.resolve.close, and the answer of /beat) and the client closes. An eviction waits up to
GATE_EXT_CLOSE_WAIT_S for the process to leave and refuses the waker when it does not.

Bench mode measures power profiles safely: /bench/start refuses while another stack holds a running service or a job is in
flight, then every /wake without the bench id gets 409 "bench", the cap is the bench's watts and the profiles are not applied.
/bench/end (or GATE_BENCH_TTL_S, default 3600 s, or a person's session starting) restores the limit found before.

Config: gpu-host/host.env (KEY=VALUE lines, never sourced here) and the environment (wins). Keys: GATE_TOKEN (required), GATE_BENCH_TOKEN (for /bench/*; unset = bench mode off),
GATE_VIEW_TOKEN (read-only overview; unset = off), GATE_HOST_TOKEN (/host/*; unset = off),
GATE_POWER_TOKEN (/power/*; unset = off), GATE_INVENTORY_S 60 (the overview's container read, 0 = off; skipped while a power bench runs; it runs only with a
host or view token), GATE_MODELS_SCAN_S 600 (the model folders' listing), GATE_READY_POLL_S 1 (how often a fresh start's /healthz is asked to time ready_s),
GATE_PORT 8700, GATE_BIND (default GPU_BIND_ADDR or 0.0.0.0), GATE_IDLE_S 600, GATE_IDLE_<SERVICE> (e.g. GATE_IDLE_VIDGEN),
GATE_BATCH_TTL_S 7200, GATE_EXT_CLOSE_WAIT_S 60, GATE_BENCH_TTL_S 3600, GATE_IDLE_RESOLVE 300, GATE_RESOLVE_UID (unset; see EXTERNAL above), GATE_BLOCK_PROCS (comma-separated regexes; each is matched against the program path, argv[0], and
a "cmd:" prefix matches the whole command line instead; a match inside a docker container with no way to the GPU does not count), GATE_SOCKET_TIMEOUT_S 10, GATE_MAX_CONNS 64, GATE_STOP_WAIT_S 3, GATE_STATE_DIR
(~/.local/state/bridgeai-gate), GATE_POWER_PROFILES (default gpu-host/power_profiles.conf). The shared line: GATE_QUEUE_MAX 32 (tickets per gate),
GATE_QUEUE_PER_STACK 8, GATE_TICKET_TTL_S 45, GATE_TICKET_MAX_S 10800, GATE_HOLD_GRACE_S 90, GATE_HEAD_EVAL_S 5, GATE_SLOTS_<SERVICE> 1. Tests also use GATE_TICK_S,
GATE_PORT_<SERVICE> (port of a service), GATE_SERVICE_HOST, GATE_PROC_DIR, GATE_GPU_INDEX, GATE_TEST_CLOCK (a fake clock shift) and
GATE_TEST_PARENT (the test's pid: the gate exits once that process is gone), GATE_TEST_SENTINEL (the test's stub folder: the gate exits once
it is gone, and refuses every program while it is gone or when docker, sudo or nvidia-smi are not the stubs inside it) and GATE_TEST_WATCH_S (check interval).
Operator busy switch: the file $GATE_STATE_DIR/busy (run_services.sh busy on|off) refuses every new wake.
Operator maintenance: $GATE_STATE_DIR/maintenance (run_services.sh maint on [MIN] [WHY] | off | status, maintenance.py) refuses every new
wake and every desktop place start with 409 {"why": "maintenance", "until"}, and turns itself off at its end time, across reboots.
State (the power limit found before the first start) survives a restart in $GATE_STATE_DIR/power.json; the usage ledger is
$GATE_STATE_DIR/usage.jsonl, one line per service run, with no person data (job_s, job_n: seconds of one job of the shared line in that run;
ready_s: seconds from the start decision to the first /healthz 200 of a run the gate started, or ready_miss when it never answered in time).
"""
import contextlib
import configparser
import hmac
import importlib.util
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class _ShiftedTime:
    """Selftests only (gate_selftest.py): GATE_TEST_CLOCK names a file holding seconds added to time() and monotonic(), so the test
    moves the gate's clock forward instead of sleeping through idle times and expiries. sleep() and the rest stay real."""

    def __init__(self, real, path):
        self.real, self.path = real, path

    def _shift(self):
        try:
            with open(self.path) as f:
                return float(f.read() or 0)
        except (OSError, ValueError):
            return 0.0

    def time(self):
        return self.real.time() + self._shift()

    def monotonic(self):
        return self.real.monotonic() + self._shift()

    def __getattr__(self, k):
        return getattr(self.real, k)


if os.environ.get("GATE_TEST_CLOCK"):                      # never set in production: the real clock
    time = _ShiftedTime(time, os.environ["GATE_TEST_CLOCK"])

PROTECTED_BINS = ("docker", "sudo", "nvidia-smi")           # the programs that change the host: a test gate runs only its own stubs of them


def test_gone_reason(environ=None):
    """Selftests only. None in production: both variables below are never set there, so nothing here can end a real gate.
    GATE_TEST_SENTINEL names the test's stub folder (the one holding its docker, sudo and nvidia-smi stubs); GATE_TEST_PARENT is the
    test's pid. Returns why the gate must exit (the folder is gone or the test is dead), else None."""
    environ = os.environ if environ is None else environ
    sentinel, parent = environ.get("GATE_TEST_SENTINEL", ""), environ.get("GATE_TEST_PARENT", "")
    if sentinel and not os.path.isdir(sentinel):
        return "the test's stub folder is gone"
    if parent.isdigit():
        try:
            os.kill(int(parent), 0)
        except ProcessLookupError:
            return f"the test that started this gate (pid {parent}) is gone"
        except PermissionError:
            pass
    return None


def start_test_watch(environ=None, log=print, exit_fn=None, interval=None, sleep=None):
    """Selftests only: a thread that ends the gate at once when test_gone_reason() says so. Starts nothing (returns None) unless a test
    variable is set, so a production gate has no such thread. GATE_TEST_WATCH_S (default 1) is the check interval."""
    environ = os.environ if environ is None else environ
    if not (environ.get("GATE_TEST_SENTINEL") or environ.get("GATE_TEST_PARENT", "").isdigit()):
        return None
    exit_fn = exit_fn or (lambda: os._exit(0))
    every = interval if interval is not None else float(environ.get("GATE_TEST_WATCH_S", "1") or 1)

    def watch():
        while True:
            (sleep or time.sleep)(every)
            why = test_gone_reason(environ)
            if why:
                log(f"{why}: exiting")
                exit_fn()
                return

    t = threading.Thread(target=watch, daemon=True)
    t.start()
    return t


def guard_test_commands(environ=None):
    """Selftests only. A test gate that outlived its temporary folder would find the real docker and sudo on PATH, and could stop a real
    container or change the card's power limit. So with GATE_TEST_SENTINEL set, every program this process starts is refused
    (FileNotFoundError, so run_cmd answers 127) when the stub folder is gone, and docker, sudo and nvidia-smi must resolve to a file
    inside that folder: fail closed. Without the variable nothing is changed."""
    environ = os.environ if environ is None else environ
    sentinel = environ.get("GATE_TEST_SENTINEL", "")
    if not sentinel:
        return False
    stub_dir = os.path.realpath(sentinel)
    real_popen = subprocess.Popen

    class GuardedPopen(real_popen):
        def __init__(self, args, *a, **k):
            if not os.path.isdir(stub_dir):
                raise FileNotFoundError("test stub folder is gone: no external command")
            argv = [args] if isinstance(args, (str, bytes, os.PathLike)) else list(args)
            prog = os.fsdecode(argv[0]) if argv else ""
            if os.path.basename(prog) in PROTECTED_BINS:
                path = (k.get("env") or os.environ).get("PATH", "")
                found = prog if os.sep in prog else shutil.which(prog, path=path)
                if not found or os.path.dirname(os.path.realpath(found)) != stub_dir:
                    raise FileNotFoundError(f"{os.path.basename(prog)} is not the test's stub: refused")
            super().__init__(args, *a, **k)

    subprocess.Popen = GuardedPopen
    return True


guard_test_commands()                                       # inert unless GATE_TEST_SENTINEL is set (selftests)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_GPU = os.path.dirname(HERE)                            # gpu-host/
MAX_BODY = 4096
NAME_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")

# service -> (port, VRAM need in MB, ready budget in s). Measured numbers: gpu-host/run_services.sh.
SERVICES = {
    "upscaler": (8600, 380, 30), "transcoder": (8610, 300, 30), "stt": (8620, 1540, 40), "llm": (8630, 5200, 60),
    "tts": (8640, 0, 20), "tts-hq": (8650, 5300, 90), "imggen": (8660, 6500, 150), "vidgen": (8670, 7000, 360),
    "vidpost": (8680, 2500, 150), "mosher": (8690, 0, 30),
    # resolve is EXTERNAL (see EXTERNAL): its port is only an id. Its 2500 MB need is an estimate, not a measured peak; GATE_NEED_RESOLVE
    # overrides it.
    "resolve": (8695, 2500, 120),
}
# Services that are not docker containers: the client starts and closes them, the gate only grants, watches /proc and asks.
# proc matches argv[0]; display is the DISPLAY of /proc/<pid>/environ that makes the process ours (the MCP session's private Xvfb).
# GATE_<SERVICE>_UID (GATE_RESOLVE_UID): the account the client runs as. Its environ is unreadable to the gate, so a process of that real uid
# whose environ cannot be read counts as ours (Config.ext_uid).
EXTERNAL = {"resolve": {"proc": re.compile(r"^/opt/resolve/bin/resolve$"), "display": ":99"}}
DEFAULT_IDLE = {"resolve": 300}                              # idle seconds when GATE_IDLE_<SERVICE> is not set
# Matched against argv[0] (the program path); "cmd:" patterns against the whole command line. A file or an argument that
# merely contains a name (tail -f vrserver.txt, pgrep -f vrserver) does not count as the machine being in use.
# A match inside a docker container that cannot use the GPU is not a person at the machine: a test can start a VR runtime there.
CGROUP_CONTAINER = re.compile(r"(?:/docker-|/docker/)([0-9a-f]{64})(?![0-9a-f])")
TASKS = ("nightprep",)                                   # the gate's own GPU work with no container (Gate.task_hold): a power profile key each
DEFAULT_BLOCK = [
    r"(^|/)monado-service$", r"(^|/)vrserver$", r"(^|/)vrcompositor$", r"^/opt/resolve/bin/resolve$",
    r"cmd:(^|/)reaper SteamLaunch( |$)", r"cmd:^(\S*/)?python3?[0-9.]* (\S*/)?proton (run|waitforexitandrun)( |$)",
]
# gpu_selfcheck.py and driver_watch.py write these files into the state dir; /state shows only fixed words from them.
SELFCHECK_FILE, DRIVER_WATCH_FILE = "selfcheck.json", "driver_watch.json"
OUTSIDE_FILE = "outside.json"                                                     # gpu_outside.py: GPU use that did not go through the gate
OUTSIDE_STATUS = ("ok", "pending", "outside", "no_tool", "error")
OUTSIDE_KINDS = ("host_process", "unknown_container", "service_not_leased")
SELFCHECK_VERDICTS = ("ok", "degraded", "error")
SELFCHECK_REASONS = ("param_missing", "module_not_loaded", "ratio_low", "tf32_ratio_low", "tflops_low", "throttled_hw", "probe_failed",
                     "no_gpu", "cap_mismatch", "no_reference", "no_gate_token", "no_bench_token", "bench_ttl_short")
DRIVER_UPDATES = ("none", "same_branch", "newer_branch")
DRIVER_SECURITY = ("current", "fix_available", "fix_not_in_repo", "unknown")     # driver_watch.py: the installed driver against NVIDIA's bulletins
UPDATE_CLASSES = ("none", "security", "performance", "unknown")                  # of the available update: urgent / measure before adopting
UNLOCK_UPSTREAM = ("none", "stable_newer", "beta_only", "unknown")
# gpu_selfcheck.py's `unlocks` section (gpu-host/unlocks.py gpu_host items): /state shows only these names, the ones in drift
UNLOCK_ITEMS = ("unlock_param", "unlock_dkms", "unlock_effect", "persistence", "rest_cap", "profile_cap", "driver_compat", "cpu_driver", "epp",
                "governor", "boost", "llm_flags", "imggen_flags", "vidgen_flags", "comfy_version", "ram")
VERSION_RE = re.compile(r"^[0-9][0-9.]{0,15}$")
STOP_REASONS = ("idle", "evicted", "off", "released", "batch_done", "gate_stop")   # last_stop words (others: "other")
INFLIGHT_MAX_S = 1800                                        # a wake with no done older than this no longer counts as a running job
# The shared line (opt-in by "queue" in the /wake body): services that run one job at a time and that the bots share. A job of these waits
# for a slot in arrival order instead of colliding inside the service (its own lock answers 429 to a second job). GATE_SLOTS_<SVC> overrides.
QUEUED = {"imggen": 1, "vidgen": 1, "vidpost": 1}
EST_DEFAULT = {"imggen": 30, "vidgen": 420, "vidpost": 300}  # seconds of one job when nothing better is known (the gateway's AVG_S)
COLD_COST = {"imggen": 40, "vidgen": 120, "vidpost": 60}     # a stopped service loads its model before its first job
LEDGER_SEED_BYTES = 65536                                    # the tail of usage.jsonl read at start for the last job_s of each service
# GET paths the view token (GATE_VIEW_TOKEN) may read; a query string is allowed (/host/thermal?minutes=N)
VIEW_PATHS = ("/state", "/host/overview", "/host/thermal", "/host/maintenance", "/host/inventory")
READY_WATCH_X = 3                                            # a start is timed until /healthz answers or 3x its ready budget passed


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + msg, flush=True)


def parse_env_file(path):
    out = {}
    try:
        lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        k, sep, v = line.partition("=")
        k, v = k.strip(), v.strip()
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            continue
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k] = v
    return out


class Config:
    def __init__(self, environ=None):
        env = os.environ if environ is None else environ
        file_vals = parse_env_file(env.get("GATE_ENV_FILE") or os.path.join(REPO_GPU, "host.env"))
        self._v = dict(file_vals)
        if environ is None:                                # a real start: host_control reads its HOST_* settings from os.environ, so the file's values go there (the process's own env wins)
            for k, v in file_vals.items():
                if k.startswith("HOST_"):
                    os.environ.setdefault(k, v)
        self._v.update({k: v for k, v in env.items() if k.startswith(("GATE_", "GPU_BIND_ADDR"))})
        self.token = self.get("GATE_TOKEN", "")
        self.bench_token = self.get("GATE_BENCH_TOKEN", "")
        self.bench_token_clash = bool(self.bench_token) and self.bench_token == self.token
        if self.bench_token_clash:
            self.bench_token = ""                            # the stacks' token must never open a bench: bench mode stays off
        self.host_token = self.get("GATE_HOST_TOKEN", "")         # /host/*: games and power of this machine; its own token, off while unset
        if self.host_token == self.token:
            self.host_token = ""                                  # the stacks' token must never start a game or suspend the machine
        # /power/*: the power budget's own token (ops/power/power_budget.py): read /power/state and put the host in maintenance of owner
        # "power" for a few minutes; nothing else (not /host/*, not the stacks' /wake). Off while unset or equal to another token.
        self.power_token = self.get("GATE_POWER_TOKEN", "")
        if self.power_token in (self.token, self.host_token, self.bench_token):
            self.power_token = ""
        # the operator's overview page: GET /state, /host/overview, /host/thermal and /host/maintenance only (no games, power, wake or
        # bench). Off while unset or equal to any other token (view_clash says so at start).
        self.view_token = self.get("GATE_VIEW_TOKEN", "")
        self.view_clash = bool(self.view_token) and self.view_token in (self.token, self.host_token, self.bench_token, self.power_token,
                                                                       self.get("GATE_HOST_TOKEN", ""), self.get("GATE_BENCH_TOKEN", ""),
                                                                       self.get("GATE_POWER_TOKEN", ""))
        if self.view_clash:
            self.view_token = ""
        # how often a fresh start's /healthz is asked, to time ready_s; at least 0.1 s (0 would spin on a refused port, a negative
        # value would end the timing thread in time.sleep)
        self.ready_poll_s = max(0.1, float(self.get("GATE_READY_POLL_S", "1")))
        # the overview's inventory (inventory.py): containers every inventory_s (0 = off), the model folders every models_scan_s
        self.inventory_s = max(0.0, float(self.get("GATE_INVENTORY_S", "60") or 0))
        self.models_scan_s = max(30.0, float(self.get("GATE_MODELS_SCAN_S", "600") or 600))
        self.port = int(self.get("GATE_PORT", "8700"))
        self.bind = self.get("GATE_BIND", "") or self.get("GPU_BIND_ADDR", "") or "0.0.0.0"
        self.idle_s = float(self.get("GATE_IDLE_S", "600"))
        self.batch_ttl_s = float(self.get("GATE_BATCH_TTL_S", "7200"))
        self.tick_s = float(self.get("GATE_TICK_S", "10"))
        raw = self.get("GATE_BLOCK_PROCS", "")
        pats = [p.strip() for p in raw.split(",") if p.strip()] if raw.strip() else DEFAULT_BLOCK
        self.block = [(re.compile(p[4:] if p.startswith("cmd:") else p), p.startswith("cmd:")) for p in pats]
        self.socket_timeout = float(self.get("GATE_SOCKET_TIMEOUT_S", "10"))
        self.max_conns = max(1, int(self.get("GATE_MAX_CONNS", "64")))
        self.stop_wait_s = float(self.get("GATE_STOP_WAIT_S", "3"))
        self.ext_close_wait_s = float(self.get("GATE_EXT_CLOSE_WAIT_S", "60"))
        self.bench_ttl_s = float(self.get("GATE_BENCH_TTL_S", "3600"))
        self.state_dir = self.get("GATE_STATE_DIR", "") or os.path.join(os.path.expanduser("~"), ".local", "state", "bridgeai-gate")
        self.profiles = self.get("GATE_POWER_PROFILES", "") or os.path.join(REPO_GPU, "power_profiles.conf")
        self.proc_dir = self.get("GATE_PROC_DIR", "") or "/proc"
        self.ext_uid = {}                                    # {external service: uid of the account its client runs as} (GATE_RESOLVE_UID)
        for n in EXTERNAL:
            raw_uid = self.get("GATE_" + n.upper().replace("-", "_") + "_UID", "").strip()
            if raw_uid.isdigit() and int(raw_uid) > 0:       # never root: a root process proves nothing about who started it
                self.ext_uid[n] = int(raw_uid)
            elif raw_uid:
                log(f"GATE_{n.upper()}_UID={raw_uid!r} is not a uid above 0: ignored (an unreadable environ keeps blocking)")
        self.gpu_index = int(self.get("GATE_GPU_INDEX", "0"))
        pub = self.get("GPU_BIND_ADDR", "")                  # a container published on one address is not on loopback
        self.service_host = self.get("GATE_SERVICE_HOST", "") or (pub if pub and pub != "0.0.0.0" else "127.0.0.1")
        # llm prompt cache kept across the idle stop (llama.cpp --slot-save-path, mounted at /slots): the host folder, empty = off
        self.llm_slots_dir = self.get("GATE_LLM_SLOTS_DIR", "") or self.get("LLM_SLOTS_DIR", "")
        self.llm_slots = max(1, int(self.get("GATE_LLM_SLOTS", self.get("LLM_SLOTS", "2")) or 2))
        self.llm_slot_ttl_s = float(self.get("GATE_LLM_SLOT_TTL_S", str(24 * 3600)))
        # the shared line
        self.queue_max = max(1, int(self.get("GATE_QUEUE_MAX", "32")))              # tickets waiting on this gate (one card)
        self.queue_per_stack = max(1, int(self.get("GATE_QUEUE_PER_STACK", "8")))   # tickets waiting of one stack
        self.ticket_ttl_s = float(self.get("GATE_TICKET_TTL_S", "45"))              # a ticket not polled for this long is dropped
        self.ticket_max_s = float(self.get("GATE_TICKET_MAX_S", "10800"))           # backstop: a ticket older than this ends queue_timeout
        self.hold_grace_s = float(self.get("GATE_HOLD_GRACE_S", "90"))              # a job with no done stops holding its slot this long
                                                                                    # after its service went idle (_job_live)
        self.head_eval_s = float(self.get("GATE_HEAD_EVAL_S", "5"))                 # a head refused for room is tried again at most this often

    def service_slots(self, name):
        """Jobs at once of a service in the shared line: GATE_SLOTS_<SERVICE>, else QUEUED."""
        return max(1, int(self.get("GATE_SLOTS_" + name.upper().replace("-", "_"), str(QUEUED.get(name, 1)))))

    def get(self, key, default=""):
        return self._v.get(key, default)

    def service_port(self, name):
        return int(self.get("GATE_PORT_" + name.upper().replace("-", "_"), str(SERVICES[name][0])))

    def service_need(self, name):
        """VRAM need in MB of a service on THIS card: GATE_NEED_<SERVICE> in host.env (a smaller card or model, e.g. a 6 GB card with a
        smaller LLM), else the measured default of SERVICES."""
        return int(self.get("GATE_NEED_" + name.upper().replace("-", "_"), str(SERVICES[name][1])))

    def service_idle(self, name):
        return float(self.get("GATE_IDLE_" + name.upper().replace("-", "_"), str(DEFAULT_IDLE.get(name, self.idle_s))))


def run_cmd(argv, timeout=60):
    """(returncode, stdout). A missing binary or a timeout is (127|124, '')."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, ""


def num(s):
    try:
        return int(round(float(s)))
    except (TypeError, ValueError):
        return None


class Gpu:
    """nvidia-smi for one card (index 0 for now)."""

    def __init__(self, index):
        self.index = index

    def info(self):
        q = "name,power.limit,power.default_limit,power.min_limit,power.max_limit,memory.free,power.draw"
        rc, out = run_cmd(["nvidia-smi", "-i", str(self.index), f"--query-gpu={q}", "--format=csv,noheader,nounits"], 15)
        f = [x.strip() for x in out.strip().splitlines()[0].split(",")] if rc == 0 and out.strip() else []
        if len(f) < 7:
            return {"name": None, "limit_w": None, "default_w": None, "min_w": None, "max_w": None, "free_mb": None, "draw_w": None}
        return {"name": f[0], "limit_w": num(f[1]), "default_w": num(f[2]), "min_w": num(f[3]), "max_w": num(f[4]),
                "free_mb": num(f[5]), "draw_w": float(f[6]) if re.fullmatch(r"[0-9.]+", f[6]) else None}

    def set_limit(self, watts, info, quiet=False):
        """Clamp to the card's range and apply with a fixed argv. Returns the applied watts when the read-back matches, else None.
        quiet: do not log a failure (a restore that is retried every tick logs once)."""
        w = int(watts)
        if info.get("min_w") is not None:
            w = max(w, info["min_w"])
        if info.get("max_w") is not None:
            w = min(w, info["max_w"])
        argv = ["sudo", "-n", "/usr/bin/nvidia-smi", "-pl", str(w)] + (["-i", str(self.index)] if self.index else [])
        rc, _ = run_cmd(argv, 20)
        now = self.info().get("limit_w")
        ok = rc == 0 and now == w
        if ok or not quiet:
            log(f"power: set {w} W {'ok' if ok else 'FAILED (rc=%s, now %s)' % (rc, now)}")
        return w if ok else None


def load_profiles(path):
    """[(section name lowercased, {service: watts})], only numeric values of known services and of the gate's own tasks (TASKS)."""
    cp = configparser.ConfigParser(inline_comment_prefixes=("#",), interpolation=None)
    try:
        cp.read(path, encoding="utf-8")
    except (configparser.Error, OSError) as e:
        log(f"power profiles unreadable: {type(e).__name__}")
        return []
    out = []
    for sec in cp.sections():
        vals = {k.lower(): num(v) for k, v in cp.items(sec) if (k.lower() in SERVICES or k.lower() in TASKS) and num(v)}
        out.append((sec.lower(), vals))
    return out


def profile_for(profiles, gpu_name):
    best = None
    for sec, vals in profiles:
        if gpu_name and sec in gpu_name.lower() and (best is None or len(sec) > len(best[0])):
            best = (sec, vals)
    return best[1] if best else {}


def read_json_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def load_watch(state_dir, now=None):
    """(selfcheck, driver_watch) for GET /state: the last results of gpu_selfcheck.py and driver_watch.py, each cut down to
    values of a known shape (a file in the state dir is not trusted to be well formed). None when absent or unreadable."""
    now = time.time() if now is None else now

    def age(d):
        t = d.get("at")
        return max(0, int(now - t)) if isinstance(t, (int, float)) and not isinstance(t, bool) else None

    sc = read_json_file(os.path.join(state_dir, SELFCHECK_FILE))
    if sc is not None and sc.get("verdict") in SELFCHECK_VERDICTS:
        why = sc.get("reasons") if isinstance(sc.get("reasons"), list) else []
        drv = sc.get("driver")
        cost = sc.get("extra_cost_pct")
        sc = {"verdict": sc["verdict"], "reasons": [r for r in why if r in SELFCHECK_REASONS], "age_s": age(sc),
              "driver": drv if isinstance(drv, str) and VERSION_RE.match(drv) else None,
              "extra_cost_pct": int(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) and 0 <= cost <= 300 else None,
              "unlock_drift": unlock_drift(sc.get("unlocks"))}
    else:
        sc = None
    dw = read_json_file(os.path.join(state_dir, DRIVER_WATCH_FILE))
    if dw is not None and dw.get("updates") in DRIVER_UPDATES:
        newest = dw.get("newest")
        det = dw.get("security_detail") if isinstance(dw.get("security_detail"), dict) else {}
        fix = det.get("fixed_in")
        dw = {"age_s": age(dw), "updates": dw["updates"], "newest": newest if isinstance(newest, str) and VERSION_RE.match(newest) else None,
              "security": dw.get("security") if dw.get("security") in DRIVER_SECURITY else None,
              "update_class": dw.get("update_class") if dw.get("update_class") in UPDATE_CLASSES else None,
              "unlock_upstream": dw.get("unlock_upstream") if dw.get("unlock_upstream") in UNLOCK_UPSTREAM else None,
              "security_fix": fix if isinstance(fix, str) and VERSION_RE.match(fix) else None,
              **{k: dw.get(k) is True for k in ("kernel_pending", "dkms_gap", "boot_low", "unlock_mismatch", "apt_stale")}}
    else:
        dw = None
    return sc, dw


def unlock_drift(u):
    """The unlock items in drift, in UNLOCK_ITEMS order (names only, never their detail); None when the section is missing or
    unreadable (an older selfcheck, or unlocks.py failed), [] when every item is ok, unknown or record."""
    if not isinstance(u, dict) or not isinstance(u.get("drift"), list):
        return None
    return [i for i in UNLOCK_ITEMS if i in u["drift"]]


def load_outside(state_dir, now=None):
    """The last result of gpu_outside.py for GET /state, cut down to fixed words and numbers (never the process or container names
    it keeps for the operator). None when absent or unreadable."""
    now = time.time() if now is None else now
    d = read_json_file(os.path.join(state_dir, OUTSIDE_FILE))
    if d is None or d.get("status") not in OUTSIDE_STATUS:
        return None
    def n(k, hi):
        v = d.get(k)
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= hi else 0
    t = d.get("at")
    kinds = d.get("kinds") if isinstance(d.get("kinds"), list) else []
    return {"status": d["status"], "count": n("count", 1000), "vram_mib": n("vram_mib", 1 << 20),
            "kinds": sorted({k for k in kinds if k in OUTSIDE_KINDS}),
            "age_s": max(0, int(now - t)) if isinstance(t, (int, float)) and not isinstance(t, bool) else None}


class Lease:
    def __init__(self, stack, mode, batch, jobs):
        self.id = secrets.token_hex(8)
        self.stack, self.mode, self.batch, self.jobs = stack, mode, batch, jobs
        self.done = 0
        self.inflight = 0                                    # wakes minus dones, floor 0: overlapping jobs of one stack
        self.holds = {}                                      # job id -> {svc, t0, t_last, wakes, units}: the jobs of a client that sent a job id
        self.svcs = set()
        self.last_svc = None
        self.last_wake = 0.0
        self.last_act = time.time()


class Gate:
    """Locking: `lock` guards the state below and is never held across a subprocess or an HTTP call. `power_lock` serializes
    the power limit changes (lock order: power_lock, then lock). A service in `starting` or `stopping` is mid docker call."""

    def __init__(self, cfg):
        self.last_stack = {}                                 # service -> the stack of the most recent lease (whose prompt cache a save keeps)
        self.cfg = cfg
        self.gpu = Gpu(cfg.gpu_index)
        self.lock = threading.RLock()
        self.power_lock = threading.Lock()
        self.leases = {}                                     # id -> Lease
        self.runs = {}                                       # service -> run record (for the ledger)
        self.first_seen = {}
        self.running = set()                                 # last docker view (updated by docker_ps and by our own starts/stops)
        self.starting = {}                                   # service -> time its docker start began
        self.stopping = {}                                   # service -> Event set when its docker stop (or external close) is done
        self.close_req = {}                                  # external service -> reason the client was asked to close it
        self.bench = None                                    # {"id", "watts", "t0", "stack"} while a power bench runs
        self.tasks = {}                                      # name -> {"t0"}: the gate's own GPU work (the places' night prep), held like a lease:
                                                             # its power profile applies (power_profiles.conf key = the name), sleep_ok is false
        self.t_start = time.monotonic()
        self.waking = 0                                      # /wake requests past the bench check and not answered yet
        self.gen = 0                                         # bumped whenever a start or stop finishes, so a stale docker_ps is dropped
        self.profiles = load_profiles(cfg.profiles)
        self.last_sample = time.time()
        self.power_file = os.path.join(cfg.state_dir, "power.json")
        self.ledger = os.path.join(cfg.state_dir, "usage.jsonl")
        os.makedirs(cfg.state_dir, exist_ok=True)
        self.pw = self._load_power()                         # {"found": W|None, "set": W|None}
        self.block_logged = None
        self.gpuless = {}                                     # container id -> bool: a container's device settings never change
        self.ignored_logged = None
        self.failed = None                                   # a target the last set_limit could not apply
        self.restore_failed = False                          # the last restore could not be done; retried every tick
        # the shared line (QUEUED services): tickets in arrival order, each {id, seq, stack, svc, job, units, t0, last_poll, state, eval}
        self.queue = []
        self.qseq = 0
        self.q_gone = {}                                     # ticket id -> (time, why): dropped for its age (queue_timeout) or by /off
                                                             # (queue_off), so its next poll says why instead of unknown_ticket
        self.svc_seen = {}                                   # service -> {t, busy: True|False|None, eta_s, avg_s, asleep}: its last /status read
        self.svc_busy_at = {}                                # service -> the last time its own /status said busy (the hold grace counts from it)
        self.dones = 0                                       # every /done: a head refused for room is tried again after one
        self.est_ewma = {}                                   # service -> seconds of one job, measured here from grant to /done
        self.last_ready = {}                                 # service -> seconds from its last start to its first /healthz 200 (ready_s)
        self.est_seed = self._ledger_seed()                  # service -> the last job_s of the ledger (and last_ready from its ready_s)
        self.blocked_cache = (-1e18, None)                   # (time, value) of the last blocked(), for the polls of waiting tickets
        self.last_stop = {}                                  # service -> {"reason", "t"} of its last stop (the overview's "evicted")
        self.inv = {"at": None, "ok": False, "containers": [], "models": [], "models_at": None, "skipped": 0, "truncated": False}

    # ---- docker ----
    def docker_ps(self):
        """{container name: state} for the table's names, or None when docker fails. Call without the lock."""
        with self.lock:
            gen = self.gen
        rc, out = run_cmd(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.State}}"], 30)
        if rc != 0:
            return None
        ps = {}
        for line in out.splitlines():
            n, _, s = line.partition("\t")
            if n in SERVICES and n not in EXTERNAL:
                ps[n] = s.strip()
        ps.update(self.ext_ps())
        with self.lock:
            if gen == self.gen:                              # a start or stop finished meanwhile: this view may be older than ours
                for n in EXTERNAL:
                    if n in self.starting and ps[n] == "running":
                        self._ext_up(n)
                self.running = {n for n, s in ps.items() if s == "running"}
        return ps

    def _ext_up(self, svc):
        """/proc shows the external service the client was granted: it is running now. Lock held."""
        self.starting.pop(svc, None)
        self.gen += 1
        self.start_run(svc)
        self.runs[svc]["ready"] = True                       # the process exists; the client waits for the tool itself
        for l in self.holders(svc):
            self.note_stack(svc, l)
        log(f"{svc} is up (client started it)")

    def _proc_argv0(self, pid):
        try:
            raw = open(os.path.join(self.cfg.proc_dir, pid, "cmdline"), "rb").read(4096)
        except OSError:
            return None
        return raw, raw.split(b"\0", 1)[0].decode("utf-8", "replace")

    def _proc_display(self, pid):
        """The DISPLAY of the process's environ, None when it has none, False when the environ cannot be read (another user's)."""
        try:
            raw = open(os.path.join(self.cfg.proc_dir, pid, "environ"), "rb").read(1 << 20)
        except OSError:
            return False                                     # unreadable: not ours unless its uid says so (_ext_match)
        for kv in raw.split(b"\0"):
            if kv.startswith(b"DISPLAY="):
                return kv[8:].decode("utf-8", "replace")
        return None

    def _proc_uid(self, pid):
        """The real uid of /proc/<pid>/status (first field of "Uid:"), None when unreadable."""
        try:
            for line in open(os.path.join(self.cfg.proc_dir, pid, "status"), "rb").read(1 << 16).splitlines():
                if line.startswith(b"Uid:"):
                    return int(line.split()[1])
        except (OSError, ValueError, IndexError):
            pass
        return None

    def _ext_match(self, pid, argv0):
        """The external service this process is (right program on the gate-managed display, or, when its environ cannot be read, run by the
        client's own account GATE_<SERVICE>_UID), else None."""
        for n, spec in EXTERNAL.items():
            if not spec["proc"].search(argv0):
                continue
            disp = self._proc_display(pid)
            if disp == spec["display"]:
                return n
            uid = self.cfg.ext_uid.get(n)
            if disp is False and uid is not None and self._proc_uid(pid) == uid:
                return n
        return None

    def ext_ps(self):
        """{external service: "running"|"exited"} from /proc. Call without the lock."""
        out = {n: "exited" for n in EXTERNAL}
        me = str(os.getpid())
        try:
            pids = [p for p in os.listdir(self.cfg.proc_dir) if p.isdigit() and p != me]
        except OSError:
            return out
        for p in pids:
            got = self._proc_argv0(p)
            if got:
                n = self._ext_match(p, got[1])
                if n:
                    out[n] = "running"
        return out

    # ---- power ----
    def _load_power(self):
        try:
            d = json.load(open(self.power_file))
            return {"found": num(d.get("found")), "set": num(d.get("set"))}
        except (OSError, ValueError, AttributeError):
            return {"found": None, "set": None}

    def _save_power(self):
        try:
            if self.pw["found"] is None and self.pw["set"] is None:
                os.unlink(self.power_file)
            else:
                json.dump(self.pw, open(self.power_file, "w"))
        except OSError:
            pass

    def _power_rest(self, info):
        """No service runs: give the limit back. The saved state is dropped only when the limit was restored or someone else
        changed it; an unreadable limit or a failed restore keeps it and the next tick tries again."""
        if self.pw["set"] is not None and self.pw["found"] is not None:
            limit = info["limit_w"]
            if limit is None:
                if not self.restore_failed:
                    log("power: limit unreadable, will retry the restore")
                self.restore_failed = True
                return
            if limit == self.pw["set"]:
                if not self.restore_failed:
                    log(f"power: all stopped, restoring {self.pw['found']} W")
                if self.gpu.set_limit(self.pw["found"], info, quiet=self.restore_failed) is None:
                    if not self.restore_failed:
                        log("power: restore failed, will retry")
                    self.restore_failed = True
                    return
            else:
                log("power: limit changed by someone else, left as is")
        self.pw = {"found": None, "set": None}
        self.failed = None
        self.restore_failed = False
        self._save_power()

    def power_sync(self):
        """Bring the limit in line with the services that run or are starting. Call without the state lock."""
        with self.power_lock:
            with self.lock:
                running = set(self.running) | set(self.starting) | set(self.tasks)
                if self.bench:
                    return                                   # a bench owns the limit
            info = self.gpu.info()
            if not running:
                return self._power_rest(info)
            self.restore_failed = False
            if self.pw["found"] is None and info["limit_w"] is not None:
                self.pw["found"] = info["limit_w"]
            prof = profile_for(self.profiles, info["name"])
            vals = [prof[s] for s in running if s in prof]
            if vals and info["limit_w"] is not None:
                target = max(vals)
                if info["min_w"] is not None:
                    target = max(target, info["min_w"])
                if info["max_w"] is not None:
                    target = min(target, info["max_w"])
                if target != self.pw["set"] and (self.pw["set"] is not None or target != info["limit_w"]):
                    if target != self.failed:                # a failing sudo rule is logged once, not every tick
                        done = self.gpu.set_limit(target, info)
                        self.failed = None if done is not None else target
                        if done is not None:
                            self.pw["set"] = done
                elif self.pw["set"] is None and target == info["limit_w"]:
                    self.pw["set"] = target
            self._save_power()

    # ---- blocking ----
    def _gpuless_container(self, pid):
        """True only when PID runs in a docker container that was given no way to the GPU. Anything not known for sure (no
        container, docker does not answer, an unexpected answer) is False, so the process blocks."""
        try:
            with open(os.path.join(self.cfg.proc_dir, pid, "cgroup"), errors="replace") as f:
                ids = CGROUP_CONTAINER.findall(f.read(4096))
        except OSError:
            return False
        if not ids:
            return False
        cid = ids[-1]
        if cid not in self.gpuless:
            rc, out = run_cmd(["docker", "inspect", "--type", "container", cid], 10)
            try:
                if rc != 0:
                    return False
                c = json.loads(out)[0]
                host, env = c["HostConfig"], c["Config"].get("Env") or []
                sources = [m.get("Source") or "" for m in c["Mounts"]]
                got = (host["Privileged"] is False and host.get("Runtime") in ("", "runc")
                       and not any(host.get(k) for k in ("Devices", "DeviceRequests", "DeviceCgroupRules", "CapAdd"))
                       and all(e.split("=", 1)[1] in ("", "void", "none") for e in env if e.startswith("NVIDIA_VISIBLE_DEVICES="))
                       and not any(s in ("/", "/dev") or s.startswith("/dev/") for s in sources))
            except (ValueError, LookupError, TypeError, AttributeError):
                return False
            if len(self.gpuless) > 256:
                self.gpuless.clear()
            self.gpuless[cid] = got
        return self.gpuless[cid]

    def blocked(self):
        """None, "maintenance" (the operator's maintenance with an end time, maintenance.py), "busy" or "vr" (VR, a game or Resolve
        is running). Call without the lock."""
        if _maintenance().info(self.cfg.state_dir):
            return "maintenance"
        if os.path.exists(os.path.join(self.cfg.state_dir, "busy")):
            return "busy"
        me = str(os.getpid())
        try:
            pids = [p for p in os.listdir(self.cfg.proc_dir) if p.isdigit() and p != me]
        except OSError:
            return None
        for p in pids:
            got = self._proc_argv0(p)
            if not got:
                continue
            raw, argv0 = got
            cmd = raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()
            if any(spec["proc"].search(argv0) for spec in EXTERNAL.values()) and self._ext_match(p, argv0):
                continue                                     # the MCP session's own Resolve (private display) is a gate task, not a person
            for rx, whole in self.cfg.block:
                if rx.search(cmd if whole else argv0):
                    if self._gpuless_container(p):
                        if self.ignored_logged != rx.pattern:
                            log(f"not blocking: process matches {rx.pattern!r} in a container without the GPU")
                            self.ignored_logged = rx.pattern
                        break                                # this process only; the others are still checked
                    if self.block_logged != rx.pattern:
                        log(f"blocked: process matches {rx.pattern!r}")      # the name stays in this log only
                        self.block_logged = rx.pattern
                    return "vr"
        self.block_logged = None
        return None

    # ---- leases ----
    def find_lease(self, stack, mode, batch, svc):
        for l in self.leases.values():
            if l.stack != stack or l.mode != mode:
                continue
            if mode == "batch" and l.batch == batch:
                return l
            if mode == "interactive" and svc in l.svcs:
                return l
        return None

    def holders(self, svc, exclude=None):
        return [l for l in self.leases.values() if svc in l.svcs and l is not exclude]

    def batch_holds(self, svc):
        return any(l.mode == "batch" for l in self.holders(svc))

    def lease_of(self, lid):
        return self.leases.get(lid) if isinstance(lid, str) else None

    def inflight(self, svc, now):
        """A job is in flight when some lease of the service has more wakes than dones (up to INFLIGHT_MAX_S)."""
        return any(svc in l.svcs and l.inflight > 0 and now - l.last_wake < INFLIGHT_MAX_S for l in self.leases.values())

    def lease_for(self, body):
        """The lease of this request (reused or new). Lock held."""
        lease = self.find_lease(body["stack"], body["mode"], body["batch"], self._svc_of(body["port"]))
        if lease is None:
            lease = Lease(body["stack"], body["mode"], body["batch"], body["jobs"])
            self.leases[lease.id] = lease
        lease.jobs = body["jobs"] if body["jobs"] is not None else lease.jobs
        return lease

    def attach(self, lease, svc, now, job=None, units=1):
        """One granted wake. With a job id (a client of the shared line) the job is held on the lease: its wakes (chain segments, a retry)
        are one job, its slot is counted by _occupied, and its /done measures how long it took. Lock held."""
        if lease.inflight > 0 and now - lease.last_wake >= INFLIGHT_MAX_S:
            lease.inflight = 0                               # wakes that never got a done expired: they must not count again with this one
            lease.holds.clear()
        lease.svcs.add(svc)
        lease.last_wake = lease.last_act = now
        lease.last_svc = svc
        lease.inflight += 1
        self.last_stack[svc] = lease.stack
        if job:
            h = lease.holds.get(job)
            if h is not None and h["svc"] == svc:
                h["t_last"] = now
                h["wakes"] += 1
            else:
                seen = self.svc_seen.get(svc) or {}
                cold = svc in self.starting or not self.runs.get(svc, {}).get("ready", True) \
                    or (seen.get("asleep") is True and now - seen.get("t", 0) <= self._fresh_s())    # its time includes the model load
                                                             # (asleep: the container is up, its ComfyUI starts on the first job)
                lease.holds[job] = {"svc": svc, "t0": now, "t_last": now, "wakes": 1, "units": units or 1, "cold": cold}

    def _svc_of(self, port):
        return next((n for n in SERVICES if self.cfg.service_port(n) == port), None)

    def detach(self, svc):
        """Drop svc from every lease; an interactive lease with nothing left goes away. Lock held."""
        for l in list(self.leases.values()):
            l.svcs.discard(svc)
            for job, h in list(l.holds.items()):
                if h["svc"] == svc:                          # the service is gone: so are the jobs held in it
                    l.inflight = max(0, l.inflight - h["wakes"])
                    del l.holds[job]
            if not l.svcs and l.mode == "interactive":
                del self.leases[l.id]

    # ---- runs and ledger ----
    def start_run(self, svc, info=None, adopted=False, t_wake=None):
        info = info or {}
        now = time.time()
        self.runs[svc] = {"service": svc, "start": now, "act": now, "wh": 0.0, "limit_w": info.get("limit_w"), "stacks": {},
                          "adopted": adopted, "ready": adopted,      # ready: its /healthz answered (or it was already up)
                          "t_wake": t_wake or now,                   # when the gate decided to start it (before docker start): ready_s counts from here
                          "bench": self.bench["id"] if self.bench else None}

    def note_ready(self, svc, run):
        """Lock held. The run's first /healthz 200: ready_s, once, for a container the gate started itself (an adopted run or an
        external service has no start to time)."""
        if "ready_s" in run or run.get("adopted") or svc in EXTERNAL or self.runs.get(svc) is not run:
            return
        run["ready_s"] = round(max(0.0, time.time() - run["t_wake"]), 1)
        self.last_ready[svc] = run["ready_s"]
        log(f"{svc} ready after {run['ready_s']:g} s")

    def ready_watch(self, svc, run):
        """A fresh start's clock (own thread): asks its /healthz every GATE_READY_POLL_S until it answers (note_ready), the run ends, or
        READY_WATCH_X times its ready budget passed (ready_miss in the ledger). Only times; never changes what a wake answers."""
        limit = run["t_wake"] + READY_WATCH_X * SERVICES[svc][2]
        while True:
            with self.lock:
                if self.runs.get(svc) is not run or "ready_s" in run:
                    return
            if self.service_healthy(svc):                    # HTTP outside the lock
                with self.lock:
                    self.note_ready(svc, run)
                return
            if time.time() >= limit:
                with self.lock:
                    if self.runs.get(svc) is run:
                        run["ready_miss"] = True
                return
            time.sleep(self.cfg.ready_poll_s)

    def note_stack(self, svc, lease):
        run = self.runs.get(svc)
        if not run:
            return
        st = run["stacks"].setdefault(lease.stack, {"jobs": 0, "mode": lease.mode, "batches": []})
        st["mode"] = lease.mode
        if lease.mode == "batch" and lease.batch not in st["batches"]:
            st["batches"].append(lease.batch)

    def end_run(self, svc, reason):
        run = self.runs.pop(svc, None)
        self.detach(svc)
        if not run:
            return
        end = time.time()
        self.last_stop[svc] = {"reason": reason if reason in STOP_REASONS else "other", "t": int(end)}
        rec = {"service": svc, "start": int(run["start"]), "end": int(end), "seconds": int(round(end - run["start"])),
               "wh": round(run["wh"], 3), "limit_w": run["limit_w"], "stacks": run["stacks"], "stop_reason": reason}
        bench = run.get("bench") or (self.bench["id"] if self.bench else None)
        if bench:
            rec["bench"] = bench
        if "ready_s" in run:                                 # seconds from the start decision to its first /healthz 200
            rec["ready_s"] = run["ready_s"]
        elif run.get("ready_miss"):
            rec["ready_miss"] = True                         # its /healthz never answered within READY_WATCH_X x its budget
        if run.get("job_s"):                                 # seconds of one job (grant to /done, per unit) measured in this run
            rec["job_s"] = int(round(sum(run["job_s"]) / len(run["job_s"])))
            rec["job_n"] = len(run["job_s"])
        try:
            with open(self.ledger, "a") as f:
                f.write(json.dumps(rec) + "\n")
        except OSError as e:
            log(f"ledger write failed: {type(e).__name__}")

    def stop_service(self, svc, reason, guard=None, wait=False):
        """docker stop outside the lock. `guard(svc)` is checked under the lock first; False (or a service that is not up, or
        is mid start/stop) means nothing is stopped. Returns True when it stopped.
        An external service is never stopped: the close is only requested (True) and the client does it. wait=True (eviction)
        then waits for the process to leave and returns False if it did not."""
        with self.lock:
            if svc not in self.running or svc in self.stopping or svc in self.starting or (guard and not guard(svc)):
                return False
            ev = self.stopping[svc] = threading.Event()
            if svc in EXTERNAL:
                self.close_req[svc] = reason
        if svc in EXTERNAL:
            log(f"close requested for {svc} ({reason})")
            return self._ext_wait(svc, ev, self.cfg.ext_close_wait_s) if wait else True
        if svc == "llm" and self.cfg.llm_slots_dir:
            self.llm_save()                                  # its prompt cache, so the next start does not read the conversation again
        rc, _ = run_cmd(["docker", "stop", svc], 90)
        log(f"stop {svc} ({reason}){'' if rc == 0 else ' docker rc=%s' % rc}")
        with self.lock:
            self.running.discard(svc)
            self.gen += 1
            self.end_run(svc, reason)
            self.stopping.pop(svc, None)
        ev.set()
        self.power_sync()
        return True

    def _ext_finish(self, svc):
        """The external process is gone: end its run with the reason of the close request. Lock held."""
        reason = self.close_req.pop(svc, None) or "gate_stop"
        self.running.discard(svc)
        self.gen += 1
        self.end_run(svc, reason)
        ev = self.stopping.pop(svc, None)
        if ev:
            ev.set()

    def _ext_wait(self, svc, ev, timeout):
        """Wait for a requested close: True when the process left. On timeout the request is withdrawn (the gate never kills),
        False. Polls /proc, so it does not depend on the tick."""
        end = time.time() + timeout
        while True:
            if ev.is_set():
                return True
            if self.ext_ps()[svc] != "running":
                with self.lock:
                    if self.stopping.get(svc) is ev:
                        self._ext_finish(svc)
                self.power_sync()
                return True
            left = end - time.time()
            if left <= 0:
                break
            ev.wait(min(0.25, left))
        with self.lock:
            if self.stopping.get(svc) is ev:
                self.stopping.pop(svc, None)
                self.close_req.pop(svc, None)
                ev.set()
        log(f"{svc}: the client did not close it in time, close request withdrawn")
        return False

    def stop_unheld(self, svcs, reason):
        """Stop every service in svcs that no lease holds and that is not working right now. A service that works (its own
        /status) is left to the idle loop: something without a lease may be using it. Returns the stopped names."""
        with self.lock:
            cand = [s for s in sorted(svcs) if s in self.running and not self.holders(s)]
        stopped = []
        for s in cand:
            if self.service_busy(s):                         # HTTP outside the lock
                continue
            if self.stop_service(s, reason, lambda x: not self.holders(x)):
                stopped.append(s)
        return stopped

    # ---- API operations (each takes the lock itself, in short steps) ----
    def wake(self, body):
        port = body["port"]
        svc = self._svc_of(port)
        if svc is None:
            return 404, {"why": "unknown"}
        with self.lock:
            bench = self.bench["id"] if self.bench else None
            if body.get("bench") != bench:                   # a bench runs and this wake is not its own (or the bench is over)
                return 409, {"why": "bench"}
            self.waking += 1                                 # bench_start refuses while a wake is in progress
        try:
            if body.get("queue") and svc in QUEUED:
                return self._wake_queued(svc, body)
            if body.get("queue"):                            # a service outside the shared line: today's path, no job held
                body = dict(body, queue=False, job=None, ticket=None)
            return self._wake_run(svc, body)
        finally:
            with self.lock:
                self.waking -= 1

    def _wake_run(self, svc, body, out=None):
        """The wake path (docker, nvidia-smi, /proc and HTTP outside the lock). OUT (a dict, the shared line): out["stuck"] is set on a
        refusal for room that the line cannot free (_refuse_reason)."""
        ps = self.docker_ps()
        if ps is None or svc not in ps:
            return 503, {"why": "not_installed"}
        relaxed = bool(body.get("queue"))                    # a client of the shared line: a job of another that is long silent and whose
        ctx = {"relaxed": relaxed}                           # service says idle no longer protects that service from an eviction
        for _ in range(6):
            with self.lock:
                step = self._wake_step(svc, body, ctx)
            kind = step[0]
            if kind == "reply":
                if out is not None:
                    out["stuck"] = bool(ctx.get("stuck"))
                return step[1], step[2]
            if kind == "env":                                # nvidia-smi and /proc outside the lock
                ctx["blocked"], ctx["info"] = self.blocked(), self.gpu.info()
            elif kind == "wait":                             # the service is being stopped right now
                if svc in EXTERNAL:
                    self._ext_wait(svc, step[1], self.cfg.ext_close_wait_s)      # not closed in time: the request is withdrawn
                else:
                    step[1].wait(self.cfg.stop_wait_s)
                ctx = {"evicted": ctx.get("evicted"), "relaxed": relaxed}
            elif kind == "probe":
                return self._wake_probe(svc, step[1])
            elif kind == "evict":
                _, cands, why = step
                busy = [s for s in cands if self.service_busy(s)]
                if busy:
                    self._log_refusal(svc, why, ctx, f"; its /status says busy: {', '.join(busy)}")
                    return 409, {"why": why}
                for s in cands:
                    log(f"evict idle {s} to make room for {svc}")
                    if not self.stop_service(s, "evicted", lambda x: self._evictable(x, relaxed=relaxed), wait=True):
                        self._log_refusal(svc, why, ctx, f"; could not stop {s}")
                        return 409, {"why": why}
                ctx = {"evicted": True, "relaxed": relaxed}
            else:
                return self._wake_grant(svc, body) if svc in EXTERNAL else self._wake_start(svc, body)
        log(f"refuse {svc} for a stack: exclusive (transition did not settle)")
        return 409, {"why": "exclusive"}

    def _eta_left(self, t0, svc):
        return max(1, int(SERVICES[svc][2] - (time.time() - t0) + 0.999))

    def _wake_step(self, svc, body, ctx):
        """One decision under the lock: ("reply", code, obj) | ("env",) | ("wait", event) | ("probe", lease id) |
        ("evict", [svc], why) | ("start",)."""
        now = time.time()
        if body.get("bench") != (self.bench["id"] if self.bench else None):
            return "reply", 409, {"why": "bench"}            # a bench began (or ended) since the check in wake(): decide under this lock
        if svc in EXTERNAL and svc in self.running and svc in self.stopping and self.close_req.get(svc) == "idle":
            self.close_req.pop(svc, None)                    # a call came while the idle close was pending: it is in use, keep it
            ev = self.stopping.pop(svc, None)
            if ev:
                ev.set()
            log(f"{svc}: idle close withdrawn, a client wants it")
        if svc in self.starting:                             # another request started it a moment ago
            lease = self.lease_for(body)
            self.attach(lease, svc, now, body.get("job"), body.get("units", 1))
            return "reply", 202, {"lease": lease.id, "running": False, "eta_s": self._eta_left(self.starting[svc], svc)}
        if svc in self.stopping:
            return "wait", self.stopping[svc]
        if svc in self.running:
            lease = self.lease_for(body)
            self.attach(lease, svc, now, body.get("job"), body.get("units", 1))
            if svc not in self.runs:
                self.start_run(svc, adopted=True)
            run = self.runs[svc]
            run["act"] = now
            self.note_stack(svc, lease)
            if not run["ready"] and now - run["start"] < SERVICES[svc][2]:
                return "probe", lease.id                     # started a moment ago: ready only when its /healthz answers
            run["ready"] = True
            return "reply", 200, {"lease": lease.id, "running": True, "eta_s": 0}
        if "blocked" not in ctx:
            return ("env",)
        why, cands = self._refuse_reason(svc, ctx, now)
        if cands:
            return "evict", cands, why
        if why:
            self._log_refusal(svc, why, ctx, locked=True)
            return "reply", 409, self.why_body(why)
        self.starting[svc] = now
        return ("start",)

    def _evictable(self, svc, now=None, relaxed=False):
        """Idle under interactive leases only: no batch, no job in flight, and a lease exists (an unleased service is left to the
        idle rule, we cannot tell who uses it). The service's own /status is checked by the caller, outside the lock.
        relaxed (a wake of the shared line), for a QUEUED service only: a job held by a job id stops keeping it GATE_HOLD_GRACE_S after
        that service's /status went idle (a client killed mid-job; _inflight_relaxed). Every other service, and wakes of no job id, keep
        the strict in-flight test: a transcoder's /status says idle during a large upload or download while the call is still running."""
        now = now or time.time()
        hs = self.holders(svc)
        busy = self._inflight_relaxed(svc, now) if relaxed and svc in QUEUED else self.inflight(svc, now)
        return svc in self.running and svc not in self.stopping and svc not in self.starting and bool(hs) \
            and not self.batch_holds(svc) and not busy

    def _refuse_reason(self, svc, ctx, now):
        """(why, evict list): why None = go. With a non-empty list the caller stops those idle services first and refuses with
        `why` only if that fails. Lock held. ctx["stuck"]: a refusal for room that the shared line cannot free by waiting: a service in
        the way is held by a batch lease (never evicted, and the batch's own next jobs would wait behind the head), or the memory missing
        is not the gate's (free + every running service that is not batch-held is still short)."""
        ctx["stuck"] = False
        if ctx["blocked"]:
            return ctx["blocked"], []
        need = self.cfg.service_need(svc)
        active = set(self.running) | set(self.starting)
        if svc == "vidgen":
            conflict = [s for s in sorted(active) if s != "vidgen" and self.cfg.service_need(s) > 0]
        else:
            conflict = ["vidgen"] if need > 0 and "vidgen" in active else []
        relaxed = ctx.get("relaxed", False)
        if conflict:
            ok = not ctx.get("evicted") and all(self._evictable(s, now, relaxed) for s in conflict)
            ctx["stuck"] = not ok and any(self.batch_holds(s) for s in conflict)
            return "exclusive", conflict if ok else []
        free = ctx["info"]["free_mb"]
        if need > 0 and free is not None and free < need:
            ours = sum(self.cfg.service_need(s) for s in self.running if not self.batch_holds(s))
            ctx["stuck"] = free + ours < need
            pool = sorted((s for s in self.running if self.cfg.service_need(s) > 0 and self._evictable(s, now, relaxed)), key=lambda s: -self.cfg.service_need(s))
            pick, got = [], free
            for s in pool:
                if got >= need:
                    break
                pick.append(s)
                got += self.cfg.service_need(s)
            return "vram", pick if (got >= need and not ctx.get("evicted")) else []
        return None, []

    def _log_refusal(self, svc, why, ctx, more="", locked=False):
        """One line for a refused wake. locked: the caller already holds the state lock."""
        with contextlib.nullcontext() if locked else self.lock:
            detail = self._refusal_detail(svc, why, ctx, time.time())
        log(f"refuse {svc} for a stack: {why}{detail}{more}")

    def _refusal_detail(self, svc, why, ctx, now):
        """What a refusal for room ("vram", "exclusive") was up against, for the gate log: the need and the free memory, then each service the
        gate runs with what it needs, who holds it (stack and lease mode, or "unleased") and whether the gate sees a job of it in flight. Memory that the
        sum does not explain is held outside the gate. Lock held; stack names stay in the host's own log. Never raises: the log line is not the answer."""
        try:
            if why not in ("vram", "exclusive"):
                return ""
            free = (ctx.get("info") or {}).get("free_mb")
            relaxed = ctx.get("relaxed", False)
            parts = []
            for s in sorted(set(self.running) | set(self.starting)):
                who = ",".join(sorted({f"{l.stack}/{l.mode}" for l in self.holders(s)})) or "unleased"
                state = "starting" if s in self.starting else "no job in flight" if self._evictable(s, now, relaxed) else "in use"    # its /status is not asked here
                parts.append(f"{s} {self.cfg.service_need(s)} MB ({state}; {who})")
            return f" (needs {self.cfg.service_need(svc)} MB, free {free} MB; gate runs: {'; '.join(parts) or 'nothing'})"
        except Exception:
            return ""

    def _wake_probe(self, svc, lid):
        ok = self.service_healthy(svc)                       # HTTP outside the lock
        with self.lock:
            run = self.runs.get(svc)
            if run is None or ok:
                if run is not None:
                    run["ready"] = True
                    if ok:
                        self.note_ready(svc, run)
                return 200, {"lease": lid, "running": True, "eta_s": 0}
            if time.time() - run["start"] >= SERVICES[svc][2]:
                run["ready"] = True                          # budget over: the caller sees the truth itself
                return 200, {"lease": lid, "running": True, "eta_s": 0}
            return 202, {"lease": lid, "running": False, "eta_s": self._eta_left(run["start"], svc)}

    def _wake_start(self, svc, body):
        self.power_sync()                                    # counts svc: it is in `starting`
        rc, _ = run_cmd(["docker", "start", svc], 120)
        info = self.gpu.info() if rc == 0 else None
        run = None
        with self.lock:
            t_wake = self.starting.pop(svc, None)
            if rc != 0:
                self.detach(svc)                             # leases that joined while it was starting
            else:
                self.running.add(svc)
                self.gen += 1
                self.start_run(svc, info, t_wake=t_wake)
                run = self.runs[svc]
                lease = self.lease_for(body)
                self.attach(lease, svc, time.time(), body.get("job"), body.get("units", 1))
                for l in self.holders(svc):
                    self.note_stack(svc, l)
        if rc != 0:
            log(f"docker start {svc} failed rc={rc}")
            self.power_sync()
            return 503, {"why": "start_failed"}
        log(f"start {svc} ({body['mode']})")
        threading.Thread(target=self.ready_watch, args=(svc, run), daemon=True).start()
        if svc == "llm" and self.cfg.llm_slots_dir and self.llm_saved():
            restored = self.llm_restore()                    # waits for its /health (a few s): the caller's first call finds the cache
            with self.lock:
                run = self.runs.get(svc)
                if run is not None and restored is not None:
                    run["ready"] = True
            if restored is not None:
                return 200, {"lease": lease.id, "running": True, "eta_s": 0, "restored": restored}
        return 202, {"lease": lease.id, "running": False, "eta_s": SERVICES[svc][2]}

    def _wake_grant(self, svc, body):
        """An external service: the start is granted, the client does it. The power profile is applied first (svc is in
        `starting`), so the measured limit is set before the program boots."""
        self.power_sync()
        with self.lock:
            self.close_req.pop(svc, None)
            lease = self.lease_for(body)
            self.attach(lease, svc, time.time())
            if svc in self.runs:
                self.note_stack(svc, lease)
        log(f"grant {svc} ({body['mode']}): the client starts it")
        return 202, {"lease": lease.id, "running": False, "eta_s": SERVICES[svc][2], "go": True}

    # ---- the shared line: arrival order for the services the bots share (QUEUED), opt-in by "queue" in the /wake body ----
    # One line per gate, so one per card: imggen, vidgen and vidpost exclude each other through VRAM and the video model, so a picture
    # and a video must be ordered in the same line. Only the head is ever granted, on its own poll, through the normal wake path (outside
    # the lock), so no ticket overtakes another. Order key: (rank within its stack, arrival): round-robin between bots, first come first
    # served within a bot; a ticket's rank only falls, so nobody starves. Everything here is dict and list work under the lock; docker,
    # nvidia-smi, /proc and HTTP stay in _wake_run and tick. A client without "queue" keeps today's answers.
    def _fresh_s(self):
        return max(30.0, 3 * self.cfg.tick_s)

    def _seen_idle(self, svc, now):
        """Lock held: the service's last /status read is fresh and says idle (unknown or unreadable is not idle)."""
        s = self.svc_seen.get(svc)
        return bool(s) and s.get("busy") is False and now - s["t"] <= self._fresh_s()

    def _job_live(self, svc, t, now, idle):
        """Lock held: a job of svc whose last wake was at T still counts: younger than INFLIGHT_MAX_S, and unless the service's fresh /status
        says idle (IDLE) and GATE_HOLD_GRACE_S has passed since the later of T and the last time that /status said busy. So the grace counts
        from when the service went idle, not from the last wake (a chain segment runs far longer than the grace)."""
        if now - t >= INFLIGHT_MAX_S:
            return False
        return not (idle and now - max(t, self.svc_busy_at.get(svc, 0.0)) > self.cfg.hold_grace_s)

    def _occupied(self, svc, now):
        """Lock held: jobs in flight on svc, for its slots. Each held job, and each lease with wakes of no job id (an older client), counts
        while _job_live: a killed client frees its slot about GATE_HOLD_GRACE_S after its service went idle, with no heartbeat. A read-only
        view: inflight is never changed here."""
        if svc not in self.running and svc not in self.starting:
            return 0
        idle, n = self._seen_idle(svc, now), 0
        for l in self.leases.values():
            held = 0
            for h in l.holds.values():
                held += h["wakes"]
                if h["svc"] == svc and self._job_live(svc, h["t_last"], now, idle):
                    n += 1
            if l.inflight - held > 0 and l.last_svc == svc and svc in l.svcs and self._job_live(svc, l.last_wake, now, idle):
                n += 1
        return n

    def _inflight_relaxed(self, svc, now):
        """Lock held: the in-flight test of an eviction asked by a wake of the shared line, for a QUEUED service. Only the jobs held by a
        job id (a client of the line, whose service's /status is busy while the job runs) are let go by _job_live; wakes of no job id (an
        older client) count as strictly as in inflight()."""
        idle = self._seen_idle(svc, now)
        for l in self.leases.values():
            if svc not in l.svcs:
                continue
            if l.inflight - sum(h["wakes"] for h in l.holds.values()) > 0 and now - l.last_wake < INFLIGHT_MAX_S:
                return True
            if any(h["svc"] == svc and self._job_live(svc, h["t_last"], now, idle) for h in l.holds.values()):
                return True
        return False

    def _has_hold(self, stack, job, svc):
        return any(l.stack == stack and job in l.holds and l.holds[job]["svc"] == svc for l in self.leases.values())

    def _q_order(self):
        """Lock held: the tickets, next first."""
        rank, keyed = {}, []
        for t in self.queue:                                 # self.queue is in arrival order
            r = rank.get(t["stack"], 0)
            rank[t["stack"]] = r + 1
            keyed.append((r, t["seq"], t))
        keyed.sort(key=lambda x: (x[0], x[1]))
        return [x[2] for x in keyed]

    def _q_next(self, now):
        """Lock held: the ticket to grant next: the first in order that is being granted or still polls. A ticket not polled for more than
        twice its poll_s (+2 s) keeps its place but is passed over meanwhile: a dead client would stall the line until GATE_TICKET_TTL_S."""
        for t in self._q_order():
            if t["state"] == "granting" or now - t["last_poll"] <= 2 * t.get("poll_s", 10) + 2:
                return t
        return None

    def _q_drop(self, t):
        if t in self.queue:
            self.queue.remove(t)

    def _q_sweep(self, now):
        """Lock held: drop the tickets not polled for GATE_TICKET_TTL_S, and the ones older than GATE_TICKET_MAX_S (their next poll
        says queue_timeout). A ticket being granted stays."""
        for t in list(self.queue):
            if t["state"] == "granting":
                continue
            if now - t["t0"] > self.cfg.ticket_max_s:
                self.queue.remove(t)
                self.q_gone[t["id"]] = (now, "queue_timeout")
                log(f"shared line: a {t['svc']} ticket expired after {int(now - t['t0'])} s (GATE_TICKET_MAX_S)")
            elif now - t["last_poll"] > self.cfg.ticket_ttl_s:
                self.queue.remove(t)
                log(f"shared line: a {t['svc']} ticket dropped, its client stopped polling")
        for tid, g in list(self.q_gone.items()):
            if now - g[0] > 2 * self.cfg.ticket_ttl_s + 60:
                del self.q_gone[tid]

    def _est(self, svc, now):
        """Lock held: seconds of one job of svc: the service's own fresh /status avg_s, else measured here, else the ledger, else a default."""
        s = self.svc_seen.get(svc)
        if s and now - s["t"] <= self._fresh_s() and s.get("avg_s"):
            return s["avg_s"]
        return self.est_ewma.get(svc) or self.est_seed.get(svc) or EST_DEFAULT.get(svc, 60)

    def _q_eta(self, order, i, now):
        """Lock held: seconds before ticket i of ORDER starts: what is left of the jobs in flight, the jobs ahead (est x units), and a model
        load each time the line moves to a service that is not up. A guess, rounded up to 10 s."""
        w0 = 0.0
        for svc in QUEUED:
            if not self._occupied(svc, now):
                continue
            s = self.svc_seen.get(svc)
            if s and s.get("busy") is True and now - s["t"] <= self._fresh_s() and s.get("eta_s"):
                left = s["eta_s"]
            else:
                jobs = [(h["t0"], h["units"]) for l in self.leases.values() for h in l.holds.values() if h["svc"] == svc]
                jobs += [(l.last_wake, 1) for l in self.leases.values() if l.last_svc == svc and svc in l.svcs and l.inflight > 0]
                t0, units = min(jobs) if jobs else (now, 1)
                left = max(5.0, self._est(svc, now) * units - (now - t0))
            w0 = max(w0, left)
        ev = order[0].get("eval") if order else None
        if not w0 and ev:
            w0 = 60.0                                        # the head was refused for room by work with no estimate (another service)
        eta, prev = w0, None
        for t in order[:i + 1]:
            if t is not order[i]:
                eta += self._est(t["svc"], now) * t["units"]
            if t["svc"] != prev and (t["svc"] not in self.running or (prev is not None and "vidgen" in (prev, t["svc"]))):
                eta += COLD_COST.get(t["svc"], 0)
            prev = t["svc"]
        return int(-(-eta // 10) * 10)

    def _q_answer(self, t, now):
        """Lock held: the answer to a ticket that waits. Fixed words and numbers only: nothing about the other tickets but their count."""
        order = self._q_order()
        i = order.index(t)
        t["poll_s"] = 3 if i <= 1 else 10                    # the next one polls often too: a freed slot does not sit idle for long
        return 202, {"queued": True, "ticket": t["id"], "position": i + 1, "eta_s": self._q_eta(order, i, now), "poll_s": t["poll_s"]}

    def _blocked_now(self):
        v = self.blocked()
        with self.lock:
            self.blocked_cache = (time.time(), v)
        return v

    def _blocked_cached(self, max_age=2.0):
        """blocked() at most every MAX_AGE seconds: the polls of up to GATE_QUEUE_MAX waiting tickets do not each scan /proc."""
        with self.lock:
            t, v = self.blocked_cache
        return v if time.time() - t <= max_age else self._blocked_now()

    def _wake_queued(self, svc, body):
        """A /wake with "queue" for a QUEUED service: the first one takes a ticket, later ones poll with it (a first wake of a job that
        already has a ticket, a resend, polls that ticket). The next ticket (_q_next) is granted when its service has a free slot, through
        the normal wake path; a refusal for room keeps its place, unless the line cannot free that room by waiting (a batch lease, memory
        that is not the gate's): then it gets today's immediate 409. vr, busy, maintenance and bench are never queued; a job that already
        holds its slot (a chain segment, a retry, a poll whose grant answer was lost) skips the line. "try" (a client that has another host
        to try): granted only when the line is empty and a slot is free, else 409 queue_busy and no ticket."""
        stack, job, tid, try_only = body["stack"], body["job"], body.get("ticket"), bool(body.get("try"))
        blocked = self._blocked_now() if tid is None else self._blocked_cached()
        t, why = None, None
        with self.lock:
            now = time.time()
            self._q_sweep(now)
            if self._has_hold(stack, job, svc):
                for x in [x for x in self.queue if x["stack"] == stack and x["job"] == job]:
                    self.queue.remove(x)
            else:
                if tid is not None:
                    t = next((x for x in self.queue if x["id"] == tid), None)
                    if t is None or t["stack"] != stack or t["svc"] != svc or t["job"] != job:
                        gone = self.q_gone.pop(tid, None) if t is None else None
                        if gone is not None:
                            return 409, {"why": gone[1]}
                        return 404, {"why": "unknown_ticket"}
                else:                                        # a resend of a first wake: the ticket it already has, never a second one
                    t = next((x for x in self.queue if x["stack"] == stack and x["job"] == job and x["svc"] == svc), None)
                if blocked:
                    if t is not None:
                        self._q_drop(t)
                    why = blocked
                else:
                    if t is None:
                        if try_only and (self.queue or self._occupied(svc, now) >= self.cfg.service_slots(svc)):
                            return 409, {"why": "queue_busy"}
                        if len(self.queue) >= self.cfg.queue_max or sum(x["stack"] == stack for x in self.queue) >= self.cfg.queue_per_stack:
                            log(f"refuse {svc} for a stack: queue_full")
                            return 409, {"why": "queue_full"}
                        self.qseq += 1
                        t = {"id": secrets.token_hex(8), "seq": self.qseq, "stack": stack, "svc": svc, "job": job, "units": body.get("units") or 1,
                             "t0": now, "last_poll": now, "state": "waiting", "eval": None, "poll_s": 3}
                        self.queue.append(t)
                    t["last_poll"] = now
                    ev = t["eval"]
                    held_back = ev is not None and now - ev["t"] < self.cfg.head_eval_s and ev["gen"] == self.gen and ev["dones"] == self.dones
                    if self._q_next(now) is not t or t["state"] != "waiting" or held_back \
                            or self._occupied(svc, now) >= self.cfg.service_slots(svc):
                        return self._q_answer(t, now)
                    t["state"] = "granting"                  # stays in the line meanwhile, so nobody else's position moves
        if why:
            log(f"refuse {svc} for a stack: {why}")
            return 409, self.why_body(why)
        if t is None:
            return self._wake_run(svc, body)
        code, out, ans, room = 503, {"why": "start_failed"}, None, {"stuck": False}
        try:
            code, out = self._wake_run(svc, body, room)
        finally:
            with self.lock:
                now = time.time()
                if code == 409 and out.get("why") in ("vram", "exclusive") and t in self.queue and not room["stuck"] and not try_only:
                    t.update(state="waiting", last_poll=now, eval={"t": now, "gen": self.gen, "dones": self.dones, "why": out["why"]})
                    ans = self._q_answer(t, now)
                else:
                    self._q_drop(t)
        if ans is not None:
            return ans
        if code == 409 and room["stuck"]:
            log(f"shared line: {svc} refused for room the line cannot free ({out.get('why')}): no ticket")
        if code in (200, 202) and now - t["t0"] >= 1:
            log(f"shared line: {svc} granted after {int(now - t['t0'])} s")
        return code, out

    def cancel(self, tid):
        """The client left the line (its command ended or was cut). Idempotent: an unknown ticket is fine."""
        with self.lock:
            t = next((x for x in self.queue if x["id"] == tid), None)
            if t is not None:
                self.queue.remove(t)
            self.q_gone.pop(tid, None)
        return 200, {"ok": True}

    def _job_sample(self, h, now):
        """Lock held: a held job ended: its time per unit feeds the estimate and the run's job_s in the ledger. A job granted while its
        service was still loading paid the model load: that part (COLD_COST) is not job time. The /done comes at the end of the client's
        command, after its own work (joining segments, converting a picture): when the service's /status was seen busy during the job,
        the job ends at most one tick after that last busy read."""
        svc, run = h["svc"], self.runs.get(h["svc"])
        end, busy_at = now, self.svc_busy_at.get(svc)
        if busy_at is not None and busy_at >= h["t0"]:
            end = min(now, busy_at + self.cfg.tick_s)
        took = end - h["t0"] - (COLD_COST.get(svc, 0) if h.get("cold") else 0)
        per = took / max(1, h["units"])
        if not 1 <= per <= INFLIGHT_MAX_S:
            return
        old = self.est_ewma.get(svc)
        self.est_ewma[svc] = per if old is None else 0.7 * old + 0.3 * per
        if run is not None:
            run.setdefault("job_s", []).append(per)

    def _ledger_seed(self):
        """{service: job_s} from the last lines of usage.jsonl that have one: the estimate of a fresh gate. Read once, at start."""
        seed = {}
        try:
            with open(self.ledger, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - LEDGER_SEED_BYTES))
                lines = f.read().splitlines()
        except OSError:
            return seed
        for line in lines:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            r = d.get("ready_s")
            if d.get("service") in SERVICES and isinstance(r, (int, float)) and not isinstance(r, bool) and 0 <= r <= 3600:
                self.last_ready[d["service"]] = r            # /state last_ready_s survives a gate restart
            v = d.get("job_s")
            if d.get("service") in QUEUED and type(v) is int and 1 <= v <= INFLIGHT_MAX_S:
                seed[d["service"]] = v
        return seed

    def queue_state(self, now):
        """Lock held: the line for /state, in counts only (no stack, ticket or job ids)."""
        per = {s: sum(t["svc"] == s for t in self.queue) for s in QUEUED}
        return {"waiting": len(self.queue), "services": per,
                "oldest_s": int(now - min(t["t0"] for t in self.queue)) if self.queue else None}

    # ---- llm prompt cache across the idle stop ----
    # A conversation of 32k tokens costs ~3 min of prefill on a 6 GB Turing card every time the idle rule stops the model. llama.cpp
    # (>= v0.7.0: context checkpoints included, needed by hybrid models like Qwen3.5) saves a slot to a file and restores it in under
    # a second. The gate saves every slot right before the stop and restores them right after the next start; llm-slots.json keeps
    # who the cache belongs to (the stack of the last lease) and how many tokens, which /state shows so a router can tell a warm
    # restart from a cold one. The files are the person's conversation in model form: kept GATE_LLM_SLOT_TTL_S (24 h), then deleted.
    def _llm_call(self, path, body, timeout):
        req = urllib.request.Request(f"http://{self.cfg.service_host}:{self.cfg.service_port('llm')}{path}",
                                     data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read(65536) or b"{}")

    def _llm_meta_path(self):
        return os.path.join(self.cfg.state_dir, "llm-slots.json")

    def _llm_forget(self):
        for f in [self._llm_meta_path()] + [os.path.join(self.cfg.llm_slots_dir, f"slot{i}.bin") for i in range(self.cfg.llm_slots)]:
            try:
                os.unlink(f)
            except OSError:
                pass

    def llm_saved(self, now=None):
        """{"stack", "tokens", "at", "slots": {i: n}} of a fresh save, else None (an expired one is deleted)."""
        d = read_json_file(self._llm_meta_path())
        if not isinstance(d, dict) or not isinstance(d.get("slots"), dict) or not d["slots"]:
            return None
        if (now or time.time()) - (num(d.get("at")) or 0) > self.cfg.llm_slot_ttl_s:
            self._llm_forget()
            log("llm prompt cache expired: files deleted")
            return None
        return d

    def llm_save(self):
        slots = {}
        t0 = time.time()
        for i in range(self.cfg.llm_slots):
            try:
                d = self._llm_call(f"/slots/{i}?action=save", {"filename": f"slot{i}.bin"}, 60)
            except (OSError, ValueError) as e:
                log(f"llm slot {i} save failed: {type(e).__name__}")
                continue
            n = int(num(d.get("n_saved")) or 0)
            if n > 0:
                slots[str(i)] = n
            else:
                try:
                    os.unlink(os.path.join(self.cfg.llm_slots_dir, f"slot{i}.bin"))
                except OSError:
                    pass
        meta = {"at": int(time.time()), "stack": self.last_stack.get("llm"), "tokens": max(slots.values(), default=0), "slots": slots}
        try:
            os.makedirs(self.cfg.state_dir, exist_ok=True)
            tmp = self._llm_meta_path() + ".tmp"
            with open(tmp, "w") as f:
                json.dump(meta, f)
            os.replace(tmp, self._llm_meta_path())
        except OSError as e:
            log(f"llm prompt cache: could not write its record ({type(e).__name__})")
        log(f"llm prompt cache saved: {sum(slots.values())} tokens in {len(slots)} slot(s), {time.time() - t0:.1f} s")

    def llm_restore(self):
        """Wait for the server, put the saved slots back. {"stack", "tokens"} restored, or None (nothing restored)."""
        meta = self.llm_saved()
        if not meta:
            return None
        t0 = time.time()
        while time.time() - t0 < SERVICES["llm"][2]:
            try:
                if self._service_get("llm", "/health")[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.5)
        got = 0
        for i, n in meta["slots"].items():
            try:
                d = self._llm_call(f"/slots/{int(i)}?action=restore", {"filename": f"slot{int(i)}.bin"}, 60)
                got = max(got, int(num(d.get("n_restored")) or 0))
            except (OSError, ValueError) as e:
                log(f"llm slot {i} restore failed: {type(e).__name__}")
        log(f"llm prompt cache restored: up to {got} tokens ({meta.get('stack')}), {time.time() - t0:.1f} s after the start")
        return {"stack": meta.get("stack"), "tokens": got} if got else None

    def beat(self, lid):
        """The client is alive and using the service (a call or a render runs): every beat resets the idle clock of the run and
        the lease. A beat extends the in-flight window (last_wake) only while a call is in flight."""
        with self.lock:
            lease = self.lease_of(lid)
            if lease is None:
                return 404, {"why": "unknown_lease"}
            now = time.time()
            lease.last_act = now                             # every beat is activity: the proxy beats only while a call or a render runs
            if lease.inflight > 0:
                lease.last_wake = now                        # only a call in flight extends the in-flight window
            for s in lease.svcs:
                if s in self.runs:
                    self.runs[s]["act"] = now
            close = next((self.close_req[s] for s in sorted(lease.svcs) if s in self.close_req), None)
        return 200, {"close": close}

    def down(self, lid):
        """The client closed its external service. /proc is the truth: the run ends when the process is gone (the tick sees it
        too); a start that never came up is dropped."""
        with self.lock:
            lease = self.lease_of(lid)
            if lease is None:
                return 404, {"why": "unknown_lease"}
            svcs = [s for s in sorted(lease.svcs) if s in EXTERNAL]
        ps = self.ext_ps()
        with self.lock:
            for s in svcs:
                if ps[s] == "running":
                    log(f"{s}: client reports it closed but its process is still there")
                elif s in self.starting:
                    self.starting.pop(s, None)
                    self.detach(s)
                    log(f"{s}: start abandoned by the client")
                elif s in self.running:
                    if s not in self.stopping:
                        self.close_req[s] = "released"       # the client closed it on its own
                    self._ext_finish(s)
        self.power_sync()
        return 200, {"ok": True}

    def done(self, lid, wakes=1, job=None):
        """One job finished. `wakes`: how many /wake calls that job made (a chained video asks once per segment and says done once):
        all of them leave the in-flight count, while the job counts once for a batch. `job`: the job id a client of the shared line
        woke with: its hold ends (its slot is free) and its time is measured."""
        svcs = None
        with self.lock:
            lease = self.lease_of(lid)
            if lease is None:
                return 404, {"why": "unknown_lease"}
            now = time.time()
            lease.done += 1
            h = lease.holds.pop(job, None) if job else None
            lease.inflight = max(0, lease.inflight - max(1, wakes, h["wakes"] if h else 1))
            lease.last_act = now
            self.dones += 1
            svc = h["svc"] if h else lease.last_svc
            if h:
                self._job_sample(h, now)
            if svc in self.runs:
                self.runs[svc]["act"] = now
                st = self.runs[svc]["stacks"].setdefault(lease.stack, {"jobs": 0, "mode": lease.mode, "batches": []})
                st["jobs"] += 1
            count = lease.done
            if lease.mode == "batch" and lease.jobs and lease.done >= lease.jobs:
                svcs = set(lease.svcs)
                self.leases.pop(lease.id, None)
        if svcs is not None:
            self.stop_unheld(svcs, "batch_done")
        return 200, {"done": count, "closed": svcs is not None}

    def release(self, lid, close):
        with self.lock:
            lease = self.lease_of(lid)
            if lease is None:
                return 404, {"why": "unknown_lease"}
            svcs = set(lease.svcs)
            self.leases.pop(lease.id, None)
        return 200, {"stopped": self.stop_unheld(svcs, "released") if close else []}

    def off(self, stack, port, keep_queue=False):
        """The stack's interactive leases end (of every service, or of PORT's). Its waiting tickets leave the line too, and their next poll
        says queue_off; KEEP_QUEUE (the gateway freeing its own idle lease before a wake) leaves them waiting."""
        svc = None
        if port is not None:
            svc = self._svc_of(port)
            if svc is None:
                return 404, {"why": "unknown"}
        touched = set()
        with self.lock:
            for l in list(self.leases.values()):
                if l.stack == stack and l.mode == "interactive" and (svc is None or svc in l.svcs):
                    touched |= set(l.svcs)
                    self.leases.pop(l.id, None)
            for t in [t for t in self.queue if t["stack"] == stack and (svc is None or t["svc"] == svc)] if not keep_queue else []:
                self.queue.remove(t)                         # the person turned the GPU off: this stack's waiting jobs leave the line
                self.q_gone[t["id"]] = (time.time(), "queue_off")
        return 200, {"stopped": self.stop_unheld(touched, "off")}

    def uptime_s(self):
        """Seconds the host has been up: /proc/uptime, else how long this gate has run. GPU hosts are off on purpose, so the ops bot judges
        "no selfcheck result yet" and "no check since boot" by this and not by wall-clock age alone."""
        try:
            with open(os.path.join(self.cfg.proc_dir, "uptime")) as f:
                return int(float(f.read().split()[0]))
        except (OSError, ValueError, IndexError):
            return int(time.monotonic() - self.t_start)

    def state(self):
        self.docker_ps()
        info = self.gpu.info()
        blocked = self.blocked()
        with self.lock:
            now = time.time()
            svcs = {}
            for n in SERVICES:
                hs = self.holders(n)
                running = n in self.running
                mode = "batch" if any(l.mode == "batch" for l in hs) else "interactive" if hs else None
                left = None
                if running and not self.batch_holds(n):
                    act = self.runs.get(n, {}).get("act", now)
                    left = max(0, int(self.cfg.service_idle(n) - (now - act)))
                svcs[n] = {"port": self.cfg.service_port(n), "running": running, "leases": len(hs), "mode": mode, "idle_left_s": left,
                           "last_ready_s": self.last_ready.get(n)}
                if n == "llm" and self.cfg.llm_slots_dir:
                    saved = self.llm_saved(now)
                    svcs[n]["saved"] = {k: saved.get(k) for k in ("stack", "tokens", "at", "slots")} if saved else None   # slots: tokens per slot, so a router can tell WHICH conversation is kept
                if n in EXTERNAL:
                    svcs[n]["close"] = self.close_req.get(n)
                if n in QUEUED:
                    svcs[n]["jobs"], svcs[n]["slots"] = self._occupied(n, now), self.cfg.service_slots(n)
            self._q_sweep(now)
            queue = self.queue_state(now)
            b = self.bench
            tasks = sorted(self.tasks)
        sc, dw = load_watch(self.cfg.state_dir)              # two small files: outside the lock like every other read
        outside = load_outside(self.cfg.state_dir)
        why = sorted({f"running:{n}" for n in self.running} | {f"starting:{n}" for n in self.starting}
                     | {f"lease:{n}" for n, v in svcs.items() if v["leases"]} | ({"bench"} if b else set()) | {f"task:{n}" for n in tasks}
                     | ({"queue"} if queue["waiting"] else set()))
        return {"gpu": {k: info.get(k) for k in ("name", "limit_w", "default_w", "min_w", "max_w", "free_mb", "draw_w")},
                "blocked": blocked, "maintenance": _maintenance().info(self.cfg.state_dir), "services": svcs,
                # sleep_ok: nothing of the gate's would be cut by a host suspend (no service up or starting, no lease, no bench, no task,
                # no ticket waiting). A host that suspends itself asks this first; a service starting (loading its model) counts as busy.
                "sleep_ok": not why, "sleep_why": why,
                "bench": {"id": b["id"], "watts": b["watts"], "started": int(b["t0"])} if b else None, "tasks": tasks, "queue": queue,
                "up_s": self.uptime_s(), "selfcheck": sc, "driver_watch": dw, "outside": outside}

    # ---- idle loop ----
    def _service_get(self, svc, path):
        url = f"http://{self.cfg.service_host}:{self.cfg.service_port(svc)}{path}"
        with urllib.request.urlopen(url, timeout=2) as r:
            return r.status, r.read(65536)

    def service_healthy(self, svc):
        """True when the service's own /healthz answers 200."""
        if svc in EXTERNAL:
            return True
        try:
            return self._service_get(svc, "/healthz")[0] == 200
        except OSError:
            return False

    def service_status(self, svc):
        """{"busy": True|False|None, "eta_s", "avg_s"} from the service's own /status (the services expose it without a token); busy None
        when it gives none or an unreadable one. HTTP: call without the lock."""
        none = {"busy": None, "eta_s": None, "avg_s": None, "asleep": False}
        try:
            d = json.loads(self._service_get(svc, "/status")[1])
        except (OSError, ValueError):
            return none
        if not isinstance(d, dict):
            return none
        lanes = d.get("lanes") if isinstance(d.get("lanes"), dict) else {}
        busy = d.get("state") == "running" or (num(d.get("queued")) or 0) > 0 or any(
            isinstance(v, dict) and (num(v.get("busy")) or 0) > 0 for v in lanes.values())

        def secs(k):
            v = d.get(k)
            return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 86400 else None
        return {"busy": busy, "eta_s": secs("eta_s"), "avg_s": secs("avg_s"), "asleep": d.get("state") == "asleep"}

    def service_busy(self, svc):
        """True when the service's own /status says it works. The read is kept (svc_seen) for the shared line's slots and estimates."""
        if svc in EXTERNAL:
            return False                                     # nothing listens: in-flight calls and /beat tell the gate
        st = self.service_status(svc)
        with self.lock:
            now = time.time()
            self.svc_seen[svc] = dict(st, t=now)
            if st["busy"] is True:
                self.svc_busy_at[svc] = now
        return st["busy"] is True

    def idle_expired(self, svc, now):
        """Lock held: no batch lease, no job in flight, and no activity for the service's idle time."""
        run = self.runs.get(svc)
        return bool(run) and not self.batch_holds(svc) and not self.inflight(svc, now) and now - run["act"] > self.cfg.service_idle(svc)

    def tick(self):
        with self.lock:
            b = self.bench
        if b:                                                # before any docker view: a bench must end even when docker is down
            if time.time() - b["t0"] > self.cfg.bench_ttl_s:
                log("bench expired (GATE_BENCH_TTL_S)")
                self.bench_end(b["id"])
            elif self.blocked():
                log("bench ended: a person's session or the operator's switch is active")
                self.bench_end(b["id"])
        if self.docker_ps() is None:
            return
        with self.lock:
            cand = sorted(set(self.running) - set(self.starting))
        busy = {s for s in cand if self.service_busy(s)}     # HTTP polls happen outside the lock
        if self.docker_ps() is None:
            return
        info = self.gpu.info()
        to_stop = []
        with self.lock:
            now = time.time()
            running = set(self.running) - set(self.starting)
            for s in sorted(running):
                if s not in self.runs:
                    log(f"found {s} running without a lease")
                    self.start_run(s, adopted=True)
            for s in list(self.starting):
                if s in EXTERNAL and now - self.starting[s] > 2 * SERVICES[s][2]:
                    log(f"{s}: granted but never showed up, grant dropped")
                    self.starting.pop(s)
                    self.detach(s)
            for s in list(self.stopping):
                if s in EXTERNAL and s not in self.running:  # its process left after the close request
                    self._ext_finish(s)
            for s in list(self.runs):
                if s not in running and s not in self.stopping and s not in self.starting:
                    log(f"{s} stopped outside the gate")
                    self.end_run(s, "gate_stop")             # stopped by hand or exited on its own
            running = {s for s in running if s in self.runs}
            dt = now - self.last_sample
            self.last_sample = now
            if running and info["draw_w"] is not None and dt < 600:
                for s in running:
                    self.runs[s]["wh"] += info["draw_w"] * dt / 3600.0 / len(running)
            for s in running:
                self.runs[s]["limit_w"] = info["limit_w"]
            for l in self.leases.values():
                if l.inflight > 0 and now - l.last_wake >= INFLIGHT_MAX_S:
                    log("lease in-flight count expired (wakes without a done)")
                    l.inflight = 0                           # the count cannot outlive its jobs
                    l.holds.clear()
                for job, h in list(l.holds.items()):
                    if now - h["t_last"] >= INFLIGHT_MAX_S:
                        l.inflight = max(0, l.inflight - h["wakes"])
                        del l.holds[job]
            self._q_sweep(now)
            for lid, l in list(self.leases.items()):
                if l.mode == "batch" and now - l.last_act > self.cfg.batch_ttl_s:
                    log("batch lease dropped (no activity for GATE_BATCH_TTL_S)")
                    self.leases.pop(lid)
            for s in sorted(running):
                if s in self.stopping:
                    continue
                if self.inflight(s, now) or s in busy:
                    self.runs[s]["act"] = now
                if self.idle_expired(s, now):
                    to_stop.append(s)
        for s in to_stop:
            self.stop_service(s, "idle", lambda x: self.idle_expired(x, time.time()))
        self.power_sync()

    # ---- the overview's inventory (inventory.py): read by its own loop, served from memory ----
    def inventory_refresh(self, now=None):
        """One read of the containers (docker) and, every models_scan_s, of the model folders. Call without the lock; never raises."""
        inv = _inventory()
        now = time.time() if now is None else now
        with self.lock:
            if self.bench:                                   # nothing of ours runs on top of a power bench: the last read stays
                return
        try:
            conts = inv.containers(run_cmd, set(SERVICES))
        except Exception as e:                           # a docker oddity must not end the loop
            log(f"inventory: containers failed ({type(e).__name__})")
            conts = None
        with self.lock:
            cur = dict(self.inv)
        scan = None
        if cur["models_at"] is None or now - cur["models_at"] >= self.cfg.models_scan_s:
            try:
                scan = inv.scan_models(inv.model_roots(self.cfg.get))
            except Exception as e:
                log(f"inventory: model scan failed ({type(e).__name__})")
        with self.lock:
            if conts is not None:
                self.inv.update(at=int(now), ok=True, containers=conts)
            else:
                self.inv["ok"] = False                       # the last good list stays, with its time
            if scan is not None:
                self.inv.update(models=scan["models"], models_at=int(now), skipped=scan["skipped"], truncated=scan["truncated"])

    def service_states(self, now=None):
        """{service: {state, since, leases, last_stop, comfy}} from the gate's memory only (lock held inside, no docker, no HTTP)."""
        now = time.time() if now is None else now
        out = {}
        with self.lock:
            for n in SERVICES:
                run, seen, last = self.runs.get(n) or {}, self.svc_seen.get(n) or {}, self.last_stop.get(n)
                if n in self.stopping:
                    st = "stopping"
                elif n in self.starting:
                    st = "starting"
                elif n in self.running:
                    ready = run.get("ready") or "ready_s" in run or run.get("adopted")
                    st = "busy" if (self.inflight(n, now) or seen.get("busy") is True) else "ready" if ready else "starting"
                else:
                    st = "evicted" if last and last["reason"] == "evicted" else "stopped"
                comfy = None
                if n in QUEUED and n in self.running and seen:
                    comfy = not seen.get("asleep")           # the wrapper is up; ComfyUI (and a model) only while not "asleep"
                out[n] = {"state": st, "since": int(run["start"]) if run.get("start") and n in self.running else (last or {}).get("t"),
                          "leases": len(self.holders(n)), "last_stop": dict(last) if last else None, "comfy": comfy}
        return out

    def inventory(self):
        """GET /host/inventory: the last background read and the services' states, with each model marked loaded or not."""
        states = self.service_states()
        with self.lock:
            inv = json.loads(json.dumps(self.inv))           # a copy: the loop may replace it meanwhile
        inv["models"] = _inventory().loaded(inv["models"], inv["containers"], states)
        return dict(inv, services=states)

    # ---- the gate's own tasks (the places' night prep): GPU work with no service container ----
    def task_busy(self):
        """None when the card is free for a task of the gate's own, else why not: "vr" / "busy" (a person or the operator's switch), "bench",
        or "services" (a service up or starting, a lease or a wake in flight: the stacks' work comes first)."""
        blocked = self.blocked()
        if blocked:
            return blocked
        with self.lock:
            if self.bench:
                return "bench"
            if self.running or self.starting or self.waking or self.leases or self.queue:
                return "services"
        return None

    def task_hold(self, name):
        """Hold the card for a task: refused (the reason) while task_busy says so; its power profile (power_profiles.conf, key = name) applies
        and sleep_ok stays false until task_release. Returns None when held."""
        why = self.task_busy()
        if why:
            return why
        with self.lock:
            self.tasks[name] = {"t0": time.time()}
        log(f"task {name} holds the card")
        self.power_sync()
        return None

    def task_release(self, name):
        with self.lock:
            had = self.tasks.pop(name, None)
        if had:
            log(f"task {name} released the card after {round(time.time() - had['t0'])} s")
            self.power_sync()

    def why_body(self, why):
        """The 409 body for a refusal: maintenance adds its end time (null = until the operator turns it off), so the bot and the door can say
        until when; every other reason is {"why": why} as before."""
        if why == "maintenance":
            return _maintenance().refusal(_maintenance().info(self.cfg.state_dir))
        return {"why": why}

    # ---- bench: measure a power profile with nothing else on the card ----
    def bench_start(self, stack, watts):
        blocked = self.blocked()
        if blocked:
            return 409, self.why_body(blocked)               # a person's VR session or the operator's switch: never cap the card
        ps = self.docker_ps()
        if ps is None:
            return 503, {"why": "unavailable"}
        with self.lock:
            cand = sorted(set(self.running))
        busy_by_status = any(self.service_busy(s) for s in cand)   # HTTP outside the lock
        with self.lock:
            now = time.time()
            if self.bench:
                return 409, {"why": "bench"}
            active = set(self.running) | set(self.starting)
            other = any(l.stack != stack for s in active for l in self.holders(s))
            unleased = any(not self.holders(s) for s in active)      # adopted, or left by a gate restart: whose is it?
            if busy_by_status or other or unleased or self.starting or self.waking or self.tasks or self.queue or any(self.inflight(s, now) for s in SERVICES):
                return 409, {"why": "busy_jobs"}
            b = self.bench = {"id": secrets.token_hex(4), "watts": watts, "t0": now, "stack": stack}
        with self.power_lock:
            info = self.gpu.info()
            fresh = self.pw["found"] is None
            applied = None
            if info["limit_w"] is not None:
                if fresh:
                    self.pw["found"] = info["limit_w"]
                applied = self.gpu.set_limit(watts, info)
            if applied is None:
                if fresh:
                    self.pw["found"] = None
                with self.lock:
                    self.bench = None
                return 503, {"why": "power_failed"}
            self.pw["set"] = applied
            b["watts"] = applied
            self._save_power()
        log(f"bench {b['id']} started at {applied} W")
        return 200, {"bench": b["id"]}

    def bench_watts(self, bid, watts):
        with self.power_lock:
            with self.lock:
                b = self.bench
                if not b or b["id"] != bid:
                    return 404, {"why": "unknown_bench"}
            info = self.gpu.info()
            applied = self.gpu.set_limit(watts, info)
            if applied is None:
                return 503, {"why": "power_failed"}
            self.pw["set"] = applied
            b["watts"] = applied
            self._save_power()
        return 200, {"bench": bid, "watts": applied}

    def bench_end(self, bid):
        with self.power_lock:
            with self.lock:
                b = self.bench
                if not b or b["id"] != bid:
                    return 404, {"why": "unknown_bench"}
            info = self.gpu.info()
            if self.pw["set"] is not None and self.pw["found"] is not None:
                if info["limit_w"] is None:
                    # the limit cannot be read, but the write may still work: try it before the saved value is given up
                    if self.gpu.set_limit(self.pw["found"], info) is None:
                        log("bench: restore failed, the tick retries it")
                        self.restore_failed = True
                elif info["limit_w"] == self.pw["set"]:
                    if self.gpu.set_limit(self.pw["found"], info) is None:
                        log("bench: restore failed, the tick retries it")
                        self.restore_failed = True
                else:
                    log("power: limit changed by someone else, left as is")
            if not self.restore_failed:
                self.pw = {"found": None, "set": None}
                self.failed = None
                self._save_power()
            with self.lock:
                self.bench = None
        log(f"bench {bid} ended")
        self.power_sync()                                    # normal power logic resumes
        return 200, {"ok": True}

    def shutdown(self):
        with self.lock:
            for s in list(self.runs):
                self.end_run(s, "gate_stop")                 # services keep running; the next gate adopts them


def validate(path, d):
    """Return a cleaned body or None."""
    if not isinstance(d, dict):
        return None
    def s(k, null=False):
        v = d.get(k)
        return v if (isinstance(v, str) and NAME_RE.match(v)) or (null and v is None) else False
    def i(k, null=False, lo=1, hi=100000):
        v = d.get(k)
        return v if (type(v) is int and lo <= v <= hi) or (null and v is None) else False
    if path == "/wake":
        mode = d.get("mode", "interactive")
        stack, batch, jobs, port = s("stack"), s("batch", True) if "batch" in d else None, i("jobs", True) if "jobs" in d else None, i("port", lo=1, hi=65535)
        bench = s("bench", True) if "bench" in d else None
        if mode not in ("interactive", "batch") or False in (stack, batch, jobs, port, bench) or (mode == "batch" and not batch):
            return None
        out = {"port": port, "stack": stack, "mode": mode, "batch": batch if mode == "batch" else None, "jobs": jobs if mode == "batch" else None,
               "bench": bench}
        queue = d.get("queue", False)
        if not isinstance(queue, bool):
            return None
        if queue:                                            # the shared line: a job id (one per command), its size, and the ticket of a poll
            job, units = s("job"), i("units", lo=1, hi=10) if "units" in d else 1
            ticket = s("ticket") if "ticket" in d else None
            try_only = d.get("try", False)
            if job is False or not 8 <= len(job) or False in (units, ticket) or not isinstance(try_only, bool):
                return None
            out.update(queue=True, job=job, units=units, ticket=ticket, **({"try": True} if try_only else {}))
        return out
    if path == "/bench/start":
        stack, watts = s("stack"), i("watts", hi=1000)
        return None if False in (stack, watts) else {"stack": stack, "watts": watts}
    if path == "/bench/watts":
        bench, watts = s("bench"), i("watts", hi=1000)
        return None if False in (bench, watts) else {"bench": bench, "watts": watts}
    if path == "/bench/end":
        bench = s("bench")
        return {"bench": bench} if bench else None
    if path == "/done":
        lid, wakes = d.get("lease"), i("wakes", lo=1, hi=1000) if "wakes" in d else 1
        job = s("job") if "job" in d else None
        if job is False or (job is not None and len(job) < 8):
            return None
        return {"lease": lid, "wakes": wakes, "job": job} if isinstance(lid, str) and NAME_RE.match(lid) and wakes is not False else None
    if path == "/cancel":
        ticket = s("ticket")
        return {"ticket": ticket} if ticket else None
    if path in ("/beat", "/down"):
        lid = d.get("lease")
        return {"lease": lid} if isinstance(lid, str) and NAME_RE.match(lid) else None
    if path == "/release":
        lid, close = d.get("lease"), d.get("close", False)
        return {"lease": lid, "close": close} if isinstance(lid, str) and NAME_RE.match(lid) and isinstance(close, bool) else None
    if path == "/off":
        stack, port = s("stack"), i("port", True, 1, 65535) if "port" in d else None
        keep = d.get("keep_queue", False)
        return None if False in (stack, port) or not isinstance(keep, bool) else {"stack": stack, "port": port, "keep_queue": keep}
    return None


def make_handler(gate):
    cfg = gate.cfg

    class Handler(BaseHTTPRequestHandler):
        server_version = "gate"
        timeout = cfg.socket_timeout                        # an idle or half-sent connection is dropped, not held for ever

        def log_message(self, *a):
            pass

        def _send(self, code, obj, text=None):
            body = (text if text is not None else json.dumps(obj)).encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/plain" if text is not None else "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _auth(self, token=None):
            got = self.headers.get("Authorization", "")
            return hmac.compare_digest(got.encode(), ("Bearer " + (cfg.token if token is None else token)).encode())

        def _power(self, method):
            """/power/*: only the power budget's token (GATE_POWER_TOKEN). GET /power/state = /state (the card's draw); /power/maintenance
            GET, or POST {"on": bool, "minutes": 1-60, "why"}: maintenance of owner "power", always with an end (renewed while the budget
            holds, so a power service that dies leaves nothing on for long); it never replaces nor lifts the operator's own."""
            if not cfg.power_token:
                return self._send(403, {"why": "power_disabled"})
            if not self._auth(cfg.power_token):
                return self._send(401, {"why": "token"})
            mt = _maintenance()
            if method == "GET" and self.path == "/power/state":
                return self._send(200, gate.state())
            if self.path != "/power/maintenance":
                return self._send(404, {"why": "not_found"})
            if method == "GET":
                return self._send(200, {"maintenance": mt.info(cfg.state_dir)})
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if not 0 < n <= MAX_BODY:
                    raise ValueError
                body = json.loads(self.rfile.read(n))
                on, mins = body["on"], body.get("minutes", 10)
                if not isinstance(on, bool) or not isinstance(mins, int) or isinstance(mins, bool) or not 1 <= mins <= 60:
                    raise ValueError
            except (ValueError, KeyError, TypeError, UnicodeError, AttributeError):
                return self._send(400, {"why": "bad_request"})
            if on:
                got = mt.turn_on(mins, str(body.get("why", ""))[:mt.WHY_MAX], sdir=cfg.state_dir, owner="power")
                if got.get("owner") != "power":
                    log("power budget asked for maintenance: the operator's is on and stays")
                return self._send(200, {"maintenance": got, "mine": got.get("owner") == "power"})
            lifted = mt.turn_off(cfg.state_dir, owner="power")
            if lifted:
                log("maintenance of the power budget lifted")
            return self._send(200, {"lifted": lifted, "maintenance": mt.info(cfg.state_dir)})

        def _viewer(self):
            """True when the request carries the view token (GATE_VIEW_TOKEN, the operator's overview page)."""
            return bool(cfg.view_token) and self._auth(cfg.view_token)

        def _view(self):
            """A request with the view token: the few reads of VIEW_PATHS (GET only), else 403 view_only. Never a fallback to another token."""
            base = self.path.partition("?")[0]
            if base not in VIEW_PATHS:
                return self._send(403, {"why": "view_only"})
            if base == "/state":
                return self._send(200, gate.state())
            return self._host("GET", viewer=True)

        def _host(self, method, viewer=False):
            """/host/*: only the host token (never the stacks' token); 403 host_disabled while GATE_HOST_TOKEN is unset or equals GATE_TOKEN.
            viewer: the view token already passed (_view), for one of the reads of VIEW_PATHS."""
            if not viewer and not cfg.host_token:
                return self._send(403, {"why": "host_disabled"})
            if not viewer and not self._auth(cfg.host_token):
                return self._send(401, {"why": "token"})
            hc = _host_control()
            if method == "GET" and self.path == "/host/games":
                return self._send(200, {"games": hc.inventory(), "running": sorted(hc.running())})
            if method == "GET" and self.path == "/host/state":
                return self._send(200, hc.state())
            if method == "GET" and self.path == "/host/overview":          # the operator's one view: the machine and every place, no new probes
                return self._send(200, _places(cfg.state_dir).overview())
            if method == "GET" and self.path == "/host/inventory":         # containers and models, from the inventory loop's memory
                return self._send(200, gate.inventory())
            if method == "GET" and self.path == "/host/screenshot":
                code, out = hc.screenshot()
                if code != 200:
                    return self._send(code, out)
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(out)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return self.wfile.write(out)
            if method == "GET" and self.path.startswith("/host/rec/file"):
                q = dict(x.split("=", 1) for x in self.path.partition("?")[2].split("&") if "=" in x)
                try:
                    part = int(q.get("part", "1"))
                except ValueError:
                    part = 0
                code, out = hc.rec_part_file(q.get("name", ""), part)
                if code != 200:
                    return self._send(code, out)
                try:
                    size = os.path.getsize(out)
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(size))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    with open(out, "rb") as f:
                        while True:
                            chunk = f.read(1 << 20)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                    return
                finally:
                    import shutil
                    shutil.rmtree(os.path.dirname(out), ignore_errors=True)
            if self.path == "/host/maintenance":                           # the operator's maintenance from the host-token holder
                mt = _maintenance()
                if method == "GET":
                    return self._send(200, {"maintenance": mt.info(cfg.state_dir)})
                if method == "POST":
                    try:
                        n = int(self.headers.get("Content-Length", "0"))
                        if not 0 < n <= MAX_BODY:
                            raise ValueError
                        body = json.loads(self.rfile.read(n))
                        on, mins = body["on"], body.get("minutes", 30)
                        if not isinstance(on, bool) or not isinstance(mins, int) or isinstance(mins, bool) or not 0 <= mins <= 1440:
                            raise ValueError
                    except (ValueError, KeyError, TypeError, UnicodeError, AttributeError):
                        return self._send(400, {"why": "bad_request"})
                    if on:
                        got = mt.turn_on(mins, str(body.get("why", ""))[:mt.WHY_MAX], sdir=cfg.state_dir, owner="operator")
                        log(f"maintenance on by the operator (host token): {got.get('why', '')!r}")
                        return self._send(200, {"maintenance": got})
                    lifted = mt.turn_off(cfg.state_dir)
                    log(f"maintenance off by the operator (host token): {'lifted' if lifted else 'was off'}")
                    return self._send(200, {"lifted": lifted, "maintenance": mt.info(cfg.state_dir)})
            if self.path == "/host/nightprep":                             # the places' night prep (night_prep.py): the before-sleep hook starts it and waits
                pl = _places(cfg.state_dir)
                if pl is None:
                    return self._send(403, {"why": "places_disabled"})
                np = _place_control().gate_module("night_prep")
                if method == "GET":
                    return self._send(200, np.status(pl))
                if method == "POST":
                    return self._send(*np.start(pl, {"busy": gate.task_busy, "hold": lambda: gate.task_hold(np.PREP_TASK),
                                                     "release": lambda: gate.task_release(np.PREP_TASK), "log": log}))
            if method == "GET" and self.path == "/host/capture":
                return self._send(200, hc.capture_status(hc.CAPTURE_PATH))
            if method == "GET" and self.path.startswith("/host/clip"):
                q = dict(x.split("=", 1) for x in self.path.partition("?")[2].split("&") if "=" in x)
                try:
                    secs = int(q["s"]) if "s" in q else hc.CLIP_DEFAULT_S
                except ValueError:
                    secs = hc.CLIP_DEFAULT_S
                code, out = hc.clip(secs, profile=q.get("p"), conf_path=hc.CAPTURE_PATH)
                if code != 200:
                    return self._send(code, out)
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(out["mp4"])))
                self.send_header("X-Clip-Seconds", str(out["secs"]))
                self.send_header("X-Clip-Audio", "1" if out["audio"] else "0")
                self.send_header("X-Clip-Profile", out["profile"])
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return self.wfile.write(out["mp4"])
            if method == "GET" and self.path.startswith("/host/thermal"):
                try:
                    mins = max(1, min(1440, int(self.path.split("minutes=")[1]))) if "minutes=" in self.path else 60
                except (ValueError, IndexError):
                    mins = 60
                return self._send(200, hc.thermal_history(os.path.join(cfg.state_dir, "thermal.csv"), mins))
            if method == "POST" and self.path in ("/host/launch", "/host/power", "/host/capture", "/host/rec"):
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                    if not 0 < n <= MAX_BODY:
                        raise ValueError
                    body = json.loads(self.rfile.read(n))
                except (ValueError, UnicodeError):
                    return self._send(400, {"why": "bad_request"})
                if not isinstance(body, dict):
                    return self._send(400, {"why": "bad_request"})
                if self.path == "/host/launch":
                    code, out = hc.launch(body.get("appid"))
                elif self.path == "/host/capture":
                    code, out = hc.set_capture(hc.CAPTURE_PATH, body.get("enabled"), body.get("profile"))
                elif self.path == "/host/rec":
                    act = body.get("action")
                    if act == "start":
                        code, out = hc.rec_start(hc.CAPTURE_PATH, body.get("profile"))
                    elif act == "stop":
                        code, out = hc.rec_stop()
                    elif act == "delete":
                        code, out = hc.rec_delete(body.get("name"))
                    else:
                        code, out = 400, {"why": "bad_action"}
                else:
                    code, out = hc.power(body.get("action"))
                return self._send(code, out)
            return self._send(404, {"why": "not_found"})

        def _place(self, method):
            """/place/*: the token of ONE place (never the stacks' token, never the host token): it opens, closes, keeps and reads that place and no other."""
            pl = _places(cfg.state_dir)
            if pl is None:
                return self._send(403, {"why": "places_disabled"})
            got = self.headers.get("Authorization", "")
            name = pl.find_by_token(got[7:] if got.startswith("Bearer ") else "")
            if not name:
                return self._send(401, {"why": "token"})
            path, _, qs = self.path.partition("?")
            q = {k: urllib.parse.unquote_plus(v) for k, v in (x.split("=", 1) for x in qs.split("&") if "=" in x)}
            if method == "GET" and path == "/place/state":
                # the operator's maintenance rides along, so the door can say "maintenance until HH:MM" instead of offering a start
                return self._send(200, dict(pl.info(name), maintenance=_maintenance().info(gate.cfg.state_dir)))
            if method == "GET" and path == "/place/games":
                return self._send(*pl.games(name))
            if method == "GET" and path == "/place/diag":
                return self._send(*pl.diag_report(name))
            if method == "GET" and path == "/place/screen":
                code, out = pl.screen(name)
                if code != 200:
                    return self._send(code, out)
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(out)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return self.wfile.write(out)
            if method == "GET" and path == "/place/files":
                return self._send(*pl.files(name))
            if method == "GET" and path == "/place/file":           # a file of `output`, streamed (up to 1.9 GB: never in memory)
                fd, size = pl.open_file(name, "output", q.get("name", ""))
                if isinstance(size, dict):
                    return self._send(fd, size)
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(size))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    with os.fdopen(os.dup(fd), "rb") as f:
                        while True:
                            chunk = f.read(1 << 20)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                finally:
                    os.close(fd)
                return
            if method == "POST" and path == "/place/input":         # a file for `input`, streamed in; the name is one path component
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    n = -1
                code, out = pl.put_input(name, q.get("name", ""), self.rfile, n)
                if code != 200:
                    self.close_connection = True                    # an unread body must not be taken as the next request
                return self._send(code, out)
            if method == "GET" and path == "/place/moonlight":
                return self._send(*pl.moonlight_list(name))
            if method == "POST" and path in ("/place/start", "/place/stop", "/place/keep", "/place/killgame", "/place/convert", "/place/shrink", "/place/delete", "/place/moonlight/pin", "/place/moonlight/unpair"):
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    n = -1
                body = {}
                if 0 < n <= MAX_BODY:
                    try:
                        body = json.loads(self.rfile.read(n))
                    except (ValueError, UnicodeError):
                        return self._send(400, {"why": "bad_request"})
                    if not isinstance(body, dict):
                        return self._send(400, {"why": "bad_request"})
                elif n != 0:
                    return self._send(400, {"why": "bad_request"})
                if path == "/place/convert":
                    code, out = pl.convert(name, body.get("name"), body.get("quality", "hq"))
                elif path == "/place/shrink":
                    code, out = pl.shrink(name, body.get("name"), body.get("max_mb", 1900))
                elif path == "/place/delete":
                    code, out = pl.delete_output(name, body.get("name"))
                elif path == "/place/moonlight/pin":
                    code, out = pl.moonlight_pin(name, body.get("pin"))
                elif path == "/place/moonlight/unpair":
                    code, out = pl.moonlight_unpair(name, body.get("device"))
                elif path == "/place/killgame":
                    code, out = pl.kill_game(name)
                else:                                               # nothing in the body matters for these: the place is the token's
                    if path == "/place/start" and body.get("desktop") is not None:
                        code, out = pl.start(name, body.get("desktop"))
                    else:
                        code, out = {"/place/start": pl.start, "/place/keep": pl.keep}.get(path, pl.stop)(name)
                return self._send(code, out)
            return self._send(404, {"why": "not_found"})

        def do_GET(self):
            if self.path == "/healthz":
                return self._send(200, None, "ok gate")
            if not self.path.startswith("/place/") and self._viewer():
                return self._view()
            if self.path.startswith("/power/"):
                return self._power("GET")
            if self.path.startswith("/host/"):
                return self._host("GET")
            if self.path.startswith("/place/"):
                return self._place("GET")
            if not self._auth():
                return self._send(401, {"why": "token"})
            if self.path == "/state":
                return self._send(200, gate.state())
            self._send(404, {"why": "not_found"})

        def do_POST(self):
            if not self.path.startswith("/place/") and self._viewer():
                return self._send(403, {"why": "view_only"})     # the view token reads; it never writes anything
            if self.path.startswith("/power/"):
                return self._power("POST")
            if self.path.startswith("/host/"):
                return self._host("POST")
            if self.path.startswith("/place/"):
                return self._place("POST")
            if self.path.startswith("/bench/"):             # only the bench token; never the stacks' token, never a fallback to it
                if not cfg.bench_token:
                    return self._send(403, {"why": "bench_disabled"})
                if not self._auth(cfg.bench_token):
                    return self._send(401, {"why": "token"})
            elif not self._auth():
                return self._send(401, {"why": "token"})
            if self.path not in ("/wake", "/done", "/cancel", "/beat", "/down", "/release", "/off", "/bench/start", "/bench/watts", "/bench/end"):
                return self._send(404, {"why": "not_found"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if n > MAX_BODY:
                self.rfile.read(min(n, 1 << 20))            # drain, so the client sees the answer and not a reset
                return self._send(413, {"why": "too_big"})
            try:
                if n <= 0:
                    raise ValueError
                body = validate(self.path, json.loads(self.rfile.read(n)))
            except (ValueError, UnicodeError):
                body = None
            if body is None:
                return self._send(400, {"why": "bad_request"})
            if self.path == "/wake":
                code, out = gate.wake(body)
            elif self.path == "/done":
                code, out = gate.done(body["lease"], body["wakes"], body["job"])
            elif self.path == "/cancel":
                code, out = gate.cancel(body["ticket"])
            elif self.path == "/beat":
                code, out = gate.beat(body["lease"])
            elif self.path == "/down":
                code, out = gate.down(body["lease"])
            elif self.path == "/bench/start":
                code, out = gate.bench_start(body["stack"], body["watts"])
            elif self.path == "/bench/watts":
                code, out = gate.bench_watts(body["bench"], body["watts"])
            elif self.path == "/bench/end":
                code, out = gate.bench_end(body["bench"])
            elif self.path == "/release":
                code, out = gate.release(body["lease"], body["close"])
            else:
                code, out = gate.off(body["stack"], body["port"], body["keep_queue"])
            self._send(code, out)

    return Handler


def _host_control():
    """host_control.py next to this file, loaded on first use (python3 -I does not put the script's directory on sys.path)."""
    mod = sys.modules.get("host_control")
    if mod is None:
        spec = importlib.util.spec_from_file_location("host_control", os.path.join(os.path.dirname(os.path.abspath(__file__)), "host_control.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules["host_control"] = mod
        spec.loader.exec_module(mod)
    return mod


def _inventory():
    """inventory.py next to this file, loaded on first use like host_control."""
    mod = sys.modules.get("inventory")
    if mod is None:
        spec = importlib.util.spec_from_file_location("inventory", os.path.join(os.path.dirname(os.path.abspath(__file__)), "inventory.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules["inventory"] = mod
        spec.loader.exec_module(mod)
    return mod


def _maintenance():
    """maintenance.py next to this file, loaded on first use like place_control."""
    mod = sys.modules.get("maintenance")
    if mod is None:
        spec = importlib.util.spec_from_file_location("maintenance", os.path.join(os.path.dirname(os.path.abspath(__file__)), "maintenance.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules["maintenance"] = mod
        spec.loader.exec_module(mod)
    return mod


def _place_control():
    """place_control.py next to this file, loaded on first use (same reason as host_control)."""
    mod = sys.modules.get("place_control")
    if mod is None:
        spec = importlib.util.spec_from_file_location("place_control", os.path.join(os.path.dirname(os.path.abspath(__file__)), "place_control.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules["place_control"] = mod
        spec.loader.exec_module(mod)
    return mod


_PLACES = []


def _places(state_dir=None):
    """The one Places object, or None while there is no places folder on this host (then /place/* answers 403 places_disabled)."""
    if not _PLACES:
        pc = _place_control()
        if not os.path.isdir(pc.ROOT):
            return None
        _PLACES.append(pc.Places(state_path=os.path.join(state_dir or os.path.join(os.path.expanduser("~"), ".local", "state", "bridgeai-gate"), "places.json")))
    return _PLACES[0]


class Server(ThreadingHTTPServer):
    """One thread per connection, at most max_conns at a time: more are closed at once, so idle peers cannot starve the gate."""
    daemon_threads = True

    def __init__(self, addr, handler, max_conns):
        super().__init__(addr, handler)
        self.slots = threading.BoundedSemaphore(max_conns)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def main():
    cfg = Config()
    if not cfg.token:
        sys.exit("GATE_TOKEN is required (gpu-host/host.env): the gate never runs without a token")
    if cfg.bench_token_clash:
        log("GATE_BENCH_TOKEN equals GATE_TOKEN: bench mode stays off (it needs its own value)")
    elif not cfg.bench_token:
        log("GATE_BENCH_TOKEN is not set: /bench/* is refused")
    if cfg.view_clash:
        log("GATE_VIEW_TOKEN equals another token: the view token stays off (it needs its own value)")
    pl = _places(cfg.state_dir)
    if cfg.view_token and pl is not None and pl.find_by_token(cfg.view_token) is not None:
        cfg.view_token, cfg.view_clash = "", True
        log("GATE_VIEW_TOKEN equals a place token: the view token stays off (it needs its own value)")
    gate = Gate(cfg)
    gate.docker_ps()
    gate.tick()

    def loop():
        while True:
            time.sleep(cfg.tick_s)
            try:
                gate.tick()
            except Exception as e:                           # keep the loop alive; the next tick retries
                log(f"tick error: {type(e).__name__}")

    threading.Thread(target=loop, daemon=True).start()
    if (cfg.host_token or cfg.view_token) and cfg.inventory_s > 0:   # the overview's inventory: its own loop, never in a request
        def inv_loop():
            while True:
                try:
                    gate.inventory_refresh()
                except Exception as e:
                    log(f"inventory error: {type(e).__name__}")
                time.sleep(cfg.inventory_s)
        threading.Thread(target=inv_loop, daemon=True).start()
    # Selftests only, never set in production: a gate whose test died (a crash, a timeout) or whose stub folder is gone must exit, or it
    # would go on running with the real docker and sudo on PATH. start_test_watch() does nothing without the test variables.
    start_test_watch(log=log)
    if cfg.host_token or cfg.view_token:                     # /host/* is on (or the overview reads it): keep a minute-by-minute heat log
        _host_control().CAPTURE_PATH = os.environ.get("HOST_CAPTURE_FILE") or os.path.join(cfg.state_dir, "capture.json")
        _host_control().start_thermal_log(os.path.join(cfg.state_dir, "thermal.csv"), float(os.environ.get("HOST_THERMAL_S", "60")))
    if pl is not None:                                       # places on this host: the idle clock (warn, then close) runs here
        _place_control().start_clock(pl, float(os.environ.get("PLACE_TICK_S", "60")), log)
        log(f"places: {len(pl.names())} with a gate token, idle limit {pl.idle_s / 60:g} min")
    srv = Server((cfg.bind, cfg.port), make_handler(gate), cfg.max_conns)

    def bye(*_):
        gate.shutdown()
        os._exit(0)

    signal.signal(signal.SIGTERM, bye)
    log(f"gate listening on {cfg.bind}:{cfg.port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        gate.shutdown()


if __name__ == "__main__":
    main()
