#!/usr/bin/env python3
"""The close of a round (K4), run by `ops/pipeline.sh deploy` at its end, or by hand:
  python3 ops/closing.py [--deploy-rc N] [--wait-min M] [--no-wait] [--sleep-later]
  python3 ops/closing.py --sleep-watch [--wait-min M]     (started by --sleep-later; not by hand)

One block, the operator's closing checklist (2026-11-28) minus what needs a person:
  1. repos: uncommitted files and commits not pushed, for this repo and the others in CLOSE_REPOS;
  2. the deploy's rc (0 = every stack, 3 = awake stacks left to the waker);
  3. ops/after_batch.py (read-only checks): NEW failures (something to tell people) apart from the known ones;
  4. sleep: waits up to M minutes (default 25) until the machines in CLOSE_MACHINES (default pve4,aishur) are asleep, read from the wake
     service's /estado on the always-on host (WAKE_URL), never by ssh into them: a login counts as activity and keeps a host up.
     With --sleep-later (what ops/pipeline.sh uses) the close does not wait: it reports the rest at once and a detached watcher
     (--sleep-watch) waits for the sleep, writes BUILD_DIR/out/sleep-watch.json, shows a desktop notice on the operator's machine
     (notify-send, when there is a session) and sends one line to CLOSE_NOTIFY_CMD when set. The next close prints that result first.
     The wait was 11-22 min of every deploy (2026-11-30) while the deploy's own work took about 4.
  5. the list (B22): item ids that commits since the last close name in parentheses ("(K4)", "(S2, SEC-POL-14)") but that the operator's
     pending lists (local-notes/pendientes-*.md, the newest, and local-notes/bloqueantes.md; never in git) do not mark done ("hecho",
     "resuelto" or ✅ in any row of that id). On 2026-11-30, 14 items were found done but unmarked by hand. Only those two files: other
     notes (red-de-tareas, red.yaml) number their own nodes and the same id means something else there. CLOSE_NOTES overrides the folder
     (default: the main checkout's local-notes, found through git even from a deploy worktree).
Ends with "CIERRE OK" or what is pending. With NEW failures, the block also goes to CLOSE_NOTIFY_CMD on stdin (a command that sends it
to the operator's ops bot; nothing is sent when it is unset). Exit 1 only when something NEW failed; a machine still awake after the wait
or an unpushed commit is said, not failed.

Settings: the environment or BUILD_DIR/after_batch.env (KEY=VALUE, read, never run): WAKE_URL (the wake service's …/despertar address;
/estado is next to it), CLOSE_REPOS (the operator's other repos, paths separated by ':'; this repo is always first), CLOSE_MACHINES,
CLOSE_NOTIFY_CMD.
"""
import argparse
import shutil
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))


def load_conf(build_dir=None):
    conf = {}
    path = os.path.join(build_dir or os.environ.get("BUILD_DIR", "/mnt/nvme/bridgeai-build"), "after_batch.env")
    try:
        for line in open(path):
            m = re.match(r"\s*([A-Z_][A-Z0-9_]*)=(.*)$", line)
            if m:
                conf[m.group(1)] = m.group(2).strip().strip("'\"")
    except OSError:
        pass
    for k in ("WAKE_URL", "CLOSE_REPOS", "CLOSE_MACHINES", "CLOSE_NOTIFY_CMD"):
        if os.environ.get(k):
            conf[k] = os.environ[k]
    return conf


def git(repo, *args):
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout


def repo_line(repo):
    """One line: the repo's name, files not committed (tracked / new) and commits not pushed. None when it is not a repo here."""
    rc, top = git(repo, "rev-parse", "--show-toplevel")
    if rc != 0:
        return None
    _, st = git(repo, "status", "--porcelain")
    mod = sum(1 for l in st.splitlines() if l and not l.startswith("??"))
    new = sum(1 for l in st.splitlines() if l.startswith("??"))
    rc, ahead = git(repo, "rev-list", "--count", "@{u}..HEAD")
    _, branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    push = f"{ahead.strip()} sin subir" if rc == 0 else "sin rama remota"
    clean = mod == 0 and rc == 0 and ahead.strip() == "0"
    text = f"{os.path.basename(top.strip())} ({branch.strip()}): " + ("todo commiteado y subido" if clean else f"{mod} archivo(s) sin commitear, {push}") \
        + (f"; {new} archivo(s) nuevo(s) sin seguir" if new else "")
    return text, clean


