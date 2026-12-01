#!/usr/bin/env python3
"""jobwatch: free "tell me when it's done" for long jobs (renders, transcodes, remote tasks).

Runs as a Hermes cron job with --no-agent (no LLM, no cost): every 5 minutes Hermes executes this script
and delivers its stdout verbatim to Telegram; EMPTY stdout = silence. Nothing here talks to Telegram.

Registry: one JSON file per job in /workdir/jobs/ (the bind-mounted dir, so it survives rebuilds):
  {"title": "Render del video X",          # shown in the message
   "pid": 1234,                             # done when this process is gone (or a zombie), and/or
   "done_file": "/workdir/out/video.mp4",   # done when this file exists, and/or
   "check_cmd": "ssh resolve-host 'test -f /x'",  # done when this check exits 0 (20s limit); only `test -e|-f|-s|-d PATH`,
                                            # here or as `ssh HOST 'test -f PATH'` (no shell: see safe_check_argv)
   "output": "/hermes-files/<uuid>/x.mp4",  # optional, appended to the message
   "started": 1791150000,                   # epoch seconds (set by the writer; used for duration)
   "timeout_min": 120}                      # optional, default 120: reports "not finished" and drops it

`gateway aviso` (the promise "te aviso...", backed) writes the same files with "aviso": "v<N>" and "lang", and two more kinds:
  {"trabajo": "t12", ...}                   # done when that work-ledger entry (/workdir/.trabajos/ledger.json) has finished
  {"watch": "llegada", "lat": .., "lon": .., "radius_m": 300, "place": "..", "since": <track time at creation>, ...}
                                            # the first live-location point (/workdir/.location-track.jsonl) newer than `since`
                                            # within radius_m of the place; no new point for TRACK_STALE_S = the person stopped
                                            # sharing it: said once, and the watch ends
Their messages follow the person's language (es/ru/en).

Notice hours (avisos.py, operator 2026-12-01): a finished job ("trabajo") outside the person's hours is not printed but put in their
notice queue (/workdir/.avisos-cola.json); the always-on runner sends it at the window start, grouped with anything else held, and the
person sees it at once if they write first. A failure ("problema") and an arrival the person asked for ("recordatorio") go out at once.
A job file's own "push" (siempre|horario|nunca, from `gateway aviso ... --push`) wins. Held only while an always-on runner reads this
space (.agenda-runner fresh): with none, everything is printed as before, except "nunca" (it waits for the next message either way).

A job is reported once, then its file is deleted. Unreadable files are renamed *.bad and reported (and removed after 7
days). A file younger than 3 seconds is left for the next run: the agent may still be writing it.
"""
import glob
import json
import os
import re
import shlex
import subprocess
import time

REGISTRY = os.environ.get("JOBWATCH_DIR", "/workdir/jobs")
WORKDIR = os.environ.get("JOBWATCH_WORKDIR") or os.path.dirname(REGISTRY.rstrip("/")) or "/workdir"
AVISOS_MODULE = os.environ.get("AVISOS_MODULE") or "/usr/local/lib/aibridge/avisos.py"
RUNNER_MAX_AGE_S = 3 * 3600             # gateway.py AGENDA_RUNNER_MAX_AGE_S
GATEWAY = os.environ.get("JOBWATCH_GATEWAY", "gateway")
TRACK = os.environ.get("AIBRIDGE_LOCATION_TRACK", "/workdir/.location-track.jsonl")
LEDGER = os.path.join(os.environ.get("TRABAJOS_DIR", "/workdir/.trabajos"), "ledger.json")
TRACK_STALE_S = 30 * 60
TXT = {
    "es": {"done": "✅ {title} terminó (tardó {mins}).", "failed": "❌ {title} falló (tras {mins}).", "cut": "⚠️ {title} se cortó sin terminar (tras {mins}).",
           "cancelled": "{title}: se canceló.", "gone": "{title}: ya no figura en el registro de trabajos, dejo de vigilarlo.",
           "timeout": "⚠️ {title}: no terminó tras {max} min, dejo de vigilarlo.",
           "arrived": "📍 Estás a {d} de {place} ({hm}).", "arrived_text": "📍 {title} (estás a {d} de {place}, {hm}).",
           "far_timeout": "⚠️ Dejé de vigilar tu llegada a {place}: pasaron {max} min.",
           "stale": "⚠️ Hace {mins} que no recibo tu ubicación en vivo: dejo de vigilar tu llegada a {place}. Si querés, compartila de nuevo y pedímelo."},
    "ru": {"done": "✅ {title}: готово (заняло {mins}).", "failed": "❌ {title}: ошибка (через {mins}).", "cut": "⚠️ {title}: прервалось, не закончив (через {mins}).",
           "cancelled": "{title}: отменено.", "gone": "{title}: больше нет в журнале задач, перестаю следить.",
           "timeout": "⚠️ {title}: не закончилось за {max} мин, перестаю следить.",
           "arrived": "📍 До {place} {d} ({hm}).", "arrived_text": "📍 {title} (до {place} {d}, {hm}).",
           "far_timeout": "⚠️ Перестал следить за прибытием в {place}: прошло {max} мин.",
           "stale": "⚠️ {mins} нет вашей live-локации: перестаю следить за прибытием в {place}. Включите трансляцию снова и попросите ещё раз."},
    "en": {"done": "✅ {title} is done (took {mins}).", "failed": "❌ {title} failed (after {mins}).", "cut": "⚠️ {title} was cut off before finishing (after {mins}).",
           "cancelled": "{title}: cancelled.", "gone": "{title}: no longer in the job ledger, not watching it any more.",
           "timeout": "⚠️ {title}: not done after {max} min, not watching it any more.",
           "arrived": "📍 You are {d} from {place} ({hm}).", "arrived_text": "📍 {title} (you are {d} from {place}, {hm}).",
           "far_timeout": "⚠️ Stopped watching your arrival at {place}: {max} min went by.",
           "stale": "⚠️ No live location from you for {mins}: stopped watching your arrival at {place}. Share it again and ask me if you want."},
}


