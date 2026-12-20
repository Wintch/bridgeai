#!/usr/bin/env python3
"""stack-sleep: put this stack to sleep ON DEMAND, for real (the program is dormir.py, installed as /usr/local/bin/dormir; `stack-sleep` is
its English name, not `sleep`, which is coreutils).

  stack-sleep                  nothing running -> asks the waker to stop this stack within a minute; work running -> lists it, changes nothing
  stack-sleep --anyway         sleep even though work is running (it is cut; say what gets cut and how to resume it)
  stack-sleep --when-done      sleep as soon as the running work is done (no 10-minute idle wait)
  stack-sleep --status         only list what is running
  stack-sleep --cancel         withdraw a pending request
  stack-sleep --stop [filter]  stop the running downloads/renders now (subs-fetch, yt-dlp, aria2c, ffmpeg, demucs, whisper); a filter
                               ("subs", a channel name) limits it. Does NOT sleep. This is what /jobs stop runs.
  --user                       plain text for the person instead of notes for the agent (what the Telegram commands print)

Why. The person once typed "go to sleep", "shut down", "shutdown", "poweroff" and the agent answered "Shut down. Until
next time." three times without running anything: the stack stayed up with seven downloads going. The agent cannot stop its own
container (no docker socket inside); the waker on the host can. This writes the request file the waker reads
(/workdir/.dormir.json, see ops/wake/waker.py). Say "I am going to sleep" only when this printed OK.

What the person reads is in their language (locales/README.md; English when there is none). The words `--stop` accepts for
"everything" and "the subtitles" are those of every installed language (locales/<tag>/dormir.data.json).
"""
import importlib.util, json, os, re, signal, sys, time

REQ = os.environ.get("DORMIR_REQUEST", "/workdir/.dormir.json")
JOBS = os.environ.get("DORMIR_JOBS_DIR", "/workdir/jobs")
PROCS = os.environ.get("DORMIR_PROCESSES", "/root/.hermes/processes.json")
LONG = re.compile(r"(^|/)(subs-fetch|yt-dlp|aria2c|ffmpeg|demucs|whisper)( |$)")
SELF = os.getpid()
STOPPED = []        # pids the last parar() signalled


def _lang_module():
    """aibridge_lang.py: beside this file (the repo), else where the image installs it."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "aibridge_lang.py"), "/usr/local/lib/aibridge/aibridge_lang.py"):
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("aibridge_lang", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise SystemExit("dormir: aibridge_lang.py is not installed")


L = _lang_module()

# the mode stored in the request file (the waker reads it, so it never changes) -> the words --status shows for it
MODES = {"ahora": L.markc("shutdown mode", "now"), "cuando-termine": L.markc("shutdown mode", "when the work ends")}


def cmdlines():
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == SELF:
            continue
        try:
            raw = open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\0", b" ").decode(errors="replace").strip()
            state = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0]
        except OSError:
            continue
        if raw and state not in "ZX":
            out.append((int(pid), raw))
    return out


def procs_table():
    procs = cmdlines()
    ppid = {}
    for p, _ in procs:
        try:
            ppid[p] = int(open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            ppid[p] = 0
    return procs, ppid


def family_tops():
    """(pid, cmdline) of each long-running command whose parent is not itself one (a subs-fetch, not its yt-dlp children)."""
    procs, ppid = procs_table()
    long_pids = {p for p, c in procs if LONG.search(c) and "dormir" not in c and "stack-sleep" not in c}
    return [(p, c) for p, c in procs if p in long_pids and ppid.get(p) not in long_pids]


def descendants(root):
    procs, ppid = procs_table()
    out, frontier = [], [root]
    while frontier:
        cur = frontier.pop()
        for p, _ in procs:
            if ppid.get(p) == cur and p not in out:
                out.append(p)
                frontier.append(p)
    return out


def running_work():
    """Human lines about what a stop would cut. Only the top of each family, not every child."""
    lang = L.for_person()
    lines = [L.tr("process {pid}: {command}", lang, pid=p, command=c[:110]) for p, c in family_tops()]
    try:
        registered = len([f for f in os.listdir(JOBS) if f.endswith(".json")])
    except OSError:
        registered = 0
    if registered:
        lines.append(L.tr("{n} job(s) registered in {dir} (end notices pending)", lang, n=registered, dir=JOBS))
    return lines


def parar(filtro=None):
    """Stop the families (ancestors first, so nothing relaunches its children), wait, then force. Returns the stopped command lines."""
    everything, subtitles = L.words("dormir", "all"), L.words("dormir", "subtitles")
    tops = [(p, c) for p, c in family_tops() if not filtro or filtro in everything or filtro.lower() in c.lower()
            or (filtro.lower() in subtitles and ("subs-fetch" in c or "yt-dlp" in c))]
    victims = []
    for p, c in tops:
        victims.append((p, c))
    all_pids = []
    for p, _ in victims:
        all_pids += [p] + descendants(p)
    _, ppid = procs_table()
    up = set()
    for p, _ in victims:                      # the shell that started a victim is what the ledger may hold the pid of
        q, n = ppid.get(p), 0
        while q and q > 1 and n < 8 and q != SELF:
            up.add(q)
            q, n = ppid.get(q), n + 1
    STOPPED[:] = list(dict.fromkeys(all_pids + sorted(up)))
    ledger_stopped(STOPPED)                   # BEFORE the signals: the gateway that sees its child die writes its own end, and must find the stop flag
    for p in all_pids:
        try:
            os.kill(p, signal.SIGTERM)
        except OSError:
            pass
    for _ in range(12):
        time.sleep(0.5)
        if not any(os.path.exists(f"/proc/{p}") and not open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()[0] in "ZX" for p in all_pids):
            break
    for p in all_pids:
        try:
            if os.path.exists(f"/proc/{p}") and open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()[0] not in "ZX":
                os.kill(p, signal.SIGKILL)
        except OSError:
            pass
    return [f"{p}: {c[:100]}" for p, c in victims]


def ledger_stopped(pids):
    """The work ledger (trabajos.py) is told these processes were stopped by the person, so the router does not report them as cut.
    Any failure is ignored: stopping must work without the ledger."""
    try:
        import importlib.machinery, importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        for path in ("/usr/local/bin/trabajos", os.path.join(here, "trabajos.py")):
            if os.path.isfile(path):
                spec = importlib.util.spec_from_file_location("aibridge_trabajos", path, loader=importlib.machinery.SourceFileLoader("aibridge_trabajos", path))
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                mod.stopped_by_person(pids)
                return
    except Exception:
        pass


def person_lang():
    """The person's chosen language (/settings language: es, ru or en), so the host writes the last message in it; "" when they have none or chose auto."""
    try:
        lang = json.load(open(os.environ.get("AIBRIDGE_PREFS", "/workdir/.prefs.json"))).get("lang")
    except (OSError, ValueError, AttributeError):
        return ""
    return lang if lang in ("es", "ru", "en") else ""


