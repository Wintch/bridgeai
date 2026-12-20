#!/usr/bin/env python3
"""Talk to the GUEST bot through its Hermes API, without Telegram: one message, or the test battery (ops/guest_battery.json).

  ask_guest.py "message"                      one turn in the session "claude-pruebas"
  ask_guest.py --session lote1 "message"      another session (its own transcript on the guest)
  ask_guest.py --new "message"                a fresh session named with the time
  ask_guest.py --expect-s 120 "message"       exit 3 when the turn takes longer than this
  ask_guest.py --battery chat|full            the battery: each task timed, judged pass/slow, logged; [--only ID,ID] [--if-gpu-awake]
                                              (skip the GPU tasks while the GPU host sleeps: never wake it just for this) [--json]

Only the guest: no person's bot is ever reached from here. A sleeping guest is woken first with the waker's test wake
(ops/wake/test_wake.py on the stacks host). Every turn is logged with its time in ASK_GUEST_LOG (default
~/.local/share/bridgeai/ask_guest.jsonl; the guest holds no person's data). Caveat: this is the web/API front; Telegram-only paths (photo
delivery by the adapter, buttons) are not exercised. A delivered file is seen three ways: a MEDIA: line; an inline image, which the API
front puts in place of a MEDIA: line of a small picture (`![image](data:image/...;base64,...)`, read in memory: size and dimensions); and,
only when neither is in the reply, a bare /workdir/... path to a file that exists in the guest (Telegram sends such a path as an
attachment, the API does not: the task result notes it).

Battery: before each task the background is read (a pipeline lane or the test battery running here, the stacks host short of memory or
loaded, the GPU busy with something else, the home model's slots busy). While it is busy the task waits (up to rule.background_wait_s), then
it is recorded as skipped:background, not as a failure. A slow task is run once more before it counts as slow (not a task that
continues another's session: its second ask would work on its own first result). The guest is checked, and woken if needed, before every
ask. File facts (size, headings,
picture size, video length and fps) and the guest's gateway log line are read inside the guest container over ssh, read-only.

Settings (environment first, then BUILD_DIR/pipeline.env and BUILD_DIR/after_batch.env, KEY=VALUE, read, never run):
  AIBRIDGE_HOST     user@host of the stacks host (the guest's wake, its files and log)
  GUEST_URL         the guest API's base URL (default http://<host of AIBRIDGE_HOST>:GUEST_PORT, port default 8650)
  GUEST_KEY_FILE    the guest's API key, a 0600 file outside the repo (default ~/.config/bridgeai/guest-api.key); never printed
  GUEST_CONTAINER   the guest's container (default guest-prueba); GUEST_STACK its name for the test wake (default the same)
  GPU_HOST, GPU_SSH_ALIAS, GPU_ADDR   the GPU host, as after_batch (only read when it already answers a ping)
  BATTERY_GPU_HOST  the gateways host name a gpu_host criterion wants (unset: any GPU host but the CPU fallback)
  BATTERY_BUSY_LANES  lanes whose lock means "busy" (default: selftests guest deploy); BATTERY_MAX_LOAD (default 3.0)
  HOME_LLM_URL      the home model's base URL, for its /slots (unset: not looked at)
  ASK_GUEST_LOG     the log file
"""
import argparse, base64, binascii, datetime as dt, fcntl, glob, importlib.util, json, os, re, shlex, statistics, subprocess, sys, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
BUILD_DIR = os.environ.get("BUILD_DIR", "/var/lib/bridgeai-build")
BATTERY = os.path.join(HERE, "guest_battery.json")
KEYS = ("AIBRIDGE_HOST", "GUEST_URL", "GUEST_PORT", "GUEST_KEY_FILE", "GUEST_CONTAINER", "GUEST_STACK", "GPU_HOST", "GPU_SSH_ALIAS", "GPU_ADDR",
        "BATTERY_GPU_HOST", "BATTERY_BUSY_LANES", "BATTERY_MAX_LOAD", "HOME_LLM_URL", "ASK_GUEST_LOG")
PRESSURE = {"swap_used_mb": 1900, "mem_avail_mb": 300}                 # as ops/stage_expect.json host_pressure (B8)
GPU_BUSY_UTIL = 15                                                     # % GPU use with nothing of ours running: someone else's work (B2)
GATE_SERVICES = ("upscaler", "transcoder", "stt", "llm", "tts", "tts-hq", "imggen", "vidgen", "vidpost", "mosher")
# Paths whose change makes the post-deploy battery a full one (media, gateway, gate or router): everything else runs the chat set. Docs,
# examples and selftests under them do not count (NOT_FULL): a full run wakes the GPU host.
FULL_PATHS = ("aibridge/gateway.py", "aibridge/router.py", "aibridge/trabajos.py", "aibridge/SKILL_video", "aibridge/SKILL_image", "gpu-host/",
              "transcoder/", "upscaler/", "stt/", "tts/", "llm/", "aibridge/ops/guest_battery.json",
              "aibridge/locales/es/ops.guest_battery", "aibridge/locales/ru/ops.guest_battery")
