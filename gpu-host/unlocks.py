#!/usr/bin/env python3
"""Are the speed-ups and settings of a machine still in place? Read-only checks with an expected value each. Standard library only, no
root: runs on the GPU host (gpu_selfcheck.py and after_batch over ssh), on the stacks host and on the operator's PC (after_batch).

  unlocks.py gpu_host [--expect-json JSON] [--json]    the GPU host: unlock, persistence, power caps, CPU, service flags, ComfyUI version
  unlocks.py docker_host [--expect-json JSON]          the stacks host: zram swap, CPU governor, memory
  unlocks.py pc [--expect-json JSON]                   the operator's PC: home-model flags, its power cap, driver, CPU, PCIe, memory

Each item ends ok, drift (it moved away from the expected value), unknown (it could not be read) or record (no expected value yet: the
operator decides it first). Prints one line per item, `UNLOCK <item> ok|fail <detail>`; only drift is a fail. Exit 0 always.

Expected values: DEFAULTS below, under the JSON given with --expect-json, or the untracked gpu-host/unlocks.json next to host.env (same
shape as aibridge/ops/unlocks.json.example). The service flags and power caps expected on the GPU host are not written here: they are
read from run_services.sh and power_profiles.conf of this repo (host.env resolves their ${VAR:-default}), so a change there is a change
of the expectation. Memory speed and DIMM count need root (dmidecode): a root oneshot writes /run/bridgeai/hwfacts.json
({"dimms": N, "configured_mts": M}); without it those items are unknown.
Values read from a container's environment are filtered to the few names checked here: a token in it is never read into the result.
"""
import json
import os
import re
import shlex
import subprocess
import sys

try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:                                                       # run from stdin (python3 - ...)
    HERE = os.getcwd()
if not os.path.exists(os.path.join(HERE, "run_services.sh")):
    HERE = None                                                         # not the repo's gpu-host/: only --expect-json counts

# A machine's own hardware (driver, PCIe slot, memory, zram size) has no default here: it is recorded until the operator writes it in the
# untracked unlocks.json (BUILD_DIR/unlocks.json, gpu-host/unlocks.json), so another machine never reads as drift.
DEFAULTS = {
    "gpu_host": {"persistence": "Enabled", "cpu_driver": "active", "epp": "performance", "governor": None, "boost": "1",
                 "rest_cap_w": None, "unlock_ratio_min": 0.75, "cap_tolerance_w": 1.0},
    "pc": {"llm_unit": "bridgeai-llm-pc.service", "llm_flags": "-fa on -ub 1024 -b 2048 -c 81920 -np 2 -kvu --no-cache-idle-slots",
           "llm_service": "llm", "driver": None, "persistence": None, "governor": "schedutil", "boost": "1", "pcie_gen": None,
           "pcie_width": None, "ram_mts": None, "dimms": None, "cap_tolerance_w": 1.0},
    "docker_host": {"zram_gb": None, "zram_slack": 0.1, "governor": None, "ram_mts": None, "dimms": None},
}
HWFACTS = "/run/bridgeai/hwfacts.json"
COMFY_BENCHED = "comfy_benched.json"     # in bench_gate's home: the ComfyUI commit its last image/video numbers were measured on
CPU = "/sys/devices/system/cpu"
CHECKED_SERVICES = ("llm", "imggen", "vidgen")
ENV_CHECKED = ("COMFY_ARGS", "TRITON_CACHE_DIR")                         # the only environment names ever read from a container
HOST_ARGS = {"-m", "--model", "--mmproj", "--alias", "--slot-save-path"}  # per-host values (host.env): not compared
GATE_SERVICES = ("upscaler", "transcoder", "stt", "llm", "tts", "tts-hq", "imggen", "vidgen", "vidpost", "mosher")
LEDGER_TAIL = 65536
LEDGER_DAYS = 7


# ------------------------------------------------------------------------------------------------------------------- access
def run(argv, timeout=15):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, ""


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def read_tail(path, n=LEDGER_TAIL):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - n))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return None