def pid_gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    try:  # a zombie is finished too
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] == "Z"
    except OSError:
        return True


HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,99}$")
TEST_FLAGS = ("-e", "-f", "-s", "-d")


def safe_check_argv(cmd):
    """The argv for a check_cmd, or None when it is not one of the allowed shapes. This runs every 5 minutes with nobody
    watching and outside Hermes's command approval, so it is never handed to a shell (an earlier version used `shell=True`, which ran
    whatever text the agent wrote into the job file). Allowed: `test -e|-f|-s|-d PATH`, and the same on another machine as
    `ssh HOST 'test -f PATH'` (or unquoted)."""
    try:
        parts = shlex.split(str(cmd))
    except ValueError:
        return None
    def test_argv(p):
        if len(p) == 3 and p[0] == "test" and p[1] in TEST_FLAGS and p[2] and not p[2].startswith("-"):
            return p
        return None
    if test_argv(parts):
        return parts
    if len(parts) >= 3 and parts[0] == "ssh" and HOST_RE.match(parts[1]):
        inner = parts[2:]
        if len(inner) == 1:
            try:
                inner = shlex.split(inner[0])
            except ValueError:
                return None
        t = test_argv(inner)
        if t:
            return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", parts[1], "test", t[1], shlex.quote(t[2])]
    return None