NOT_FULL = re.compile(r"(\.(md|txt|example)|_selftest\.py)$|/(fixtures|videobench)/")


# ------------------------------------------------------------------------------------------------------------------ settings
def settings(environ=None, build_dir=None):
    env = os.environ if environ is None else environ
    bd = build_dir or env.get("BUILD_DIR") or BUILD_DIR
    conf = {}
    for f in (os.path.join(bd, "pipeline.env"), os.path.join(bd, "after_batch.env")):
        try:
            for line in open(f, encoding="utf-8"):
                k, sep, v = line.strip().partition("=")
                if sep and k in KEYS and not line.lstrip().startswith("#"):
                    conf[k] = v.strip().strip('"').strip("'")
        except OSError:
            pass
    conf.update({k: env[k] for k in KEYS if env.get(k)})
    host = conf.get("AIBRIDGE_HOST", "").partition("@")[2] or conf.get("AIBRIDGE_HOST", "")
    if not conf.get("GUEST_URL") and host:
        conf["GUEST_URL"] = f"http://{host}:{conf.get('GUEST_PORT') or 8650}"
    conf.setdefault("GUEST_KEY_FILE", "~/.config/bridgeai/guest-api.key")
    conf.setdefault("GUEST_CONTAINER", "guest-prueba")
    conf.setdefault("GUEST_STACK", conf["GUEST_CONTAINER"])
    conf.setdefault("ASK_GUEST_LOG", "~/.local/share/bridgeai/ask_guest.jsonl")
    conf.setdefault("GPU_ADDR", conf.get("GPU_HOST", "").partition("@")[2])
    return conf


def read_key(path, repo=REPO):
    """The key, or raises ValueError with why not: the file must be outside the repo and readable by its owner only."""
    p = os.path.realpath(os.path.expanduser(path))
    if p == os.path.realpath(repo) or p.startswith(os.path.realpath(repo) + os.sep):
        raise ValueError("the key file is inside the repository: keep it outside (GUEST_KEY_FILE)")
    try:
        st = os.stat(p)
    except OSError:
        raise ValueError(f"no key file at GUEST_KEY_FILE ({path})")
    if st.st_mode & 0o077:
        raise ValueError("the key file is readable by others: chmod 600 it")
    key = open(p, encoding="utf-8").read().strip()
    if not key:
        raise ValueError("the key file is empty")
    return key


def ssh(target, remote, alias=None, timeout=60, stdin=None):
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"] + (["-o", f"HostKeyAlias={alias}"] if alias else []) + [target, remote]
    try:
        r = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


# ------------------------------------------------------------------------------------------------------------------- the world
INSPECT_PY = r'''
import json, os, subprocess, sys
since, paths = float(sys.argv[1]), sys.argv[2:]
files = {}
for p in paths[:5]:
    f = {}
    if not os.path.isfile(p):
        files[p] = {"missing": True}; continue
    try:
        f["bytes"] = os.path.getsize(p)
    except OSError:
        files[p] = {"missing": True}; continue
    if f["bytes"] < 2_000_000 and p.lower().endswith((".md", ".txt", ".markdown")):
        try:
            f["headings"] = sum(1 for l in open(p, encoding="utf-8", errors="replace") if l.lstrip().startswith("#"))
        except OSError:
            pass
    try:
        from PIL import Image
        with Image.open(p) as im:
            f["width"], f["height"] = im.size
    except Exception:
        pass
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,avg_frame_rate,r_frame_rate:format=duration",
                            "-of", "json", p], capture_output=True, text=True, timeout=30)
        d = json.loads(r.stdout or "{}")
        s = (d.get("streams") or [{}])[0]
        dur = float((d.get("format") or {}).get("duration") or 0)
        if dur > 0:
            f["duration"] = round(dur, 3)
            n, _, m = (s.get("avg_frame_rate") or s.get("r_frame_rate") or "0/1").partition("/")
            f["fps"] = round(float(n) / float(m or 1), 3) if float(m or 1) else None
            f.setdefault("width", s.get("width")); f.setdefault("height", s.get("height"))
    except Exception:
        pass
    files[p] = f
gw = []
for name in ("/workdir/.gateway-log.jsonl",):
    try:
        with open(name, "rb") as fh:
            fh.seek(0, 2); fh.seek(max(0, fh.tell() - 400000))
            for line in fh.read().decode("utf-8", "replace").splitlines():
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict) and (d.get("ts") or 0) >= since:
                    gw.append({k: d.get(k) for k in ("ts", "gateway", "host", "ok", "fallback", "seconds", "part", "route", "error")})
    except OSError:
        pass
print(json.dumps({"files": files, "gw": gw}))
'''