def write_request(mode, force):
    with open(REQ + ".tmp", "w") as f:
        json.dump({"ts": time.time(), "mode": mode, "force": force, "lang": person_lang()}, f)
    os.replace(REQ + ".tmp", REQ)


def pending_request():
    try:
        return json.load(open(REQ))
    except (OSError, ValueError):
        return None


# The English flags (shown); the older Spanish ones stay accepted, hidden (the controls plugin and bots' memories use them).
FLAG_EN = {"--anyway": "--igual", "--when-done": "--cuando-termine", "--status": "--estado", "--cancel": "--cancelar", "--stop": "--parar",
           "--user": "--usuario"}


def main(argv):
    argv = [FLAG_EN.get(a, a) for a in argv]
    user = "--usuario" in argv
    argv = [a for a in argv if a != "--usuario"]
    lang = L.for_person()
    dreaming = L.tr("💤 Dreaming", lang)      # the word of the host's last message (ops/wake/waker.py), as the person will see it
    if "--parar" in argv:
        rest = [a for a in argv if a != "--parar"]
        done = parar(rest[0] if rest else None)
        if done:
            ledger_stopped(STOPPED)
        if not done:
            print(L.tr("There was nothing to stop.", lang) if user else "nothing to stop")
            return 0
        print(L.tr("I stopped {n} job(s):\n{list}\nTo carry on with the subtitles: /jobs resume", lang, n=len(done),
                   list="\n".join("• " + d for d in done)) if user else "STOPPED\n" + "\n".join(done))
        return 0
    if "--cancelar" in argv:
        try:
            os.unlink(REQ)
            print(L.tr("Done, I cancelled the shutdown.", lang) if user else "OK: shutdown request withdrawn")
        except OSError:
            print(L.tr("There was no shutdown pending.", lang) if user else "there was no request")
        return 0
    work = running_work()
    if "--estado" in argv:
        req = pending_request()
        mode = str(req.get("mode")) if req else ""
        word = L.trc("shutdown mode", MODES[mode], lang) if mode in MODES else mode
        extra = "\n" + L.tr("Pending shutdown: {mode}", lang, mode=word) if req else ""
        print(("\n".join(work) if work else L.tr("nothing running", lang)) + extra)
        return 0
    if "--cuando-termine" in argv:
        write_request("cuando-termine", False)
        print((L.tr("Request received: I carry on with what is running and, when it ends and the container is off, I write you «💤 Dreaming».", lang) if work
               else L.tr("Request received: nothing is running; I write you «💤 Dreaming» when I am off (up to 1 minute).", lang))
              if user else "OK: request sent, the host stops me as soon as what is running ends" + ("" if work else " (nothing is running now: in under a minute)")
              + f". The «{dreaming}» message is written by the host at the end; do not say that you are asleep already.")
        return 0
    if work and "--igual" not in argv:
        if user:
            print(L.tr("Work is in progress, I am not shutting down yet:\n{list}\n\n/sleep now — I cut everything and go to sleep\n"
                       "/sleep later — I go to sleep when it ends\n/jobs stop — I only stop the downloads and stay awake", lang,
                       list="\n".join("• " + w for w in work)))
        else:
            print("WORK IS RUNNING, not shutting down yet:")
            print("\n".join("  " + l for l in work))
            print("-> Tell the person what would be cut and ask: shall I cut it and shut down (stack-sleep --anyway), wait until it ends "
                  "(stack-sleep --when-done) or carry on? If it is subs-fetch it resumes with: subs-fetch --all /workdir/descargas")
        return 3
    # --igual (--anyway) is the person's explicit "sleep anyway": forced even when this process list shows nothing, because the waker may still see
    # the gateway's counter above 0 (a leaked counter made "/dormir ya" an unforced request that was dropped twice)
    write_request("ahora", bool(work) or "--igual" in argv)
    if user:
        print(L.tr("Request received. I close this turn and, when the container is really off (up to 1 minute), I write you «💤 Dreaming»: "
                   "that will be my last message.", lang)
              + (" " + L.tr("{n} running job(s) are cut: the subtitles resume with /jobs resume.", lang, n=len(work)) if work else ""))
    else:
        print("OK: shutdown request sent. The host stops the container in under a minute, as soon as this turn ends."
              + (f" {len(work)} running process(es) are cut." if work else ""))
        print(f"-> Say in one line that the request is sent, that you are not asleep yet and that the last message («{dreaming}») "
              "is written by the host when the container has stopped. Write nothing after it and do not say \"shut down\" or \"until next time\".")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
