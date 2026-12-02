#!/usr/bin/env python3
"""The close of a round (K4), run by `ops/pipeline.sh deploy` at its end, or by hand:
  python3 ops/closing.py [--deploy-rc N] [--wait-min M] [--no-wait] [--sleep-later]
  python3 ops/closing.py --sleep-watch [--wait-min M]     (started by --sleep-later; not by hand)

One block, the operator's closing checklist (2026-11-28) minus what needs a person:
  1. repos: uncommitted files and commits not pushed, for this repo and the others in CLOSE_REPOS; and any worktree of this repo whose
     CHANGELOG holds a deploy entry origin/main does not have ("changelog sin subir": the deploy writes it in its own worktree, B33);
     and any gate.py of a test (under /tmp or in a worktree) still running on this machine, read from /proc (B36, never killed: said);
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


def unshipped_changelogs(repo, path="aibridge/CHANGELOG.md"):
    """[(worktree, [deploy sha, ...])]: worktrees of REPO whose CHANGELOG has an entry ("## <sha> — date", written by ops/pipeline.sh
    deploy in its own worktree) that origin/main does not have. On 2026-11-28/29 six of them were never committed and the public
    changelog missed them for two days (B33): nothing said so. Never raises; a git failure gives [] (the close says nothing it cannot see)."""
    import re
    try:
        rc, main_txt = git(repo, "show", f"origin/main:{path}")
        rc2, wts = git(repo, "worktree", "list", "--porcelain")
        if rc != 0 or rc2 != 0:
            return []
        shipped = set(re.findall(r"^## (\w+) ", main_txt, re.M))
        out = []
        for line in wts.splitlines():
            if not line.startswith("worktree "):
                continue
            wt = line[len("worktree "):]
            rc3, diff = git(wt, "diff", "--", path)
            if rc3 != 0 or not diff:
                continue
            new = [h for h in re.findall(r"^\+## (\w+) ", diff, re.M) if h not in shipped]
            if new:
                out.append((wt, new))
        return out
    except (OSError, subprocess.SubprocessError):
        return []


def stray_gates(proc="/proc", uptime_s=None):
    """[(pid, script, cwd, age_s or None)]: gate.py processes of a test left running on THIS machine (B36). On 2026-12-01 two gate.py
    started by gate_selftest hours earlier lost their temp folder with the docker/sudo stubs, fell through to the real docker and sudo,
    stopped the operator's llm container and changed the card's power limit. A process counts when its script or its working folder is
    under /tmp or /var/tmp, or in a worktree (a folder named bridgeai-wt-*), or its environment carries GATE_TEST_PARENT or
    GATE_TEST_SENTINEL. Read from `proc` (a root folder, so the test can use a fake tree): never pgrep, never ssh, and nothing is killed.
    A battery that is running right now shows up too: look at its age. Never raises."""
    out = []
    try:
        names = os.listdir(proc)
    except OSError:
        return out
    try:
        up = uptime_s if uptime_s is not None else float(open(os.path.join(proc, "uptime")).read().split()[0])
    except (OSError, ValueError, IndexError):
        up = None
    for n in sorted((x for x in names if x.isdigit()), key=int):
        d = os.path.join(proc, n)
        try:
            argv = [x for x in open(os.path.join(d, "cmdline"), "rb").read().decode("utf-8", "replace").split("\0") if x]
        except OSError:
            continue
        script = next((x for x in argv[:4] if os.path.basename(x) == "gate.py"), None)   # python [-I] .../gate.py: not an editor or grep on it
        if not script:
            continue
        try:
            cwd = os.readlink(os.path.join(d, "cwd"))
        except OSError:
            cwd = ""
        if not os.path.isabs(script) and cwd:
            script = os.path.normpath(os.path.join(cwd, script))
        try:
            env = open(os.path.join(d, "environ"), "rb").read()
        except OSError:
            env = b""
        in_test = lambda path: path.startswith(("/tmp/", "/var/tmp/")) or "/bridgeai-wt-" in path   # noqa: E731
        if not (in_test(script) or in_test(cwd + "/") or b"GATE_TEST_PARENT=" in env or b"GATE_TEST_SENTINEL=" in env):
            continue
        age = None
        try:
            start = int(open(os.path.join(d, "stat")).read().rsplit(")", 1)[1].split()[19])
            if up is not None:
                age = max(0, int(up - start / os.sysconf("SC_CLK_TCK")))
        except (OSError, ValueError, IndexError):
            pass
        out.append((int(n), script, cwd, age))
    return out


def run_after_batch():
    """(rc, NEW names, STILL names, its summary line) of ops/after_batch.py."""
    try:
        r = subprocess.run([sys.executable, os.path.join(HERE, "after_batch.py")], capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        return 2, [], [], "after_batch no terminó en 15 min"
    out = r.stdout + r.stderr
    new = re.search(r"NEW \(probably this batch\): (.*)", out)
    still = re.search(r"STILL failing: (.*)", out)
    summary = next((l.strip() for l in out.splitlines() if re.search(r"\d+ checks in|^INCOMPLETE:", l.strip())), "after_batch: sin resumen")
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


ID_IN_PARENS = re.compile(r"\(([^()]{1,200})\)")
ITEM_ID = re.compile(r"^[A-Z]{1,2}[0-9]{1,3}[a-z]?$")
SEC_ID = re.compile(r"^SEC-[A-Z]+-[0-9]+$")
LEAD_ID = re.compile(r"^([A-Z]{1,2}[0-9]{1,3}[a-z]?):\s")          # "S7: ..." at the start of a subject
ROW_ID = re.compile(r"^\|\s*([A-Z]{1,2}[0-9]{1,3}[a-z]?)\s*\|")
# Done is read from the status, never from free text: the cell right after the id starts with "**hecho" / "✅" (not "hecho en rama",
# not "Paso 1 hecho", not "(3) hecho": partial), or the row's last cell (bloqueantes' Estado) starts with "resuelto" / "hecho".
DONE_FIRST = re.compile(r"^\**\s*(hecho(?! en rama)|✅)", re.I)
DONE_LAST = re.compile(r"^\**\s*(resuelto|hecho)(?!.*\ben rama\b)(?!.*\(rama\b)", re.I)   # done on a branch only is not done, in either column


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


def row_done(line):
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    return len(cells) > 1 and (bool(DONE_FIRST.match(cells[1])) or (len(cells) > 2 and bool(DONE_LAST.match(cells[-1]))))


def list_status(folder):
    """{id: done?} from the newest pendientes-*.md and bloqueantes.md; an id is done when ANY of its rows says so in its status."""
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
                status[m.group(1)] = status.get(m.group(1), False) or row_done(line)
    return status


def ids_in_subject(subject):
    """Item ids a subject names: "S7: ..." at its start, and in each parenthesized group, per segment (split on , and ;), the id that opens
    the segment ("(S10 step 1)" -> S10; "(MiniMax H3, ...)" -> nothing), or every token when the segment is only ids ("P14/P15", "T4+T5",
    "K4-K6", "SEC-POL-14" skipped). Known limit: a segment opened by a name shaped like an id ("(T4 GPU)", "(A100, T4)") cannot be told from
    "(S10 step 1)"; an id no list knows only goes to the "named and in no list" line, a list id would show as to review."""
    out = []
    m = LEAD_ID.match(subject)
    if m:
        out.append(m.group(1))
    for group in ID_IN_PARENS.findall(subject):
        for seg in re.split(r"\s*[,;]\s*", group.strip()):
            words = seg.split()
            if not words:
                continue
            parts = [w.strip(".:") for w in re.split(r"[/+\-–]", words[0]) if w.strip(".:")] if not SEC_ID.match(words[0]) else []
            parts = [x for x in parts if not SEC_ID.match(x) and x not in ("SEC", "POL") and not x.isdigit()]   # "S5/SEC-POL-13" -> S5
            if parts and all(ITEM_ID.match(x) for x in parts):
                out += parts
    return out


def head_of(repo):
    for ref in ("origin/main", "HEAD"):
        r = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "-q", ref], capture_output=True, text=True, timeout=10)
        if r.returncode == 0 and r.stdout.strip():
            return ref, r.stdout.strip()
    return None, None


def commit_ids(repo, since_sha=None, since_time=None):
    """[(id, short hash)] named by the commits that reached main since the last close: `since_sha..origin/main` (a branch merged later is
    still seen, whatever its commit date), else commits after since_time. Raises RuntimeError when git cannot answer."""
    ref, _ = head_of(repo)
    if not ref:
        raise RuntimeError("no origin/main or HEAD")
    args = [f"{since_sha}..{ref}"] if since_sha else [ref, "--since=" + time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(since_time or 0))]
    r = subprocess.run(["git", "-C", repo, "log", *args, "--format=%h%x09%s"], capture_output=True, text=True, timeout=30)
    if r.returncode != 0 and since_sha:   # the recorded commit is gone (history rewritten): fall back to the date
        return commit_ids(repo, None, since_time)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "git log failed").strip()[:120])
    out = []
    for line in r.stdout.splitlines():
        h, _, subject = line.partition("\t")
        out += [(i, h) for i in ids_in_subject(subject)]
    return out


def list_lag(repo, folder, since_time=None, since_sha=None):
    """(lag, unknown): ids the commits name that the lists know but do not mark done [(id, [hashes])], and ids no list knows; None when
    there are no lists."""
    status = list_status(folder)
    if status is None:
        return None
    lag, unknown = {}, {}
    for i, h in commit_ids(repo, since_sha, since_time):
        if i not in status:
            unknown.setdefault(i, []).append(h)
        elif not status[i]:
            lag.setdefault(i, []).append(h)
    return sorted(lag.items()), sorted(unknown)


def last_close_path(conf):
    return os.path.join(conf.get("BUILD_DIR") or os.environ.get("BUILD_DIR", "/mnt/nvme/bridgeai-build"), "out", "closing-last.json")


def list_step(conf):
    """The close's step 5 line and whether it is something pending. Never raises: a failure is said, and the window does not move."""
    try:
        rec = json.load(open(last_close_path(conf)))
    except (OSError, ValueError):
        rec = {}
    if not isinstance(rec, dict) or not isinstance(rec.get("at"), (int, float)) or rec["at"] < 1_000_000_000:
        rec = {}   # a corrupt or foreign record: start again from the last three days (it is rewritten after this look)
    if not isinstance(rec.get("sha"), str) or not re.fullmatch(r"[0-9a-f]{7,40}", rec.get("sha") or ""):
        rec.pop("sha", None)
    try:
        got = list_lag(REPO, notes_dir(), rec.get("at") or time.time() - 3 * 86400, rec.get("sha"))
        if got is None:
            return "5. Lista: no encontré local-notes (pendientes/bloqueantes): no se miró", False
        lag, unknown = got
        _, sha = head_of(REPO)
    except Exception as e:   # noqa: BLE001 (the close must still print and alert; this step is informative)
        return f"5. Lista: no se pudo mirar ({type(e).__name__}: {str(e)[:80]})", False
    try:
        os.makedirs(os.path.dirname(last_close_path(conf)), exist_ok=True)
        with open(last_close_path(conf) + ".tmp", "w") as f:
            json.dump({"at": int(time.time()), "sha": sha}, f)
        os.replace(last_close_path(conf) + ".tmp", last_close_path(conf))
    except OSError:
        pass
    extra = f" · nombrados y en ninguna lista: {', '.join(unknown[:8])}" if unknown else ""
    if lag:
        # a commit that names an item is progress, not proof it is finished: these are to look at, mark done or note the progress
        return (f"5. Lista: {len(lag)} ítem(s) con commits desde el último cierre y sin marcar hecho (revisar: terminado o avance): "
                + ", ".join(f"{i} ({' '.join(hs[:3])})" for i, hs in lag) + extra), True
    return "5. Lista: al día con los commits desde el último cierre" + extra, False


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
    for wt, shas in unshipped_changelogs(REPO):
        lines.append(f"   changelog sin subir: {os.path.basename(wt)} tiene la entrada de {', '.join(shas)} y main no: "
                     f"commitearla y subirla antes de borrar ese worktree")
        if "changelog de un deploy sin subir" not in pending:
            pending.append("changelog de un deploy sin subir")
    for pid, script, cwd, age in stray_gates(os.environ.get("CLOSE_PROC_DIR", "/proc")):
        lines.append(f"   gate.py de prueba corriendo: pid {pid} ({script}" + (f", hace {age // 60} min" if age is not None else "") + "); "
                     "si su test ya terminó es un huérfano con el PATH del sistema (B36): matarlo a mano (esto no mata nada)")
        if "gate.py de prueba corriendo" not in pending:
            pending.append("gate.py de prueba corriendo")
    if a.deploy_rc is not None:
        lines.append("2. Deploy: " + {0: "todos los stacks en la imagen nueva", 3: "algunos stacks despiertos: el waker los actualiza al quedar quietos"}
                     .get(a.deploy_rc, f"terminó con rc {a.deploy_rc}"))
        if a.deploy_rc not in (0, 3):
            pending.append("el deploy falló")
    rc, new, still, summary = run_after_batch()
    lines.append(f"3. after_batch: {summary}")
    if rc == 3:      # B24: a pass that lost a host (asleep or gone partway) checked nothing it could count: not a clean close
        pending.append("after_batch incompleto (un equipo se durmió o dejó de responder; no se comparó ni se guardó la línea de base)")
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
    line5, behind = list_step(conf)
    lines.append(line5)
    if behind:
        pending.append("lista para revisar")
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