class World:
    """Everything that touches a machine or the clock, in one place so a test can replace it."""

    def __init__(self, conf):
        self.conf = conf
        self.key = None

    def now(self):
        return time.time()

    def sleep(self, s):
        time.sleep(s)

    def healthy(self):
        try:
            with urllib.request.urlopen(self.conf["GUEST_URL"].rstrip("/") + "/health", timeout=5) as r:
                return r.status == 200
        except (OSError, urllib.error.URLError, ValueError):
            return False

    def wake(self):
        if not self.conf.get("AIBRIDGE_HOST"):
            return False
        rc, out, err = ssh(self.conf["AIBRIDGE_HOST"], "cd ~/aibridge && python3 ops/wake/test_wake.py "
                           f"{shlex.quote(self.conf['GUEST_STACK'])} --timeout 300", timeout=330)
        return rc == 0

    def ask(self, message, session, timeout=900):
        """(status, text, error word or None). A 503 runtime_draining (the API adapter is still attaching after a boot) is retried
        every 3 s for up to a minute, as any client would."""
        body = json.dumps({"model": "hermes-agent", "messages": [{"role": "user", "content": message}]}).encode()
        for attempt in range(21):
            req = urllib.request.Request(self.conf["GUEST_URL"].rstrip("/") + "/v1/chat/completions", data=body, method="POST",
                                         headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
                                                  "X-Hermes-Session-Id": session})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    d = json.loads(r.read())
                    return r.status, ((d.get("choices") or [{}])[0].get("message") or {}).get("content") or "", None
            except urllib.error.HTTPError as e:
                txt = e.read()[:300].decode("utf-8", "replace")
                if e.code == 503 and "runtime_draining" in txt and attempt < 20:
                    self.sleep(3)
                    continue
                return e.code, "", txt
            except (OSError, urllib.error.URLError, ValueError) as e:
                return None, "", type(e).__name__
        return None, "", "draining"

    def gpu_awake(self):
        a = self.conf.get("GPU_ADDR")
        return bool(a) and subprocess.run(["ping", "-c1", "-W1", a], capture_output=True).returncode == 0

    def inspect(self, since, paths):
        """{"files": {path: facts}, "gw": [lines]} read inside the guest container, or None when it cannot be read."""
        if not self.conf.get("AIBRIDGE_HOST"):
            return None
        paths = [p for p in paths if p.startswith("/") and "\n" not in p][:5]
        remote = (f"docker exec -i {shlex.quote(self.conf['GUEST_CONTAINER'])} python3 -I - {since:.1f} "
                  + " ".join(shlex.quote(p) for p in paths))
        rc, out, _ = ssh(self.conf["AIBRIDGE_HOST"], remote, timeout=90, stdin=INSPECT_PY)
        try:
            return json.loads(out) if rc == 0 else None
        except ValueError:
            return None

    def background(self, gpu_awake=False):
        """What else runs: lanes held here, the stacks host's memory and load, and with gpu_awake the GPU's use (never pinged or woken here)."""
        snap = {"lanes": held_lanes((self.conf.get("BATTERY_BUSY_LANES") or "selftests guest deploy").split())}
        if self.conf.get("AIBRIDGE_HOST"):
            rc, out, _ = ssh(self.conf["AIBRIDGE_HOST"], "cat /proc/loadavg; grep -E '^(MemAvailable|SwapTotal|SwapFree):' /proc/meminfo", timeout=20)
            snap.update(parse_host(out) if rc == 0 else {"host": "unreadable"})
        snap["gpu_awake"] = gpu_awake
        if gpu_awake and self.conf.get("GPU_HOST"):
            rc, out, _ = ssh(self.conf["GPU_HOST"], "nvidia-smi --query-gpu=utilization.gpu,power.limit --format=csv,noheader,nounits; "
                             "docker ps --format '{{.Names}}'", self.conf.get("GPU_SSH_ALIAS"), timeout=20)
            if rc == 0:
                snap.update(parse_gpu(out))
        if self.conf.get("HOME_LLM_URL"):
            try:
                with urllib.request.urlopen(self.conf["HOME_LLM_URL"].rstrip("/") + "/slots", timeout=4) as r:
                    snap["slots_busy"] = sum(1 for s in json.loads(r.read()) if isinstance(s, dict) and s.get("is_processing"))
            except (OSError, urllib.error.URLError, ValueError):
                pass
        return snap


def own_files():
    """The files this process holds open: a lane lock among them was inherited from the caller (lane_lock.sh keeps it on fd 197), so this
    run is inside that lane (a battery started by the deploy itself), and that lane is not someone else's work."""
    out = set()
    try:
        for fd in os.listdir("/proc/self/fd"):
            try:
                out.add(os.path.realpath(os.readlink(f"/proc/self/fd/{fd}")))
            except OSError:
                pass
    except OSError:
        pass
    return out


def lane_lock_dir():
    """The lane locks' folder, as lane_lock_dir in ops/lib/lane_lock.sh: LANE_LOCK_DIR, else /run/user/<uid> when it exists and is writable,
    else /tmp (never XDG_RUNTIME_DIR: a caller without it, from cron or ssh, would look at another file)."""
    run = f"/run/user/{os.getuid()}"
    return os.environ.get("LANE_LOCK_DIR") or (run if os.path.isdir(run) and os.access(run, os.W_OK) else "/tmp")