def run_after_batch():
    """(rc, NEW names, STILL names, its summary line) of ops/after_batch.py."""
    try:
        r = subprocess.run([sys.executable, os.path.join(HERE, "after_batch.py")], capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        return 2, [], [], "after_batch no terminó en 15 min"
    out = r.stdout + r.stderr
    new = re.search(r"NEW \(probably this batch\): (.*)", out)
    still = re.search(r"STILL failing: (.*)", out)
    summary = next((l.strip() for l in out.splitlines() if re.search(r"\d+ checks in", l)), "after_batch: sin resumen")
    names = lambda m: [x.strip() for x in m.group(1).split(",") if x.strip()] if m else []
    return r.returncode, names(new), names(still), summary


def machines_awake(wake_url, machines, fetch=None):
    """{machine: True/False/None} from the wake service's /estado (None: not listed, or the service did not answer)."""
    base = re.sub(r"/despertar.*$", "", wake_url.rstrip("/"))
    try:
        if fetch:
            data = fetch(base + "/estado")
        else:
            with urllib.request.urlopen(base + "/estado", timeout=10) as r:
                data = json.load(r)
    except Exception:
        return {m: None for m in machines}
    return {m: (data.get(m) or {}).get("despierta") if isinstance(data.get(m), dict) else None for m in machines}


def wait_asleep(wake_url, machines, minutes, every=30, fetch=None, sleep=time.sleep, now=time.monotonic):
    t0 = now()
    state = machines_awake(wake_url, machines, fetch)
    while minutes > 0 and any(v for v in state.values()) and now() - t0 < minutes * 60:
        sleep(every)
        state = machines_awake(wake_url, machines, fetch)
    return state, round((now() - t0) / 60, 1)


ID_IN_PARENS = re.compile(r"\(([^()]{1,80})\)")
ITEM_ID = re.compile(r"^[A-Z]{1,2}[0-9]{1,3}[a-z]?$")
ROW_ID = re.compile(r"^\|\s*([A-Z]{1,2}[0-9]{1,3}[a-z]?)\s*\|")
DONE = re.compile(r"hecho|resuelto|✅", re.I)


def notes_dir(repo=None):
    """CLOSE_NOTES, else <main checkout>/local-notes (a linked worktree's common git dir is the main checkout's .git)."""
    if os.environ.get("CLOSE_NOTES"):
        return os.environ["CLOSE_NOTES"]
    try:
        common = subprocess.run(["git", "-C", repo or REPO, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return os.path.join(os.path.dirname(common), "local-notes") if common else None


def list_status(folder):
    """{id: done?} from the newest pendientes-*.md and bloqueantes.md; an id is done when ANY of its rows says so."""
    if not folder or not os.path.isdir(folder):
        return None
    files = sorted(f for f in os.listdir(folder) if re.match(r"^pendientes-\d{4}-\d{2}-\d{2}\.md$", f))[-1:] + ["bloqueantes.md"]
    status = {}
    for f in files:
        try:
            lines = open(os.path.join(folder, f), encoding="utf-8", errors="replace").read().splitlines()
        except OSError:
            continue
        for line in lines:
            m = ROW_ID.match(line)
            if m:
                status[m.group(1)] = status.get(m.group(1), False) or bool(DONE.search(line))
    return status


def commit_ids(repo, since):
    """[(id, short hash)] named in parentheses by the commits of origin/main (HEAD if no remote) after `since` (epoch)."""
    out = []
    for ref in ("origin/main", "HEAD"):
        iso = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(since))   # git reads an ISO date with its zone; "@epoch" it does not
        r = subprocess.run(["git", "-C", repo, "log", ref, f"--since={iso}", "--format=%h%x09%s"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            break
    for line in r.stdout.splitlines():
        h, _, subject = line.partition("\t")
        for group in ID_IN_PARENS.findall(subject):
            for tok in re.split(r"[,/;]\s*|\s+", group.strip()):
                if ITEM_ID.match(tok):
                    out.append((tok, h))
    return out


def list_lag(repo, folder, since):
    """Ids the commits since `since` name that the lists know but do not mark done: [(id, [hashes])]; None when there are no lists."""
    status = list_status(folder)
    if status is None:
        return None
    lag = {}
    for i, h in commit_ids(repo, since):
        if i in status and not status[i]:
            lag.setdefault(i, []).append(h)
    return sorted(lag.items())


def last_close_path(conf):
    return os.path.join(conf.get("BUILD_DIR") or os.environ.get("BUILD_DIR", "/mnt/nvme/bridgeai-build"), "out", "closing-last.json")


def sleep_line(state, took):
    return ", ".join(f"{m} " + {True: "despierta", False: "dormida", None: "sin dato"}[v] for m, v in state.items()) + (f" (esperé {took:g} min)" if took else "")


def watch_path(conf):
    return os.path.join(conf.get("BUILD_DIR") or os.environ.get("BUILD_DIR", "/mnt/nvme/bridgeai-build"), "out", "sleep-watch.json")


def sleep_watch(conf, machines, minutes, wait=None, notify=None, clock=time.time):
    """The detached half of --sleep-later: wait, record, tell. Returns the record."""
    wait = wait or (lambda: wait_asleep(conf["WAKE_URL"], machines, minutes))
    start = clock()
    state, took = wait()
    rec = {"started": int(start), "ended": int(clock()), "minutes": took, "state": state, "line": sleep_line(state, took)}
    path = watch_path(conf)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w") as f:
            json.dump(rec, f)
        os.replace(path + ".tmp", path)
    except OSError:
        pass
    awake = [m for m, v in state.items() if v]
    text = (f"⚠️ cierre: {', '.join(awake)} sigue(n) despierta(s) después de {took:g} min" if awake else f"💤 cierre: {rec['line']}")
    (notify or default_notify)(conf, text)
    return rec


def default_notify(conf, text):
    if shutil.which("notify-send") and (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        subprocess.run(["notify-send", "bridgeai", text], timeout=10, check=False)
    if conf.get("CLOSE_NOTIFY_CMD"):
        try:
            subprocess.run(shlex.split(conf["CLOSE_NOTIFY_CMD"]), input=text, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass


def spawn_watcher(minutes):
    """Start --sleep-watch detached: its own session, no inherited descriptors (the pipeline's lane lock stays the pipeline's)."""
    log = os.path.join(os.environ.get("BUILD_DIR", "/mnt/nvme/bridgeai-build"), "logs", "sleep-watch.log")
    try:
        os.makedirs(os.path.dirname(log), exist_ok=True)
        out = open(log, "a")
    except OSError:
        out = subprocess.DEVNULL
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "--sleep-watch", "--wait-min", f"{minutes:g}"], stdin=subprocess.DEVNULL,
                     stdout=out, stderr=out, start_new_session=True, close_fds=True)


def main(argv=None, spawn=None):
    ap = argparse.ArgumentParser(description="the close of a round (K4)")
    ap.add_argument("--deploy-rc", type=int)
    ap.add_argument("--wait-min", type=float, default=25)
    ap.add_argument("--no-wait", action="store_true")
    ap.add_argument("--sleep-later", action="store_true")
    ap.add_argument("--sleep-watch", action="store_true")
    a = ap.parse_args(argv)
    conf = load_conf()
    machines = [m.strip() for m in conf.get("CLOSE_MACHINES", "pve4,aishur").split(",") if m.strip()]
    if a.sleep_watch:
        if conf.get("WAKE_URL"):
            sleep_watch(conf, machines, a.wait_min)
        return 0
    lines, pending = ["== CIERRE =="], []
    try:
        prev = json.load(open(watch_path(conf)))
        lines.append(f"0. Sueño del cierre anterior ({time.strftime('%d/%m %H:%M', time.localtime(prev['ended']))}): {prev['line']}")
    except (OSError, ValueError, KeyError, TypeError):
        pass
    repos = [REPO] + [os.path.expanduser(p) for p in conf.get("CLOSE_REPOS", "").split(":") if p.strip()]
    lines.append("1. Repos:")
    for r in repos:
        got = repo_line(r)
        if got:
            lines.append("   " + got[0])
            if not got[1]:
                pending.append("repos sin commitear o sin subir")
    if a.deploy_rc is not None:
        lines.append("2. Deploy: " + {0: "todos los stacks en la imagen nueva", 3: "algunos stacks despiertos: el waker los actualiza al quedar quietos"}
                     .get(a.deploy_rc, f"terminó con rc {a.deploy_rc}"))
        if a.deploy_rc not in (0, 3):
            pending.append("el deploy falló")
    rc, new, still, summary = run_after_batch()
    lines.append(f"3. after_batch: {summary}")
    if new:
        lines.append("   NUEVAS (hay que avisar): " + ", ".join(new))
    if still:
        lines.append("   conocidas: " + ", ".join(still))
    if conf.get("WAKE_URL") and a.sleep_later and not a.no_wait:
        (spawn or spawn_watcher)(a.wait_min)
        lines.append(f"4. Sueño: lo vigila un proceso aparte hasta {a.wait_min:g} min (aviso en el escritorio y en el próximo cierre)")
    elif conf.get("WAKE_URL"):
        minutes = 0 if a.no_wait else a.wait_min
        if minutes:
            print(f"(espero hasta {minutes:g} min a que se duerman {', '.join(machines)}, mirando el despertador; Ctrl-C corta solo la espera)", flush=True)
        try:
            state, took = wait_asleep(conf["WAKE_URL"], machines, minutes)
        except KeyboardInterrupt:
            state, took = machines_awake(conf["WAKE_URL"], machines), None
        awake = [m for m, v in state.items() if v]
        unknown = [m for m, v in state.items() if v is None]
        lines.append("4. Sueño: " + sleep_line(state, took))
        if awake:
            pending.append("máquinas despiertas")
    else:
        lines.append("4. Sueño: sin WAKE_URL, no se miró")
    try:
        since = json.load(open(last_close_path(conf)))["at"]
    except (OSError, ValueError, KeyError, TypeError):
        since = time.time() - 3 * 86400   # no earlier close recorded: the last three days
    lag = list_lag(REPO, notes_dir(), since)
    if lag is None:
        lines.append("5. Lista: no encontré local-notes (pendientes/bloqueantes): no se miró")
    elif lag:
        # a commit that names an item is progress, not proof it is finished: these are to look at, mark done or note the progress
        lines.append(f"5. Lista: {len(lag)} ítem(s) con commits desde el último cierre y sin marcar hecho (revisar: terminado o avance): "
                     + ", ".join(f"{i} ({' '.join(hs[:3])})" for i, hs in lag))
        pending.append("lista para revisar")
    else:
        lines.append("5. Lista: al día con los commits desde el último cierre")
    try:
        os.makedirs(os.path.dirname(last_close_path(conf)), exist_ok=True)
        with open(last_close_path(conf) + ".tmp", "w") as f:
            json.dump({"at": int(time.time())}, f)
        os.replace(last_close_path(conf) + ".tmp", last_close_path(conf))
    except OSError:
        pass
    lines.append("CIERRE OK" if not new and not pending else "CIERRE con pendientes: " + "; ".join(dict.fromkeys((["fallas NUEVAS"] if new else []) + pending)))
    block = "\n".join(lines)
    print(block)
    if new and conf.get("CLOSE_NOTIFY_CMD"):
        try:
            subprocess.run(shlex.split(conf["CLOSE_NOTIFY_CMD"]), input=block, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"(no pude avisar al bot de ops: {type(e).__name__})")
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