def jload(text):
    try:
        d = json.loads(text) if text else None
    except ValueError:
        return None
    return d


# ---------------------------------------------------------------------------------------------------------- pure: repo files
def parse_env(text):
    """KEY=VALUE lines (host.env), never sourced."""
    out = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        k, sep, v = line.partition("=")
        k, v = k.strip(), v.strip()
        if sep and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            out[k] = v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"" else v
    return out


def profile_caps(text, gpu_name):
    """{service: watts} of the power_profiles.conf section that matches the card (a section name is a case-insensitive part of the name)."""
    out, cur = {}, None
    for line in (text or "").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.fullmatch(r"\[(.+)\]", line)
        if m:
            cur = m.group(1).strip().lower()
            continue
        k, sep, v = line.partition("=")
        if sep and cur and gpu_name and cur in gpu_name.lower():
            try:
                out[k.strip()] = float(v.strip())
            except ValueError:
                pass
    return out


VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(:?[-+])?([^}]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def resolve(token, env):
    """A run_services.sh word with its ${VAR:-default} / ${VAR-default} / $VAR filled from host.env; None when it cannot be (an array,
    ${VAR:+...}, a variable with no value and no default)."""
    if "[@]" in token:
        return None
    bad = []

    def sub(m):
        name = m.group(1) or m.group(4)
        op, default = m.group(2), m.group(3)
        if op in (":+", "+"):
            bad.append(name)
            return ""
        if name in env and (env[name] != "" or op == "-"):
            return env[name]
        if op in (":-", "-"):
            return default
        bad.append(name)
        return ""
    out = VAR.sub(sub, token)
    return None if bad else out


def service_run(text, svc):
    """The words of `run <svc> ...` in run_services.sh (continuation lines joined), or None."""
    joined = re.sub(r"\\\n\s*", " ", text or "")
    for line in joined.splitlines():
        m = re.search(r"(?:^|\s|&&)run\s+" + re.escape(svc) + r"\s+(.*)$", line)
        if m:
            try:
                return shlex.split(m.group(1), comments=False)
            except ValueError:
                return None
    return None


IMAGE = re.compile(r"^[a-z][a-z0-9_.-]*:[A-Za-z0-9_.-]+$")


def pairs(args):
    """{flag: value or True} of a command line: a flag's value is the next word unless that is a flag too."""
    out, i = {}, 0
    while i < len(args):
        a = args[i]
        if a.startswith("-"):
            if i + 1 < len(args) and not args[i + 1].startswith("-"):
                out[a] = args[i + 1]
                i += 2
                continue
            out[a] = True
        i += 1
    return out


def expected_services(run_text, env):
    """{service: {"cmd": {flag: value}, "env": {NAME: value}, "tmpfs": {path: [options]}}} as run_services.sh creates the containers."""
    out = {}
    for svc in CHECKED_SERVICES:
        words = service_run(run_text, svc)
        if words is None:
            continue
        exp = {"cmd": {}, "env": {}, "tmpfs": {}}
        res = [resolve(re.sub(r",(?:uid|gid)=[^,]*", "", w), env) for w in words]   # the service uid is per host: not compared
        img = next((i for i, w in enumerate(res) if w and IMAGE.match(w)), None)
        opts = res[:img] if img is not None else res
        for i, w in enumerate(opts[:-1]):
            nxt = opts[i + 1]
            if w == "-e" and nxt and "=" in nxt:
                k, _, v = nxt.partition("=")
                if k in ENV_CHECKED:
                    exp["env"][k] = v
            elif w == "--tmpfs" and nxt and ":" in nxt:
                path, _, o = nxt.partition(":")
                exp["tmpfs"][path] = sorted(x for x in o.split(",") if x and not x.startswith(("uid=", "gid=")))
        if img is not None:
            cmd = [w for w in res[img + 1:] if w is not None]
            exp["cmd"] = {k: v for k, v in pairs(cmd).items() if k not in HOST_ARGS}
        out[svc] = exp
    return out