def held_lanes(names, lock_dir=None, own=None):
    """The lanes (ops/lib/lane_lock.sh) whose lock someone else holds now: taken and let go at once when free, never waited for. A lane
    this process runs inside (its lock inherited, see own_files) is not busy."""
    d = lock_dir or lane_lock_dir()
    own = own_files() if own is None else own
    out = []
    for n in names:
        f = os.path.join(d, f"bridgeai-lane-{n}.lock")
        if not os.path.exists(f) or os.path.realpath(f) in own:
            continue
        try:
            with open(f, "a") as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fh, fcntl.LOCK_UN)
                except OSError:
                    out.append(n)
        except OSError:
            pass
    return out


def parse_host(out):
    lines = out.splitlines()
    d = {}
    try:
        d["load1"] = float(lines[0].split()[0])
    except (IndexError, ValueError):
        pass
    mem = {}
    for l in lines[1:]:
        k, _, v = l.partition(":")
        try:
            mem[k.strip()] = int(v.split()[0]) // 1024
        except (IndexError, ValueError):
            pass
    if "MemAvailable" in mem:
        d["mem_avail_mb"] = mem["MemAvailable"]
    if "SwapTotal" in mem and "SwapFree" in mem:
        d["swap_used_mb"] = mem["SwapTotal"] - mem["SwapFree"]
    return d


def parse_gpu(out):
    lines = out.strip().splitlines()
    d = {"gpu_running": sorted(set(l.strip() for l in lines[1:]) & set(GATE_SERVICES))}
    try:
        u, w = [x.strip() for x in lines[0].split(",")]
        d["gpu_util"], d["gpu_limit_w"] = float(u), float(w)
    except (IndexError, ValueError):
        pass
    return d


# ------------------------------------------------------------------------------------------------------------------- pure parts
def busy_reasons(snap, max_load=3.0):
    """Fixed words for what would spoil a timing now (empty: go). Pure."""
    out = []
    if snap.get("lanes"):
        out.append("lane:" + ",".join(snap["lanes"]))                  # B5
    if snap.get("mem_avail_mb") is not None and snap["mem_avail_mb"] < PRESSURE["mem_avail_mb"]:
        out.append("host_memory")                                      # B8
    if snap.get("swap_used_mb") is not None and snap["swap_used_mb"] > PRESSURE["swap_used_mb"]:
        out.append("host_swap")
    if snap.get("load1") is not None and snap["load1"] > max_load:
        out.append("host_load")
    if snap.get("gpu_util") is not None and snap["gpu_util"] > GPU_BUSY_UTIL:
        out.append("gpu_busy")                                         # B2/B4
    if snap.get("slots_busy"):
        out.append("home_model_busy")                                  # B7
    return out


def media_paths(text):
    out = []
    for l in (text or "").splitlines():
        s = l.strip()
        if s.startswith("MEDIA:"):
            out.append(s[6:].strip())
    return out


DATA_URL = re.compile(r"!\[[^\]\n]*\]\(data:(image/[A-Za-z0-9.+-]+);base64,([A-Za-z0-9+/=\s]*)\)")
BARE_PATH = re.compile(r"(?<![/:\w.])/workdir/(?:[\w.\-]+/)*[\w.\-]+\.[A-Za-z0-9]{1,8}\b")


def image_size(b):
    """(width, height) from the header bytes of a PNG, GIF, JPEG, WebP or BMP picture, or None. Pure, stdlib only."""
    try:
        if b[:8] == b"\x89PNG\r\n\x1a\n" and b[12:16] == b"IHDR":
            return int.from_bytes(b[16:20], "big"), int.from_bytes(b[20:24], "big")
        if b[:6] in (b"GIF87a", b"GIF89a"):
            return int.from_bytes(b[6:8], "little"), int.from_bytes(b[8:10], "little")
        if b[:2] == b"BM":
            return int.from_bytes(b[18:22], "little", signed=True), abs(int.from_bytes(b[22:26], "little", signed=True))
        if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
            kind = b[12:16]
            if kind == b"VP8X":
                return 1 + int.from_bytes(b[24:27], "little"), 1 + int.from_bytes(b[27:30], "little")
            if kind == b"VP8 " and b[23:26] == b"\x9d\x01\x2a":
                return int.from_bytes(b[26:28], "little") & 0x3FFF, int.from_bytes(b[28:30], "little") & 0x3FFF
            if kind == b"VP8L" and b[20:21] == b"\x2f":
                v = int.from_bytes(b[21:25], "little")
                return (v & 0x3FFF) + 1, ((v >> 14) & 0x3FFF) + 1
            return None
        if b[:2] == b"\xff\xd8":                                     # JPEG: walk the segments to the first frame header (SOFn)
            i = 2
            while i + 4 <= len(b):
                if b[i] != 0xFF:
                    return None
                m = b[i + 1]
                if m == 0xFF:                                          # fill byte
                    i += 1
                    continue
                if m in (0x01, 0xD8) or 0xD0 <= m <= 0xD7:             # markers without a length
                    i += 2
                    continue
                n = int.from_bytes(b[i + 2:i + 4], "big")
                if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                    return int.from_bytes(b[i + 7:i + 9], "big"), int.from_bytes(b[i + 5:i + 7], "big")
                i += 2 + n
    except (IndexError, ValueError):
        pass
    return None


