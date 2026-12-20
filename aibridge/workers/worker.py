#!/usr/bin/env python3
"""Always-on worker: run ONE scheduled job type for the people that have it, on a machine that never sleeps, so the Docker host (it
suspends itself when idle) and the people's stacks wake only because a person talks to them. WORKERS.md has the why, the data
ownership table, the events, and how to move a job from a stack to here.

  worker.py run TYPE [--stack S]   for each person with the job: pull (only if the host is awake) -> one-shot container -> push
  worker.py sync [--type T]        push what waits, when the host is awake (a timer every few minutes; never wakes the host)
  worker.py check [--ssh]          validate the config (and try BatchMode ssh to the Docker host)
  worker.py schedule TYPE          the type's systemd OnCalendar line (install.sh uses it)
  worker.py status                 per stack and type: last pull, last run, what waits to be pushed; per agenda: entries, next due
  worker.py bg-tick [--stack S]    the background tasks (BACKGROUND_TASKS.md): carry each person's queued tasks to the isolated task worker VM,
                                   bring the results back, tell the person (their notice hours and push decide when); needs the `background`
                                   block of the config (a timer every background.every_min, default 1)
  worker.py agenda-tick [--stack S]  the person's agenda (AGENDA.md): run the due entries of everyone with local_workdir (a timer
                                   every agenda_every_min, default 1); a long type runs detached (`agenda-run`, internal)

Types (the method lives here; a job names only its TYPE and the person's paths):
  subs      the old Hermes cron `subs-nuevos`: /root/.hermes/scripts/subs_new.py on a local copy of the person's subtitles folder
            (channels.json + the registered channel folders of /workdir/descargas). What it prints (only when a human must know) is
            NOT sent to Telegram: it becomes a notice file in the person's workdir (.worker-notices/).
  jobnight  the old Hermes cron `jobnight`: /root/.hermes/scripts/jobnight.py (= jobpush.py --night) on a local copy of the
            person's jobfinder and /workdir/.prefs.json. Only the night summary goes back (merged into data/.jobpush-pending.json,
            which the waker's hook 50-job-summary or the web router hands to the person), plus the early-alert lines.
  revista   the Hermes AGENT cron `revista` (local data only, needs the model): the job's current prompt from the person's space,
            `hub revista` in a one-shot container, one chat request to the person's own provider (router.py's cloud order), the answer
            sent through the stack's own bot via the always-on Bot API server and saved as <workdir>/revista/<date>.md
            (revista_job.py has the pieces).
  recordatorio  agenda only: an entry's text sent through the stack's own bot at its time, "🕖 Scheduled · <label> <HH:MM>" first;
            no model. The agenda also runs subs, jobnight and revista entries through the types above (WORKERS.md section 11).

The container: the stacks' own image (`docker run --rm --restart=no`, default bridge network), no .env, no keys, no gateways.json,
memory/CPU/pids caps and a hard timeout from the config (on timeout: `docker kill`). Root inside (the scripts live in /root), with the
stacks' capability profile, and the files it wrote are given back to the worker's user at the end. A person whose agent runs
unprivileged (the space's workdir is the agent's uid 10001 with a setgid shared group, ops/stack_nonroot.sh) is written AS that
agent: every container that writes into their space runs as 10001:<the space's group> with umask 007 and no capabilities, so what
it leaves is the agent's to edit and the group's to share (space_user()). A folder of the agent's never gets a root job container,
whatever its mode bits (job_user()).

The person's folder is theirs to rearrange at any moment (links included), and this runner has more rights than they do: nothing
below a workdir, a persist folder or a local copy is followed (safefs.py), no `-v` source has a name they can change, and a pull is
staged on the Docker host without following links (collect.py) before rsync sees it. WORKERS.md "Links in a person's folder".

Data flow, no broker: files. `pull` = collect.py there, then rsync over ssh from aibridge@<docker host>, only when `ssh true` answers (ops/project_publish.py
host_awake: an asleep host is "later", never woken); asleep = the last pulled copy, or a skip when there is none. `push` = rsync of
the outputs into the worker's inbox on the Docker host, then apply.py there puts them in the workdir by the ownership rules; never
--delete, never a person-owned file. Outputs wait (outgoing/) while the host sleeps; `sync` delivers them later.

Local data (people.<stack>.local_workdir): the person's workdir already lives on THIS machine (the operator moved it here and the
Docker host mounts it back over NFS). Then there is no pull, no push, no ssh and no "is the host awake": the container works on the
real folders in place, exactly as the stack's own cron did (jobnight writes the jobfinder's data/ itself: the night summary, its state,
the pipeline), and only what the cron used to print or send elsewhere (subs notices, early-alert lines) goes through apply.py, run here
by the same rules (`apply`: docker = a one-shot container as root with no network; direct = this python3). The files it wrote are NOT
chowned to the worker's user: they stay the stack's, as its own cron left them.

Tracing: every step is one line in <state_dir>/events.jsonl and, when ops/lib/bus.py has its config, the same event on the bus as
ev.worker.<type>.<event> (shadow mode, like ops/wake/waker.py): ids, counts and durations only, never text or paths.

Config: $WORKERS_CONFIG, else ~/.config/aibridge-workers/workers.json, else workers.json next to this file (git-ignored).
See workers.json.example. Standard library only.
"""
import argparse
import datetime
import errno
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.join(HERE, "lib"), os.path.join(os.path.dirname(HERE), "ops", "lib")):
    if os.path.isfile(os.path.join(_p, "bus.py")):
        sys.path.append(_p)   # appended, never first: nothing there may shadow a stdlib module
        break
try:
    import bus      # event bus, shadow mode (ops/lib/bus.py): off without its config
except ImportError:
    bus = None
try:
    import notify   # the operator's ops bot (ops/lib/notify.py, installed beside bus.py): never the person
except ImportError:
    notify = None


def _beside(name):
    """Where a module of this runner lives: next to this file (installed), else one folder up (the repo's aibridge/, for avisos.py)."""
    for d in (HERE, os.path.dirname(HERE)):
        if os.path.isfile(os.path.join(d, name + ".py")):
            return os.path.join(d, name + ".py")
    return os.path.join(HERE, name + ".py")


def _load_beside(name):
    """A module that lives next to this file (python3 -I leaves this folder out of sys.path; an already imported one is reused)."""
    if name not in sys.modules:
        import importlib.util
        spec = importlib.util.spec_from_file_location(name, _beside(name))
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


safefs = _load_beside("safefs")             # files under a folder somebody else can write: no link below its root is followed
revista_job = _load_beside("revista_job")   # the revista type's space reader, model call and Telegram send
agenda_file = _load_beside("agenda_file")   # the person's agenda: due times, the locked start/end writes (AGENDA.md)
avisos = _load_beside("avisos")             # notice hours and push per type, the held notices' queue (WORKERS.md section 13)
background = _load_beside("background")     # the person's queue of background tasks (BACKGROUND_TASKS.md)
background_bridge = _load_beside("background_bridge")   # carries them to the isolated task worker and back
BUS_ON = False      # set by main(): the selftests import this module and must never publish
NOTIFY_ON = False   # set by main(): the selftests never message the operator

JOB_TYPES = ("subs", "jobnight", "revista")
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
CAPS = ("CHOWN", "DAC_OVERRIDE", "FOWNER", "KILL", "SETGID", "SETUID", "NET_RAW")   # the stacks' profile (ops/container_hardening.py)
APPLY_CAPS = ("CHOWN", "DAC_OVERRIDE", "FOWNER")
# SEC-POL-16: the uid a person's agent runs as when their stack is unprivileged (Dockerfile.hermes-agent AGENT_UID; the
# selftest keeps the two equal) and the umask everything written into such a space gets (the agent's AGENT_UMASK: owner and group, never
# others).
AGENT_UID = 10001
SPACE_UMASK = "007"
DEFAULTS = {"subs": {"memory": "1g", "cpus": 1, "timeout_s": 3600, "pids": 256},
            "jobnight": {"memory": "2g", "cpus": 2, "timeout_s": 3600, "pids": 512},
            # revista: memory/cpus/pids cap its two small containers (the space reader, `hub revista`); timeout_s is the whole run's
            # hard deadline (reader + hub + every model try + the sends)
            "revista": {"memory": "256m", "cpus": 0.5, "timeout_s": 900, "pids": 64}}
SCRIPTS = {"subs": "/root/.hermes/scripts/subs_new.py", "jobnight": "/root/.hermes/scripts/jobnight.py"}
SUBS_ENV = ("SUBS_BACKLOG_PER_RUN", "SUBS_PACE", "SUBS_SLOTS", "SUBS_STALL_HOURS", "SUBS_CLIENT", "SUBS_COOLDOWN_MIN", "SUBS_SOFT_COOLDOWN_MIN", "AIBRIDGE_LANGS")
# subs: transient files that never travel, the per-channel scan state (shared: the newer copy wins), and the channel names it accepts
SUBS_TRANSIENT = (".subs.lock", ".todo.txt", "*.part", "*.tmp", "*.vtt", "*.ytdl", "*.worker-tmp")
SUBS_STATE = (".nocaps.tsv", ".unavailable.tsv", ".ids.cache", ".subs-progress.json")
SAFE_NAME = re.compile(r"^[A-Za-z0-9_@][A-Za-z0-9._@ -]{0,120}\Z")   # no wildcard, no slash, no leading dot, no newline
KEEP_MAX = 64 * 1024 * 1024      # subs: the largest file a job's output may be to travel (a sparse file would fill a disk)
# jobnight: files of data/ the worker owns (never pulled over its own), the ones it seeds once from the host, what it does not copy at all
JOB_OWNED = ("data/.jobpush-state.json", "data/.jobpush-carry.json", "data/.jobpush-prescan.json", "data/.jobpush-pending.json",
             "data/.jobpush-running", "data/.jobpush-chain.out", "data/jobpush.log", "data/jobpush-scan.log", "data/scan-history.tsv",
             "data/scan-runs.tsv", "data/run-timings.tsv")
JOB_SEED = ("data/.jobpush-carry.json", "data/jobpush.log", "data/scan-history.tsv", "data/scan-runs.tsv", "data/run-timings.tsv")
JOB_SKIP = ("/.git/", "/output/", "/reports/", "/interview-prep/", "/batch/logs/", "*.lock", "*.part")   # not needed for a scan
TOLD_KEEP = 200
URL_RE = re.compile(r"https?://[^\s|]+")
ADDED_KEEP_DAYS = 14
BOT_API_RE = re.compile(r"^https?://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?/?$")


class ConfigError(Exception):
    pass


# ---------------------------------------------------------------- config
def config_path():
    for p in (os.environ.get("WORKERS_CONFIG"), os.path.expanduser("~/.config/aibridge-workers/workers.json"), os.path.join(HERE, "workers.json")):
        if p and os.path.isfile(p):
            return p
    raise ConfigError("no config: set WORKERS_CONFIG or create ~/.config/aibridge-workers/workers.json (see workers.json.example)")


def _keys(d, allowed, where, errs):
    for k in d:
        if k not in allowed and not k.startswith("_"):
            errs.append(f"{where}: unknown key {k!r}")


def validate(cfg):
    """All the problems of a config, as short lines (an empty list = good). Strict: an unknown key is an error, "_comment" keys are fine."""
    errs = []
    if not isinstance(cfg, dict):
        return ["the config is not a JSON object"]
    _keys(cfg, ("host", "image", "host_image", "apply", "remote_inbox", "state_dir", "sync_every_min", "agenda_every_min", "types", "people", "background"),
          "config", errs)
    people_ = cfg.get("people") if isinstance(cfg.get("people"), dict) else {}
    all_local = bool(people_) and all(isinstance(pc, dict) and "local_workdir" in pc for pc in people_.values())
    if (not all_local or "host" in cfg) and not re.match(r"^[a-z_][a-z0-9_-]*@[A-Za-z0-9][A-Za-z0-9.-]*$", str(cfg.get("host", ""))):
        errs.append("host: want user@host (the Docker host's aibridge user); optional only when every person has local_workdir")
    for k in ("image", "host_image"):
        if k in cfg and not re.match(r"^[a-z0-9][a-z0-9._/:@-]{0,200}$", str(cfg[k])):
            errs.append(f"{k}: not an image name")
    if cfg.get("apply", "docker") not in ("docker", "direct"):
        errs.append("apply: docker or direct")
    for k in ("remote_inbox",):
        if k in cfg and not safe_remote(cfg[k]):
            errs.append(f"{k}: only letters, digits, . _ - / ~ and no '..'")
    if "sync_every_min" in cfg and not (isinstance(cfg["sync_every_min"], int) and 1 <= cfg["sync_every_min"] <= 60):
        errs.append("sync_every_min: 1..60")
    if "agenda_every_min" in cfg and not (isinstance(cfg["agenda_every_min"], int) and 1 <= cfg["agenda_every_min"] <= 30):
        errs.append("agenda_every_min: 1..30")
    types = cfg.get("types")
    if not isinstance(types, dict) or not (types or all_local):
        errs.append("types: at least one job type ({} only when every person has local_workdir: agenda reminders only)")
        types = {}
    for t, tc in types.items():
        if t not in JOB_TYPES:
            errs.append(f"types.{t}: unknown type (known: {', '.join(JOB_TYPES)})")
            continue
        if not isinstance(tc, dict):
            errs.append(f"types.{t}: not an object")
            continue
        _keys(tc, ("schedule", "memory", "cpus", "timeout_s", "pids"), f"types.{t}", errs)
        if not re.match(r"^[A-Za-z0-9 *:/,._+~-]{1,120}$", str(tc.get("schedule", ""))):
            errs.append(f"types.{t}.schedule: a systemd OnCalendar expression")
        if "memory" in tc and not re.match(r"^[1-9][0-9]{0,5}[kmg]$", str(tc["memory"])):
            errs.append(f"types.{t}.memory: like 512m or 2g")
        if "cpus" in tc and not (isinstance(tc["cpus"], (int, float)) and 0.1 <= tc["cpus"] <= 64):
            errs.append(f"types.{t}.cpus: 0.1..64")
        if "timeout_s" in tc and not (isinstance(tc["timeout_s"], int) and 1 <= tc["timeout_s"] <= 86400):
            errs.append(f"types.{t}.timeout_s: 1..86400 seconds")
        if "pids" in tc and not (isinstance(tc["pids"], int) and 16 <= tc["pids"] <= 4096):
            errs.append(f"types.{t}.pids: 16..4096")
    people = cfg.get("people")
    if not isinstance(people, dict) or not people:
        errs.append("people: at least one stack")
        people = {}
    for s, pc in people.items():
        if not re.match(r"^[a-z0-9][a-z0-9_-]{0,31}$", s):
            errs.append(f"people.{s}: a stack name ([a-z0-9_-])")
            continue
        if not isinstance(pc, dict):
            errs.append(f"people.{s}: not an object")
            continue
        _keys(pc, ("remote_workdir", "local_workdir", "jobs", "bot_api", "local_persist", "bot_token_file", "timezone", "avisos", "lang"),
              f"people.{s}", errs)
        if "lang" in pc and not (isinstance(pc["lang"], str) and re.fullmatch(r"[a-z]{2,3}(-[A-Za-z0-9]{2,4})?", pc["lang"])):
            errs.append(f"people.{s}.lang: a language pack's tag, like es or ru")
        if "timezone" in pc and not avisos.zone_ok(pc["timezone"]):
            errs.append(f"people.{s}.timezone: a zone this machine knows, like America/Argentina/Buenos_Aires (the person's notice hours use it)")
        if "avisos" in pc:
            if not isinstance(pc["avisos"], dict):
                errs.append(f"people.{s}.avisos: an object like {{\"{avisos.FROM}\": \"08:00\", \"{avisos.UNTIL}\": \"22:00\"}}")
            else:
                _keys(pc["avisos"], (avisos.FROM, avisos.UNTIL, avisos.DIGEST, "push", "tareas"), f"people.{s}.avisos", errs)
                errs.extend(f"people.{s}.avisos.{e}" for e in avisos.clean(pc["avisos"])[1])
            if "local_workdir" not in pc:
                errs.append(f"people.{s}.avisos: for the agenda runner, local data mode only (local_workdir)")
        if "bot_api" in pc and not BOT_API_RE.match(str(pc["bot_api"])):
            errs.append(f"people.{s}.bot_api: the Bot API server's base URL, like http://<host>:<port> (no path, no token)")
        if "local_persist" in pc and not _abs_ok(pc["local_persist"]):
            errs.append(f"people.{s}.local_persist: an absolute path on this machine (letters, digits, . _ - /, no '..')")
        if ("bot_api" in pc or "local_persist" in pc) and "local_workdir" not in pc:
            errs.append(f"people.{s}: bot_api and local_persist are for the agenda runner, local data mode only (local_workdir)")
        if "remote_workdir" in pc and not safe_remote(pc["remote_workdir"]):
            errs.append(f"people.{s}.remote_workdir: only letters, digits, . _ - / ~ and no '..'")
        if "local_workdir" in pc:
            lw = str(pc["local_workdir"])
            if "remote_workdir" in pc:
                errs.append(f"people.{s}: remote_workdir or local_workdir, not both")
            if not (lw.startswith("/") and safe_remote(lw) and lw.rstrip("/") not in ("", "/")):
                errs.append(f"people.{s}.local_workdir: an absolute path on this machine (letters, digits, . _ - /, no '..')")
        jobs = pc.get("jobs", {} if "local_workdir" in pc else None)
        if not isinstance(jobs, dict) or not (jobs or "local_workdir" in pc):
            errs.append(f"people.{s}.jobs: at least one job (none only with local_workdir: the agenda's reminders)")
            continue
        for t, jc in jobs.items():
            where = f"people.{s}.jobs.{t}"
            if t not in types:
                errs.append(f"{where}: no such type in types")
                continue
            if not isinstance(jc, dict):
                errs.append(f"{where}: not an object")
                continue
            if t == "subs":
                _keys(jc, ("subs_dir", "env"), where, errs)
                if not re.match(r"^[A-Za-z0-9._-]{1,64}$", str(jc.get("subs_dir", "descargas"))) or jc.get("subs_dir") in (".", ".."):
                    errs.append(f"{where}.subs_dir: one folder name")
                env = jc.get("env", {})
                if not isinstance(env, dict):
                    errs.append(f"{where}.env: an object")
                    env = {}
                for k, v in env.items():
                    if k not in SUBS_ENV:
                        errs.append(f"{where}.env: {k} is not one of {', '.join(SUBS_ENV)}")
                    elif not re.match(r"^[A-Za-z0-9._-]{1,32}$", str(v)):
                        errs.append(f"{where}.env.{k}: a short plain value")
            if t == "revista":
                validate_revista(jc, pc, where, errs)
            if t == "jobnight":
                _keys(jc, ("timezone", "lang", "jobfinder_dir"), where, errs)
                tz = str(jc.get("timezone", ""))
                if not re.match(r"^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+){0,2}$", tz):
                    errs.append(f"{where}.timezone: required, like America/Argentina/Buenos_Aires (the person's zone: the night key and the 12-21 h refusal use it)")
                else:
                    try:
                        import zoneinfo
                        zoneinfo.ZoneInfo(tz)
                    except Exception:
                        errs.append(f"{where}.timezone: {tz} is not a zone this machine knows")
                if "lang" in jc and jc["lang"] not in ("es", "ru", "en"):
                    errs.append(f"{where}.lang: es, ru or en")
                if not re.match(r"^[A-Za-z0-9._-]{1,64}$", str(jc.get("jobfinder_dir", "jobfinder"))) or jc.get("jobfinder_dir") in (".", ".."):
                    errs.append(f"{where}.jobfinder_dir: one folder name")
    validate_bot_files(people, errs, cfg.get("state_dir") or "~/.local/share/aibridge-workers")
    if "background" in cfg:
        validate_background(cfg["background"], people, errs)
    return errs