def expected_flags_text(flags):
    return pairs(shlex.split(flags or ""))


# ---------------------------------------------------------------------------------------------------------------- gathering
def smi(cmd, fields):
    rc, out = cmd(["nvidia-smi", "--query-gpu=" + ",".join(fields), "--format=csv,noheader,nounits"])
    if rc != 0 or not out.strip():
        return {}
    vals = [v.strip() for v in out.strip().splitlines()[0].split(",")]
    if len(vals) != len(fields):
        return {}
    return {f: (None if v in ("", "N/A") or v.startswith("[") else v) for f, v in zip(fields, vals)}


def strip(x):
    return x.strip() if isinstance(x, str) else None


def cpu_facts(rd):
    return {"cpu_driver": strip(rd(f"{CPU}/amd_pstate/status")), "epp": strip(rd(f"{CPU}/cpu0/cpufreq/energy_performance_preference")),
            "governor": strip(rd(f"{CPU}/cpu0/cpufreq/scaling_governor")), "boost": strip(rd(f"{CPU}/cpufreq/boost"))}


def hwfacts(rd):
    d = jload(rd(HWFACTS))
    return d if isinstance(d, dict) else None


def container_facts(cmd, svc):
    """{cmd, env (only ENV_CHECKED), tmpfs, image} of a container (created or running; nothing is started), or None."""
    rc, out = cmd(["docker", "inspect", svc, "--format", "{{json .Config.Cmd}}\t{{json .Config.Env}}\t{{json .HostConfig.Tmpfs}}\t{{.Image}}"])
    if rc != 0 or "\t" not in out:
        return None
    parts = out.strip().split("\t")
    if len(parts) != 4:
        return None
    c, e, t = (jload(p) for p in parts[:3])
    env = {}
    for kv in e if isinstance(e, list) else []:
        k, _, v = str(kv).partition("=")
        if k in ENV_CHECKED:                                           # never keep the rest: a service token lives in there
            env[k] = v
    tmpfs = {p: sorted(x for x in str(o).split(",") if x and not x.startswith(("uid=", "gid="))) for p, o in (t or {}).items()} if isinstance(t, dict) else {}
    return {"cmd": [str(x) for x in c] if isinstance(c, list) else [], "env": env, "tmpfs": tmpfs, "image": parts[3][7:19]}


def ledger_runs(text, now, days=LEDGER_DAYS):
    """The gate's usage.jsonl runs of the last days that were not a bench: [{service, start, end, limit_w}]."""
    out = []
    for line in (text or "").splitlines():
        d = jload(line)
        if not isinstance(d, dict) or d.get("bench") or not isinstance(d.get("limit_w"), (int, float)):
            continue
        if not isinstance(d.get("start"), (int, float)) or not isinstance(d.get("end"), (int, float)) or d["end"] < now - days * 86400:
            continue
        out.append({"service": d.get("service"), "start": d["start"], "end": d["end"], "limit_w": float(d["limit_w"])})
    return out


