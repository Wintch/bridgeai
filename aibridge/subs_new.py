#!/usr/bin/env python3
"""Scheduled, no model: fetch the subtitles of videos published lately in every registered channel, then a slice of any backlog.

Hermes runs this as `hermes cron create "every 3h" --name subs-nuevos --no-agent --script subs_new.py --deliver telegram`: what it prints
is sent to the person, EMPTY output = silence. So it prints only when something needs a human: the site rate-limited us, or the run failed.

1. `subs-fetch --all /workdir/descargas --new` looks at the newest 40 videos of each channel (one request each), asks for the ones not on
   disk and not known to lack captions, and exits quickly when there are none. A channel already being downloaded by a long job is skipped
   (exit 3), not an error.
2. `subs-fetch --all /workdir/descargas --backlog N` then works on the channels that are NOT complete (videos of the listing with no file,
   not known caption-less or unavailable), about N videos in all. Without this step a backlog stopped by a rate limit stays
   stopped, with thousands of videos missing and nothing saying so. Silent too; a rate limit here is not repeated to
   the person (step 1 already says it when it happens, and the next round tries again by itself).
3. `subs-fetch --status` (no requests to the site): if the number of videos missing has not gone down for STALL_H hours, the person is
   told once, with the number; told again only after it moved and stalled anew. A backlog can stand still for days (a guard that
   pauses everything every round, for one) with nothing said: a silent schedule needs a stall alarm.

Hermes kills a no-agent cron script after 1 h, so both steps share DEADLINE_S.

What is printed for the person is in their language (locales/README.md; English when there is none).
"""
import importlib.util, json, os, re, shlex, subprocess, sys, time

PARENT = os.environ.get("SUBS_PARENT", "/workdir/descargas")
CMD = shlex.split(os.environ.get("SUBS_FETCH_CMD", "subs-fetch"))
BACKLOG = int(os.environ.get("SUBS_BACKLOG_PER_RUN", "170"))   # ~50 min at the `gentle` pace: 2 channels x ~100 videos an hour (the deadline below is 55 min)
DEADLINE_S = 55 * 60
NEW_TIMEOUT_S = 20 * 60
MIN_BACKLOG_S = 5 * 60   # less time than this left: no backlog slice this round
STALL_H = float(os.environ.get("SUBS_STALL_HOURS", "24"))
STATUS_TIMEOUT_S = 120
MISSING = re.compile(r"not complete with (\d+) videos missing")


def _lang_module():
    """aibridge_lang.py: beside this file (the repo), else where the image installs it."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "aibridge_lang.py"), "/usr/local/lib/aibridge/aibridge_lang.py"):
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("aibridge_lang", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise SystemExit("subs_new: aibridge_lang.py is not installed")


L = _lang_module()

def run(args, timeout):
    try:
        r = subprocess.run(CMD + args, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        return None, ""
    except OSError as exc:
        return "oserror", str(exc)


def stall_check(now=None):
    """Step 3: say once when the number of missing videos has not gone down for STALL_H hours. State: PARENT/.subs-stall.json."""
    now = now or time.time()
    code, out = run(["--status", PARENT], STATUS_TIMEOUT_S)
    if code != 0:
        return
    m = MISSING.search(out)
    path = os.path.join(PARENT, ".subs-stall.json")
    if not m:   # every channel COMPLETE: nothing to watch
        try:
            os.remove(path)
        except OSError:
            pass
        return
    missing = int(m.group(1))
    try:
        st = json.load(open(path))
    except (OSError, ValueError):
        st = {}
    if "last" not in st or missing < st["last"]:
        st = {"since": now, "told": False}
    st["last"] = missing
    if not st["told"] and now - st["since"] >= STALL_H * 3600:
        st["told"] = True
        print(L.tr("subs-nuevos: the subtitle backlog has not gone down for {hours} h: {missing} videos are missing. It retries by itself "
                   "every 3 h, but something is holding it back: it has to be checked (`subs-fetch --status /workdir/descargas`).",
                   L.for_person(), hours=f"{(now - st['since']) / 3600:.0f}", missing=missing))
    try:
        with open(path + ".tmp", "w") as f:
            json.dump(st, f)
        os.replace(path + ".tmp", path)
    except OSError:
        pass


WORKER_JOBS = os.environ.get("WORKER_JOBS_FILE", "/workdir/.worker-jobs")


def worker_owned():
    """/workdir/.worker-jobs gives this round to an always-on worker (workers/WORKERS.md): the stack's copy must not run it too. The worker's
    own run is pointed elsewhere (WORKER_JOBS_FILE) or mounts only the subtitles folder, so it is never refused."""
    try:
        with open(WORKER_JOBS, encoding="utf-8", errors="replace") as f:
            return bool(set(f.read(4096).split()).intersection(("subs-nuevos", "subs")))
    except OSError:
        return False


def main(argv=()):
    force = "--force" in argv
    if not force and worker_owned():
        # stderr: what this script prints on stdout is delivered to the person by the cron; this only tells whoever ran it by hand
        print(f"subs-nuevos: {WORKER_JOBS} gives this round to an always-on machine: not run here (--force runs it anyway)", file=sys.stderr)
        return 0
    rounds(["--force"] if force else [])
    stall_check()
    return 0


def rounds(extra=()):
    t0 = time.time()
    lang = L.for_person()
    code, out = run(["--all", PARENT, "--new", *extra], NEW_TIMEOUT_S)
    if code == "oserror":
        print(L.tr("subs-nuevos: I could not run subs-fetch: {error}", lang, error=out))
        return 0
    if code is None:
        print(L.tr("subs-nuevos: checking the channels took more than {minutes} minutes and was cut off.", lang, minutes=NEW_TIMEOUT_S // 60))
        return 0
    if code == 75 or "RATE LIMITED" in out:
        print(L.tr("subs-nuevos: YouTube slowed down the requests; a 1 hour pause, it retries by itself on the next round.", lang))
        return 0
    if code not in (0, 3):
        tail = "\n".join(out.strip().splitlines()[-3:])
        print(L.tr("subs-nuevos: it failed (code {rc}).\n{tail}", lang, rc=code, tail=tail))
        return 0
    left = DEADLINE_S - (time.time() - t0)
    if BACKLOG <= 0 or left < MIN_BACKLOG_S:
        return 0
    code, out = run(["--all", PARENT, "--backlog", str(BACKLOG), *extra], left)
    if code not in (0, 3, 75, None) and "RATE LIMITED" not in out and "SOFT BLOCK" not in out:
        tail = "\n".join(out.strip().splitlines()[-3:])
        print(L.tr("subs-nuevos: the subtitle backlog failed (code {rc}).\n{tail}", lang, rc=code, tail=tail))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