def inline_images(text):
    """The inline images of a reply (the API front's `![image](data:image/...;base64,...)` in place of a MEDIA: line), each as file facts
    read in memory: {bytes, mime, inline, width, height} (no width/height when the header is not one known). Pure."""
    out = []
    for m in DATA_URL.finditer(text or ""):
        try:
            raw = base64.b64decode(re.sub(r"\s+", "", m.group(2)), validate=True)
        except (binascii.Error, ValueError):
            out.append({"inline": True, "mime": m.group(1), "undecodable": True})
            continue
        f = {"inline": True, "mime": m.group(1), "bytes": len(raw)}
        wh = image_size(raw)
        if wh:
            f["width"], f["height"] = wh
        out.append(f)
    return out


def bare_paths(text):
    """/workdir/... file paths written in the reply's text, outside MEDIA: lines and inline images, in order, once each. Pure."""
    body = "\n".join(l for l in DATA_URL.sub(" ", text or "").splitlines() if not l.strip().startswith("MEDIA:"))
    out = []
    for m in BARE_PATH.finditer(body):
        if m.group(0) not in out:
            out.append(m.group(0))
    return out


def to_inspect(text):
    """The guest paths a reply names: MEDIA: lines first, then (only when nothing was delivered explicitly) its bare paths. Pure."""
    paths = media_paths(text)
    if paths or DATA_URL.search(text or ""):
        return paths
    return paths + bare_paths(text)


def delivered(text, facts):
    """(keys, files, unknown, notes): what the reply delivered, in order. keys are MEDIA: paths, `inline:N` for inline images and the bare
    paths that exist in the guest; files maps each key to its facts (the inspection's, or the in-memory ones of an inline image). Bare
    paths count only when the reply has neither a MEDIA: line nor an inline image; while the guest's files cannot be read (facts None)
    they count unverified and `media` is noted unknown. Pure."""
    paths = media_paths(text)
    files = dict((facts or {}).get("files") or {})
    keys, unk, notes = list(paths), [], []
    for i, f in enumerate(inline_images(text), 1):
        keys.append(f"inline:{i}")
        files[f"inline:{i}"] = f
    if not keys:
        bare = bare_paths(text)
        if facts is None:
            keys += bare
            if bare:
                unk.append("media")
        else:
            keys += [p for p in bare if files.get(p) and not files[p].get("missing")]
        if bare and keys:
            notes.append("file delivered as a bare path, no MEDIA: line (the API does not attach it; Telegram does)")
    return keys, files, unk, notes