def gather_gpu_host(cmd=run, rd=read, tail=read_tail, env=None, state_dir=None, now=None):
    import time
    now = time.time() if now is None else now
    env = env or {}
    sd = state_dir or env.get("GATE_STATE_DIR") or os.path.join(os.path.expanduser("~"), ".local", "state", "bridgeai-gate")
    s = smi(cmd, ["name", "persistence_mode", "power.limit", "driver_version"])
    rc, ps = cmd(["docker", "ps", "--format", "{{.Names}}"])
    running = sorted(set(ps.split()) & set(GATE_SERVICES)) if rc == 0 else None
    rc, unit = cmd(["systemctl", "is-enabled", "bridgeai-gpu-power.service"])
    kern = strip(rd("/proc/sys/kernel/osrelease"))
    rc, dk = cmd(["dkms", "status", "gpu-unlock"])
    cmdline = rd("/proc/cmdline") or ""
    m = re.search(r"(?:^|\s)gpu_unlock\.targets=(\S+)", cmdline)
    sc = jload(rd(os.path.join(sd, "selfcheck.json")))
    dw = jload(rd(os.path.join(sd, "driver_watch.json")))
    benched = jload(rd(os.path.join(bench_home(env), COMFY_BENCHED)))
    return {
        "gpu": {"name": s.get("name"), "persistence": s.get("persistence_mode"), "limit_w": float(s["power.limit"]) if s.get("power.limit") else None,
                "driver": s.get("driver_version")},
        "running": running, "power_unit": strip(unit) or None, "kernel": kern,
        "dkms": dk if rc == 0 else None, "param": strip(rd("/sys/module/gpu_unlock/parameters/targets")),
        "cmdline_param": m.group(1) if m else None,
        "ratio": sc.get("ratio") if isinstance(sc, dict) else None,
        "benched_comfy": benched.get("comfy") if isinstance(benched, dict) and isinstance(benched.get("comfy"), str) else None,
        "unlock_mismatch": dw.get("unlock_mismatch") if isinstance(dw, dict) else None,
        "cpu": cpu_facts(rd), "containers": {svc: container_facts(cmd, svc) for svc in CHECKED_SERVICES},
        "comfy": comfy_rev(cmd, env),
        "ledger": ledger_runs(tail(os.path.join(sd, "usage.jsonl")), now), "hw": hwfacts(rd),
    }


def comfy_rev(cmd, env):
    """The commit of the host's ComfyUI checkout (IMGGEN_COMFY, default ~/imggen/ComfyUI), or None."""
    d = env.get("IMGGEN_COMFY") or os.path.join(os.path.expanduser("~"), "imggen", "ComfyUI")
    rc, rev = cmd(["git", "-c", f"safe.directory={d}", "-C", d, "rev-parse", "--short=12", "HEAD"])
    return strip(rev) if rc == 0 and strip(rev) else None


def bench_home(env):
    return env.get("BENCH_GATE_HOME") or os.path.join(os.path.expanduser("~"), "bench_gate")


def confirm_comfy(home, rev, now):
    """bench_gate.py, after its image or video task measured: the ComfyUI commit those numbers belong to. comfy_version is drift from a
    change of the checkout until a bench run confirms it (a selfcheck never does)."""
    os.makedirs(home, exist_ok=True)
    tmp = os.path.join(home, COMFY_BENCHED + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"comfy": rev, "at": int(now)}, f)
    os.replace(tmp, os.path.join(home, COMFY_BENCHED))


def gather_pc(cmd=run, rd=read, unit="bridgeai-llm-pc.service"):
    s = smi(cmd, ["name", "power.limit", "driver_version", "persistence_mode", "pcie.link.gen.max", "pcie.link.width.current"])
    rc, text = cmd(["systemctl", "--user", "cat", unit])
    exec_line = next((l.split("=", 1)[1] for l in text.splitlines() if l.startswith("ExecStart=")), None) if rc == 0 else None
    rc_a, act = cmd(["systemctl", "--user", "is-active", unit])
    rc_c, cron = cmd(["crontab", "-l"])
    return {"unit_found": rc == 0, "exec": exec_line, "llm_active": strip(act) == "active",
            "gpu": {"name": s.get("name"), "limit_w": float(s["power.limit"]) if s.get("power.limit") else None, "driver": s.get("driver_version"),
                    "persistence": s.get("persistence_mode"), "pcie_gen": s.get("pcie.link.gen.max"), "pcie_width": s.get("pcie.link.width.current")},
            "cap_holders": sum(1 for l in cron.splitlines() if "gpu_power.sh" in l and not l.lstrip().startswith("#")) if rc_c == 0 else None,
            "cpu": cpu_facts(rd), "hw": hwfacts(rd)}


def gather_docker_host(cmd=run, rd=read):
    size = strip(rd("/sys/block/zram0/disksize"))
    sw = rd("/proc/swaps")
    return {"zram_bytes": int(size) if size and size.isdigit() else None, "zram_swap": ("zram0" in sw) if sw is not None else None,
            "cpu": cpu_facts(rd), "hw": hwfacts(rd)}