def validate_background(bc, people, errs):
    """The `background` block: where the isolated task worker VM is and which key reaches it (BACKGROUND_TASKS.md)."""
    if not isinstance(bc, dict):
        errs.append("background: an object like {\"host\": \"workers\", \"key\": \"~/.ssh/workers_bridge\", \"known_hosts\": \"~/.ssh/workers_known_hosts\"}")
        return
    _keys(bc, ("host", "user", "key", "known_hosts", "port", "every_min"), "background", errs)
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,120}$", str(bc.get("host", ""))):
        errs.append("background.host: the task worker VM's name or address")
    if "user" in bc and not re.match(r"^[a-z_][a-z0-9_-]{0,31}$", str(bc["user"])):
        errs.append("background.user: the account whose key is restricted to the forced command (default bridge)")
    for k in ("key", "known_hosts"):
        v = bc.get(k)
        if v is None or bot_file_path(v) is None:
            errs.append(f"background.{k}: a path on this machine (absolute or ~/), letters, digits, . _ - /")
    if "port" in bc and not (isinstance(bc["port"], int) and not isinstance(bc["port"], bool) and 1 <= bc["port"] <= 65535):
        errs.append("background.port: 1..65535")
    if "every_min" in bc and not (isinstance(bc["every_min"], int) and not isinstance(bc["every_min"], bool) and 1 <= bc["every_min"] <= 30):
        errs.append("background.every_min: 1..30")
    if not any(isinstance(pc, dict) and "local_workdir" in pc for pc in people.values()):
        errs.append("background: needs at least one person with local_workdir (the queue is read from their workdir on this machine)")


def bot_file_path(p):
    """A bot_token_file value as a path on this machine (`~/` is this user's home), or None when it is not a plain absolute path."""
    p = str(p)
    if p.startswith("~/") and safe_remote(p):
        p = os.path.expanduser(p)
    return os.path.normpath(p) if _abs_ok(p) else None


def _under(p, root):
    root = os.path.normpath(str(root)).rstrip("/")
    return bool(root) and (p == root or p.startswith(root + "/"))


def validate_bot_files(people, errs, state_dir):
    """people.<stack>.bot_token_file (WORKERS.md section 12): the stack's bot token for the send-only route, in its own file on this
    machine. Needs local_workdir and a bot_api; never inside a person's space (the folder that holds their workdir and persist, which
    the stacks see), their persist or hub folder, the worker's state (its containers mount parts of it), nor inside the worker's own
    code; one file per stack. Paths are compared as given and with links resolved."""
    def revista_of(pc):
        jobs = pc.get("jobs") if isinstance(pc.get("jobs"), dict) else {}
        return jobs.get("revista") if isinstance(jobs.get("revista"), dict) else {}

    def forms(p):
        return {os.path.normpath(p), os.path.realpath(p)}
    seen, spaces = {}, []
    for pc in people.values():
        if isinstance(pc, dict) and isinstance(pc.get("local_workdir"), str):
            lw = pc["local_workdir"].rstrip("/")
            rv = revista_of(pc)
            spaces += [lw, os.path.dirname(lw), pc.get("local_persist") or rv.get("local_persist") or os.path.join(os.path.dirname(lw), "persist"),
                       rv.get("local_hub")]
    spaces.append(os.path.expanduser(str(state_dir)))
    spaces = {f for sp in spaces if isinstance(sp, str) and _abs_ok(sp) for f in forms(sp)}
    code = forms(os.path.dirname(os.path.dirname(HERE)))
    for s, pc in people.items():
        if not isinstance(pc, dict) or "bot_token_file" not in pc:
            continue
        where = f"people.{s}.bot_token_file"
        if "local_workdir" not in pc or not (pc.get("bot_api") or revista_of(pc).get("bot_api")):
            errs.append(f"{where}: needs local_workdir and a bot_api (the agenda runner's send-only route)")
        p = bot_file_path(pc["bot_token_file"])
        if p is None:
            errs.append(f"{where}: an absolute path on this machine, or ~/... (letters, digits, . _ - /, no '..')")
            continue
        mine = forms(p)
        if any(_under(f, sp) for f in mine for sp in spaces):
            errs.append(f"{where}: not inside a person's space, persist or hub folder, nor the worker's state (stacks or the worker's "
                        f"containers can read those)")
        if any(_under(f, c) for f in mine for c in code):
            errs.append(f"{where}: not inside the worker's code or the repo checkout")
        other = next((seen[f] for f in mine if f in seen), None)
        if other:
            errs.append(f"{where}: the same file as people.{other}.bot_token_file (one file per bot)")
        for f in mine:
            seen.setdefault(f, s)


def _abs_ok(p):
    p = str(p)
    return p.startswith("/") and safe_remote(p) and p.rstrip("/") not in ("", "/")


def validate_revista(jc, pc, where, errs):
    _keys(jc, ("job", "local_persist", "local_hub", "local_gateways", "local_stack_env", "bot_api", "timezone", "cloud_order",
               "model_timeout_s"), where, errs)
    if "local_workdir" not in pc:
        errs.append(f"{where}: the revista runs in local data mode only (local_workdir, WORKERS.md 2b)")
    if not re.match(r"^[A-Za-z0-9._-]{1,64}$", str(jc.get("job", "revista"))):
        errs.append(f"{where}.job: the Hermes cron job's name")
    if not _abs_ok(jc.get("local_hub", "")):
        errs.append(f"{where}.local_hub: required, the absolute path of the person's hub folder on this machine (<hubdata>/people/<stack>)")
    for k in ("local_persist", "local_gateways", "local_stack_env"):
        if k in jc and not _abs_ok(jc[k]):
            errs.append(f"{where}.{k}: an absolute path on this machine (letters, digits, . _ - /, no '..')")
    if "bot_api" in jc and not BOT_API_RE.match(str(jc["bot_api"])):
        errs.append(f"{where}.bot_api: the Bot API server's base URL, like http://<host>:<port> (no path, no token)")
    if "timezone" in jc:
        try:
            import zoneinfo
            zoneinfo.ZoneInfo(str(jc["timezone"]))
        except Exception:
            errs.append(f"{where}.timezone: not a zone this machine knows")
    co = jc.get("cloud_order", [])
    if not (isinstance(co, list) and all(isinstance(x, str) and len(x) <= 80 for x in co)):
        errs.append(f"{where}.cloud_order: a list of router.py CLOUD names")
    if "model_timeout_s" in jc and not (isinstance(jc["model_timeout_s"], int) and 10 <= jc["model_timeout_s"] <= 900):
        errs.append(f"{where}.model_timeout_s: 10..900 seconds")


def safe_remote(p):
    p = str(p)
    return bool(re.match(r"^[A-Za-z0-9._/~-]{1,300}$", p)) and ".." not in p.split("/") and not p.startswith("-")


def load_config(path=None):
    path = path or config_path()
    try:
        cfg = json.load(open(path))
    except (OSError, ValueError) as e:
        raise ConfigError(f"cannot read {path}: {type(e).__name__}")
    errs = validate(cfg)
    if errs:
        raise ConfigError("bad config " + path + ":\n  " + "\n  ".join(errs))
    cfg.setdefault("image", "aibridge-hermes-agent:latest")
    cfg.setdefault("host_image", cfg["image"])
    cfg.setdefault("apply", "docker")
    cfg.setdefault("remote_inbox", "aibridge/worker-inbox")
    cfg.setdefault("sync_every_min", 2)
    cfg.setdefault("agenda_every_min", 1)
    if "background" in cfg:
        cfg["background"].setdefault("user", "bridge")
        cfg["background"].setdefault("port", 22)
        cfg["background"].setdefault("every_min", 1)
    cfg["state_dir"] = os.path.expanduser(cfg.get("state_dir") or "~/.local/share/aibridge-workers")
    for t, tc in cfg["types"].items():
        for k, v in DEFAULTS[t].items():
            tc.setdefault(k, v)
    for s, pc in cfg["people"].items():
        pc.setdefault("jobs", {})
        if "local_workdir" not in pc:
            pc.setdefault("remote_workdir", f"aibridge/stacks/{s}/workdir")
    return cfg


# ---------------------------------------------------------------- tracing
def token(x):
    return re.sub(r"[^a-z0-9_-]", "_", str(x).lower())[:64] or "_"