def long_text(tokens, plant):
    """About `tokens` tokens (4 characters each) of neutral synthetic text with the planted line in the middle. Pure, the same every time."""
    base = ["The wind moved the leaves in the park while the sun went down slowly.", "A blue bicycle went along the street without making a sound.",
            "In the library, the shelves held books about geography and cooking.", "The afternoon train reached the old station on time.",
            "On the table there were a cup, a notebook and a blunt pencil.", "The clouds changed shape above the quiet river."]
    out, n, i = [], 0, 0
    while n < tokens * 4:
        s = f"{i + 1}. {base[i % len(base)]}"
        out.append(s)
        n += len(s) + 1
        i += 1
    out.insert(len(out) // 2, plant + ".")
    return "\n".join(out)


def message_of(task):
    g = task.get("generate")
    if g:
        return long_text(int(g["tokens"]), g["plant"]) + "\n\n" + g["question"]
    return task["message"]


def norm(s):
    return re.sub(r"[\s.!\u00a1\u00bf?]+$", "", (s or "").strip().lower()).strip()


def evaluate(task, reply, facts, done, gpu_host=None):
    """(failed reasons, unknown criteria) of one attempt. `facts` is the inspection ({files, gw}) or None; `done` the earlier tasks'
    results (for scale_of). Pure."""
    crit = task.get("pass") or {}
    bad = []
    paths, files, unk, _ = delivered(reply, facts)
    if not any(k in crit for k in ("media", "media_min")):
        unk = []
    first = files.get(paths[0]) if paths else None
    if "reply_equals" in crit and norm(reply) != norm(crit["reply_equals"]):
        bad.append(f"reply is not {crit['reply_equals']!r}")
    for w in crit.get("reply_contains") or []:
        if w.lower() not in (reply or "").lower():
            bad.append(f"reply lacks {w!r}")
    if crit.get("cyrillic") and not re.search("[Ѐ-ӿ]", reply or ""):
        bad.append("reply is not in Cyrillic")
    if "media" in crit and len(paths) != crit["media"]:
        bad.append(f"{len(paths)} file(s), expected {crit['media']}")
    if "media_min" in crit and len(paths) < crit["media_min"]:
        bad.append(f"{len(paths)} file(s), expected at least {crit['media_min']}")
    need_file = [k for k in ("file_min_bytes", "headings_min", "scale_of", "duration_s", "fps") if k in crit]
    if need_file and paths:
        if first is None and facts is None:
            unk += need_file
        elif not first or first.get("missing") or first.get("undecodable"):
            bad.append("the file is not there")
        else:
            if "file_min_bytes" in crit and (first.get("bytes") or 0) < crit["file_min_bytes"]:
                bad.append(f"file {first.get('bytes')} bytes (< {crit['file_min_bytes']})")
            if "headings_min" in crit:
                if first.get("headings") is None:
                    unk.append("headings_min")
                elif first["headings"] < crit["headings_min"]:
                    bad.append(f"{first['headings']} heading(s) (< {crit['headings_min']})")
            if "scale_of" in crit:
                ref = ((done.get(crit["scale_of"]["task"]) or {}).get("file") or {})
                f = crit["scale_of"]["factor"]
                if not ref.get("width") or not first.get("width"):
                    unk.append("scale_of")
                elif abs(first["width"] / ref["width"] - f) > 0.02 * f or abs(first["height"] / ref["height"] - f) > 0.02 * f:
                    bad.append(f"{first['width']}x{first['height']} is not {f}x {ref['width']}x{ref['height']}")
            for k, label in (("duration_s", "duration"), ("fps", "fps")):
                if k in crit:
                    v, tol = crit[k]
                    got = first.get(label)
                    if got is None:
                        unk.append(k)
                    elif abs(got - v) > tol:
                        bad.append(f"{label} {got} (expected {v} ±{tol})")
    g = crit.get("gw")
    if g:
        if facts is None:
            unk.append("gw")
        else:
            rows = [r for r in facts.get("gw") or [] if r.get("gateway") == g["gateway"] and not r.get("part")]
            if not rows:
                bad.append(f"no {g['gateway']} line in the guest's gateway log")
            else:
                r = rows[-1]
                for k, v in (g.get("equal") or {}).items():
                    if r.get(k) != v:
                        bad.append(f"{g['gateway']} {k}={r.get(k)!r} (expected {v!r})")
                if r.get("host") in (g.get("host_not") or []):
                    bad.append(f"{g['gateway']} ran on {r.get('host') or 'no host'}")
                elif g.get("gpu_host") and gpu_host and r.get("host") != gpu_host:
                    bad.append(f"{g['gateway']} ran on {r.get('host')}, expected {gpu_host}")
    return bad, unk


def route_of(facts):
    rows = [r for r in (facts or {}).get("gw") or [] if r.get("route")]
    return rows[-1]["route"] if rows else None


def learned_e(history, task_id, route=None, n=5, need=3):
    """The median of the last passing warm runs of a task (same route when there is one), or None while there are fewer than `need`."""
    v = [h["secs"] for h in history if h.get("task") == task_id and h.get("pass") and not h.get("cold") and not h.get("skipped")
         and isinstance(h.get("secs"), (int, float)) and (route is None or h.get("route") == route)][-n:]
    return round(statistics.median(v), 1) if len(v) >= need else None


def expected_s(task, route, cold, history, learn_min):
    """(E or None, source word). cold_add_s on top when cold."""
    e, src = task.get("e"), "documented"
    if route and route in (task.get("e_by_route") or {}):
        e, src = task["e_by_route"][route], f"documented for {route}"
    if e is None:
        e, src = learned_e(history, task["id"], route, need=learn_min), "learned"
    if e is None:
        return None, "learning"
    if cold and task.get("cold_add_s"):
        return e + task["cold_add_s"], src + f" +{task['cold_add_s']} s cold"
    return e, src


def limit_of(e, a, slow_x):
    return None if e is None else max(slow_x * e, e + (a or 0))


def battery_set_for(files):
    """full when a changed file touches media, the gateway, the gate or the router; else chat. Pure."""
    return "full" if any(f.startswith(FULL_PATHS) and not NOT_FULL.search(f) for f in files) else "chat"


# ---------------------------------------------------------------------------------------------------------------------- run
def load_battery(path=None):
    """The battery with each task's words filled in: a task with "lang" takes its message (and what only a reply in that language must
    hold) from that language's ops.guest_battery.data.json; without the language packs it keeps the English written in the battery."""
    with open(path or BATTERY, encoding="utf-8") as f:
        battery = json.load(f)
    packs = os.path.join(HERE, "..", "aibridge_lang.py")
    if not os.path.isfile(packs):
        return battery
    spec = importlib.util.spec_from_file_location("aibridge_lang", packs)
    L = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(L)
    for task in battery.get("tasks", []):
        words = L.data("ops.guest_battery", task["lang"]).get(task.get("id"), {}) if task.get("lang") else {}
        for key, value in words.items():
            task[key] = {**task.get(key, {}), **value} if isinstance(value, dict) else value
    return battery


def read_log(path):
    out = []
    try:
        for line in open(os.path.expanduser(path), encoding="utf-8"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    return out


def append_log(path, rec):
    p = os.path.expanduser(path)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def ensure_up(world):
    """False when the guest already answers, True when it had to be woken and answers now; RuntimeError when it does not wake."""
    if world.healthy():
        return False
    if not world.wake() or not world.healthy():
        raise RuntimeError("the guest did not wake")
    return True


def wait_background(world, rule, max_load, gpu_awake):
    """(snapshot, busy reasons): waits while something else would spoil the timing, up to rule.background_wait_s."""
    end = world.now() + float(rule.get("background_wait_s", 120))
    while True:
        snap = world.background(gpu_awake)
        why = busy_reasons(snap, max_load)
        if not why or world.now() >= end:
            return snap, why
        world.sleep(float(rule.get("background_step_s", 15)))


def run_battery(world, battery, which="chat", only=None, if_gpu_awake=False, out=print, run_id=None):
    """Runs the set; returns [{id, g, status (pass|fail|slow|skipped), secs, e, limit, why, cold, attempts, route}] and logs every attempt."""
    conf, rule = world.conf, battery.get("rule") or {}
    slow_x, learn_min = float(rule.get("slow_x", 1.5)), int(rule.get("learn_min", 3))
    max_load = float(conf.get("BATTERY_MAX_LOAD") or 3.0)
    tasks = {t["id"]: t for t in battery["tasks"]}
    ids = [i for i in battery["sets"][which] if not only or i in only]
    log_path = conf["ASK_GUEST_LOG"]
    history = read_log(log_path)
    run_id = run_id or f"battery-{dt.datetime.now():%m%d-%H%M%S}"
    woke = False                                       # whether the guest had to be woken before the attempt being logged
    gpu_awake = None
    gpu_seen_cold = False
    done, sessions, results = {}, {}, []

    def log_attempt(t, rec):
        append_log(log_path, dict({"ts": round(world.now(), 1), "run": run_id, "task": t["id"], "g": t.get("g"), "woke": woke}, **rec))

    for tid in ids:
        t = tasks[tid]
        res = {"id": tid, "g": t.get("g"), "status": "skipped", "secs": None, "e": None, "limit": None, "why": [], "cold": False, "attempts": 0,
               "route": None, "notes": []}
        results.append(res)
        if t.get("gpu") and gpu_awake is None:
            gpu_awake = world.gpu_awake()
            if not gpu_awake:
                gpu_seen_cold = True
        if t.get("gpu") and if_gpu_awake and not gpu_awake:
            res["why"] = ["gpu_asleep"]
            log_attempt(t, {"skipped": "gpu_asleep"})
            out(f"skip {t.get('g')} {tid}: the GPU host sleeps (--if-gpu-awake)")
            continue
        if t.get("after") and (done.get(t["after"]) or {}).get("status") not in ("pass", "slow"):
            res["why"] = ["dependency"]
            log_attempt(t, {"skipped": "dependency"})
            out(f"skip {t.get('g')} {tid}: {t['after']} did not pass")
            continue
        snap, busy = wait_background(world, rule, max_load, bool(t.get("gpu") and gpu_awake))
        if busy:
            res["why"] = ["background:" + ",".join(busy)]
            log_attempt(t, {"skipped": "background", "background": snap, "busy": busy})
            out(f"skip {t.get('g')} {tid}: background busy ({', '.join(busy)})")
            continue
        cold = bool(t.get("gpu")) and (gpu_seen_cold or (snap.get("gpu_running") is not None and t.get("service") not in snap["gpu_running"]))
        if t.get("gpu"):
            gpu_seen_cold, gpu_awake = False, True                     # after this task the GPU host is up
        session = sessions.get(t.get("after")) or f"battery-{tid}-{dt.datetime.now():%m%d-%H%M%S}"
        msg = message_of(t)
        final = None
        for attempt in (1, 2):
            try:                                       # before every attempt: a long wait or a long task may outlast the guest's idle time
                woke = ensure_up(world)
            except RuntimeError as e:
                final = {"secs": None, "e": None, "src": "", "limit": None, "slow": False, "ok": False, "why": [str(e)], "unknown": [],
                         "route": None, "notes": [], "file": None}
                log_attempt(t, {"session": session, "attempt": attempt, "pass": False, "why": [str(e)], "background": snap})
                res["attempts"] = attempt
                break
            t0 = world.now()
            status, reply, err = world.ask(msg, session)
            secs = round(world.now() - t0, 1)
            crit = t.get("pass") or {}
            paths = to_inspect(reply)
            need = (any(k in crit for k in ("file_min_bytes", "headings_min", "scale_of", "duration_s", "fps", "gw")) or t.get("generate")
                    or (any(k in crit for k in ("media", "media_min")) and paths != media_paths(reply)))
            facts = world.inspect(t0 - 1, paths) if need and status == 200 else None
            keys, files, _, notes = delivered(reply, facts)
            route = route_of(facts)
            bad, unk = evaluate(t, reply, facts, done, conf.get("BATTERY_GPU_HOST")) if status == 200 else ([f"status {status} {(err or '')[:80]}"], [])
            e, src = expected_s(t, route, cold and attempt == 1, history, learn_min)
            lim = limit_of(e, t.get("a"), slow_x)
            slow = lim is not None and secs > lim
            ok = not bad
            log_attempt(t, {"session": session, "attempt": attempt, "secs": secs, "e": e, "e_src": src, "limit": lim, "pass": ok, "slow": slow,
                            "cold": cold and attempt == 1, "route": route, "media": len(keys), "status": status, "why": bad, "unknown": unk,
                            "notes": notes, "background": snap})
            final = {"secs": secs, "e": e, "src": src, "limit": lim, "slow": slow, "ok": ok, "why": bad, "unknown": unk, "route": route,
                     "notes": notes, "file": files.get(keys[0]) if keys else None}
            res["attempts"] = attempt
            # a task that continues another's session is never re-run: its second ask would work on its own first result
            if not (ok and slow and rule.get("rerun_if_slow", True)) or attempt == 2 or t.get("after"):
                break
            out(f"     {t.get('g')} {tid}: slow ({secs} s > {lim:.0f} s): once more")
        sessions[tid] = session
        res.update(secs=final["secs"], e=final["e"], limit=final["limit"], why=final["why"], cold=cold and res["attempts"] == 1, route=final["route"],
                   status="fail" if not final["ok"] else "slow" if final["slow"] else "pass", unknown=final["unknown"], notes=final["notes"])
        done[tid] = dict(res, file=final["file"])
        exp = f"E {final['e']:.0f} s {final['src']}, slow over {final['limit']:.0f} s" if final["e"] is not None and final["limit"] is not None else "E still learning"
        out(f"{'ok  ' if res['status'] == 'pass' else 'FAIL'} {t.get('g')} {tid}: {final['secs']} s ({exp})"
            + (f"; {'; '.join(final['why'])}" if final["why"] else "") + (f"; not read: {', '.join(final['unknown'])}" if final["unknown"] else "")
            + ("; cold" if res["cold"] else "") + (f"; route {final['route']}" if final["route"] else "")
            + (f"; {'; '.join(final['notes'])}" if final["notes"] else ""))
    return results


def one_message(world, a):
    session = f"claude-{dt.datetime.now():%m%d-%H%M%S}" if a.new else a.session
    woke = ensure_up(world)
    t0 = world.now()
    status, text, err = world.ask(a.message, session, a.timeout)
    secs = round(world.now() - t0, 1)
    media = media_paths(text) + [f"inline:{i}" for i, _ in enumerate(inline_images(text), 1)]
    slow = a.expect_s is not None and secs > a.expect_s
    append_log(world.conf["ASK_GUEST_LOG"], {"ts": round(world.now(), 1), "session": session, "chars_in": len(a.message), "status": status,
                                             "secs": secs, "woke": woke, "media": len(media), "chars_out": len(text), "expect_s": a.expect_s,
                                             "slow": slow, "error": err})
    print(text if text else f"(no text; status={status} error={err})")
    print(f"\n[session {session} | {secs} s | status {status} | MEDIA {len(media)}" + (f" | SLOWER than expected {a.expect_s} s" if slow else "") + "]",
          file=sys.stderr)
    return 0 if status == 200 and not slow else (3 if slow else 2)


def main(argv=None, world=None, battery_path=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("message", nargs="?")
    ap.add_argument("--session", default="claude-pruebas")
    ap.add_argument("--new", action="store_true")
    ap.add_argument("--timeout", type=float, default=900)
    ap.add_argument("--expect-s", type=float, default=None)
    ap.add_argument("--battery", choices=("chat", "full"))
    ap.add_argument("--only", default="")
    ap.add_argument("--if-gpu-awake", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.battery and not a.message:
        ap.error("a message, or --battery chat|full")
    world = world or World(settings())
    if not world.conf.get("GUEST_URL"):
        print("ask_guest: no GUEST_URL (or AIBRIDGE_HOST) in the environment or BUILD_DIR/after_batch.env", file=sys.stderr)
        return 2
    try:
        world.key = world.key or read_key(world.conf["GUEST_KEY_FILE"])
    except ValueError as e:
        print(f"ask_guest: {e}", file=sys.stderr)
        return 2
    try:
        if not a.battery:
            return one_message(world, a)
        res = run_battery(world, load_battery(battery_path), a.battery, [x for x in a.only.split(",") if x], a.if_gpu_awake,
                          out=(lambda s: print(s, file=sys.stderr)) if a.json else print)
    except RuntimeError as e:
        print(f"ask_guest: {e}", file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
    st = [r["status"] for r in res]
    return 2 if "fail" in st else 3 if "slow" in st else 0


if __name__ == "__main__":
    sys.exit(main())