# --------------------------------------------------------------------------------------------------------------- pure: judge
def item(name, state, detail):
    return {"item": name, "state": state, "detail": detail}


def same(name, got, want, what=None):
    """ok/drift/unknown/record of a plain value."""
    what = what or name
    if want is None:
        return item(name, "record" if got is not None else "unknown", f"{what} {got if got is not None else 'unreadable'} (no expected value yet)")
    if got is None:
        return item(name, "unknown", f"{what} unreadable")
    ok = str(got).strip().lower() == str(want).strip().lower()
    return item(name, "ok" if ok else "drift", f"{what} {got}" + ("" if ok else f", expected {want}"))


def flags_item(name, got_cmd, want):
    """The expected flag/value pairs against a command line."""
    if got_cmd is None:
        return item(name, "unknown", "no container or unit to read")
    have = pairs(got_cmd)
    miss = [f"{k} {v}" if v is not True else k for k, v in sorted(want.items()) if have.get(k) != v]
    return item(name, "drift" if miss else "ok", ("missing or different: " + ", ".join(miss)) if miss else f"{len(want)} flag(s) as configured")


def container_item(svc, c, exp):
    if c is None:
        return item(f"{svc}_flags", "unknown", f"no {svc} container (docker inspect)")
    bad = []
    for k, v in sorted(exp.get("cmd", {}).items()):
        if pairs(c["cmd"]).get(k) != v:
            bad.append(f"{k} {v}" if v is not True else k)
    for k, v in sorted(exp.get("env", {}).items()):
        if c["env"].get(k) != v:
            bad.append(f"{k}={v}")
    for path, opts in sorted(exp.get("tmpfs", {}).items()):
        have = set(c["tmpfs"].get(path) or [])
        lack = [o for o in opts if o not in have]
        if path not in c["tmpfs"] or lack:
            bad.append(f"tmpfs {path} " + ",".join(lack or opts))
    n = len(exp.get("cmd", {})) + len(exp.get("env", {})) + len(exp.get("tmpfs", {}))
    return item(f"{svc}_flags", "drift" if bad else "ok",
                ("not as run_services.sh creates it: " + "; ".join(bad) + " (run_services.sh create)") if bad else f"{n} setting(s) as run_services.sh creates it")


def ram_items(hw, want_mts, want_dimms):
    if not hw:
        return [item("ram", "unknown", "no hwfacts.json (root oneshot not installed)")]
    got = f"{hw.get('dimms')} DIMM(s) at {hw.get('configured_mts')} MT/s"
    if want_mts is None and want_dimms is None:
        return [item("ram", "record", got + " (no expected value yet)")]
    ok = (want_mts is None or hw.get("configured_mts") == want_mts) and (want_dimms is None or hw.get("dimms") == want_dimms)
    return [item("ram", "ok" if ok else "drift", got + ("" if ok else f", expected {want_dimms} at {want_mts} MT/s"))]


def cap_runs_item(runs, caps, tol):
    """Each run of the last days had the profile's cap: with several services at once the highest of theirs applies (gate rule)."""
    if not runs:
        return item("profile_cap", "unknown", f"no service run in the gate's ledger in {LEDGER_DAYS} days")
    judged, bad = 0, []
    for r in runs:
        over = [o for o in runs if o["start"] < r["end"] and r["start"] < o["end"]]
        vals = [caps[o["service"]] for o in over if o["service"] in caps]
        if not vals or len(vals) != len(over):
            continue                                                   # a service without a measured cap: the gate leaves the limit alone
        judged += 1
        if abs(r["limit_w"] - max(vals)) > tol:
            bad.append(f"{r['service']} {r['limit_w']:.0f} W (profile {max(vals):.0f})")
    if not judged:
        return item("profile_cap", "unknown", "no run of a service with a profile cap")
    return item("profile_cap", "drift" if bad else "ok", (f"{len(bad)} of {judged} run(s) off the profile: " + "; ".join(bad[-3:])) if bad else
                f"{judged} run(s) at the profile cap")