def emit(cfg, jtype, event, **data):
    """One event: a line in <state_dir>/events.jsonl and, when the bus is on, ev.worker.<type>.<event> on the bus. data: ids, counts,
    durations, short enums; anything else is dropped here (a value is never free text)."""
    clean = {}
    for k, v in data.items():
        if isinstance(v, bool) or isinstance(v, int) or (isinstance(v, float) and v == v):
            clean[k] = round(v, 1) if isinstance(v, float) else v
        elif isinstance(v, str) and re.match(r"^[a-z0-9_.:-]{1,64}$", v):
            clean[k] = v
    subject = f"ev.worker.{token(jtype)}.{token(event)}"
    rec = {"ts": round(time.time(), 3), "subject": subject, "data": clean}
    try:
        os.makedirs(cfg["state_dir"], mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(cfg["state_dir"], "events.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")
    except OSError:
        pass
    if BUS_ON:
        try:
            # synchronous: this is a short-lived command, a queued event would die with it
            bus.send(subject, dict(clean, pub_ts=rec["ts"]), f"{clean.get('run') or clean.get('stack', '-')}-{token(event)}-{int(rec['ts'] * 1000)}")
        except Exception:
            pass
    return rec


# ---------------------------------------------------------------- ssh / rsync
def ssh(cfg, command, input=None, timeout=120):
    return subprocess.run(["ssh", *SSH_OPTS, cfg["host"], command], input=input, capture_output=True, timeout=timeout)


def host_awake(cfg):
    """Can the Docker host be reached now (ops/project_publish.py host_awake)? It suspends itself when nobody uses it: asleep is
    "later", never a failure, and this never wakes it."""
    try:
        return ssh(cfg, "true", timeout=30).returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


def rsync(*args, timeout=3600):
    """rsync -a over the same BatchMode ssh; returns (exit code, files transferred, stderr tail). Never --delete towards the host."""
    cmd = ["rsync", "-a", "--stats", "-e", "ssh " + " ".join(SSH_OPTS), *args]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, 0, "timeout"
    m = re.search(r"Number of regular files transferred: ([\d,.]+)", r.stdout)
    return r.returncode, int(re.sub(r"[,.]", "", m.group(1))) if m else 0, r.stderr.strip()[-1000:]


def remote_abs(p):
    """A remote path as the remote shell should see it: relative paths (and "~/...") are under the aibridge user's home."""
    if p == "~" or p.startswith("~/"):
        p = p[2:]
    return shlex.quote(p) if p.startswith("/") else '"$HOME"/' + shlex.quote(p)


# ---------------------------------------------------------------- one job of one person
def space_user(path):
    """"10001:<gid>" when the person's space at `path` belongs to an unprivileged agent with a shared group (shared mode: the folder
    is AGENT_UID's, setgid, group not root), else None: a root stack, where the containers stay root as before. Read from the folder
    itself, so the worker follows `ops/stack_nonroot.sh on|off` with no config change."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if st.st_uid == AGENT_UID and st.st_mode & stat.S_ISGID and st.st_gid != 0:
        return f"{AGENT_UID}:{st.st_gid}"
    return None


def job_user(path):
    """space_user(), and never root for a folder that is the agent's: it owns the folder, so it can drop setgid (or change the group)
    itself, and the next job would run as root. Such a folder is written as the agent with the folder's group. Used for every container
    that runs a job; the file one-shots (module_call: this repo's own code) keep space_user()."""
    user = space_user(path)
    if user:
        return user
    try:
        st = os.stat(path)
    except OSError:
        return None
    return f"{AGENT_UID}:{st.st_gid or AGENT_UID}" if st.st_uid == AGENT_UID else None


def drop_unless_regular(path):
    """Before rsync writes ONE file here: whatever else holds that name goes (rsync writes INTO a link that points at a folder)."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return
    if stat.S_ISDIR(mode):
        shutil.rmtree(path)
    elif not stat.S_ISREG(mode):
        os.unlink(path)


def drop_links(root):
    """Remove every link and special file under a local copy (a job container writes there) before a pull: rsync must find none to
    write through. What the host has comes back with the pull. Also gives this user back its access (safefs.tidy). OSError when some
    of it cannot be done."""
    safefs.tidy(root, unlink_others=True)


def in_group(gid):
    return gid == os.getegid() or gid in os.getgroups()


def as_space(user, caps):
    """The docker flags for who a container runs as: the space's agent (no capabilities: a non-root process has none anyway) or root
    with `caps`."""
    if user:
        return ["--user", user]
    out = []
    for c in caps:
        out += ["--cap-add", c]
    return out


def space_entry(user, image, entry, args):
    """--entrypoint ... image args, with umask SPACE_UMASK first when the container runs as the space's agent (docker has no umask flag)."""
    if not user:
        return ["--entrypoint", entry, image, *args]
    return ["--entrypoint", "/bin/sh", image, "-c", f'umask {SPACE_UMASK}; exec "$@"', "sh", entry, *args]


class Job:
    kind = None

    def __init__(self, cfg, stack):
        self.cfg, self.stack = cfg, stack
        self.tc = cfg["types"][self.kind]
        self.pc = cfg["people"][stack]
        self.jc = self.pc["jobs"][self.kind]
        self.base = os.path.join(cfg["state_dir"], stack, self.kind)
        self.copy = os.path.join(self.base, "copy")
        self.outgoing = os.path.join(self.base, "outgoing")
        self.lwd = self.pc["local_workdir"].rstrip("/") if "local_workdir" in self.pc else None   # local data mode
        self.wd = self.lwd or self.pc["remote_workdir"].rstrip("/")
        self.inbox = f"{cfg['remote_inbox'].rstrip('/')}/{stack}/{self.kind}"
        self.run_id = f"{self.kind}-{stack}-{int(time.time())}"
        self.events = []        # (event, reason) of this run: the agenda runner reads its outcome from them
        self.agenda = None      # a run of an agenda entry: {"id", "label", "hm", "lang"} for the 🕖 Scheduled header
        self.user = None        # local data in an unprivileged space: "10001:<gid>", the containers run as the person's agent (space_user)
        for d in (self.base, self.copy, self.outgoing):
            os.makedirs(d, mode=0o700, exist_ok=True)

    # --- meta and lock
    def meta(self):
        try:
            return json.load(open(os.path.join(self.base, "meta.json")))
        except (OSError, ValueError):
            return {}

    def save_meta(self, **kw):
        m = self.meta()
        m.update(kw)
        tmp = os.path.join(self.base, "meta.json.tmp")
        with open(tmp, "w") as f:
            json.dump(m, f)
        os.replace(tmp, os.path.join(self.base, "meta.json"))

    def lock(self):
        f = open(os.path.join(self.base, ".lock"), "a")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            f.close()
            return None

    def ev(self, event, **data):
        self.events.append((event, data.get("reason")))
        return emit(self.cfg, self.kind, event, stack=self.stack, run=token(self.run_id), **data)

    def has_copy(self):
        return bool(self.meta().get("last_pull"))

    def refused(self, reason, count=1):
        """A link (or a special file) where a file of the person's was wanted: not followed, and said."""
        self.ev("refused", reason=reason, count=count)

    def folders(self):
        """Local data: what of the workdir the job works on (a link there that leaves the workdir refuses the run)."""
        return []

    def container_name(self):
        return f"aibridge-worker-{self.kind}-{self.stack}"

    def drop_leftover(self):
        """A leftover container of a crashed run of ours goes before the copy is touched or the next one starts."""
        try:
            subprocess.run(["docker", "rm", "-f", self.container_name()], capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass

    # --- the Docker host's side of a pull (collect.py)
    def staging(self):
        """Where this job's pull is staged on the Docker host: inside the worker's own inbox, never in a person's folder."""
        return f"{self.cfg['remote_inbox'].rstrip('/')}/.collect/{self.stack}/{self.kind}"

    def collect(self, items, skip=()):
        """collect.py on the Docker host: these items of the workdir into staging() (no items: staging() is removed).
        -> ({"refused": [...]}, 0) or (None, exit code)."""
        cmd = " ".join(["python3 -I -B -", remote_abs(self.wd), remote_abs(self.staging()),
                        *(shlex.quote("--skip=" + p) for p in skip), "--", *(shlex.quote(i) for i in items)])
        try:
            r = ssh(self.cfg, cmd, input=safefs.bundle(os.path.join(HERE, "collect.py")), timeout=3600)
            got = json.loads(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1]) if r.returncode == 0 else None
        except (subprocess.SubprocessError, OSError, ValueError, IndexError):
            return None, -1
        return (got, 0) if isinstance(got, dict) and isinstance(got.get("refused"), list) else (None, r.returncode or -1)

    # --- the parts each type fills in
    def pull(self):
        """Refresh the local copy. True = fresh, False = failed (a run may use the last copy), None = do not run at all."""
        raise NotImplementedError

    def container(self):
        """(mounts [(host, container, ro)], env {k: v})."""
        raise NotImplementedError

    def before_run(self):
        pass

    def prepare_space(self):
        """Local data in an unprivileged space: what the agent-uid container needs from this side. None = ready, else a failure reason."""
        return None

    def after_run(self, stdout):
        pass

    def apply_args(self):
        raise NotImplementedError

    def job_written(self):
        """The folders of this runner that the job container writes."""
        return []

    def reclaim(self):
        """Before and after a run: this user can again read what is in the folders the job writes, whatever modes the job or the
        host left there. What cannot be fixed is refused later, file by file."""
        for d in self.job_written():
            try:
                safefs.tidy(d)
            except OSError:
                pass

    def clear_copy(self, root):
        """drop_links before a pull. False: it could not be done, so nothing is pulled into this copy (the run that may follow on it
        gives the files back to this user)."""
        try:
            drop_links(root)
        except OSError:
            self.ev("failed", reason="copy_unusable", rc=0)
            return False
        return True

    def collect_failed(self, rc):
        self.ev("failed", reason="pull_too_big" if rc == 3 else "pull", rc=rc)

    def waiting(self):
        """Files waiting in outgoing/ (or in the host inbox, not applied yet)."""
        n = sum(len(f) for _, _, f in os.walk(self.outgoing))
        return n + (1 if self.meta().get("inbox_dirty") else 0)

    # --- the container
    def docker_cmd(self, name):
        mounts, env = self.container()
        cmd = ["docker", "run", "--rm", "--name", name, "--restart=no", "--network", "bridge",
               "--memory", self.tc["memory"], "--memory-swap", self.tc["memory"], "--cpus", str(self.tc["cpus"]),
               "--pids-limit", str(self.tc["pids"]), "--security-opt", "no-new-privileges", "--cap-drop", "ALL"]
        cmd += as_space(self.user, CAPS)
        cmd += ["-w", "/"]      # not the image's WORKDIR, /workdir: the person's folder (a yt-dlp.conf there would be read from the cwd)
        cmd += ["--label", f"aibridge.worker={self.kind}"]
        for src, dst, ro in mounts:
            cmd += ["-v", f"{src}:{dst}" + (":ro" if ro else "")]
        for k, v in sorted(env.items()):
            cmd += ["-e", f"{k}={v}"]
        if self.user:
            # an unprivileged space: the job runs as the person's agent (the image's /root and scripts are that uid's), umask 007: what it writes
            # is the agent's, shared with the space's group, exactly as if the agent had run its own cron
            return cmd + ["--entrypoint", "/bin/sh", self.cfg["image"], "-c", f'umask {SPACE_UMASK}; exec python3 "$1"', "worker",
                          SCRIPTS[self.kind]]
        # the files the job wrote go back to this user (the scripts need root: they live in /root/.hermes/scripts)
        # local data: the real folders, left to the stack's owner (no chown); a copy: given to this user
        owner = "" if self.lwd else f"{os.getuid()}:{os.getgid()}"
        cmd += ["--entrypoint", "/bin/sh", self.cfg["image"], "-c",
                'python3 "$1"; rc=$?; [ -z "$2" ] || chown -R "$2" /workdir 2>/dev/null; exit $rc', "worker", SCRIPTS[self.kind], owner]
        return cmd

    def run_container(self):
        """Returns (result, rc, stdout). result: ok | exit | timeout | docker."""
        name = self.container_name()
        log_path = os.path.join(self.base, "last-run.log")
        self.drop_leftover()
        try:
            p = subprocess.Popen(self.docker_cmd(name), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace")
        except (OSError, subprocess.SubprocessError):
            return "docker", -1, ""
        try:
            out, err = p.communicate(timeout=self.tc["timeout_s"])
            result = "ok" if p.returncode == 0 else "docker" if p.returncode in (125, 126, 127) else "exit"
        except subprocess.TimeoutExpired:
            try:
                subprocess.run(["docker", "kill", name], capture_output=True, timeout=60)
            except (OSError, subprocess.SubprocessError):
                pass
            try:
                out, err = p.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                p.kill()
                out, err = p.communicate()
            result = "timeout"
        try:   # the operator's local log of the last run (this machine only, mode 600): never an event, never pushed
            fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {self.run_id} result={result} rc={p.returncode}\n--- stdout\n{out[-20000:]}\n--- stderr\n{err[-20000:]}\n")
        except OSError:
            pass
        return result, p.returncode, out or ""

    # --- the whole run
    def run(self):
        lk = self.lock()
        if lk is None:
            self.ev("skipped", reason="busy")
            return 0
        with lk:
            t0 = time.time()
            if self.lwd:
                if not os.path.isdir(self.lwd):
                    self.ev("failed", reason="local_missing", rc=0)
                    return 1
                self.user = job_user(self.lwd)
                if any(safefs.leaves(self.lwd, d, "/workdir") for d in self.folders()):
                    self.ev("failed", reason="linked_outside", rc=0)
                    return 1
                why = self.prepare_space() if self.user else None
                if why:
                    self.ev("failed", reason=why, rc=0)
                    return 1
                self.save_meta(last_pull=int(t0))   # the data is here: always "fresh"
            elif host_awake(self.cfg):
                self.drop_leftover()
                ok = self.pull()
                if ok is None:
                    return 1
                if not ok and not self.has_copy():
                    self.ev("skipped", reason="nothing_to_run")
                    return 0
            else:
                self.ev("skipped_host_asleep", has_copy=self.has_copy(), waiting=self.waiting(), step="pull")
                if not self.has_copy():
                    return 0
            m = self.meta()
            self.ev("started", copy_age_s=int(t0 - m.get("last_pull", t0)))
            self.reclaim()
            self.before_run()
            t1 = time.time()
            result, rc, out = self.run_container()
            self.reclaim()
            produced = self.after_run(out)
            secs = round(time.time() - t1, 1)
            self.save_meta(last_run={"ts": int(t1), "result": result, "rc": rc, "secs": secs})
            if result == "ok":
                self.ev("done", secs=secs, rc=rc, **produced)
            else:
                self.ev("failed", reason=result, rc=rc if isinstance(rc, int) else -1, secs=secs, **produced)
            if self.waiting():
                if self.lwd or host_awake(self.cfg):
                    self.push()
                else:
                    self.ev("skipped_host_asleep", has_copy=True, waiting=self.waiting(), step="push")
            return 0 if result == "ok" else 1

    def sync(self):
        """Push what waits, if anything and if the host is awake. Quiet: an asleep host is not an event here (every few minutes)."""
        if not self.waiting():
            return 0
        lk = self.lock()
        if lk is None:
            return 0
        with lk:
            if not self.lwd and not host_awake(self.cfg):
                return 0
            return self.push()

    def push(self):
        """outgoing/ -> the worker's inbox on the host (rsync, sent files leave outgoing/), then apply.py there."""
        t0 = time.time()
        sent = 0
        if self.lwd:
            return self.apply_local(t0)
        if any(f for _, _, f in os.walk(self.outgoing)):
            r = ssh(self.cfg, "mkdir -p " + remote_abs(self.inbox))
            if r.returncode != 0:
                self.ev("failed", reason="push_inbox", rc=r.returncode)
                return 1
            self.save_meta(inbox_dirty=True)
            rc, sent, _ = rsync("--remove-source-files", "--no-links", "--no-D", self.outgoing + "/", f"{self.cfg['host']}:{self.inbox}/")
            prune_empty(self.outgoing)
            if rc != 0:
                self.ev("failed", reason="push_rsync", rc=rc)
                return 1
        try:
            r = ssh(self.cfg, self.apply_command(), input=safefs.bundle(os.path.join(HERE, "apply.py")), timeout=600)
        except (subprocess.SubprocessError, OSError):
            self.ev("failed", reason="push_apply", rc=-1)
            return 1
        try:
            counts = json.loads(r.stdout.decode().strip().splitlines()[-1])
        except (ValueError, IndexError):
            counts = {}
        counts = {k: v for k, v in counts.items() if isinstance(v, int)}
        if r.returncode != 0:
            self.ev("failed", reason="push_apply", rc=r.returncode, **counts)
            return 1
        self.save_meta(inbox_dirty=False, last_push=int(time.time()))
        self.ev("pushed", files=sent, secs=round(time.time() - t0, 1), **counts)
        return 0

    def apply_local(self, t0):
        """Local data: apply.py here, outgoing/ as its inbox, the real workdir as the target (same rules as on the Docker host)."""
        args = ["--type", self.kind] + self.apply_args()
        if self.cfg["apply"] == "direct":
            cmd = [sys.executable, os.path.join(HERE, "apply.py"), *args, "--inbox", self.outgoing, "--workdir", self.lwd]
            stdin = None
        else:
            cmd = ["docker", "run", "--rm", "-i", "--restart=no", "--network", "none", "--memory", "256m", "--pids-limit", "64",
                   "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "-w", "/"]   # not the image's WORKDIR
            for c in APPLY_CAPS:
                cmd += ["--cap-add", c]
            cmd += ["-v", f"{self.lwd}:/workdir", "-v", f"{self.outgoing}:/inbox", "--entrypoint", "python3", self.cfg["host_image"],
                    "-I", "-B", "-", *args, "--inbox", "/inbox", "--workdir", "/workdir"]
            stdin = safefs.bundle(os.path.join(HERE, "apply.py"))
        try:
            r = subprocess.run(cmd, input=stdin, capture_output=True, timeout=600)
        except (subprocess.SubprocessError, OSError):
            self.ev("failed", reason="push_apply", rc=-1)
            return 1
        try:
            counts = json.loads(r.stdout.decode().strip().splitlines()[-1])
        except (ValueError, IndexError):
            counts = {}
        counts = {k: v for k, v in counts.items() if isinstance(v, int)}
        prune_empty(self.outgoing)
        if r.returncode != 0:
            self.ev("failed", reason="push_apply", rc=r.returncode, **counts)
            return 1
        self.save_meta(inbox_dirty=False, last_push=int(time.time()))
        self.ev("pushed", files=0, secs=round(time.time() - t0, 1), **counts)
        return 0

    def apply_command(self):
        args = ["--type", self.kind] + self.apply_args()
        if self.cfg["apply"] == "direct":
            return " ".join(["python3", "-I", "-B", "-", *args, "--inbox", remote_abs(self.inbox), "--workdir", remote_abs(self.wd)])
        cmd = ["docker", "run", "--rm", "-i", "--restart=no", "--network", "none", "--memory", "256m", "--pids-limit", "64",
               "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "-w", "/"]
        for c in APPLY_CAPS:
            cmd += ["--cap-add", c]
        cmd += ["-v", f"{remote_abs(self.wd)}:/workdir", "-v", f"{remote_abs(self.inbox)}:/inbox",
                "--entrypoint", "python3", shlex.quote(self.cfg["host_image"]), "-I", "-B", "-", *args, "--inbox", "/inbox", "--workdir", "/workdir"]
        return " ".join(cmd)


def prune_empty(root):
    for d, _, _ in os.walk(root, topdown=False):
        if d != root:
            try:
                os.rmdir(d)
            except OSError:
                pass


def stamp():
    return time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + f".{int(time.time() * 1000) % 1000:03d}Z"


# ---------------------------------------------------------------- subs
class SubsJob(Job):
    """The subtitles of the person's registered channels. Local copy: copy/ = their /workdir/descargas, but only channels.json, the
    registered channel folders and the shared pause file; nothing else of their downloads. Local data: the workdir itself is mounted."""
    kind = "subs"

    def __init__(self, cfg, stack):
        super().__init__(cfg, stack)
        self.sdir = self.jc.get("subs_dir", "descargas")

    def folders(self):
        return [self.sdir]

    def channels(self):
        try:
            reg = json.loads(safefs.read(self.copy, "channels.json"))     # the job container writes copy/
        except (OSError, ValueError):
            return []
        return sorted(n for n in reg if isinstance(n, str) and SAFE_NAME.match(n)) if isinstance(reg, dict) else []

    def state_filters(self, names):
        f = ["--include=/.subs-cooldown"]
        for n in names:
            f += [f"--include=/{n}/"] + [f"--include=/{n}/{s}" for s in SUBS_STATE]
        return f + ["--exclude=*"]

    def pull(self):
        try:
            return self._pull()
        finally:
            self.collect([])          # the staged copy on the host does not stay

    def _pull(self):
        t0 = time.time()
        host = self.cfg["host"]
        sdir = self.sdir
        staged = f"{self.staging()}/{sdir}"
        # 1. the registry is the person's: the host's copy wins
        got, rc = self.collect([f"{sdir}/channels.json"])
        if got is None:
            self.collect_failed(rc)
            return False
        if got["refused"]:           # channels.json, or the subtitles folder itself, is a link
            self.ev("failed", reason="linked_folder", rc=0)
            return None
        if not self.clear_copy(self.copy):
            return self.has_copy()
        registry = os.path.join(self.copy, "channels.json")
        drop_unless_regular(registry)
        rc, n1, err = rsync(f"{host}:{staged}/channels.json", registry)
        if rc != 0:
            self.ev("failed", reason="pull_no_channels" if "No such file" in err else "pull", rc=rc)
            return False
        names = self.channels()
        got, rc = self.collect([f"{sdir}/channels.json", f"{sdir}/.subs-cooldown", *(f"{sdir}/{n}/" for n in names)], SUBS_TRANSIENT)
        if got is None:
            self.collect_failed(rc)
            return self.has_copy()
        if got["refused"]:
            self.refused("linked_folder", len(got["refused"]))
        # 2. what the host has and the worker does not (new channels, subtitles fetched there by hand): never over the worker's files
        filt = [f"--exclude={x}" for x in SUBS_TRANSIENT] + [f"--include=/{n}/***" for n in names] + ["--exclude=*"]
        rc2, n2, _ = rsync("--ignore-existing", *filt, f"{host}:{staged}/", self.copy + "/")
        # 3. the shared scan state and the pause: the newer copy wins
        rc3, n3, _ = rsync("--update", *self.state_filters(names), f"{host}:{staged}/", self.copy + "/")
        if rc2 not in (0, 24) or rc3 not in (0, 24):
            self.ev("failed", reason="pull", rc=rc2 or rc3)
            return self.has_copy()
        self.save_meta(last_pull=int(time.time()))
        self.ev("pulled", files=n1 + n2 + n3, channels=len(names), secs=round(time.time() - t0, 1))
        return True

    def container(self):
        if self.lwd:
            # The workdir itself (nothing in it can redirect this mount): links inside resolve in the container. .worker-jobs is then
            # visible and names this round as an always-on worker's, so the script is told to look elsewhere.
            env = {"SUBS_PARENT": f"/workdir/{self.sdir}", "WORKER_JOBS_FILE": "/worker/no-worker-jobs"}
            mounts = [(self.lwd, "/workdir", False)]
        else:
            env = {"SUBS_PARENT": "/workdir/descargas"}
            mounts = [(self.copy, "/workdir/descargas", False)]
        lang = (self.agenda or {}).get("lang") or person_lang(self.cfg, self.stack)
        if lang:      # subs_new.py gets their language from here; a job's env wins
            env["AIBRIDGE_LANGS"] = lang
        env.update({k: str(v) for k, v in self.jc.get("env", {}).items()})
        return mounts, env

    def snapshot(self):
        """{path: mtime} of the regular files of the channel folders and the pause file of copy/, no link followed (the job wrote it)."""
        out = {}
        for n in self.channels():
            try:
                with safefs.folder(self.copy, n) as d:
                    for name in os.listdir(d):
                        st = os.lstat(f"{d}/{name}")
                        if stat.S_ISREG(st.st_mode):
                            out[f"{n}/{name}"] = st.st_mtime
            except safefs.Refused:
                self.refused("linked_folder")
            except OSError:
                pass
        try:
            st = safefs.lstat(self.copy, ".subs-cooldown")
            if st and stat.S_ISREG(st.st_mode):
                out[".subs-cooldown"] = st.st_mtime
        except OSError:
            pass
        return out

    def job_written(self):
        return [] if self.lwd else [self.copy]

    def keep(self, rel, kind, link=False):
        """copy/<rel> -> outgoing/<kind>/<rel>: a hard link for a new subtitle, else a snapshot (the next run may change the local one).
        A regular file of at most KEEP_MAX bytes only."""
        dst = os.path.join(self.outgoing, kind, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with safefs.held(self.copy, rel) as src:
            with os.fdopen(safefs.open_file(src, os.O_RDONLY), "rb") as f:
                st = os.fstat(f.fileno())
                if st.st_size > KEEP_MAX:
                    raise safefs.Refused(errno.EFBIG, "too big", os.path.basename(rel))
                if link:
                    try:
                        os.link(src, dst, follow_symlinks=False)
                        if os.path.samestat(os.fstat(f.fileno()), os.lstat(dst)):
                            return
                        os.unlink(dst)
                    except OSError:
                        pass
                safefs.write(dst, f)
                os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))

    def before_run(self):
        self._before = {} if self.lwd else self.snapshot()

    def after_run(self, stdout):
        """New subtitle files and changed scan state go to outgoing/; what the script printed becomes a notice file. Local data: the
        subtitles and the state are already in place, only the notice goes through apply.py."""
        after = {} if self.lwd else self.snapshot()
        new_srt = changed = 0
        for rel, mt in after.items():
            name = rel.rsplit("/", 1)[-1]
            try:
                if name.endswith(".srt") and rel not in self._before:
                    self.keep(rel, "srt", link=True)
                    new_srt += 1
                elif (name in SUBS_STATE or rel == ".subs-cooldown") and mt != self._before.get(rel):
                    self.keep(rel, "state")
                    changed += 1
            except OSError:
                self.refused("unsafe_output")     # that file stays behind, the others travel
        notices = 0
        if stdout.strip():
            d = os.path.join(self.outgoing, "notices")
            os.makedirs(d, exist_ok=True)
            # a run of the person's agenda says so in its first line (AGENDA.md 4.6): it was a schedule, not the bot in a chat
            head = revista_job.scheduled_header(self.agenda["label"], self.agenda["hm"], self.agenda["lang"]) if self.agenda else ""
            with open(os.path.join(d, f"subs-{stamp()}.txt"), "w", encoding="utf-8") as f:
                f.write(head + stdout.strip() + "\n")
            notices = 1
            self.ev("notice", count=1)
        return {"new_files": new_srt, "state_files": changed, "notices": notices}

    def apply_args(self):
        return ["--subs-dir", self.jc.get("subs_dir", "descargas")]


# ---------------------------------------------------------------- jobnight
class JobnightJob(Job):
    """The night job scan. Local copy: copy/jobfinder (the person's jobfinder without its outputs), copy/prefs.json (/workdir/.prefs.json),
    copy/hermes-config.yaml (only `timezone:`, from the config), copy/out/ (the early-alert lines). Local data: the workdir itself is
    mounted, with the zone file and copy/out/ beside it under /worker."""
    kind = "jobnight"

    def __init__(self, cfg, stack):
        super().__init__(cfg, stack)
        self.jdir = self.jc.get("jobfinder_dir", "jobfinder")
        self.local = os.path.join(self.copy, "jobfinder")
        self.data = os.path.join(self.local, "data")
        self.added = os.path.join(self.base, "pipeline-added.jsonl")

    def folders(self):
        return [self.jdir, f"{self.jdir}/data", ".prefs.json"]

    def pull(self):
        try:
            return self._pull()
        finally:
            self.collect([])          # the staged copy on the host does not stay

    def _pull(self):
        t0 = time.time()
        host = self.cfg["host"]
        staging = self.staging()
        staged = f"{staging}/{self.jdir}"
        got, rc = self.collect([".prefs.json", f"{self.jdir}/", f"{self.jdir}/data/"], JOB_SKIP)     # data/ again: refused if a link
        if got is None:
            self.collect_failed(rc)
            return self.has_copy()
        if {f"{self.jdir}/", f"{self.jdir}/data/"} & set(got["refused"]):
            self.ev("failed", reason="linked_folder", rc=0)
            return None
        if got["refused"]:
            self.refused("unsafe_prefs")
        os.makedirs(self.local, exist_ok=True)
        if not self.clear_copy(self.local):
            return self.has_copy()
        prefs = os.path.join(self.copy, "prefs.json")
        drop_unless_regular(prefs)
        rc0, n0, err0 = rsync(f"{host}:{staging}/.prefs.json", prefs)
        if rc0 != 0 and "No such file" not in err0:
            self.ev("failed", reason="pull", rc=rc0)
            return self.has_copy()
        self.default_prefs()
        # 1. the person's jobfinder, the host's copy wins (code, portals, profile, tracker, pipeline); the worker's own files of data/
        #    are excluded, which also keeps --delete (local copy only) away from them
        excl = [f"--exclude=/{p}" for p in JOB_OWNED] + [f"--exclude={p}" for p in JOB_SKIP]
        rc1, n1, err1 = rsync("--delete", *excl, f"{host}:{staged}/", self.local + "/")
        if rc1 != 0:
            self.ev("failed", reason="pull_no_jobfinder" if "No such file" in err1 else "pull", rc=rc1)
            return self.has_copy()
        # 2. the worker's own history, seeded once from the host
        seed = ["--include=/data/"] + [f"--include=/{p}" for p in JOB_SEED] + ["--exclude=*"]
        rc2, n2, _ = rsync("--ignore-existing", *seed, f"{host}:{staged}/", self.local + "/")
        # 3. what the person's side marked as told (the summary is acknowledged on the host) and the night already scanned there
        inc = os.path.join(self.base, "incoming")
        shutil.rmtree(inc, ignore_errors=True)
        rc3, _, _ = rsync("--include=/data/", "--include=/data/.jobpush-state.json", "--exclude=*", f"{host}:{staged}/", inc + "/")
        if rc3 == 0:
            self.merge_state(inc)
        self.readd_pipeline()
        if os.path.islink(self.data):
            self.ev("failed", reason="linked_folder", rc=0)
            return None
        if not self.data_root_ok():
            self.ev("failed", reason="data_root_elsewhere", rc=0)
            return None
        self.save_meta(last_pull=int(time.time()))
        self.ev("pulled", files=n0 + n1 + n2, secs=round(time.time() - t0, 1))
        return rc2 in (0, 24)

    def default_prefs(self):
        """copy/prefs.json is mounted into the job: a regular file, "{}" when the person has none."""
        prefs = os.path.join(self.copy, "prefs.json")
        drop_unless_regular(prefs)
        if not os.path.lexists(prefs):
            with open(prefs, "x") as f:
                f.write("{}")
        return prefs

    def job_written(self):
        out = os.path.join(self.copy, "out")
        return [d for d in ([out] if self.lwd else [self.local, out]) if os.path.isdir(d) and not os.path.islink(d)]

    def data_root_ok(self):
        """A .career-ops-data marker that sends the data somewhere outside the jobfinder folder is not supported (only that folder is copied)."""
        try:
            v = safefs.read(self.local, ".career-ops-data", 4096).decode("utf-8", "replace").strip()
        except safefs.Refused:
            return False
        except OSError:
            return True
        return not v or (not v.startswith("/") and ".." not in v.split("/")) or v.rstrip("/") == "/workdir/" + self.jdir

    def merge_state(self, incoming):
        """From the host's data/.jobpush-state.json (pulled into the folder `incoming`) take only what the person's side writes (told
        lists, last message, the night it already scanned): the worker's counters and carry stay the worker's."""
        rel = "data/.jobpush-state.json"
        found = {}
        for who, root in (("host", incoming), ("mine", self.local)):
            try:
                found[who] = json.loads(safefs.read(root, rel))
            except safefs.Refused:
                self.refused("unsafe_state")
            except (OSError, ValueError):
                pass
        host, mine = found.get("host"), found.get("mine")
        if not isinstance(host, dict):
            return
        if not isinstance(mine, dict):
            mine = dict(host)
        else:
            # both files are the person's: a value of another type counts as missing
            told = lambda v: [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
            when = lambda v: v if isinstance(v, (int, float)) else 0
            for k in ("closing_told", "expired_told"):
                seen = list(dict.fromkeys(told(mine.get(k)) + told(host.get(k))))
                mine[k] = seen[-TOLD_KEEP:]
            mine["last_message"] = max(when(mine.get("last_message")), when(host.get("last_message")))
            if str(host.get("night_done") or "") > str(mine.get("night_done") or ""):
                mine["night_done"] = host["night_done"]
        try:
            with safefs.held(self.local, rel, create=0o777) as path:
                safefs.write(path, json.dumps(mine).encode())
        except OSError:
            self.refused("unsafe_state")

    def pipeline_lines(self):
        try:
            return safefs.read(self.local, "data/pipeline.md").decode("utf-8", "replace").splitlines()
        except safefs.Refused:
            self.refused("unsafe_pipeline")
            return []
        except OSError:
            return []

    def readd_pipeline(self):
        """The host's pipeline.md just replaced the local one. Offers the worker's scans added and the host never got (it is the
        person's file: nothing goes back) are added again to the LOCAL copy, so a carried offer is still "in the pipeline" for jobpush."""
        now = time.time()
        rows = []
        try:
            for line in open(self.added, encoding="utf-8"):
                r = json.loads(line)
                if now - r["ts"] < ADDED_KEEP_DAYS * 86400:
                    rows.append(r)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        have = set()
        for line in self.pipeline_lines():
            have.update(URL_RE.findall(line))
        extra = [r["line"] for r in rows if not set(URL_RE.findall(r["line"])) & have]
        if extra:
            try:
                with safefs.held(self.local, "data/pipeline.md") as path:
                    fd = safefs.open_file(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o666)
                    with os.fdopen(fd, "a", encoding="utf-8") as f:
                        f.write("\n".join(extra) + "\n")
            except OSError:
                self.refused("unsafe_pipeline")
        self._write_added(rows)

    def _write_added(self, rows):
        fd = os.open(self.added, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    def prepare_space(self):
        """The early-alert folder (copy/out, this user's) is written by the agent-uid container: it becomes this user's with the space's
        group, setgid, group rwx, so the container can write there and this user can take the lines (os.replace) afterwards. This user
        must be in the space's group (the shared group: the host's writers are in it by design)."""
        gid = int(self.user.split(":")[1])
        if not in_group(gid):
            return "space_group"
        out = os.path.join(self.copy, "out")
        try:
            os.makedirs(out, exist_ok=True)
            os.chown(out, -1, gid)
            os.chmod(out, 0o2770)
        except OSError:
            return "space_group"
        return None

    def container(self):
        tz = os.path.join(self.copy, "hermes-config.yaml")
        with open(tz, "w") as f:
            f.write(f"timezone: {self.jc['timezone']}\n")
        os.chmod(tz, 0o644)   # read by the container, which may run as the space's agent, not this user
        out = os.path.join(self.copy, "out")
        os.makedirs(out, exist_ok=True)
        env = {"JOBPUSH_HERMES_CONFIG": "/worker/hermes-config.yaml",
               "GATEWAYS_CONFIG": "/worker/no-gateways.json",            # job_decide needs the person's key: off here
               "JOBPUSH_SHARED_STORE": "/worker/no-shared-store",
               "JOBPUSH_EARLY_SIGNALS": "/workdir/.worker-out/early-signals.jsonl"}
        lang = self.jc.get("lang") or self.pc.get("lang")
        if lang:      # below the person's own choice (jobpush.pick_lang); no gateways.json in this container
            env["JOBPUSH_LANG"] = lang
        if self.lwd:
            # The real jobfinder and prefs, in place, through the workdir itself: nothing in it can redirect this mount, and a link
            # inside resolves in the container. Nothing is mounted inside it (the engine would resolve that mount point here).
            env["JOBPUSH_EARLY_SIGNALS"] = "/worker/out/early-signals.jsonl"
            mounts = [(self.lwd, "/workdir", False), (tz, "/worker/hermes-config.yaml", True), (out, "/worker/out", False)]
        else:
            mounts = [(self.local, f"/workdir/{self.jdir}", False), (self.default_prefs(), "/workdir/.prefs.json", True),
                      (tz, "/worker/hermes-config.yaml", True), (out, "/workdir/.worker-out", False)]
        if self.jdir != "jobfinder":
            env["JOBPUSH_ROOT"] = f"/workdir/{self.jdir}"
        return mounts, env

    def before_run(self):
        self._before = set() if self.lwd else set(self.pipeline_lines())

    def after_run(self, stdout):
        """The night summary and the early-alert lines go to outgoing/ (each run its own file: apply.py merges them in order). Local
        data: jobpush already wrote the summary (merged under its own lock), its state and the pipeline in place; only the early-alert
        lines go through apply.py (known keys, appended)."""
        if self.lwd:
            signals = self.take_signals()
            # a link inside the workdir counts where the container saw it; one that leaves it counts as nothing
            at = safefs.resolve(self.lwd, f"{self.jdir}/data/.jobpush-pending.json", "/workdir")
            pending = 1 if at and safefs.is_file(self.lwd, at) else 0
            return {"pipeline_new": 0, "pending": pending, "signals": signals}
        new = [ln for ln in self.pipeline_lines() if ln not in self._before and URL_RE.search(ln)]
        if new:
            rows = []
            try:
                rows = [json.loads(x) for x in open(self.added, encoding="utf-8")]
            except (OSError, ValueError):
                pass
            self._write_added(rows + [{"ts": int(time.time()), "line": ln} for ln in new])
        pending = 0
        try:
            dest = os.path.join(self.outgoing, f"pending-{stamp()}.json")
            pending = int(safefs.take(self.local, "data/.jobpush-pending.json", dest))
        except OSError:
            self.refused("unsafe_pending")
        return {"pipeline_new": len(new), "pending": pending, "signals": self.take_signals()}

    def take_signals(self):
        """copy/out/early-signals.jsonl (the job wrote it) -> outgoing/. -> its lines."""
        dest = os.path.join(self.outgoing, f"signals-{stamp()}.jsonl")
        try:
            if not safefs.take(self.copy, "out/early-signals.jsonl", dest):
                return 0
            with open(dest, "rb") as f:        # in blocks: one endless line must not fill the memory
                return sum(block.count(b"\n") for block in iter(lambda: f.read(1 << 20), b""))
        except OSError:
            self.refused("unsafe_signals")
            return 0

    def apply_args(self):
        return ["--jobfinder-dir", self.jdir]


# ---------------------------------------------------------------- revista
def oncalendar_hm(cal):
    """(hour, minute) of a daily OnCalendar like "*-*-* 07:30:00 Zone", else None."""
    m = re.match(r"^\*-\*-\* (\d{1,2}):(\d{2})(?::\d{2})?(?: \S+)?$", str(cal).strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def cron_hm(expr):
    """(hour, minute) of a daily cron expression like "30 7 * * *", else None."""
    m = re.match(r"^(\d{1,2}) (\d{1,2}) \* \* \*$", str(expr).strip())
    return (int(m.group(2)), int(m.group(1))) if m else None


class RevistaJob(Job):
    """The morning magazine (WORKERS.md "The revista type"), local data only. It reads the person's space read-only (the job's prompt
    in persist/cron/jobs.json, the keys and the bot in persist/.env and auth.json), runs `hub revista` in a one-shot container without
    keys or network, writes the magazine with one model call, sends it through the stack's own bot, and CREATES
    <workdir>/revista/<date>.md (through apply.py, never over an existing file). Nothing else of the person's is written by this code;
    `hub revista` itself updates /workdir/.revista.json and .hub-read.json as it does in the stack."""
    kind = "revista"

    def __init__(self, cfg, stack):
        super().__init__(cfg, stack)
        self.job_name = self.jc.get("job", "revista")
        self.persist = (self.jc.get("local_persist") or os.path.join(os.path.dirname(self.lwd), "persist")).rstrip("/")
        self.hub = self.jc["local_hub"].rstrip("/")

    def apply_args(self):
        return []

    def today(self):
        import datetime
        tz = None
        if self.jc.get("timezone"):
            import zoneinfo
            tz = zoneinfo.ZoneInfo(self.jc["timezone"])
        return datetime.datetime.now(tz).strftime("%Y-%m-%d")

    def small_docker(self, name, mounts, caps, entry, args, stdin=False, user=None):
        """user: the space's agent ("10001:<gid>") for a container that writes into the person's space, else root with `caps`."""
        mem = self.tc["memory"]
        cmd = ["docker", "run", "--rm"] + (["-i"] if stdin else []) + [
            "--name", name, "--restart=no", "--network", "none", "--memory", mem, "--memory-swap", mem, "--cpus", str(self.tc["cpus"]),
            "--pids-limit", str(self.tc["pids"]), "--security-opt", "no-new-privileges", "--cap-drop", "ALL"]
        cmd += as_space(user, caps)
        cmd += ["--label", f"aibridge.worker={self.kind}"]
        for src, dst, ro in mounts:
            cmd += ["-v", f"{src}:{dst}" + (":ro" if ro else "")]
        return cmd + space_entry(user, self.cfg["image"], entry, args)

    def read_space(self, left):
        """The job, the keys and the bot, read-only (revista_job.READER). -> (dict or None, code)."""
        gw, senv = self.jc.get("local_gateways"), self.jc.get("local_stack_env")
        gw = gw if gw and os.path.isfile(gw) else None
        senv = senv if senv and os.path.isfile(senv) else None
        if self.cfg["apply"] == "direct":
            cmd = [sys.executable, "-I", "-B", "-", self.persist, self.lwd, self.job_name, gw or "-", senv or "-"]
        else:
            mounts = [(self.persist, "/p", True), (self.lwd, "/w", True)]
            mounts += [(gw, "/g/gateways.json", True)] if gw else []
            mounts += [(senv, "/s/env", True)] if senv else []
            name = f"aibridge-worker-revista-read-{self.stack}"
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)
            cmd = self.small_docker(name, mounts, ("DAC_OVERRIDE",), "python3",
                                    ["-I", "-B", "-", "/p", "/w", self.job_name, "/g/gateways.json" if gw else "-", "/s/env" if senv else "-"], stdin=True)
        return revista_job.run_reader(cmd, timeout=max(10, min(120, left)))

    def run_hub(self, left):
        """`hub revista` in the stacks' image: no keys, no network, the person's hub folder read-only at /hub and their workdir at
        /workdir (the hub client keeps its window there, .revista.json). -> (result, rc, text)."""
        name = f"aibridge-worker-revista-{self.stack}"
        # it writes /workdir/.revista.json and .hub-read.json: in an unprivileged space as the person's agent (space_user), else root as before
        cmd = self.small_docker(name, [(self.hub, "/hub", True), (self.lwd, "/workdir", False)], APPLY_CAPS, "python3",
                                ["/usr/local/bin/hub", "revista"], user=self.user)
        try:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)
            r = subprocess.run(cmd, capture_output=True, timeout=max(10, min(300, left)))
        except subprocess.TimeoutExpired:
            try:
                subprocess.run(["docker", "kill", name], capture_output=True, timeout=60)
            except (OSError, subprocess.SubprocessError):
                pass
            return "hub_timeout", -1, ""
        except (OSError, subprocess.SubprocessError):
            return "hub_docker", -1, ""
        if r.returncode in (125, 126, 127):
            return "hub_docker", r.returncode, ""
        out = r.stdout.decode("utf-8", "replace")
        if r.returncode != 0:   # its own plain messages ("not attached", "no feed yet") go to stderr: the model tells the person
            out = (out + "\n" + r.stderr.decode("utf-8", "replace")).strip()
        if not out.strip():
            return "hub_empty", r.returncode, ""
        return "ok", r.returncode, out[:60000]

    def save(self, day, text):
        """outgoing/revista/<day>.md -> <workdir>/revista/ through apply.py (a new name when that day's file exists)."""
        d = os.path.join(self.outgoing, "revista")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{day}.md"), "w", encoding="utf-8") as f:
            f.write(text.rstrip() + "\n")
        return self.apply_local(time.time())

    def header_parts(self, want):
        """(label, HH:MM, lang) of the 🕖 Scheduled line: the agenda entry's when this run is one, else the timer's."""
        if self.agenda:
            return self.agenda["label"], self.agenda["hm"], self.agenda["lang"]
        return self.jc.get("label") or self.job_name, f"{want[0]:02d}:{want[1]:02d}" if want else "", self.jc.get("lang") or person_lang(self.cfg, self.stack)

    def run(self):
        lk = self.lock()
        if lk is None:
            self.ev("skipped", reason="busy")
            return 0
        with lk:
            t0 = time.time()
            deadline = t0 + self.tc["timeout_s"]
            for path, why in ((self.lwd, "local_missing"), (self.persist, "persist_missing"), (self.hub, "hub_missing")):
                if not os.path.isdir(path):
                    self.ev("failed", reason=why, rc=0)
                    return 1
            self.user = job_user(self.lwd)
            day = self.today()
            if self.meta().get("last_sent_day") == day:
                self.ev("skipped", reason="already_sent")
                return 0
            space, code = self.read_space(deadline - time.time())
            if space is None:
                self.ev("failed", reason="read_" + code, rc=0)
                return 1
            job = space.get("job")
            if not job:
                self.ev("skipped", reason="no_job", jobs=int(space.get("jobs") or 0))
                return 0
            if not space.get("moved"):      # the stack still owns it (/workdir/.worker-jobs does not name it): no second magazine
                self.ev("skipped", reason="not_moved")
                return 0
            if not job.get("paused"):      # listed as moved but still on in the stack: its own cron would send one too
                self.ev("skipped", reason="job_active")
                return 0
            if not str(job.get("prompt") or "").strip():
                self.ev("failed", reason="no_prompt", rc=0)
                return 1
            if (space.get("gw") or {}).get("local_only"):
                self.ev("skipped", reason="local_only")   # submarine mode: nothing may go to a cloud model
                return 0
            tg = space.get("tg") or {}
            chats = revista_job.chats_of(tg.get("TELEGRAM_ALLOWED_USERS"))
            base = self.jc.get("bot_api", "")
            if not (tg.get("TELEGRAM_BOT_TOKEN") and base and chats):
                self.ev("failed", reason="no_bot", rc=0, token=bool(tg.get("TELEGRAM_BOT_TOKEN")), bot_api=bool(base), users=len(chats))
                return 1
            keys = space.get("keys") or {}
            if not any(keys.get(c[3]) for c in revista_job.CLOUD):
                self.ev("failed", reason="no_key", rc=0)
                return 1
            want, have = oncalendar_hm(self.tc["schedule"]), cron_hm(job.get("expr"))
            self.ev("started", copy_age_s=0, prompt_chars=len(job["prompt"]), keys=sum(1 for v in keys.values() if v),
                    schedule_differs=bool(not self.agenda and (want != have or not want)))
            result, hub_rc, digest = self.run_hub(deadline - time.time())
            if result != "ok":
                self.ev("failed", reason=result, rc=hub_rc, secs=round(time.time() - t0, 1))
                self.save_meta(last_run={"ts": int(t0), "result": result, "rc": hub_rc, "secs": round(time.time() - t0, 1)})
                return 1
            order = self.jc.get("cloud_order") or (space.get("gw") or {}).get("cloud_order") or []
            text, info = revista_job.call_model(keys, revista_job.SYSTEM.format(job=self.job_name),
                                                revista_job.user_message(job["prompt"], digest, hub_rc), deadline,
                                                per_call_s=self.jc.get("model_timeout_s", 180), cloud_order=order)
            stats = dict(hub_rc=hub_rc, digest_chars=len(digest), tries=info["tries"], model_secs=info["secs"],
                         last_code=(info["codes"] or ["none"])[-1])
            if not text:
                self.ev("failed", reason="model", rc=0, secs=round(time.time() - t0, 1), **stats)
                self.save_meta(last_run={"ts": int(t0), "result": "model", "rc": 0, "secs": round(time.time() - t0, 1)})
                return 1
            # A scheduled run says so in its first line (it must be clear a schedule did it, not the person's bot
            # in a chat): "🕖 Scheduled · revista 07:30". The saved copy keeps the plain text.
            # From the person's agenda: that entry's label, its due time and the person's language.
            label, hm, lang = self.header_parts(want)
            text_out = revista_job.scheduled_header(label, hm, lang) + text
            # Periodic news: no push by default; it waits for the person's daily digest inside their notice
            # hours, or for their next message, whichever comes first (avisos.py). Their `gateway notices push news ...` (or the
            # operator's people.<stack>.avisos.push) can make it a push again. A queue that cannot be written: sent now, as before.
            now = int(time.time())
            dec, qid = hold_notice(self.cfg, self.stack, "novedades", None, text, now, label=label, hm=hm, src=f"revista:{day}",
                                   lang=lang, tz=self.jc.get("timezone"))
            if qid:
                self.save(day, text)
                self.save_meta(last_sent_day=day)
                secs = round(time.time() - t0, 1)
                self.save_meta(last_run={"ts": int(t0), "result": "queued", "rc": 0, "secs": secs})
                stats.update(provider=info["provider"], answer_chars=len(text), queued=dec["state"],
                             held_s=(dec["at"] - now) if dec.get("at") else None)
                self.ev("done", secs=secs, rc=0, **stats)
                return 0
            sent, sfail, pieces = revista_job.send_telegram(base, tg["TELEGRAM_BOT_TOKEN"], chats, text_out)
            self.save(day, text)
            secs = round(time.time() - t0, 1)
            stats.update(provider=info["provider"], answer_chars=len(text), pieces=pieces, users=len(chats), sent=sent, send_failed=sfail)
            if sent:
                self.save_meta(last_sent_day=day)
            self.save_meta(last_run={"ts": int(t0), "result": "ok" if sent and not sfail else "send", "rc": 0, "secs": secs})
            if not sent or sfail:
                self.ev("failed", reason="send", rc=0, secs=secs, **stats)
                return 1
            self.ev("done", secs=secs, rc=0, **stats)
            return 0


JOBS = {"subs": SubsJob, "jobnight": JobnightJob, "revista": RevistaJob}


def people_with(cfg, jtype, only=None):
    return [s for s, pc in sorted(cfg["people"].items()) if jtype in pc["jobs"] and (only is None or s == only)]


# ---------------------------------------------------------------- the agenda runner (AGENDA.md, WORKERS.md section 11)
# The bot writes entries in the person's /workdir/.agenda.json (gateway agenda); `agenda-tick` (a timer every agenda_every_min) runs
# the due ones here, local data mode only, so nothing wakes the Docker host. An entry names a TYPE: subs, jobnight and revista run
# through the worker type of the same name, recordatorio sends its text through the stack's own bot. Everything a run sends or leaves
# starts with "🕖 Scheduled · <label> <HH:MM>", and the run is recorded in the person's work ledger as origin programado.
AGENDA_HERMES_JOB = {"subs": "subs-nuevos", "jobnight": "jobnight"}   # the stack's own cron that did this type before
LEDGER_KIND = {"subs": "subs"}                                        # trabajos --tipo; the rest is "other" (AGENDA.md section 1)
AGENDA_STATE_EVENT = {"listo": "done", "fallo": "failed", "omitido": "skipped",
                      "esperando_horario": "held", "resumen": "held", "proximo_mensaje": "held"}   # held: in the notice queue (avisos.py)
LATE_MARK_S = 5 * 60          # a reminder sent this late says "programado HH:MM · enviado HH:MM" (no reason: never machinery)
MAX_LATE_S = 24 * 3600        # past this a reminder is not sent: the bot finds a one-line note in the ledger on its next turn
SEND_CHECK_S = 30 * 60        # how often the runner checks it can deliver through each stack's bot (.agenda-send)
SEND_RECHECK_S = 5 * 60       # sooner while that check failed or could not be made
SEND_FAILS_NO_ROUTE = 2       # getMe failed this many checks in a row: no_route (one failure is a blip)
READ_EVERY_S = 10 * 60        # an agenda that did not change and has nothing due is read (heartbeat renewed) at least this often


def ops_alert(text):
    """One message to the operator's ops bot (notify.send: kept in its outbox and sent again when Telegram fails). Each call is one
    event (a reminder given up), not an open problem, so it is never left open in the alert list. Never to the person. Text: stack,
    entry id, counts and short reasons only."""
    if not (NOTIFY_ON and notify is not None):
        return False
    try:
        notify.send("⚠️ " + text)
        return True
    except Exception:
        return False


def agenda_ev(cfg, event, **data):
    return emit(cfg, "agenda", event, **data)


def oneshot(cfg, mounts, caps, args, stdin=False, image=None, user=None):
    """A small one-shot container of the stacks' image: python3 as root, no network, tight caps (as apply.py runs). user: a write into
    an unprivileged space runs as the person's agent ("10001:<gid>", space_user) with umask 007 and no capabilities instead.
    It starts in /, not in the image's WORKDIR (/workdir, the person's folder); a caller that runs `-` or `-c` also passes -I."""
    cmd = ["docker", "run", "--rm"] + (["-i"] if stdin else []) + [
        "--restart=no", "--network", "none", "--memory", "128m", "--memory-swap", "128m", "--pids-limit", "32",
        "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "-w", "/"]
    cmd += as_space(user, caps)
    cmd += ["--label", "aibridge.worker=agenda"]
    for src, dst, ro in mounts:
        cmd += ["-v", f"{src}:{dst}" + (":ro" if ro else "")]
    return cmd + space_entry(user, image or cfg["host_image"], "python3", args)


def _in_process(cfg, lwd, path, lock, write, create=False, reads=()):
    """A person's file in this process: `apply: direct`, or a read of a file this user can read (and every other file the operation
    reads, `reads`, when it exists), or a write of a file this user owns (a write here would give the file to this user; the stack's
    root keeps its own through the container). `create`: a missing file may be made here when the workdir is this user's."""
    if cfg["apply"] == "direct":
        return True
    if any(os.path.exists(p) and not os.access(p, os.R_OK) for p in reads):
        return False
    try:
        st = os.stat(path)
    except OSError as e:
        if not write:                     # missing: an empty read. A folder this user cannot enter (another user's 0700) is NOT missing:
            return isinstance(e, (FileNotFoundError, NotADirectoryError))      # the one-shot container reads it as its owner
        try:
            return create and os.stat(lwd).st_uid == os.getuid() and os.access(lwd, os.W_OK)
        except OSError:
            return False
    if not write:
        return os.access(path, os.R_OK)
    return st.st_uid == os.getuid() and os.access(lwd, os.W_OK) and (not os.path.exists(lock) or os.access(lock, os.W_OK))


def agenda_in_process(cfg, lwd, write):
    path, lock = agenda_file.paths(lwd)
    return _in_process(cfg, lwd, path, lock, write)    # no agenda: an empty read, and nothing to write (the bot creates it)


def module_call(cfg, lwd, mod, op, args, here):
    """Operation `op` of a file module (agenda_file, avisos) on the person's workdir -> its dict, or None when it could not run (never
    raises). `here`: run it in this process; else the module's source on stdin of a one-shot container as root (apply.py's caps)."""
    args = [str(a) for a in args]
    if here:
        try:
            return mod.run_op(op, lwd, args)
        except (OSError, ValueError, TypeError):
            return None
    # the lock, the heartbeat and the replaced agenda are written: in an unprivileged space as the person's agent, else root as before
    cmd = oneshot(cfg, [(lwd, "/workdir", False)], APPLY_CAPS, ["-I", "-B", "-", op, "/workdir", *args], stdin=True, user=space_user(lwd))
    try:
        source = safefs.bundle(mod.__file__) if mod is agenda_file else open(mod.__file__, "rb").read()   # it imports safefs
        r = subprocess.run(cmd, input=source, capture_output=True, timeout=120)
        out = json.loads(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1]) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
    return out if isinstance(out, dict) else None


def agenda_call(cfg, lwd, op, *args):
    """agenda_file's operation `op` on the person's agenda -> its dict, or None when it could not run (never raises)."""
    return module_call(cfg, lwd, agenda_file, op, args, agenda_in_process(cfg, lwd, op != "read"))


def avisos_call(cfg, lwd, op, *args):
    """avisos' operation `op` on the person's notice queue and settings -> its dict, or None when it could not run (never raises)."""
    path, lock = avisos._qpaths(lwd)
    write = op in ("put", "take", "finish", "digest")
    reads = [os.path.join(lwd, n) for n in (avisos.SETTINGS, avisos.BASE, ".prefs.json")]
    return module_call(cfg, lwd, avisos, op, args, _in_process(cfg, lwd, path, lock, write, create=True, reads=reads))


def agenda_active(entries, jtype):
    return any(agenda_file.valid(e) and e.get("type") == jtype and not e.get("paused") for e in entries)


def agenda_holds(cfg, stack, jtype):
    """Does the person's agenda have an active entry of this type? Then the type's fixed timer leaves the person alone."""
    pc = cfg["people"][stack]
    if "local_workdir" not in pc:
        return False
    snap = agenda_call(cfg, pc["local_workdir"].rstrip("/"), "read") or {}
    return agenda_active((snap.get("agenda") or {}).get("entries") or [], jtype)


def person_persist(pc):
    return (pc.get("local_persist") or (pc["jobs"].get("revista") or {}).get("local_persist")
            or os.path.join(os.path.dirname(pc["local_workdir"].rstrip("/")), "persist")).rstrip("/")


def person_bot_api(pc):
    return pc.get("bot_api") or (pc["jobs"].get("revista") or {}).get("bot_api") or ""


def person_tz(pc):
    """The person's zone for notice hours: people.<stack>.timezone, else the one their jobnight or revista job names; None = unknown."""
    for tz in (pc.get("timezone"), (pc["jobs"].get("jobnight") or {}).get("timezone"), (pc["jobs"].get("revista") or {}).get("timezone")):
        if avisos.zone_ok(tz):
            return tz
    return None


def person_base(pc, fallback_tz=None):
    """The operator's default notice settings for this stack (workers.json people.<stack>.avisos and the zone), as .avisos-base.json
    carries them to the stack side: both sides decide the same. `fallback_tz`: the zone the notice itself carries (an agenda entry's
    own, the stack's HERMES_TZ when it was made), used when workers.json names none; else the built-in default would decide, hours
    away from the stack side (which falls back to HERMES_TZ), and a follow-up could go out in the person's night."""
    base = dict(avisos.clean(pc.get("avisos") or {})[0])
    tz = person_tz(pc) or (fallback_tz if avisos.zone_ok(fallback_tz) else None)
    if tz:
        base["tz"] = tz
    return base


def person_avisos(cfg, stack, fallback_tz=None):
    """{"settings": effective notice settings, "digest_last", "lang"}: the person's .avisos.json over the operator's base. When the
    person's file cannot be read, the base alone (a decision is still made; nothing is lost either way, only its timing)."""
    pc = cfg["people"][stack]
    base = person_base(pc, fallback_tz)
    got = avisos_call(cfg, pc["local_workdir"].rstrip("/"), "settings", json.dumps(base))
    if isinstance(got, dict) and isinstance(got.get("settings"), dict):
        return got
    return {"settings": avisos.effective(None, base, fallback_tz), "digest_last": None, "lang": None}


def person_lang(cfg, stack):
    """The language this person chose (.prefs.json in their workdir, read with their notice settings; local data mode only), else the
    operator's people.<stack>.lang, else None: the text is then in English. The stack's gateways.json is not on this machine."""
    pc = (cfg.get("people") or {}).get(stack) or {}
    chosen = person_avisos(cfg, stack).get("lang") if pc.get("local_workdir") else None
    return chosen or pc.get("lang")


def hold_notice(cfg, stack, kind, task_push, text, now, label="", hm="", src="", lang=None, done=None, tz=None):
    """Decide one notice (avisos.decide: the type's push, the task's own, the person's hours) and, unless it goes out now, put it in
    the person's queue. -> (decision, queue id or None). A queue that cannot be written returns the decision "send": better a push at
    night than a lost notice."""
    info = person_avisos(cfg, stack, tz)
    eff = info["settings"]
    dec = avisos.decide(kind, task_push, eff, now, info.get("digest_last"))
    if dec["action"] == "send":
        return dec, None
    item = avisos.make_item(kind, dec["state"], text, at=dec["at"], push=dec["push"], label=label, hm=hm, checked=now, src=src,
                            lang=lang or info.get("lang"), tz=eff["tz"], now=now)
    if done:
        item["done"] = sorted(done)[:50]
    got = avisos_call(cfg, cfg["people"][stack]["local_workdir"].rstrip("/"), "put", json.dumps(item), now)
    if not (isinstance(got, dict) and got.get("id")):
        return dict(dec, action="send", queue="unwritable"), None
    return dec, got["id"]


def space_read(cfg, stack, job_name):
    """The stack's own cron job `job_name` (paused or not) and its bot's token and allowed users, read-only from persist (revista_job
    READER without the provider keys). -> (dict or None, code)."""
    pc = cfg["people"][stack]
    lwd, persist = pc["local_workdir"].rstrip("/"), person_persist(pc)
    if cfg["apply"] == "direct":
        cmd = [sys.executable, "-I", "-B", "-", persist, lwd, job_name, "-", "-", "nokeys"]
    else:
        cmd = oneshot(cfg, [(persist, "/p", True), (lwd, "/w", True)], ("DAC_OVERRIDE",),
                      ["-I", "-B", "-", "/p", "/w", job_name, "-", "-", "nokeys"], stdin=True, image=cfg["image"])
    return revista_job.run_reader(cmd, timeout=120)


def one_line(text, cap):
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩﻿]", " ", str(text or ""))).strip()[:cap]


BOT_FILE_MAX = 4096
BOT_TOKEN_RE = re.compile(r"^[0-9]{3,20}:[A-Za-z0-9_-]{20,128}$")


def read_bot_file(path):
    """The stack's bot token file (WORKERS.md section 12) -> ({"token", "chats"}, "") or (None, reason). Fails closed: it must be a
    regular file (not a link) of this user with no group or other bits, in a folder only its owner can write, small, with
    TELEGRAM_BOT_TOKEN (a bot token's shape) and TELEGRAM_ALLOWED_USERS (at least one numeric id). Other lines are ignored."""
    p = bot_file_path(path)
    if p is None:
        return None, "bot_file_path"
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError:
        return None, "bot_file_missing"
    except OSError:
        return None, "bot_file_unreadable"      # a link (ELOOP), no permission
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "bot_file_type"
        if st.st_uid != os.getuid():
            return None, "bot_file_owner"
        if st.st_mode & 0o077:
            return None, "bot_file_mode"
        if st.st_size > BOT_FILE_MAX:
            return None, "bot_file_size"
        dst = os.stat(os.path.dirname(p))
        if dst.st_mode & 0o022 or dst.st_uid not in (0, os.getuid()):
            return None, "bot_file_dir"         # someone else could swap the file
        raw = os.read(fd, BOT_FILE_MAX + 1)
    except OSError:
        return None, "bot_file_unreadable"
    finally:
        os.close(fd)
    env = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    tok = env.get("TELEGRAM_BOT_TOKEN", "")
    if not BOT_TOKEN_RE.match(tok):
        return None, "bot_file_token"
    chats = revista_job.chats_of(env.get("TELEGRAM_ALLOWED_USERS"))
    if not chats:
        return None, "bot_file_users"
    return {"token": tok, "chats": chats}, ""


def bot_file_shared(cfg, stack, tok):
    """The other stack whose bot_token_file holds the same bot (the id before ':'), or "". Each stack polls its own bot, so two files
    with one bot mean a file was made from the wrong .env: that stack's reminders would go to the other stack's people. Both refuse."""
    bot_id = tok.split(":", 1)[0]
    for s, pc in sorted(cfg["people"].items()):
        if s != stack and isinstance(pc, dict) and pc.get("bot_token_file"):
            other, _ = read_bot_file(pc["bot_token_file"])
            if other and other["token"].split(":", 1)[0] == bot_id:
                return s
    return ""


def send_ready(cfg, stack):
    """What a reminder needs before it can go out: the stack's Bot API server and the bot's token and allowed users. With
    `bot_token_file` they come from that file only (no persist read, no container); without it, from persist (read without the
    provider keys). The same check runs before each send and, every SEND_CHECK_S, for .agenda-send (gateway notice refuses a reminder
    at once when it fails). -> ({"base", "token", "chats"} or None, reason, counts)."""
    pc = cfg["people"][stack]
    base = person_bot_api(pc)
    if pc.get("bot_token_file"):
        if not base:
            return None, "no_bot", {"bot_api": False}
        bot, why = read_bot_file(pc["bot_token_file"])
        if bot is not None and bot_file_shared(cfg, stack, bot["token"]):
            bot, why = None, "bot_file_shared"
        if bot is None:
            return None, "no_bot", {"bot_api": True, "bot_file": why}
        return {"base": base, "token": bot["token"], "chats": bot["chats"]}, "", {}
    if not base or not os.path.isdir(person_persist(pc)):
        return None, "no_bot", {"bot_api": bool(base)}
    space, code = space_read(cfg, stack, "-")
    if space is None:
        return None, "read_" + code, {}
    tg = space.get("tg") or {}
    chats = revista_job.chats_of(tg.get("TELEGRAM_ALLOWED_USERS"))
    if not (tg.get("TELEGRAM_BOT_TOKEN") and chats):
        return None, "no_bot", {"bot_api": True, "token": bool(tg.get("TELEGRAM_BOT_TOKEN")), "users": len(chats)}
    return {"base": base, "token": tg["TELEGRAM_BOT_TOKEN"], "chats": chats}, "", {}


def bot_answers(base, tok, timeout=10):
    """getMe through the stack's Bot API server -> "ok" | "bad_token" (the server answered 401 or 404: the token is not a bot's, e.g.
    revoked; or a token with characters no token has, nothing sent) | "down" (no answer, or any other failure: the route may be
    closed)."""
    good, code = revista_job.bot_call(base, tok, "getMe", {}, timeout)
    if good:
        return "ok"
    return "bad_token" if code in (401, 404, -1) else "down"


def _send_file(cfg, stack):
    return os.path.join(cfg["state_dir"], f"agenda-send-{token(stack)}.json")


def note_send(cfg, stack, state, now=None, fails=0):
    """Remember what the runner knows about delivering to this stack (ok | no_bot | no_route | None = could not tell) and how many
    checks in a row failed since."""
    path = _send_file(cfg, stack)
    try:
        os.makedirs(cfg["state_dir"], mode=0o700, exist_ok=True)
        with open(path + ".tmp", "w") as f:
            json.dump({"send": state, "ts": int(now or time.time()), "fails": fails}, f)
        os.replace(path + ".tmp", path)
    except OSError:
        pass


def send_state(cfg, stack, now=None):
    """ok | no_bot | no_route | None, from the last check when it is recent enough, else checked now (send_ready, then getMe). A stack
    without bot_api costs nothing; one with it, one read of its persist and one getMe per SEND_CHECK_S. A getMe that fails once is a
    blip, not a refusal: no_route needs SEND_FAILS_NO_ROUTE failed checks in a row (SEND_RECHECK_S apart); until then, and after a
    read that failed, the last known state stays and the check comes sooner."""
    now = int(now or time.time())
    try:
        c = json.load(open(_send_file(cfg, stack)))
    except (OSError, ValueError):
        c = {}
    c = c if isinstance(c, dict) else {}
    have = c.get("send") if c.get("send") in agenda_file.SEND_STATES else None
    fails = c["fails"] if isinstance(c.get("fails"), int) and c["fails"] > 0 else 0
    ttl = SEND_CHECK_S if have in ("ok", "no_bot") and not fails else SEND_RECHECK_S
    if isinstance(c.get("ts"), int) and 0 <= now - c["ts"] < ttl:
        return have
    bot, reason, _ = send_ready(cfg, stack)
    answer = bot_answers(bot["base"], bot["token"]) if bot is not None else None
    if answer == "ok":
        have, fails = "ok", 0
    elif answer == "bad_token":            # the server says this token is no bot: no route will fix that
        have, fails = "no_bot", 0
    elif bot is not None:
        fails += 1
        have = "no_route" if fails >= SEND_FAILS_NO_ROUTE else have
    elif reason == "no_bot":
        have, fails = "no_bot", 0
    else:
        fails += 1                         # the persist read failed: nothing learned
    note_send(cfg, stack, have, now, fails)
    return have


def chat_mark(chat):
    """A chat already sent in an earlier try, as the agenda keeps it: a short hash, never the chat id."""
    return hashlib.sha256(("agenda-chat:" + str(chat)).encode()).hexdigest()[:12]


def late_marks(due, sent, tz):
    """(due, sent) as HH:MM in the entry's zone, with dd/mm on both when the day differs."""
    z = agenda_file.zone(tz)
    d, s = datetime.datetime.fromtimestamp(due, z), datetime.datetime.fromtimestamp(sent, z)
    fmt = "%d/%m %H:%M" if d.date() != s.date() else "%H:%M"
    return d.strftime(fmt), s.strftime(fmt)


def run_recordatorio(cfg, stack, e, label, hm, lang, sent=None, due=None, now=None):
    """Send the entry's text through the stack's own bot, header first. No model call. `sent`: the send time when it is late (the
    header then says when it was due and when it went out). A chat that got it in an earlier try is not sent it again.
    First the notice hours (avisos.decide): a reminder the person asked for goes out (push siempre by default); a follow-up the bot
    decided (`tipo_aviso: seguimiento`) outside the person's hours is checked now and put in the queue for the window start (state
    esperando_horario); the task's own `push` wins. -> (state, reason, counts, info for agenda_file.end)."""
    text = one_line((e.get("params") or {}).get("text"), 300)
    if not text:
        return "fallo", "no_text", {}, {"retry": False}
    now = int(now or time.time())
    kind = e.get("tipo_aviso") if e.get("tipo_aviso") in ("recordatorio", "seguimiento") else "recordatorio"
    before = set((e.get("retry") or {}).get("done") or []) if isinstance(e.get("retry"), dict) else set()
    dec, qid = hold_notice(cfg, stack, kind, e.get("push"), text, now, label=label, src=f"agenda:{e.get('id')}:{int(due or now)}",
                           lang=lang, done=before, tz=e.get("tz"))
    if qid:
        return dec["state"], "", {"held_s": (dec["at"] - now) if dec.get("at") else None}, {}
    queue_fail = {"queue": "unwritable"} if dec.get("queue") else {}
    bot, reason, counts = send_ready(cfg, stack)
    counts = dict(counts, **queue_fail)
    if bot is None:
        if reason == "no_bot":
            note_send(cfg, stack, "no_bot")
        return "fallo", reason, counts, {"retry": True}
    body = revista_job.scheduled_header(label, hm, lang, sent) + text
    n_sent = failed = pieces = 0
    done = []
    for chat in bot["chats"]:
        mark = chat_mark(chat)
        if mark in before:
            continue
        s_, f_, pieces = revista_job.send_telegram(bot["base"], bot["token"], [chat], body)
        n_sent, failed = n_sent + s_, failed + f_
        if s_ and not f_:
            done.append(mark)
    counts = {"users": len(bot["chats"]), "sent": n_sent, "send_failed": failed, "pieces": pieces,
              "already": sum(1 for c in bot["chats"] if chat_mark(c) in before), **queue_fail}
    if failed:
        return "fallo", "send", counts, {"retry": True, "done": done}
    note_send(cfg, stack, "ok")
    return "listo", "", counts, {}


def job_outcome(events, rc):
    """A worker type's run, read from its events: done (and no failed push after it) = listo; failed = fallo; skipped = omitido."""
    names = [ev for ev, _ in events]
    if "done" in names:
        later = [r for ev, r in events[names.index("done") + 1:] if ev == "failed"]
        return ("fallo", later[0] or "push") if later else ("listo", "")
    fails = [r for ev, r in events if ev == "failed"]
    if fails:
        return "fallo", fails[0] or "exit"
    skips = [r for ev, r in events if ev in ("skipped", "skipped_host_asleep")]
    if skips:
        return "omitido", skips[0] or "host_asleep"
    return ("listo", "") if rc == 0 else ("fallo", "exit")


def execute_entry(cfg, stack, e, label, hm, lang, sent=None, due=None, now=None):
    """Run one due entry by its type. -> (state, reason, counts, info for agenda_file.end)."""
    t, pc = e["type"], cfg["people"][stack]
    if t == "recordatorio":
        return run_recordatorio(cfg, stack, e, label, hm, lang, sent, due=due, now=now)
    if t not in cfg["types"] or t not in pc["jobs"]:
        return "omitido", "not_configured", {}, {}
    if t in AGENDA_HERMES_JOB and os.path.isdir(person_persist(pc)):
        space, code = space_read(cfg, stack, AGENDA_HERMES_JOB[t])
        if space is None:
            return "fallo", "read_" + code, {}, {}
        if space.get("job") and not space["job"].get("paused"):
            return "omitido", "job_active", {}, {}      # the stack's own cron still runs it: two runs would be wrong
    job = JOBS[t](cfg, stack)
    job.agenda = {"id": e["id"], "label": label, "hm": hm, "lang": lang}
    rc = job.run()
    state, reason = job_outcome(job.events, rc)
    return state, reason, {}, {}


def run_entry(cfg, stack, started_entry, lang):
    """One due entry, already marked corriendo by agenda_file.start: run it, write its end state, record it in the ledger, one event.
    A reminder: more than MAX_LATE_S late it is not sent (omitido too_late, one FAILED line in the ledger for the bot's next turn);
    sent late it carries both times; a failed send is tried again (agenda_file.RETRY_BACKOFF_S) and only the last try goes to the
    ledger; giving up is told to the operator, never to the person."""
    e, due = started_entry["entry"], int(started_entry["due"])
    started = int(e["last_run"])
    lwd = cfg["people"][stack]["local_workdir"].rstrip("/")
    t, aid = e["type"], token(e["id"])
    label = one_line(e.get("label"), 60).lstrip("-").strip() or t
    hm = datetime.datetime.fromtimestamp(due, agenda_file.zone(e.get("tz"))).strftime("%H:%M")
    late = max(0, started - due)
    agenda_ev(cfg, "started", stack=stack, entry=aid, type=t, late_s=late)
    ledger_state = None
    if t == "recordatorio" and late > MAX_LATE_S:
        state, reason, counts, info = "omitido", "too_late", {}, {}
        ledger_state = "fallo"
    else:
        try:
            sent = None
            if t == "recordatorio" and late >= LATE_MARK_S:
                hm, sent = late_marks(due, int(time.time()), e.get("tz"))
            state, reason, counts, info = execute_entry(cfg, stack, e, label, hm, lang, sent, due=due, now=started)
        except Exception:          # one broken run must not leave the entry "corriendo" or stop the other entries
            state, reason, counts, info = "fallo", "crash", {}, {"retry": t == "recordatorio"}
    ended = int(time.time())
    info = dict(info, due=due)
    done = agenda_call(cfg, lwd, "end", e["id"], started, state, json.dumps(info)) or {}
    retry_at = done.get("retry_at") if isinstance(done.get("retry_at"), int) else None
    if retry_at is None and state in ("listo", "fallo"):
        ledger_state = state
    ledger_rc = None
    if ledger_state:
        why = f"missed: not sent, more than {MAX_LATE_S // 3600} h late" if reason == "too_late" else reason
        ledger_rc = record_ledger(cfg, stack, e, label, ledger_state, why, started, ended)
    tries = done.get("tries") if isinstance(done.get("tries"), int) else 1
    agenda_ev(cfg, AGENDA_STATE_EVENT[state], stack=stack, entry=aid, type=t, reason=reason or None, secs=ended - started,
              written=bool(done.get("ended")), ledger_rc=ledger_rc, once=bool(e.get("once")), late_s=late, tries=tries,
              retry_in=(retry_at - ended) if retry_at else None, **counts)
    if t == "recordatorio" and done.get("ended") and retry_at is None and (state == "fallo" or reason == "too_late"):
        then = "paused" if e.get("once") else "it runs again at its next time"
        why = f"more than {MAX_LATE_S // 3600} h late, not sent" if reason == "too_late" else f"{tries} tries failed ({reason})"
        agenda_ev(cfg, "gave_up", stack=stack, entry=aid, reason=reason or None, tries=tries)
        ops_alert(f"agenda {stack}: reminder {aid} was not delivered: {why}; {then}. "
                  "The person was not told; the bot sees it in its work ledger.")
    return 1 if state == "fallo" else 0


def record_ledger(cfg, stack, e, label, state, reason, started, ended):
    """`trabajos record --origin scheduled ...` in the person's ledger (/workdir/.trabajos), as a one-shot of the image (root, no
    network, the workdir mounted), or with the trabajos.py installed next to this file for `apply: direct`. -> its exit code.
    It still sends the older Spanish spelling (registrar --origen programado --etiqueta --estado ...), which every trabajos.py accepts;
    the English flags (AGENDA.md) only once every stack's image has a trabajos.py that knows them."""
    lwd = cfg["people"][stack]["local_workdir"].rstrip("/")
    args = ["registrar", "--origen", "programado", "--agenda", str(e["id"]), "--etiqueta", label, "--estado", state,
            "--inicio", str(started), "--fin", str(ended), "--tipo", LEDGER_KIND.get(e["type"], "other")]
    if state == "fallo" and reason:
        args += ["--motivo", reason]
    try:
        if cfg["apply"] != "direct":
            cmd = oneshot(cfg, [(lwd, "/workdir", False)], APPLY_CAPS, ["/usr/local/bin/trabajos", *args], user=job_user(lwd))
            return subprocess.run(cmd, capture_output=True, timeout=120).returncode
        local = os.path.join(HERE, "trabajos.py")
        if not os.path.isfile(local):
            return -2
        # the ledger's folder is the person's: held open and handed to the child, so a link there is never written through
        with safefs.folder(lwd, ".trabajos", create=0o700) as ledger:
            env = dict(os.environ, TRABAJOS_DIR=ledger, AIBRIDGE_PREFS=os.path.join(lwd, ".prefs.json"))
            return subprocess.run([sys.executable, local, *args], capture_output=True, timeout=120, env=env,
                                  pass_fds=(int(ledger.rsplit("/", 1)[1]),)).returncode
    except safefs.Refused:
        return -3                       # .trabajos is a link: nothing recorded (the event carries this code)
    except (OSError, subprocess.SubprocessError):
        return -1


def agenda_problem(cfg, stack, code):
    """A person's agenda that cannot be read: one `skipped` event when it starts (and nothing every tick after), none when it heals."""
    path = os.path.join(cfg["state_dir"], f"agenda-{stack}.json")
    try:
        before = json.load(open(path)).get("problem")
    except (OSError, ValueError, AttributeError):
        before = None
    if before == code:
        return
    try:
        with open(path + ".tmp", "w") as f:
            json.dump({"problem": code}, f)
        os.replace(path + ".tmp", path)
    except OSError:
        pass
    if code:
        agenda_ev(cfg, "skipped", stack=stack, reason=code)


def spawn_run(cfg, stack, started_entry, lang):
    """A long type (subs, jobnight, revista) runs in its own detached process, so a reminder due meanwhile is not held up by it (the
    tick's unit has KillMode=process: the tick ends, the run goes on). False when it could not start."""
    payload = json.dumps({"stack": stack, "start": started_entry, "lang": lang}).encode()
    env = dict(os.environ)
    try:
        env["WORKERS_CONFIG"] = config_path()
        p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "agenda-run"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True, env=env)
        p.stdin.write(payload)
        p.stdin.close()
        return True
    except (OSError, ConfigError):
        return False


def agenda_sig(lwd):
    """(inode, mtime, size) of the agenda file: every writer replaces it (a new inode), so an equal sig means an unchanged file. None
    when it cannot be seen (then it is read every tick)."""
    try:
        st = os.lstat(agenda_file.paths(lwd)[0])
    except OSError:
        return None
    return [st.st_ino, st.st_mtime_ns, st.st_size]


def _cache_file(cfg, stack):
    return os.path.join(cfg["state_dir"], f"agenda-cache-{token(stack)}.json")


def agenda_cache(cfg, stack, data=None):
    """The last read of a person's agenda: {"sig", "next" (the next due time, null = none), "read" (when), "send" (what .agenda-send
    says)}. With `data`: write it."""
    path = _cache_file(cfg, stack)
    if data is None:
        try:
            c = json.load(open(path))
        except (OSError, ValueError):
            return {}
        return c if isinstance(c, dict) else {}
    try:
        os.makedirs(cfg["state_dir"], mode=0o700, exist_ok=True)
        with open(path + ".tmp", "w") as f:
            json.dump(data, f)
        os.replace(path + ".tmp", path)
    except OSError:
        pass
    return data


def agenda_counts(entries, now):
    """Counts only, for the operator's overview (status_push.py reads them from the cache): entries, paused, reminders still to send
    (active recordatorio entries with a next due time), reminders waiting for a retry, entries running now. Never a label or a text."""
    es = [e for e in entries if isinstance(e, dict)]
    act = [e for e in es if not e.get("paused") and agenda_file.valid(e)]
    return {"entries": len(es), "paused": sum(1 for e in es if e.get("paused")),
            "reminders": sum(1 for e in act if e.get("type") == "recordatorio" and agenda_file.due_at(e, now) is not None),
            "retrying": sum(1 for e in es if isinstance(e.get("retry"), dict)),
            "running": sum(1 for e in es if e.get("last_state") == "corriendo")}


def agenda_unchanged(c, sig, send, now):
    """Can this tick skip reading the agenda? Only when it is the same file as last time, nothing in it is due, the heartbeat is
    recent and the delivery state to publish did not change. With `apply: docker` and a file of the stack's root, a read is a
    container: a 1-min tick would start one per person per minute; this keeps it to one per READ_EVERY_S, or when the file changes."""
    if not sig or c.get("sig") != sig or c.get("send") != send:
        return False
    if not isinstance(c.get("read"), int) or not 0 <= now - c["read"] < READ_EVERY_S:
        return False
    nxt = c.get("next")
    return nxt is None or (isinstance(nxt, int) and nxt > now)


def _avisos_cache_file(cfg, stack):
    return os.path.join(cfg["state_dir"], f"avisos-cache-{token(stack)}.json")


def queue_sig(lwd):
    try:
        st = os.lstat(avisos._qpaths(lwd)[0])
    except OSError:
        return None
    return [st.st_ino, st.st_mtime_ns, st.st_size]


def avisos_due(cfg, stack, lwd, now):
    """Is a held notice due now? Read only when the queue file changed or its earliest time came (the cache keeps both): a 1-min tick
    must not start a container per person per minute."""
    path = _avisos_cache_file(cfg, stack)
    sig = queue_sig(lwd)
    if sig is None:
        return False                                      # no queue file: nothing held
    try:
        c = json.load(open(path))
    except (OSError, ValueError):
        c = {}
    c = c if isinstance(c, dict) else {}
    if c.get("sig") == sig and (c.get("next") is None or (isinstance(c.get("next"), int) and c["next"] > now)):
        return False
    got = avisos_call(cfg, lwd, "peek", now)
    if got is None:
        return False
    nxt = got.get("next_at") if isinstance(got.get("next_at"), int) else None
    try:
        os.makedirs(cfg["state_dir"], mode=0o700, exist_ok=True)
        with open(path + ".tmp", "w") as f:
            json.dump({"sig": sig, "next": nxt}, f)
        os.replace(path + ".tmp", path)
    except OSError:
        pass
    return nxt is not None and nxt <= now


def flush_held(cfg, stack, lwd, now):
    """The held notices due now (the window start, the daily digest, a retry) go out as ONE message through the stack's own bot,
    each marked "checked 03:10 · sent 08:00" (avisos.render). Sent: they leave the queue; a reminder from the agenda gets its
    ledger line then. Not sent: tried again after avisos.RETRY_S, and after avisos.PUSH_TRIES they wait only for the person's next
    message (the operator told once). Never lost. -> 1 when a send failed, else 0."""
    # with the operator's base the module applies the person's hours as they are now: due ones outside them (this runner was down
    # until the night, retries ran past the end, the hours or the zone changed) move to the next window start instead of going out
    got = avisos_call(cfg, lwd, "take", now, json.dumps(person_base(cfg["people"][stack])))
    items = (got or {}).get("items") or []
    if not items:
        return 0
    lang = got.get("lang") or cfg["people"][stack].get("lang")
    tz = next((it.get("tz") for it in items if it.get("tz")), None)
    done = set.intersection(*[set(it.get("done") or []) for it in items])
    bot, reason, counts = send_ready(cfg, stack)
    ok, n_sent, failed, sent_marks = False, 0, 0, []
    if bot is not None:
        text = avisos.render(items, lang, now, tz, mode="push")
        for chat in bot["chats"]:
            mark = chat_mark(chat)
            if mark in done:
                continue
            s_, f_, _ = revista_job.send_telegram(bot["base"], bot["token"], [chat], text)
            n_sent, failed = n_sent + s_, failed + f_
            if s_ and not f_:
                sent_marks.append(mark)
        ok = not failed
        reason = "" if ok else "send"
    res = avisos_call(cfg, lwd, "finish", json.dumps({"ids": [it["id"] for it in items], "ok": ok, "now": now, "done": sent_marks})) or {}
    kinds = {}
    for it in items:
        kinds[it["kind"]] = kinds.get(it["kind"], 0) + 1
    agenda_ev(cfg, "released" if ok else "failed", stack=stack, items=len(items), kinds=kinds, sent=n_sent, send_failed=failed,
              reason=reason or None, written=bool(res), gave_up=res.get("gave_up") or 0, **counts)
    if ok:
        for it in items:                                  # a reminder or follow-up from the agenda: now it is done
            m = re.fullmatch(r"agenda:(a\d{1,6}):\d+", str(it.get("src") or ""))
            if m:
                agenda_call(cfg, lwd, "mark", m.group(1), "listo")
                record_ledger(cfg, stack, {"id": m.group(1), "type": "recordatorio"}, it.get("label") or "recordatorio", "listo", "",
                              int(it.get("checked") or now), int(time.time()))
    if res.get("gave_up"):
        ops_alert(f"avisos {stack}: {res['gave_up']} held notice(s) could not be sent after {avisos.PUSH_TRIES} tries ({reason}); "
                  "they wait for the person's next message.")
    return 0 if ok else 1


def cmd_agenda_tick(cfg, only=None, spawn=True, now=None):
    """Every person with local_workdir: read their agenda (skipped while it did not change and nothing is due), start each due entry
    (locked: never twice for one due time), run it."""
    rc = 0
    for s, pc in sorted(cfg["people"].items()):
        if "local_workdir" not in pc or (only and s != only):
            continue
        lwd = pc["local_workdir"].rstrip("/")
        if not os.path.isdir(lwd):
            agenda_problem(cfg, s, "local_missing")
            continue
        t0 = int(now or time.time())
        send = send_state(cfg, s, t0)
        try:
            if avisos_due(cfg, s, lwd, t0):               # held notices first: the window start is a fixed minute
                rc |= flush_held(cfg, s, lwd, t0)
        except Exception as exc:                          # one person's odd queue must not stop the agenda of everyone after them
            agenda_ev(cfg, "failed", stack=s, reason="avisos_crash", error=type(exc).__name__)
            rc |= 1
        sig, cache = agenda_sig(lwd), agenda_cache(cfg, s)
        if agenda_unchanged(cache, sig, send, t0):
            continue
        snap = agenda_call(cfg, lwd, "read", json.dumps({"send": send, "avisos_base": person_base(pc)}))
        if snap is None:
            agenda_problem(cfg, s, "agenda_unreadable")
            continue
        agenda_problem(cfg, s, "agenda_linked" if snap.get("linked") else None)     # a link: not read, said once
        lang = snap.get("lang") or pc.get("lang")
        entries = (snap.get("agenda") or {}).get("entries") or []
        dues = [d for d in (agenda_file.due_at(e, t0) for e in entries if isinstance(e, dict)) if d is not None]
        # one due now keeps the next tick reading (its start may fail and leave the file as it was)
        agenda_cache(cfg, s, {"sig": sig, "next": min(dues) if dues else None, "read": t0, "send": send, "counts": agenda_counts(entries, t0)})
        for e in entries:
            if e.get("paused"):
                continue
            if not agenda_file.valid(e):     # a type or schedule this runner does not know: said once, never a loop
                if e.get("last_state") != "omitido" and (agenda_call(cfg, lwd, "mark", e.get("id"), "omitido") or {}).get("marked"):
                    agenda_ev(cfg, "skipped", stack=s, entry=token(e.get("id")), reason="bad_entry",
                              type=e.get("type") if e.get("type") in agenda_file.TYPES else "unknown")
                continue
            t_now = int(now or time.time())
            due = agenda_file.due_at(e, t_now)
            if due is None or due > t_now:
                continue
            agenda_ev(cfg, "due", stack=s, entry=token(e["id"]), type=e["type"], late_s=t_now - due)
            st = (agenda_call(cfg, lwd, "start", e["id"], t_now) or {}).get("started")
            if not st:
                continue                      # removed or paused meanwhile, or another tick took this due time
            if spawn and e["type"] != "recordatorio" and spawn_run(cfg, s, st, lang):
                continue
            rc |= run_entry(cfg, s, st, lang)
    return rc


def background_call(cfg, lwd, op, **args):
    """background.py's operation `op` on the person's queue (this process when this user may, else a one-shot container as root, like
    avisos_call). Raises OSError when it could not run: the bridge then skips this person for this tick."""
    path, lock = background._paths(lwd)[1:3]
    write = op != "view"
    reads = [os.path.join(lwd, n) for n in (".avisos.json", ".avisos-base.json")]
    got = module_call(cfg, lwd, background, op, [json.dumps(args)] if args else [], _in_process(cfg, lwd, path, lock, write, create=True, reads=reads))
    if got is None:
        raise OSError("background " + op + " could not run")
    return got


def background_notify(cfg, person, group, now=None):
    """Tell the person that tasks finished (kind `trabajo`, the group's own push when it has one): their notice hours decide (hold_notice);
    sent now through their own bot, else held for the window start. A chat without a bot (web only) keeps it for their next message.
    The queue item's `src` is the group's key, so a retried tick never queues it twice. -> True when it was sent or kept."""
    stack, now = person["stack"], int(now or time.time())
    src = "bg:" + group["key"][:70]
    dec, qid = hold_notice(cfg, stack, "trabajo", group.get("push"), group["text"], now, src=src, lang=group.get("lang"))
    if qid:
        return True
    pc, lwd = cfg["people"][stack], cfg["people"][stack]["local_workdir"].rstrip("/")
    bot, reason, counts = send_ready(cfg, stack)
    item_lang = group.get("lang") if group.get("lang") in ("es", "ru", "en") else None
    if bot is None and reason != "no_bot":
        return False                                      # a hiccup reading their bot (not "this person has none"): not told yet, tried again next tick
    if bot is None:                                       # no bot at all (web only): kept for their next message
        item = avisos.make_item("trabajo", "proximo_mensaje", group["text"], push="nunca", checked=now, src=src, lang=item_lang,
                                tz=person_tz(pc), now=now)
        got = avisos_call(cfg, lwd, "put", json.dumps(item), now)
        return bool(isinstance(got, dict) and got.get("id"))
    n_sent = failed = 0
    marks = []
    for chat in bot["chats"]:
        s_, f_, _ = revista_job.send_telegram(bot["base"], bot["token"], [chat], group["text"])
        n_sent, failed = n_sent + s_, failed + f_
        if s_ and not f_:
            marks.append(chat_mark(chat))
    agenda_ev(cfg, "background_notice", stack=stack, tasks=len(group["ids"]), sent=n_sent, send_failed=failed)
    if not failed:
        return True
    # some chat did not get it: held for a retry, the chats that did get it are marked (the queue sends only to the others)
    item = avisos.make_item("trabajo", "esperando_horario", group["text"], at=now + avisos.RETRY_S, push="horario", checked=now, src=src,
                            lang=item_lang, tz=person_tz(pc), now=now)
    item["done"] = sorted(marks)[:50]
    got = avisos_call(cfg, lwd, "put", json.dumps(item), now)
    return bool(isinstance(got, dict) and got.get("id"))


def cmd_bg_tick(cfg, only=None, now=None, transport=None):
    """One pass of the background bridge (background_bridge.tick) over every person with local_workdir. -> 0, or 1 when the task worker
    could not be reached or somebody's files were not usable (the ops bot hears about that through the events, not the person)."""
    bc = cfg.get("background")
    if not bc:
        return 0
    people = [{"stack": s, "workdir": pc["local_workdir"].rstrip("/")} for s, pc in sorted(cfg["people"].items())
              if "local_workdir" in pc and (not only or s == only) and os.path.isdir(pc["local_workdir"].rstrip("/"))]
    if transport is None:
        transport = background_bridge.SshTransport(bc["host"], bc["user"], bot_file_path(bc["key"]), bc["port"],
                                                   known_hosts=bot_file_path(bc["known_hosts"]))
    bases = {p["workdir"]: person_base(cfg["people"][p["stack"]]).get("tareas") for p in people}   # the operator's default per person

    def store(wd, op, **a):
        if op == "notices" and bases.get(wd):
            a["base"] = bases[wd]
        return background_call(cfg, wd, op, **a)
    notify = lambda p, g: background_notify(cfg, p, g, now)         # noqa: E731
    memo_path = os.path.join(cfg["state_dir"], "background-bridge.json")      # the bridge's own memory, outside the people's folders
    try:
        memo = json.load(open(memo_path))
    except (OSError, ValueError):
        memo = {}
    n = background_bridge.tick(people, store, transport, notify, now, memo=memo if isinstance(memo, dict) else {})
    try:
        os.makedirs(cfg["state_dir"], mode=0o700, exist_ok=True)
        tmp = memo_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(memo, f)
        os.replace(tmp, memo_path)
    except OSError:
        pass                                                      # the next tick starts from what it can read; nothing breaks
    agenda_ev(cfg, "background_tick", **{k: v for k, v in n.items() if isinstance(v, int)})
    return 1 if n["worker_down"] or n["skipped"] else 0


def cmd_agenda_run(cfg):
    """The detached half of spawn_run: the started entry on stdin."""
    try:
        p = json.loads(sys.stdin.read())
        stack, st = p["stack"], p["start"]
        if "local_workdir" not in cfg["people"][stack] or not isinstance(st.get("entry"), dict):
            return 2
    except (ValueError, KeyError, TypeError, AttributeError):
        return 2
    return run_entry(cfg, stack, st, p.get("lang"))


def agenda_status(cfg):
    for s, pc in sorted(cfg["people"].items()):
        if "local_workdir" not in pc:
            continue
        snap = agenda_call(cfg, pc["local_workdir"].rstrip("/"), "read")
        if snap is None or snap.get("linked"):
            print(f"agenda    {s:12} " + ("is a link: not read" if snap else "unreadable"))
            continue
        now = int(time.time())
        es = (snap.get("agenda") or {}).get("entries") or []
        nxt = sorted((agenda_file.due_at(e, now) or 0, e["id"]) for e in es if agenda_file.due_at(e, now))
        last = {}
        for e in es:
            last[e.get("last_state") or "never"] = last.get(e.get("last_state") or "never", 0) + 1
        print(f"agenda    {s:12} {len(es)} entries ({sum(1 for e in es if e.get('paused'))} paused); last states "
              + (", ".join(f"{k} {v}" for k, v in sorted(last.items())) or "-")
              + (f"; next {nxt[0][1]} in {max(0, int((nxt[0][0] - now) / 60))} min" if nxt else ""))
        q = avisos_call(cfg, pc["local_workdir"].rstrip("/"), "peek", now) or {}
        if q.get("unreadable"):
            print(f"avisos    {s:12} the notice queue file cannot be read: nothing is added to it (notices go out at once) and what "
                  "it holds waits; look at .avisos-cola.json in the person's workdir")
        if q.get("count"):
            nq = q.get("next_at")
            print(f"avisos    {s:12} {q['count']} held notice(s)" + (f"; next out in {max(0, int((nq - now) / 60))} min" if isinstance(nq, int) else
                                                                     "; waiting for the person's next message"))


# ---------------------------------------------------------------- commands
def for_one(cfg, jtype, stack, work):
    """`work()` for one person -> its exit code. Whatever their data makes it raise is their failure, and the next person runs."""
    try:
        return work()
    except Exception as exc:
        emit(cfg, jtype, "failed", stack=stack, reason="crash", error=type(exc).__name__.lower())
        return 1


def cmd_run(cfg, jtype, only):
    if jtype not in cfg["types"]:
        print(f"worker: no type {jtype} in the config", file=sys.stderr)
        return 2
    rc = 0
    def one(s):
        if agenda_holds(cfg, s, jtype):    # the person's agenda runs this type now: the fixed timer goes quiet for them
            emit(cfg, jtype, "skipped", stack=s, reason="agenda")
            return 0
        return JOBS[jtype](cfg, s).run()
    for s in people_with(cfg, jtype, only):
        rc |= for_one(cfg, jtype, s, lambda: one(s))
    return rc


def cmd_sync(cfg, only_type):
    rc = 0
    for t in cfg["types"]:
        if only_type and t != only_type:
            continue
        for s in people_with(cfg, t):
            rc |= for_one(cfg, t, s, lambda: JOBS[t](cfg, s).sync())
    return rc


def check_bots(cfg, try_send):
    """One line per stack with a bot_token_file: the file's checks (read_bot_file), and with try_send a getMe through bot_api. Counts
    and short reasons only, never the token or a chat id. -> 0, or 4 with try_send when a file or a getMe failed (without it a bad
    file is only reported: the runner refuses reminders for that stack, install.sh goes on)."""
    rc = 0
    for s, pc in sorted(cfg["people"].items()):
        if not pc.get("bot_token_file"):
            continue
        bot, why = read_bot_file(pc["bot_token_file"])
        shared = bot_file_shared(cfg, s, bot["token"]) if bot else ""
        if shared:
            bot, why = None, f"bot_file_shared (the same bot as {shared}'s file: one was made from the wrong .env)"
        line = f"  bot file {s}: " + (f"ok ({len(bot['chats'])} allowed user(s))" if bot else f"NOT USED: {why}")
        if bot and try_send:
            answer = bot_answers(person_bot_api(pc), bot["token"])
            line += f"; getMe {answer}"
            rc |= 0 if answer == "ok" else 4
        print(line)
        rc |= 0 if bot else 4
    return rc if try_send else 0


def cmd_check(cfg, try_ssh, try_send=False):
    print(f"config ok: {len(cfg['people'])} stack(s), types {', '.join(cfg['types'])}, state in {cfg['state_dir']}")
    for t, tc in cfg["types"].items():
        print(f"  {t}: OnCalendar={tc['schedule']} memory={tc['memory']} cpus={tc['cpus']} pids={tc['pids']} timeout={tc['timeout_s']}s "
              f"people: {', '.join(people_with(cfg, t)) or '-'}")
    bots_rc = check_bots(cfg, try_send)
    for stack, pc in sorted(cfg["people"].items()):   # Who the containers that write into each local space run as (reported only)
        if "local_workdir" in pc:
            u = job_user(pc["local_workdir"].rstrip("/"))
            if not u:
                print(f"  space {stack}: root stack (its containers run as root, as before)")
            else:
                gid = u.split(":")[1]
                print(f"  space {stack}: S7, its containers run as {u} with umask {SPACE_UMASK}"
                      + ("" if in_group(int(gid)) else f"; this user is NOT in group {gid}: jobnight fails with space_group"))
    if try_ssh and "host" not in cfg:
        print("ssh: not needed (every person has local_workdir)")
    elif try_ssh:
        r = subprocess.run(["ssh", *SSH_OPTS, cfg["host"], "true"], capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            print(f"ssh: ok (BatchMode) to {cfg['host'].split('@')[0]}@<docker host>")
        else:
            print(f"ssh: no answer ({r.returncode}): the Docker host may be asleep (fine: the worker waits) or the key is not "
                  f"in aibridge's authorized_keys. {r.stderr.strip()[-200:]}")
            return 3
    return bots_rc


def cmd_status(cfg):
    for t in cfg["types"]:
        for s in people_with(cfg, t):
            j = JOBS[t](cfg, s)
            m = j.meta()
            lr = m.get("last_run") or {}
            ago = lambda ts: f"{int((time.time() - ts) / 60)} min ago" if ts else "never"
            print(f"{t:9} {s:12} pull {ago(m.get('last_pull'))}; run {ago(lr.get('ts'))} {lr.get('result', '')}; "
                  f"push {ago(m.get('last_push'))}; waiting {j.waiting()}")
    agenda_status(cfg)
    return 0


def main(argv):
    global BUS_ON, NOTIFY_ON
    ap = argparse.ArgumentParser(description="Always-on worker: one scheduled job type, away from the sleeping Docker host.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run"); r.add_argument("type", choices=JOB_TYPES); r.add_argument("--stack")
    y = sub.add_parser("sync"); y.add_argument("--type", choices=JOB_TYPES)
    c = sub.add_parser("check"); c.add_argument("--ssh", action="store_true")
    c.add_argument("--send", action="store_true", help="also getMe through each bot_token_file's route")
    sc = sub.add_parser("schedule"); sc.add_argument("type", choices=JOB_TYPES + ("sync", "agenda", "bg"))
    sub.add_parser("status")
    g = sub.add_parser("agenda-tick"); g.add_argument("--stack")
    b = sub.add_parser("bg-tick"); b.add_argument("--stack")
    sub.add_parser("agenda-run")     # internal: the detached run of one started entry (stdin), from agenda-tick
    # `digest` is the English name of the `revista` type; the config key, the cron lines and every person's agenda keep `revista`
    argv = ["revista" if x == "digest" and i > 0 and argv[i - 1] in ("run", "schedule", "--type") else x for i, x in enumerate(argv)]
    a = ap.parse_args(argv)
    try:
        cfg = load_config()
    except ConfigError as e:
        print(f"worker: {e}", file=sys.stderr)
        return 2
    if a.cmd == "schedule":
        if a.type in ("sync", "agenda"):
            print(f"*:0/{cfg[a.type + '_every_min']}")
            return 0
        if a.type == "bg":
            if "background" not in cfg:
                return 1
            print(f"*:0/{cfg['background']['every_min']}")
            return 0
        if a.type not in cfg["types"]:
            return 1
        print(cfg["types"][a.type]["schedule"])
        return 0
    if a.cmd in ("check", "status"):
        return cmd_check(cfg, a.ssh, a.send) if a.cmd == "check" else cmd_status(cfg)
    if bus is not None and bus.enabled():
        BUS_ON = True
    NOTIFY_ON = True
    os.makedirs(cfg["state_dir"], mode=0o700, exist_ok=True)
    if a.cmd == "run":
        return cmd_run(cfg, a.type, a.stack)
    if a.cmd == "agenda-tick":
        return cmd_agenda_tick(cfg, a.stack)
    if a.cmd == "agenda-run":
        return cmd_agenda_run(cfg)
    if a.cmd == "bg-tick":
        return cmd_bg_tick(cfg, a.stack)
    return cmd_sync(cfg, a.type)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