def is_done(job: dict) -> bool:
    checks = []
    if job.get("pid"):
        checks.append(pid_gone(int(job["pid"])))
    if job.get("done_file"):
        checks.append(os.path.exists(job["done_file"]))
    if job.get("check_cmd"):
        argv = safe_check_argv(job["check_cmd"])
        if argv is None:
            raise NotAllowed(job["check_cmd"])
        try:
            checks.append(subprocess.run(argv, timeout=20, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0)
        except (subprocess.TimeoutExpired, OSError):
            checks.append(False)
    # Several conditions given: the job is done when ANY of them says so (e.g. process gone OR file there).
    return any(checks)


def num(value, default: float) -> float:
    """A finite number from whatever the writer put in the file, else the default."""
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return f if f == f and f not in (float("inf"), float("-inf")) else default


def minutes(started) -> str:
    try:
        m = max(0, int((time.time() - float(started)) / 60))
        return f"{m} min"
    except (TypeError, ValueError, OverflowError):
        return "?"


_AVISOS = []


def _avisos():
    if not _AVISOS:
        mod = None
        for path in (AVISOS_MODULE, os.path.join(os.path.dirname(os.path.abspath(__file__)), "avisos.py")):
            if os.path.isfile(path):
                try:
                    import importlib.machinery
                    import importlib.util
                    loader = importlib.machinery.SourceFileLoader("aibridge_avisos", path)
                    spec = importlib.util.spec_from_loader("aibridge_avisos", loader)
                    mod = importlib.util.module_from_spec(spec)
                    loader.exec_module(mod)
                except Exception:
                    mod = None
                break
        _AVISOS.append(mod)
    return _AVISOS[0]


def runner_alive(now=None):
    try:
        with open(os.path.join(WORKDIR, ".agenda-runner")) as f:
            return (now or time.time()) - int(f.read().strip() or 0) < RUNNER_MAX_AGE_S
    except (OSError, ValueError):
        return False


def held(line, kind, job, now=None):
    """Put the line in the person's notice queue instead of printing it, when their hours say so. True when it was queued. Any problem
    (no module, an unwritable queue) = False: printed now, never lost."""
    mod = _avisos()
    if mod is None or not kind:
        return False
    now = int(now or time.time())
    try:
        eff = mod.load(WORKDIR, None, os.environ.get("HERMES_TZ"))
        q = mod.read_queue(WORKDIR)
        dec = mod.decide(kind, (job or {}).get("push"), eff, now, q.get("digest_last"))
        if dec["action"] == "send" or (dec["action"] == "hold" and not runner_alive(now)):
            return False
        lang = (job or {}).get("lang") if (job or {}).get("lang") in ("es", "ru", "en") else None
        item = mod.make_item(kind, dec["state"], line, at=dec["at"], push=dec["push"], checked=now, lang=lang, tz=eff["tz"], now=now,
                             src=f"jobwatch:{(job or {}).get('aviso') or (job or {}).get('title') or ''}:{(job or {}).get('started') or ''}"[:80])
        return bool(mod.put(WORKDIR, item, now))
    except Exception:
        return False


def report(line: str, kind: str = None, job: dict = None) -> None:
    """Printed now (Hermes delivers it), or held for the person's notice hours (`kind`: trabajo, problema, recordatorio)."""
    if held(line, kind, job):
        return
    print(line, flush=True)   # out before the file is deleted: a later failure must not lose a finished job's message


class NotAllowed(Exception):
    pass


def watch_escritorio(path: str, job: dict) -> bool:
    """A person's desktop place is open: `gateway escritorio aviso` (a fixed command, no shell, nothing from the file reaches it) prints the warning before the
    idle close and the closing notice, once each, and exits 3 when there is nothing left to watch. Anything else (the host asleep) is retried next run."""
    started = num(job.get("started"), os.path.getmtime(path))
    try:
        r = subprocess.run([GATEWAY, "escritorio", "aviso"], capture_output=True, text=True, timeout=40)
    except (OSError, subprocess.SubprocessError):
        r = None
    if r is not None and r.stdout.strip():
        report(r.stdout.strip())
    if r is not None and r.returncode == 3:
        os.remove(path)
        return True
    if time.time() - started > num(job.get("timeout_min"), 1440) * 60:
        os.remove(path)
        return True
    return False


def txt(job, key, **kw):
    lang = job.get("lang") if job.get("lang") in TXT else "es"
    return TXT[lang][key].format(**kw)


def ledger_state(tid):
    """The state of a work-ledger entry ("corriendo", "listo", ...), or None when the ledger has no such entry. Read without the lock:
    trabajos replaces the file atomically."""
    try:
        with open(LEDGER, encoding="utf-8") as f:
            entries = json.load(f).get("entries") or []
    except FileNotFoundError:
        return None
    for e in entries:
        if isinstance(e, dict) and e.get("id") == tid:
            return str(e.get("state") or "")
    return None


def km(a_lat, a_lon, b_lat, b_lon):
    import math
    p = math.pi / 180
    h = math.sin((b_lat - a_lat) * p / 2) ** 2 + math.cos(a_lat * p) * math.cos(b_lat * p) * math.sin((b_lon - a_lon) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def track_points(since):
    """The live-location points newer than `since`, oldest first: [(t, lat, lon, time text)]. Only the file's tail is read."""
    try:
        with open(TRACK, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 256 * 1024))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            r = json.loads(line)
            t = float(r["t"])
            if t > since:
                out.append((t, float(r["lat"]), float(r["lon"]), str(r.get("time") or "")))
        except (ValueError, KeyError, TypeError):
            continue
    return out


def dist_text(m):
    return f"{m:.0f} m" if m < 1000 else f"{m / 1000:.1f} km"


def watch_llegada(path: str, job: dict) -> bool:
    """`gateway aviso llegada`: the first track point after `since` inside the radius is reported once; then the file goes."""
    started = num(job.get("started"), os.path.getmtime(path))
    lat, lon, radius = float(job["lat"]), float(job["lon"]), num(job.get("radius_m"), 300)
    place = str(job.get("place") or f"{lat:.5f},{lon:.5f}")[:60]
    since = num(job.get("since"), started)
    pts = track_points(since)
    for t, plat, plon, when in pts:
        d = km(plat, plon, lat, lon) * 1000
        if d <= radius:
            hm = time.strftime("%H:%M", time.localtime(t))
            title = str(job.get("title") or "").strip()[:120]
            report(txt(job, "arrived_text" if title else "arrived", title=title, d=dist_text(d), place=place, hm=hm), "recordatorio", job)
            os.remove(path)
            return True
    last = pts[-1][0] if pts else since
    if time.time() - started > num(job.get("timeout_min"), 120) * 60:
        report(txt(job, "far_timeout", place=place, max=f"{num(job.get('timeout_min'), 120):g}"), "problema", job)
    elif time.time() - max(last, started) > TRACK_STALE_S:
        report(txt(job, "stale", place=place, mins=minutes(last)), "problema", job)
    else:
        return False
    os.remove(path)
    return True


def watch_aviso_fin(path: str, job: dict) -> bool:
    """`gateway aviso fin`: done when ANY of pid / done_file / the ledger entry says so; the person's language; once."""
    started = num(job.get("started"), os.path.getmtime(path))
    timeout_min = num(job.get("timeout_min"), 120)
    title = str(job.get("title") or os.path.basename(path))[:120]
    state = None
    if job.get("trabajo"):
        state = ledger_state(str(job["trabajo"]))
    plain = {k: job[k] for k in ("pid", "done_file") if job.get(k)}
    done = bool(plain) and is_done(plain)
    if state is None and job.get("trabajo") and not plain:
        report(txt(job, "gone", title=title), "trabajo", job)
    elif state in ("fallo", "cortado", "cancelado"):
        report(txt(job, {"fallo": "failed", "cortado": "cut", "cancelado": "cancelled"}[state], title=title, mins=minutes(started)),
               "trabajo" if state == "cancelado" else "problema", job)
    elif done or state == "listo":
        report(txt(job, "done", title=title, mins=minutes(started)) + (f"\n{job['output']}" if job.get("output") else ""), "trabajo", job)
    elif time.time() - started > timeout_min * 60:
        report(txt(job, "timeout", title=title, max=f"{timeout_min:g}"), "problema", job)
    else:
        return False
    os.remove(path)
    return True


def check(path: str) -> bool:
    """Handle one job file; True when it was reported (and removed)."""
    if time.time() - os.path.getmtime(path) < 3:
        return False
    with open(path) as f:
        job = json.load(f)
    if isinstance(job, dict) and job.get("watch") == "escritorio":
        return watch_escritorio(path, job)
    if isinstance(job, dict) and job.get("watch") == "llegada":
        return watch_llegada(path, job)
    if isinstance(job, dict) and job.get("aviso"):
        return watch_aviso_fin(path, job)
    assert isinstance(job, dict) and (job.get("pid") or job.get("done_file") or job.get("check_cmd"))
    started = num(job.get("started"), os.path.getmtime(path))   # a writer that forgot it: the file's own age
    timeout_min = num(job.get("timeout_min"), 120)
    title = job.get("title") or os.path.basename(path)
    extra = f"\n{job['output']}" if job.get("output") else ""
    try:
        done = is_done(job)
    except NotAllowed:
        report(f"⚠️ {title}: no puedo vigilarlo, la comprobación no está permitida (solo `test -f RUTA`, también como "
               f"`ssh HOST 'test -f RUTA'`). Dejo de vigilarlo.")
        os.remove(path)
        return True
    if done:
        report(f"✅ {title} terminó (tardó {minutes(started)}).{extra}", "trabajo", job)
    elif time.time() - started > timeout_min * 60:
        report(f"⚠️ {title}: no terminó tras {timeout_min:g} min, dejo de vigilarlo.", "problema", job)
    else:
        return False
    os.remove(path)
    return True


def main() -> None:
    for bad in glob.glob(os.path.join(REGISTRY, "*.json.bad")):
        try:
            if time.time() - os.path.getmtime(bad) > 7 * 86400:
                os.remove(bad)
        except OSError:
            pass
    for path in sorted(glob.glob(os.path.join(REGISTRY, "*.json"))):
        try:
            check(path)
        except (ValueError, TypeError, OverflowError, OSError, AssertionError, AttributeError):
            # One bad file must not stop the others (a crash here leaves every later job unwatched, every run).
            try:
                os.replace(path, path + ".bad")
            except OSError:
                pass
            report(f"⚠️ Registro de trabajo ilegible: {os.path.basename(path)} (lo dejé como .bad)")


if __name__ == "__main__":
    main()