def judge_gpu_host(f, exp, services, caps):
    e = dict(DEFAULTS["gpu_host"], **(exp or {}))
    out = []
    p = (f.get("param") or "").lower()
    if f.get("param") is None and f.get("cmdline_param") is None:
        out.append(item("unlock_param", "unknown", "gpu_unlock parameter not readable and not on the boot line"))
    else:
        ok = p == "all" and (f.get("cmdline_param") or "").lower() == "all"
        out.append(item("unlock_param", "ok" if ok else "drift", f"targets={f.get('param') or '-'}, boot line {f.get('cmdline_param') or 'missing'}"
                        + ("" if ok else ", expected all on both")))
    if f.get("dkms") is None:
        out.append(item("unlock_dkms", "unknown", "dkms status not readable"))
    else:
        lines = [l for l in f["dkms"].splitlines() if f.get("kernel") and f["kernel"] in l]
        ok = any("installed" in l for l in lines)
        out.append(item("unlock_dkms", "ok" if ok else "drift", f"gpu-unlock {'installed' if ok else 'not installed'} for kernel {f.get('kernel') or '?'}"))
    r = f.get("ratio")
    if not isinstance(r, (int, float)):
        out.append(item("unlock_effect", "unknown", "no selfcheck ratio yet"))
    else:
        out.append(item("unlock_effect", "ok" if r >= e["unlock_ratio_min"] else "drift", f"selfcheck fp32-acc/fp16-acc ratio {r:.2f} (>= {e['unlock_ratio_min']})"))
    out.append(same("persistence", f["gpu"].get("persistence"), e["persistence"], "persistence mode"))
    if f.get("running") is None:
        out.append(item("rest_cap", "unknown", "docker ps did not answer"))
    elif f["running"]:
        out.append(item("rest_cap", "record", f"services running ({', '.join(f['running'])}): rest cap not read"))
    else:
        it = same("rest_cap", None if f["gpu"].get("limit_w") is None else int(round(f["gpu"]["limit_w"])), e["rest_cap_w"], "power limit at rest (W)")
        it["detail"] += f"; bridgeai-gpu-power.service {f.get('power_unit') or 'not installed'}"
        out.append(it)
    out.append(cap_runs_item(f.get("ledger") or [], caps, e["cap_tolerance_w"]))
    mm = f.get("unlock_mismatch")
    out.append(item("driver_compat", "unknown" if mm is None else "drift" if mm else "ok",
                    "no driver_watch result" if mm is None else "the installed gpu-unlock excludes this driver" if mm else "gpu-unlock supports this driver"))
    c = f.get("cpu") or {}
    out.append(same("cpu_driver", c.get("cpu_driver"), e["cpu_driver"], "amd_pstate"))
    out.append(same("epp", c.get("epp"), e["epp"], "EPP"))
    gov = e["governor"]
    if isinstance(gov, list):
        g = c.get("governor")
        out.append(item("governor", "unknown" if g is None else "ok" if g in gov else "drift", f"governor {g}" + ("" if g is None or g in gov else f", expected one of {', '.join(gov)}")))
    else:
        out.append(same("governor", c.get("governor"), gov))
    out.append(same("boost", c.get("boost"), e["boost"]))
    for svc in CHECKED_SERVICES:
        if services is None:                                           # no expectation that knows this host's host.env
            out.append(item(f"{svc}_flags", "unknown", "expected flags not known here (after_batch without GPU_REPO cannot see the host's host.env)"))
        elif svc in services:
            out.append(container_item(svc, (f.get("containers") or {}).get(svc), services[svc]))
    cv, benched = f.get("comfy"), f.get("benched_comfy")
    if cv is None:
        out.append(item("comfy_version", "unknown", "ComfyUI checkout not readable"))
    elif benched is None:
        out.append(item("comfy_version", "record", f"ComfyUI {cv} (no bench_gate image or video run recorded yet)"))
    elif benched != cv:
        out.append(item("comfy_version", "drift", f"ComfyUI {cv}, the image and video numbers were measured on {benched}: re-run bench_gate "
                        "--recheck --tasks imggen,vidgen"))
    else:
        out.append(item("comfy_version", "ok", f"ComfyUI {cv}, as measured by bench_gate"))
    out += ram_items(f.get("hw"), e.get("ram_mts"), e.get("dimms"))
    return out


