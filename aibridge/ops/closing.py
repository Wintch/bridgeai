#!/usr/bin/env python3
"""The close of a round (K4), run by `ops/pipeline.sh deploy` at its end, or by hand:
  python3 ops/closing.py [--deploy-rc N] [--wait-min M] [--no-wait]

One block, the operator's closing checklist (2026-11-28) minus what needs a person:
  1. repos: uncommitted files and commits not pushed, for this repo and the others in CLOSE_REPOS;
  2. the deploy's rc (0 = every stack, 3 = awake stacks left to the waker);
  3. ops/after_batch.py (read-only checks): NEW failures (something to tell people) apart from the known ones;
  4. sleep: waits up to M minutes (default 25) until the machines in CLOSE_MACHINES (default pve4,aishur) are asleep, read from the wake
     service's /estado on the always-on host (WAKE_URL), never by ssh into them: a login counts as activity and keeps a host up.
Ends with "CIERRE OK" or what is pending. With NEW failures, the block also goes to CLOSE_NOTIFY_CMD on stdin (a command that sends it
to the operator's ops bot; nothing is sent when it is unset). Exit 1 only when something NEW failed; a machine still awake after the wait
or an unpushed commit is said, not failed.

Settings: the environment or BUILD_DIR/after_batch.env (KEY=VALUE, read, never run): WAKE_URL (the wake service's …/despertar address;
/estado is next to it), CLOSE_REPOS (the operator's other repos, paths separated by ':'; this repo is always first), CLOSE_MACHINES,
CLOSE_NOTIFY_CMD.
"""
import argparse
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


def main(argv=None):
    ap = argparse.ArgumentParser(description="the close of a round (K4)")
    ap.add_argument("--deploy-rc", type=int)
    ap.add_argument("--wait-min", type=float, default=25)
    ap.add_argument("--no-wait", action="store_true")
    a = ap.parse_args(argv)
    conf = load_conf()
    lines, pending = ["== CIERRE =="], []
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
    machines = [m.strip() for m in conf.get("CLOSE_MACHINES", "pve4,aishur").split(",") if m.strip()]
    if conf.get("WAKE_URL"):
        minutes = 0 if a.no_wait else a.wait_min
        if minutes:
            print(f"(espero hasta {minutes:g} min a que se duerman {', '.join(machines)}, mirando el despertador; Ctrl-C corta solo la espera)", flush=True)
        try:
            state, took = wait_asleep(conf["WAKE_URL"], machines, minutes)
        except KeyboardInterrupt:
            state, took = machines_awake(conf["WAKE_URL"], machines), None
        awake = [m for m, v in state.items() if v]
        unknown = [m for m, v in state.items() if v is None]
        lines.append("4. Sueño: " + ", ".join(f"{m} " + {True: "despierta", False: "dormida", None: "sin dato"}[v] for m, v in state.items())
                     + (f" (esperé {took:g} min)" if took else ""))
        if awake:
            pending.append("máquinas despiertas")
    else:
        lines.append("4. Sueño: sin WAKE_URL, no se miró")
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