def judge_pc(f, exp, caps):
    e = dict(DEFAULTS["pc"], **(exp or {}))
    out = [flags_item("llm_flags", shlex.split(f["exec"]) if f.get("exec") else None, expected_flags_text(e["llm_flags"]))]
    want = caps.get(e["llm_service"])
    if not f.get("llm_active"):
        out.append(item("llm_cap", "record", "the home model is not running: cap not judged"))
    elif want is None:
        out.append(item("llm_cap", "record", f"no profile cap for {f['gpu'].get('name') or 'this card'}"))
    elif f["gpu"].get("limit_w") is None:
        out.append(item("llm_cap", "unknown", "power limit unreadable"))
    else:
        ok = abs(f["gpu"]["limit_w"] - want) <= e["cap_tolerance_w"]
        out.append(item("llm_cap", "ok" if ok else "drift", f"power limit {f['gpu']['limit_w']:.0f} W while the home model runs" + ("" if ok else f", profile {want:.0f} W")))
    h = f.get("cap_holders")
    out.append(item("cap_holder", "unknown" if h is None else "ok" if h >= 1 else "drift",
                    "crontab not readable" if h is None else f"{h} crontab line(s) run gpu_power.sh" + ("" if h else ": nothing keeps the cap")))
    d = same("driver", f["gpu"].get("driver"), e["driver"])
    if d["state"] == "drift":                                          # a new driver is noted, not an error
        d["state"], d["detail"] = "record", d["detail"] + " (a change: note it, re-measure)"
    out.append(d)
    out.append(same("persistence", f["gpu"].get("persistence"), e["persistence"], "persistence mode"))
    c = f.get("cpu") or {}
    out.append(same("governor", c.get("governor"), e["governor"]))
    out.append(same("boost", c.get("boost"), e["boost"]))
    g, w = f["gpu"].get("pcie_gen"), f["gpu"].get("pcie_width")
    if g is None or w is None:
        out.append(item("pcie", "unknown", "PCIe link unreadable"))
    elif e["pcie_gen"] is None or e["pcie_width"] is None:
        out.append(item("pcie", "record", f"gen{g} x{w} (no expected value yet)"))
    else:
        ok = str(g) == str(e["pcie_gen"]) and str(w) == str(e["pcie_width"])
        out.append(item("pcie", "ok" if ok else "drift", f"gen{g} x{w}" + ("" if ok else f", expected gen{e['pcie_gen']} x{e['pcie_width']}")))
    out += ram_items(f.get("hw"), e.get("ram_mts"), e.get("dimms"))
    return out


def judge_docker_host(f, exp):
    e = dict(DEFAULTS["docker_host"], **(exp or {}))
    out = []
    b, on = f.get("zram_bytes"), f.get("zram_swap")
    if b is None:
        out.append(item("zram", "drift" if e["zram_gb"] else "unknown", "no zram0 device"))
    else:
        gb = b / 1e9
        ok = (e["zram_gb"] is None or abs(gb - e["zram_gb"]) <= e["zram_gb"] * e["zram_slack"]) and on is not False
        state = "drift" if not ok else "record" if e["zram_gb"] is None else "ok"
        out.append(item("zram", state, f"zram0 {gb:.1f} GB, " + ("swap on" if on else "swap OFF" if on is False else "swapon unreadable")
                        + ("" if ok else f"; expected about {e['zram_gb']} GB and on" if e["zram_gb"] else "; expected on")
                        + (" (no expected size yet)" if ok and e["zram_gb"] is None else "")))
    out.append(same("governor", (f.get("cpu") or {}).get("governor"), e["governor"]))
    out += ram_items(f.get("hw"), e.get("ram_mts"), e.get("dimms"))
    return out


def lines(items):
    """`UNLOCK <item> ok|fail <detail>`: only drift fails; unknown and record say so in the detail."""
    out = []
    for i in items:
        word = "fail" if i["state"] == "drift" else "ok"
        out.append(f"UNLOCK {i['item']} {word} " + (i["detail"] if i["state"] == "ok" else f"{i['state']}: {i['detail']}"))
    return out


# --------------------------------------------------------------------------------------------------------------------- glue
def host_env():
    """host.env as the gate reads it (GATE_ENV_FILE, else gpu-host/host.env)."""
    p = os.environ.get("GATE_ENV_FILE") or (os.path.join(HERE, "host.env") if HERE else None)
    return parse_env(read(p)) if p else {}


def repo_expectations(env=None, gpu_name=None, here=None):
    """{"services": ..., "caps": ...} from this repo's run_services.sh and power_profiles.conf ({} for each when not in the repo)."""
    here = here or HERE
    if not here:
        return {"services": {}, "caps": {}}
    env = host_env() if env is None else env
    run_text = read(os.path.join(here, "run_services.sh"))
    prof = read(env.get("GATE_POWER_PROFILES") or os.path.join(here, "power_profiles.conf"))
    return {"services": expected_services(run_text, env), "caps": profile_caps(prof, gpu_name) if gpu_name else {}, "profiles": prof}


def local_expect(role):
    p = os.path.join(HERE, "unlocks.json") if HERE else None
    d = jload(read(p)) if p else None
    return (d or {}).get(role) if isinstance(d, dict) else None


def gpu_host_section(cmd=run, rd=read, env=None, state_dir=None, exp=None, repo=None):
    """{"items": [...], "facts": {...}} for gpu_selfcheck.py's result file and the check below."""
    env = host_env() if env is None else env
    f = gather_gpu_host(cmd, rd, env=env, state_dir=state_dir)
    if repo is None:
        repo = repo_expectations(env, f["gpu"].get("name"))
    caps = repo.get("caps") or profile_caps(repo.get("profiles"), f["gpu"].get("name"))
    items = judge_gpu_host(f, exp if exp is not None else local_expect("gpu_host"), repo.get("services"), caps)
    return {"items": items, "drift": [i["item"] for i in items if i["state"] == "drift"],
            "facts": {"comfy": f.get("comfy"), "driver": f["gpu"].get("driver"), "kernel": f.get("kernel")}}


def main(argv):
    if not argv or argv[0] not in ("gpu_host", "docker_host", "pc"):
        print(__doc__.strip().split("\n\n")[1], file=sys.stderr)
        return 2
    role, given = argv[0], None
    if "--expect-json" in argv:
        given = jload(argv[argv.index("--expect-json") + 1]) or {}
    if role == "gpu_host":
        g = given if given is not None else {}
        repo = {"services": g.get("services"), "profiles": g.get("profiles")} if given is not None else None
        res = gpu_host_section(exp=g.get("expect") if given is not None else None, repo=repo)
        items = res["items"]
    elif role == "docker_host":
        items = judge_docker_host(gather_docker_host(), (given or {}).get("expect") if given is not None else local_expect(role))
    else:
        e = dict(DEFAULTS["pc"], **(((given or {}).get("expect") if given is not None else local_expect(role)) or {}))
        f = gather_pc(unit=e["llm_unit"])
        caps = profile_caps((given or {}).get("profiles") or (repo_expectations({}, f["gpu"].get("name")) or {}).get("profiles"), f["gpu"].get("name"))
        items = judge_pc(f, e, caps)
    if "--json" in argv:
        print(json.dumps(items))
    else:
        print("\n".join(lines(items)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
