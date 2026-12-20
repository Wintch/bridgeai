"""place_control: start, stop and watch the desktop places (gpu-host/places/place.py) from the gate.

A place is one container per person (`NAMEdoc`) with its own folder. The gate opens one on the person's request and closes it by itself
after PLACE_IDLE_S (30 min) without anybody using it, with a warning PLACE_WARN_S (10 min) before. Isolation is by token: every place has its own
`.gate.token` (the person's stack keeps it) and the gate holds only its sha256 (`.gate.hash`), so a token opens, closes and reads ONE place and nothing
else, never another person's and never the host's games or power (those use the host token). Nothing here reads a person's files: only the hash files, the
`.ports` file and docker's own state.

"In use" means somebody touched the screen in the last minute (the X server's idle time, asked inside the container) OR the container is working hard
(CPU at or above PLACE_BUSY_CPU %, a render with nobody at the keyboard). An open tab nobody touches is not use. Stdlib only; `run` and `now` are
injected so the selftest needs no docker.
"""
import csv
import datetime
import hashlib
import hmac
import http.client
import importlib.util
import json
import os
import re
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = os.environ.get("PLACES_ROOT", "/srv/bridgeai/places")
NAME_OK = re.compile(r"[a-z][a-z0-9]{1,19}")
GAMES_DIR = os.environ.get("PLACE_GAMES_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "places", "games")
HERE = os.path.dirname(os.path.abspath(__file__))
# Where the language module and its packs are looked for (aibridge/locales/README.md): what the person reads on their desktop is translated.
# The repository's aibridge/, else lang/ of this gpu-host tree (upkeep's gate deploy puts the packs there), else install_gate.sh's copy.
LANG_PLACES = (HERE, os.path.join(HERE, "..", "..", "aibridge"), os.path.join(HERE, "..", "lang"), os.path.expanduser("~/.local/share/bridgeai-gate"))


class _English:
    """Stands in for aibridge_lang where it is not installed: every text is the source, English."""
    mark = staticmethod(lambda text: text)
    markc = staticmethod(lambda context, text: text)

    def choose(self, *wanted, langs=None):
        """The gate's own words are English here, but the person's language code is still handed on to the desktop: its image may carry
        its packs (brand_root leaves the code in ~/.bridgeai/lang)."""
        for value in [*wanted, *re.split(r"[,:\s]+", langs or "")]:
            if isinstance(value, str) and re.fullmatch(r"[a-z]{2,3}(-[A-Z]{2})?", value):
                return value
        return "en"

    def tr(self, text, code=None, /, **values):
        return re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)

    def trc(self, context, text, code=None, /, **values):
        return self.tr(text, code, **values)


def _lang_module(places=LANG_PLACES):
    """aibridge_lang.py, with the locales/ folder beside it: next to this file, in the repository, else the copy install_gate.sh left."""
    for folder in places:
        path = os.path.join(folder, "aibridge_lang.py")
        if os.path.isfile(path):
            try:
                spec = importlib.util.spec_from_file_location("aibridge_lang", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module
            except Exception as exc:      # a broken install must not take the gate down
                print(f"place_control: cannot load {path} ({type(exc).__name__}): the desktop notices are in English", file=sys.stderr)
    return _English()


L = _lang_module()


def installation_langs():
    """The installation's languages ($AIBRIDGE_LANGS, the first one primary), else None: the process's own, else the line in
    gpu-host/host.env, which the gate reads as a file and does not export."""
    if os.environ.get("AIBRIDGE_LANGS"):
        return os.environ["AIBRIDGE_LANGS"]
    value = None
    try:
        with open(os.environ.get("GATE_ENV_FILE") or os.path.join(HERE, "..", "host.env"), encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r"\s*(?:export\s+)?AIBRIDGE_LANGS\s*=(.*)", line)
                if m:
                    value = m.group(1).strip().strip("'\"")
    except OSError:
        pass
    return value or None


def vulkan_rt(text, gpu_name):
    """True/False: whether the Vulkan device named like the NVIDIA card has VK_KHR_ray_tracing_pipeline; None when no section matches."""
    for sec in re.split(r"(?m)^GPU\d+:\s*$", text)[1:]:
        m = re.search(r"deviceName\s*=\s*(.+)", sec)
        if m and m.group(1).strip() == gpu_name.strip():
            return "VK_KHR_ray_tracing_pipeline" in sec
    return None


def missing_needs(profile, needs):
    """What a machine lacks for a game: [] when it meets every need. needs = {"rt": true, "vram_gb": 6, "disk_gb": 45} (all optional; only
    what the game cannot run without, never "runs better with"). An unknown value of the machine counts as missing: never a guess in favour."""
    out = []
    if not isinstance(needs, dict):
        return out
    p = profile or {}
    if needs.get("rt") is True and p.get("rt") is not True:
        out.append("ray tracing")
    for k, label, have in (("vram_gb", "VRAM", p.get("vram_gb")), ("disk_gb", "free disk", p.get("disk_free_gb")), ("ram_gb", "RAM", p.get("ram_gb"))):
        want = needs.get(k)
        if isinstance(want, (int, float)) and not isinstance(want, bool) and want > 0 and not (isinstance(have, (int, float)) and have >= want):
            out.append(f"{label} {want:g} GB")
    return out
PROBE = (
    "import ctypes, sys\n"
    "class I(ctypes.Structure):\n"
    "    _fields_ = [('w', ctypes.c_ulong), ('s', ctypes.c_int), ('k', ctypes.c_int), ('t', ctypes.c_ulong), ('idle', ctypes.c_ulong), ('m', ctypes.c_ulong)]\n"
    "x = ctypes.CDLL('libX11.so.6'); s = ctypes.CDLL('libXss.so.1')\n"
    "x.XOpenDisplay.restype = ctypes.c_void_p; x.XDefaultRootWindow.restype = ctypes.c_ulong\n"
    "s.XScreenSaverAllocInfo.restype = ctypes.POINTER(I)\n"
    "d = x.XOpenDisplay(None)\n"
    "if not d: sys.exit(3)\n"
    "i = s.XScreenSaverAllocInfo()\n"
    "if not s.XScreenSaverQueryInfo(ctypes.c_void_p(d), ctypes.c_ulong(x.XDefaultRootWindow(ctypes.c_void_p(d))), i): sys.exit(4)\n"
    "idle = i.contents.idle // 1000\n"
    "# who is watching: established connections to the desktop's web ports (3000/3001, the door's and the browser's) and a Moonlight client\n"
    "v = 0\n"
    "for f in ('/proc/net/tcp', '/proc/net/tcp6'):\n"
    "    try:\n"
    "        for line in open(f).read().splitlines()[1:]:\n"
    "            p = line.split()\n"
    "            if len(p) > 3 and p[3] == '01' and p[1].rsplit(':', 1)[1] in ('0BB8', '0BB9'): v += 1\n"
    "    except OSError: pass\n"
    "try:\n"
    "    last = [l for l in open('/config/.config/sunshine/sunshine.log', errors='replace').read().splitlines()[-400:] if 'CLIENT CONNECTED' in l or 'CLIENT DISCONNECTED' in l]\n"
    "    if last and 'CLIENT CONNECTED' in last[-1]: v += 1\n"
    "except OSError: pass\n"
    "# sound playing (a video, music): only counts together with somebody watching\n"
    "import os, subprocess\n"
    "try: a = subprocess.run(['pactl', 'list', 'sink-inputs'], capture_output=True, text=True, timeout=5, env=dict(os.environ, LC_ALL='C')).stdout.count('Corked: no')\n"   # LC_ALL=C: pactl translates its labels (a Spanish place)
    "except Exception: a = 0\n"
    "print(idle, v, a)\n")

# A game is open in a place when one of these runs inside it: Steam's game launcher (every Steam game, native or Proton), any Windows program
# (Proton/Wine only run them for a game or its launcher) or the Quake engine. A place with an open game and somebody watching it (web or
# Moonlight) is never closed for being idle; with nobody watching it closes after PLACE_GONE_S (10 min). The
# operator's stop refuses it without --force: a game paused in a menu uses little CPU and no input, and that is not "nobody is using it".
GAME_PROCS = os.environ.get("PLACE_GAME_PROCS", r"SteamLaunch|\.exe( |$)|(^|[/ ])ioquake3( |$)|(^|[/ ])ioq3ded( |$)")

# Notices about a place's state go to the person through two ways at once: a notification on the desktop itself (when it is open) and the person's
# own Telegram bot through the wake service (PLACE_NOTIFY_URL, e.g. http://WAKE:8090/aviso_lugar), which knows the bots and sends the first notice with
# the how-to (where to turn the place on and off). Events: open, warned (closes soon), closed (idle), stopped. A notice never blocks or fails the gate.
NOTIFY_URL = os.environ.get("PLACE_NOTIFY_URL", "")
# Which events reach the person's bot at each notice level (None = all). Rule: tell a person only when it needs them (the desktop is ready to
# enter; it closes soon while they may be on it), never about the machinery (it is starting, it closed while nobody was there).
# game_crash goes at every level: it is the person's machine and they should know what happened to their game.
NOTICE_EVENTS = {"critical": {"open", "game_crash"}, "normal": {"open", "warned", "game_crash"}, "detailed": None}
INCIDENT_SPOOL = os.environ.get("PLACE_INCIDENT_SPOOL", "/var/lib/bridgeai-incidents")   # place_memguard.py writes one file per kill
READY_WAIT_S = int(os.environ.get("PLACE_READY_WAIT_S", "180"))
# The desktop notifications, event -> (title, text): {minutes} until the close, {game} the game's or program's name.
DESKTOP_TEXT = {
    "warned": (L.mark("Your desktop switches off soon"), L.mark("It switches off in {minutes} min if nobody uses it. Move the mouse to keep going.")),
    "prep_start": (L.mark("Diagnostics: Steam is compiling shaders"), L.mark("{game}: Steam is preparing its shaders. While it lasts, the game takes long to open.")),
    "prep_end": (L.mark("Diagnostics: shaders ready"), L.mark("{game}: Steam finished preparing the shaders.")),
    "shot": (L.mark("Your bot looked at your screen"), L.mark("It took a screenshot because you asked for it.")),
    "game_crash": (L.mark("{game} closed"), L.mark("It was using too much memory and I closed it to protect your desktop. It is already reported: you can "
                                                   "open it again; your saved games are still here.")),
}
# The warning escalates: seconds before the close -> desktop urgency and how long it stays (0 = until closed). Only the first step also goes to the bot.
WARN_STEPS = ((600, "low", 10), (300, "normal", 30), (60, "critical", 0))
NOTIFY_DESKTOP_SH = r"""P=$(pgrep -u "$(id -u)" -f xfce4-notifyd | head -1)
[ -n "$P" ] || exit 3
export $(tr '\0' '\n' < /proc/$P/environ | grep -E '^(DISPLAY|DBUS_SESSION_BUS_ADDRESS|XDG_RUNTIME_DIR)=' | xargs)
exec notify-send -u "$3" -t "$4" -i dialog-warning -a bridgeai "$1" "$2"
"""

# ---- files in and out (only NAME/input and NAME/output, never NAME/desktop)
FILE_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ ()+,@=-]{0,150}")      # one path component a person's file may have; no slash, no leading dot or dash
AREAS = ("input", "output")
MAX_FILE = int(os.environ.get("PLACE_MAX_FILE", str(1_900_000_000)))   # bytes: under the 2000 MB of the local Bot API
MIN_FREE = int(os.environ.get("PLACE_MIN_FREE", str(8_000_000_000)))   # an upload leaves at least this much free (Resolve intermediates are big)
LIST_MAX, LIST_DEPTH = 300, 3
TIERS = ("lb", "sq", "hq", "hqx", "444")


METRICS_COLUMNS = ["ts", "place", "in_use", "idle_s", "cpu_pct", "mem_mb", "net_tx_kbps", "place_vram_mb", "gpu_sm_pct", "gpu_enc_pct", "gpu_dec_pct",
                   "gpu_vram_used_mb", "gpu_vram_total_mb", "gpu_power_w", "gpu_temp_c", "places_running", "load1", "game"]
METRICS_MAX = 5_000_000                       # bytes; past this the file moves to .1 (one older generation is kept)
_SIZES = {"b": 1, "kb": 1e3, "mb": 1e6, "gb": 1e9, "kib": 1024, "mib": 1024 ** 2, "gib": 1024 ** 3}


def to_bytes(text):
    m = re.fullmatch(r"\s*([\d.]+)\s*([A-Za-z]+)\s*", text or "")
    return float(m.group(1)) * _SIZES.get(m.group(2).lower(), 0) if m else 0.0


def gpu_snapshot(xml_text):
    """From `nvidia-smi -q -x`: card totals and the memory each process (graphics and compute) holds, by pid. {} when the text is not that XML."""
    try:
        g = ET.fromstring(xml_text).find("gpu")
        num = lambda path: float(re.match(r"[\d.]+", g.findtext(path) or "0").group(0)) if re.match(r"[\d.]+", g.findtext(path) or "") else 0.0
        procs = {}
        for p in g.findall("processes/process_info"):
            try:
                procs[int(p.findtext("pid"))] = procs.get(int(p.findtext("pid")), 0.0) + num_of(p.findtext("used_memory"))
            except (TypeError, ValueError):
                pass
        return {"sm": num("utilization/gpu_util"), "enc": num("utilization/encoder_util"), "dec": num("utilization/decoder_util"),
                "used": num("fb_memory_usage/used"), "total": num("fb_memory_usage/total"), "power": num("gpu_power_readings/instant_power_draw") or num("gpu_power_readings/power_draw"),
                "temp": num("temperature/gpu_temp"), "procs": procs}
    except (ET.ParseError, AttributeError, TypeError):
        return {}


def num_of(text):
    m = re.match(r"[\d.]+", text or "")
    return float(m.group(0)) if m else 0.0


def hash_of(token):
    return hashlib.sha256(token.encode()).hexdigest()


DESKTOPS = ("moderno", "clasico")                # the looks a person may choose at the door (place-desktop-style)


CPU_WEIGHT = {"game": 4096, "use": 1024, "idle": 256}   # docker --cpu-shares: only matters when places compete for the processor
PREP_COLUMNS = ["ts", "place", "event", "appid", "game", "pct", "game_open", "in_use", "duration_s"]


def container(name):
    return f"{name}doc"                          # place.py: the container, its hostname and its network interface


IMAGE_TTL = 600         # build age: which image each place runs is read at most this often (by the tick, never by the overview)


DATED_TAG_RE = re.compile(r"[a-z0-9][a-z0-9._-]*:(\d{8}-(?:[0-9a-f]{7,40}|norev)(?:-dirty)?(?:\.\d+)?)")


def dated_tag(tags):
    """The newest dated tag (gpu-host/lib/image_tag.py: YYYYMMDD-<rev>) among an image's "repo:tag,repo:tag" list, or None (a build made before)."""
    found = [m.group(1) for t in (tags or "").split(",") if (m := DATED_TAG_RE.fullmatch(t.strip()))]
    # newest day first; on the same day a real commit before norev, and .10 after .9 (a plain string sort puts norev and .9 first)
    key = lambda d: (d[:8], "-norev" not in d, int(d.rpartition(".")[2]) if "." in d else 1)   # noqa: E731
    return max(found, key=key) if found else None


def docker_time(v):
    """Epoch of a docker timestamp (2026-11-29T22:19:07.123456789Z or with an offset), or None (also for docker's zero time)."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)?$", (v or "").strip())
    if not m or m.group(1).startswith("0001-"):
        return None
    try:
        return datetime.datetime.fromisoformat(m.group(1) + ("+00:00" if m.group(2) in (None, "Z") else m.group(2))).timestamp()
    except ValueError:
        return None


def gate_module(mod):
    """A module next to this file (shader_stats: Steam's shader pre-compile per game; stream_stats: the browser stream's minutes), loaded on
    first use: python3 -I does not put the script's directory on sys.path."""
    m = sys.modules.get(mod)
    if m is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location(mod, os.path.join(os.path.dirname(os.path.abspath(__file__)), mod + ".py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        m = sys.modules.setdefault(mod, m)
    return m


class Places:
    def __init__(self, root=None, state_path=None, run=None, now=None, idle_s=None, warn_s=None, busy_cpu=None, active_s=None):
        self.root = root or ROOT
        self.state_path = state_path or os.path.join(os.path.expanduser("~"), ".local", "state", "bridgeai-gate", "places.json")
        self.run = run or self._run
        self.now = now or time.time
        self.idle_s = float(os.environ.get("PLACE_IDLE_S", "1800")) if idle_s is None else idle_s
        self.warn_s = float(os.environ.get("PLACE_WARN_S", "600")) if warn_s is None else warn_s
        self.busy_cpu = float(os.environ.get("PLACE_BUSY_CPU", "80")) if busy_cpu is None else busy_cpu
        self.active_s = float(os.environ.get("PLACE_ACTIVE_S", "90")) if active_s is None else active_s    # touched within this many seconds = in use now
        self.gone_s = float(os.environ.get("PLACE_GONE_S", "600"))       # a game left open with nobody watching closes after this
        self.viewers, self.sound = {}, {}
        self.shot_lock = threading.Lock()
        self.lock = threading.Lock()

    # ---- docker, the only thing touched
    @staticmethod
    # Every command the gate runs inside a place carries its own `timeout`: when docker exec's client gives up, the process inside the container
    # keeps running otherwise (a listing that ran 26 minutes at full CPU after its request had ended, and kept the place "busy").
    def _run(argv, stdin=None, timeout=30):
        try:
            r = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=timeout)
            return r.returncode, r.stdout
        except (OSError, subprocess.SubprocessError):
            return 1, ""

    def docker(self, *args, stdin=None, timeout=30):
        return self.run(["docker", *args], stdin=stdin, timeout=timeout)

    # ---- who is who
    def find_by_token(self, token):
        """The place whose hash matches (constant time over all of them), or None. An empty or odd token matches nothing."""
        if not isinstance(token, str) or not 20 <= len(token) <= 200:
            return None
        want, found = hash_of(token), None
        try:
            names = sorted(os.listdir(self.root))
        except OSError:
            return None
        for n in names:
            if not NAME_OK.fullmatch(n):
                continue
            try:
                with open(os.path.join(self.root, n, ".gate.hash")) as f:
                    have = f.read().strip()
            except OSError:
                continue
            if hmac.compare_digest(have.encode(), want.encode()):
                found = n
        return found

    def names(self):
        out = []
        try:
            for n in sorted(os.listdir(self.root)):
                if NAME_OK.fullmatch(n) and os.path.exists(os.path.join(self.root, n, ".gate.hash")):
                    out.append(n)
        except OSError:
            pass
        return out

    # ---- state kept between ticks
    def load(self):
        try:
            with open(self.state_path) as f:
                v = json.load(f)
            return v if isinstance(v, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, st):
        d = os.path.dirname(self.state_path)
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".places-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(st, f)
            os.replace(tmp, self.state_path)
        except OSError:                          # a full disk: no half-written file left behind at every try
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def container_state(self, name):
        rc, out = self.docker("inspect", "-f", "{{.State.Status}}", container(name))
        return out.strip() if rc == 0 and out.strip() else "missing"

    def urls(self, name):
        rc, out = self.docker("inspect", "-f", "{{json .HostConfig.PortBindings}}", container(name))
        try:
            b = json.loads(out)
            ip = b["3000/tcp"][0]["HostIp"]
            return {"http": f"http://{ip}:{b['3000/tcp'][0]['HostPort']}", "https": f"https://{ip}:{b['3001/tcp'][0]['HostPort']}"}
        except (ValueError, KeyError, IndexError, TypeError):
            return {}

    def running_count(self):
        return sum(1 for n in self.names() if self.container_state(n) == "running")

    def info(self, name):
        st = self.load().get(name, {})
        cs = self.container_state(name)
        now = self.now()
        running = cs == "running"
        out = {"place": name, "state": cs, "running": running, "urls": self.urls(name) if cs != "missing" else {},
               "idle_limit_min": round(self.idle_s / 60), "warn_min": round(self.warn_s / 60)}
        if running:
            idle = max(0, now - float(st.get("last_active", now)))
            out["idle_min"] = int(idle // 60)
            out["closes_in_min"] = max(0, int((self.idle_s - idle) // 60))
            out["others_running"] = max(0, self.running_count() - 1)   # a count only: never who
        for k in ("warned_at", "closed_at", "closed_reason", "opened_at", "desktop", "prep", "night_prep"):
            if st.get(k):
                out[k] = st[k]
        for k, mod in (("shaders", "shader_stats"), ("stream", "stream_stats")):    # shader pre-compile (progress, ETA); the stream's last minutes
            v = gate_module(mod).status(self, name) if running else None
            if v:
                out[k] = v
        load = getattr(self, "last_load", None)
        if load and self.now() - load.get("ts", 0) <= 180:
            out["host"] = load
        spec = self.place_spec(name) if cs != "missing" else None
        if spec:
            out["spec"] = spec
        return out

    def place_spec(self, name):
        """What this place has, for the door's one line: the card and its memory (the cached host profile, refreshed by tick, never probed
        here), the cores it may use and its memory limit (docker inspect, kept an hour). Only what was read; nothing typed in."""
        prof = getattr(self, "_profile", None) or {}
        spec = {k: prof[k] for k in ("gpu", "vram_gb") if prof.get(k)}
        try:
            spec["cores"] = int(float(os.environ.get("PLACE_CPU_CEIL") or max(1, (os.cpu_count() or 2) - 1)))
        except ValueError:
            pass
        cache = self.__dict__.setdefault("_mem_cache", {})
        hit = cache.get(name)
        if not hit or self.now() - hit[0] > 3600:
            rc, outp = self.docker("inspect", "-f", "{{.HostConfig.Memory}}", container(name), timeout=10)
            mem = int(outp.strip()) if rc == 0 and str(outp).strip().isdigit() else 0
            hit = cache[name] = (self.now(), round(mem / 2 ** 30) if mem else None)
        if hit[1]:
            spec["mem_gb"] = hit[1]
        return spec

    # ---- the person's requests
    def _mark(self, name, **kv):
        with self.lock:
            st = self.load()
            e = st.setdefault(name, {})
            for k, v in kv.items():
                if v is None:
                    e.pop(k, None)
                else:
                    e[k] = v
            self.save(st)

    def lang(self, name):
        """The language of the person's desktop: the place's .settings.json "lang", else the installation's first language
        (AIBRIDGE_LANGS, in the environment or in host.env), else English."""
        return L.choose(self.settings(name).get("lang"), langs=installation_langs())

    def notice_level(self, name):
        """The person's level for notices to their bot (.settings.json "notice_level", the same three levels as a stack's verbosity,
        aibridge/NOTICES.md): critical = only "open" (the desktop is ready: the ball is in their court), normal = also "warned" (it closes
        soon), detailed = every event (the operator's own). Default normal."""
        try:
            with open(os.path.join(self.root, name, ".settings.json")) as f:
                v = json.load(f).get("notice_level")
            return v if v in NOTICE_EVENTS else "normal"
        except (OSError, ValueError, AttributeError):
            return "normal"

    def ready_probe(self, name):
        """True once the place's desktop answers on its HTTPS port (any HTTP status: 401 means it asks for its login, so it is up)."""
        u = self.urls(name).get("https", "")
        m = re.match(r"https://([^:/]+):(\d+)", u)
        if not m:
            return False
        try:
            ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
            c = http.client.HTTPSConnection(m.group(1), int(m.group(2)), timeout=3, context=ctx)
            c.request("HEAD", "/"); c.getresponse().read(); c.close()
            return True
        except (OSError, http.client.HTTPException, ssl.SSLError):
            return False

    def notify_when_ready(self, name, wait_s=None):
        """The "open" notice only once the person can really enter (the desktop answers), not when the container starts: a notice that the
        machine is still waking only bothers. Gives up quietly after PLACE_READY_WAIT_S (the door and the bot show the state anyway)."""
        wait_s = READY_WAIT_S if wait_s is None else wait_s
        gens = self.__dict__.setdefault("_ready_gen", {})
        gen = gens[name] = gens.get(name, 0) + 1          # only the latest start's waiter may tell "open": two starts in a row say it once
        def run():
            t0 = time.time()
            while time.time() - t0 < wait_s:
                if gens.get(name) != gen or self.container_state(name) != "running":
                    return
                if self.ready_probe(name):
                    if gens.get(name) == gen:
                        gens[name] = gen + 0.5            # told: a waiter still asleep for this same start stays quiet
                        self.notify(name, "open")
                    return
                time.sleep(2)
        threading.Thread(target=run, daemon=True).start()

    def bot_muted(self, name, now=None):
        """True while the place's .settings.json "mute_bot_until" (epoch) is in the future: diagnostics on a person's machine without messages
        to their bot (`place.py mute NAME HOURS`). It ends by itself; desktop notices still show."""
        try:
            with open(os.path.join(self.root, name, ".settings.json")) as f:
                until = json.load(f).get("mute_bot_until")
            return isinstance(until, (int, float)) and until > (now or time.time())
        except (OSError, ValueError, AttributeError):
            return False

    def notify(self, name, event, minutes=None, urgency="critical", show_s=0, bot=True, extra=""):
        """Desktop notification (warnings only) and the person's bot, in the background: never slows or breaks the clock or a request."""
        allowed = NOTICE_EVENTS.get(self.notice_level(name))
        bot = bot and not self.bot_muted(name) and (allowed is None or event in allowed)
        def run():
            try:
                texts = DESKTOP_TEXT.get(event)
                if texts and self.container_state(name) == "running":
                    lang = self.lang(name)
                    title, body = (L.tr(x, lang, minutes=minutes or "?", game=extra or "?") for x in texts)
                    self.docker("exec", "-u", self.user(name), container(name), "sh", "-c", NOTIFY_DESKTOP_SH, "sh", title, body,
                                urgency, str(int(show_s) * 1000), timeout=20)
                if NOTIFY_URL and bot:
                    q = urllib.parse.urlencode({"lugar": name, "evento": event, "min": "" if minutes is None else int(minutes), **({"juego": extra} if extra else {})})
                    urllib.request.urlopen(NOTIFY_URL + ("&" if "?" in NOTIFY_URL else "?") + q, timeout=10).read()
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    def restoring(self, name):
        """True while place.py restore holds PLACES_ROOT/.NAME.restore-lock (and after a restore that failed half-way, until the operator deletes it).
        Starting the container then would let docker make an empty home where the place's folder is being swapped."""
        return os.path.lexists(os.path.join(self.root, f".{name}.restore-lock"))

    def settings(self, name):
        try:
            with open(os.path.join(self.root, name, ".settings.json")) as f:
                v = json.load(f)
            return v if isinstance(v, dict) else {}
        except (OSError, ValueError):
            return {}

    def user(self, name):
        """"UID:UID" of the person in the place, by number: right after a start, s6 has not yet renamed abc to the place's uid, so a name would
        run as the image's default user. The place's own uid (3001-3999, place.py) or 1000 for a place made with the older shared uid."""
        u = self.settings(name).get("uid")
        u = u if isinstance(u, int) and 3001 <= u <= 3999 else 1000
        return f"{u}:{u}"

    def library_mount_ok(self, name):
        """The extra library is mounted at /config/SteamLibraryExtra, inside the person's home. If the person turned that folder into a link while
        the place ran, docker would follow it at this start and mount the library over another path of the container (one the init system runs
        as root). A real folder, or nothing there, is fine (the same check as place.py recreate)."""
        if not self.settings(name).get("library"):
            return True                          # nothing is mounted there: whatever the person keeps in that folder is theirs
        p = os.path.join(self.root, name, "desktop", "SteamLibraryExtra")
        try:
            return stat.S_ISDIR(os.lstat(p).st_mode)
        except FileNotFoundError:
            return True
        except OSError:                          # e.g. the person made their home 0700: refuse (place.py recreate puts 0751 back)
            return False

    def start(self, name, desktop=None):
        """desktop: the look the person chose at the door (DESKTOPS), or None to keep the last one. Written into the place's home for
        place-desktop-style, which applies it in the running session; never a free word."""
        if desktop is not None and desktop not in DESKTOPS:
            return 400, {"why": "bad_desktop"}
        mt = gate_module("maintenance")
        m = mt.info()                     # the operator's maintenance: no new desktop either; one already open is left alone
        if m:
            return 409, mt.refusal(m)
        if self.restoring(name):
            return 409, {"why": "restoring"}
        if not self.library_mount_ok(name):
            return 409, {"why": "bad_library_mount"}
        cs = self.container_state(name)
        if cs == "missing":
            return 404, {"why": "no_such_place"}
        now = int(self.now())
        cut = gate_module("night_prep").settle(self, name)        # a cut night prep's mark goes before the start: the clock must not take this place for it
        if (self.__dict__.get("_night") or {}).get(name):         # the night prep has it (or is starting it) with nobody in it: it is the person's now
            gate_module("night_prep").handover(self, name)
            self._mark(name, opened_at=now, closed_at=None, closed_reason=None)
        if cs != "running":
            rc, _ = self.docker("start", container(name), timeout=120)
            if rc != 0:
                return 502, {"why": "start_failed"}
            self._mark(name, opened_at=now, last_active=now, warned_at=None, warn_step=None, closed_at=None, closed_reason=None)
            self.__dict__.setdefault("_session", {}).pop(name, None)
            self.notify_when_ready(name)
        else:
            self._mark(name, last_active=now, warned_at=None, warn_step=None, **({"opened_at": now, "closed_at": None, "closed_reason": None} if cut else {}))
        if desktop:
            self.docker("exec", "-u", self.user(name), container(name), "sh", "-c",
                        'mkdir -p /config/.config/bridgeai && printf "%s\\n" "$1" > /config/.config/bridgeai/desktop && printf "%s\\n" "$2" > /config/.config/bridgeai/lang',
                        "sh", desktop, self.lang(name), timeout=20)
            self._mark(name, desktop=desktop)
        return 200, self.info(name)

    def stop(self, name, reason="person"):
        cs = self.container_state(name)
        if cs == "missing":
            return 404, {"why": "no_such_place"}
        if cs == "running":
            rc, _ = self.docker("stop", "-t", "20", container(name), timeout=60)
            if rc != 0:
                return 502, {"why": "stop_failed"}
            self._mark(name, closed_at=int(self.now()), closed_reason=reason, warned_at=None, warn_step=None)
            self.notify(name, "closed" if reason == "idle" else "stopped")
        return 200, self.info(name)

    def keep(self, name):
        if self.container_state(name) != "running":
            return 409, {"why": "not_running"}
        self._mark(name, last_active=int(self.now()), warned_at=None, warn_step=None)
        return 200, self.info(name)

    # ---- files in and out. The person's own container writes into `output` and can plant a symbolic link there: the gate runs as the host user and could be
    # made to read the host's own files through it. So every step goes through a directory fd with O_NOFOLLOW; a link, a device, a pipe is never opened.
    @staticmethod
    def rel_ok(rel):
        if not isinstance(rel, str) or not rel or len(rel) > 400:
            return None
        parts = rel.split("/")
        if len(parts) > LIST_DEPTH or any(not FILE_PART.fullmatch(x) or x.endswith(".part") or ".part." in x for x in parts):
            return None
        return parts

    def _area_fd(self, name, area):
        """An fd of NAME/input or NAME/output, opened without following links, or None."""
        if area not in AREAS or not NAME_OK.fullmatch(name or ""):
            return None
        try:
            return os.open(os.path.join(self.root, name, area), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            return None

    def _walk(self, fd, parts):
        """Opens the directories of `parts[:-1]` under fd one at a time without following links; (dir fd, last name) or (None, None). The caller closes the fd."""
        cur = os.dup(fd)
        try:
            for x in parts[:-1]:
                nxt = os.open(x, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur)
                os.close(cur)
                cur = nxt
            return cur, parts[-1]
        except OSError:
            os.close(cur)
            return None, None

    def listing(self, name, area):
        """[{name, size, mtime}] of regular files under the area (links, devices and the unfinished `.part` files are not shown), newest first, capped."""
        fd = self._area_fd(name, area)
        if fd is None:
            return None
        out, working = [], 0

        def go(dfd, prefix, depth):
            nonlocal working
            try:
                with os.scandir(dfd) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError:
                return
            for e in entries:
                if len(out) >= LIST_MAX or not FILE_PART.fullmatch(e.name):
                    continue
                try:
                    if e.is_symlink():
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if depth + 1 < LIST_DEPTH:
                            sub = os.open(e.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
                            try:
                                go(sub, prefix + e.name + "/", depth + 1)
                            finally:
                                os.close(sub)
                    elif e.is_file(follow_symlinks=False):
                        if ".part" in e.name:
                            working += 1
                            continue
                        st = e.stat(follow_symlinks=False)
                        out.append({"name": prefix + e.name, "size": st.st_size, "mtime": int(st.st_mtime)})
                except OSError:
                    continue
        try:
            go(fd, "", 0)
        finally:
            os.close(fd)
        out.sort(key=lambda x: -x["mtime"])
        return out, working

    def files(self, name):
        got = {a: self.listing(name, a) for a in AREAS}
        if any(v is None for v in got.values()):
            return 404, {"why": "no_such_place"}
        return 200, {"input": got["input"][0], "output": got["output"][0], "working": got["input"][1] + got["output"][1], "max_file": MAX_FILE}

    def open_file(self, name, area, rel):
        """(fd, size) of a regular file under the area, or (code, why). The fd is read-only and its path never contained a link."""
        parts = self.rel_ok(rel)
        if not parts:
            return 400, {"why": "bad_name"}
        base = self._area_fd(name, area)
        if base is None:
            return 404, {"why": "no_such_place"}
        try:
            dfd, last = self._walk(base, parts)
            if dfd is None:
                return 404, {"why": "no_such_file"}
            try:
                fd = os.open(last, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
            except OSError:
                return 404, {"why": "no_such_file"}
            finally:
                os.close(dfd)
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                os.close(fd)
                return 404, {"why": "no_such_file"}
            return fd, st.st_size
        finally:
            os.close(base)

    def put_input(self, name, fname, rfile, length):
        """Streams `length` bytes from rfile into NAME/input/<fname> (a free name: `-2`, `-3` ... when taken), through a `.part` file renamed when whole.
        (200, {name, size}) or (code, why). A short body leaves nothing behind."""
        if not isinstance(fname, str) or not FILE_PART.fullmatch(fname) or fname.endswith(".part") or ".part." in fname:
            return 400, {"why": "bad_name"}
        if not 0 < length <= MAX_FILE:
            return 413, {"why": "too_big", "max_bytes": MAX_FILE}
        try:
            fs = os.statvfs(self.root)
            if fs.f_bavail * fs.f_frsize - length < MIN_FREE:
                return 507, {"why": "no_space"}
        except OSError:
            return 507, {"why": "no_space"}
        fd = self._area_fd(name, "input")
        if fd is None:
            return 404, {"why": "no_such_place"}
        tmp = None
        try:
            stem, ext = os.path.splitext(fname)
            final, n = fname, 1
            while True:
                try:
                    os.stat(final, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    break
                except OSError:
                    return 500, {"why": "stat"}
                n += 1
                final = f"{stem}-{n}{ext}"
                if n > 99:
                    return 409, {"why": "too_many_copies"}
            tmp = "." + final + ".part"                      # hidden and ending in .part: never listed, never served
            out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=fd)
            got = 0
            with os.fdopen(out, "wb") as f:
                while got < length:
                    chunk = rfile.read(min(1 << 20, length - got))
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
            if got != length:
                os.unlink(tmp, dir_fd=fd)
                tmp = None
                return 400, {"why": "short_body"}
            os.rename(tmp, final, src_dir_fd=fd, dst_dir_fd=fd)
            tmp = None
            return 200, {"name": final, "size": got}
        except OSError:
            return 500, {"why": "write_failed"}
        finally:
            if tmp:
                try:
                    os.unlink(tmp, dir_fd=fd)
                except OSError:
                    pass
            os.close(fd)

    def delete_output(self, name, rel):
        parts = self.rel_ok(rel)
        if not parts:
            return 400, {"why": "bad_name"}
        base = self._area_fd(name, "output")
        if base is None:
            return 404, {"why": "no_such_place"}
        try:
            dfd, last = self._walk(base, parts)
            if dfd is None:
                return 404, {"why": "no_such_file"}
            try:
                st = os.stat(last, dir_fd=dfd, follow_symlinks=False)
                if not stat.S_ISREG(st.st_mode):
                    return 404, {"why": "no_such_file"}
                os.unlink(last, dir_fd=dfd)
                return 200, {"name": rel, "freed_bytes": st.st_size}
            except OSError:
                return 404, {"why": "no_such_file"}
            finally:
                os.close(dfd)
        finally:
            os.close(base)

    def _exec_bg(self, name, script, *args):
        """Runs a fixed shell template inside the place's container in the background (`docker exec -d`, as the person's own uid). Every value reaches
        it as a positional argument, never inside the template."""
        rc, _ = self.docker("exec", "-d", "-u", self.user(name), container(name), "sh", "-c", "umask 002; " + script, "sh", *args)   # 002: what it makes in input/output stays the gate's to delete (setgid group)
        return (200, {"started": True}) if rc == 0 else (502, {"why": "exec_failed"})

    def _missing(self, name, area, rel):
        """None when the file exists as a regular file under the area, else the (code, why) to answer."""
        r = self.open_file(name, area, rel)
        if isinstance(r[1], dict):
            return r
        os.close(r[0])
        return None

    def convert(self, name, rel, quality="hq"):
        """Makes the file of NAME/input readable by Resolve free (DNxHR + PCM) into input/resolve/<stem>.mov with `to-resolve`, inside the place."""
        if self.container_state(name) != "running":
            return 409, {"why": "not_running"}
        if quality not in TIERS:
            return 400, {"why": "bad_quality"}
        bad = self._missing(name, "input", rel)
        if bad:
            return bad
        stem = os.path.splitext(rel.rsplit("/", 1)[-1])[0]
        code, out = self._exec_bg(name, 'mkdir -p /input/resolve && exec to-resolve --quality "$1" "$2" "$3"', quality, "/input/" + rel, f"/input/resolve/{stem}.mov")
        return code, dict(out, result=f"resolve/{stem}.mov")

    def shrink(self, name, rel, max_mb=1900):
        """Makes an export of NAME/output fit Telegram (H.264 + AAC, at most max_mb) into output/telegram/<stem>.mp4 with `from-resolve`, inside the place."""
        if self.container_state(name) != "running":
            return 409, {"why": "not_running"}
        if not isinstance(max_mb, int) or not 10 <= max_mb <= 1900:
            return 400, {"why": "bad_size"}
        bad = self._missing(name, "output", rel)
        if bad:
            return bad
        stem = os.path.splitext(rel.rsplit("/", 1)[-1])[0]
        code, out = self._exec_bg(name, 'mkdir -p /output/telegram && from-resolve --max-mb "$1" "$2" "$3.part.mp4" && mv "$3.part.mp4" "$3"', str(max_mb), "/output/" + rel, f"/output/telegram/{stem}.mp4")
        return code, dict(out, result=f"telegram/{stem}.mp4")

    # ---- Moonlight pairing: the person confirms the PIN Moonlight shows and sees or revokes her paired devices, through the place's own Sunshine. Its admin page
    # answers only over localhost inside the container, so every call is a `docker exec` of curl with the admin password read from the container's own
    # environment (never on a command line, never returned).
    def _sunshine_base(self, name):
        try:
            with open(os.path.join(self.root, name, ".settings.json")) as f:
                b = json.load(f).get("sunshine")
            return int(b) if b else None
        except (OSError, ValueError, TypeError):
            return None

    def _sunshine(self, name, method, path, body=None):
        """(http-like code, parsed JSON) of one call to the place's Sunshine admin API, or (code, {"why"})."""
        base = self._sunshine_base(name)
        if not base:
            return 404, {"why": "no_moonlight"}
        if self.container_state(name) != "running":
            return 409, {"why": "not_running"}
        cmd = ('curl -sk -m15 -X "$1" -u "admin:$SUNSHINE_ADMIN_PASS" -H "Content-Type: application/json" '
               f'https://127.0.0.1:{base + 1}"$2" ' + ('-d "$3"' if body is not None else ""))
        args = ["exec", "-u", self.user(name), container(name), "sh", "-c", cmd, "sh", method, path] + ([json.dumps(body)] if body is not None else [])
        rc, out = self.docker(*args, timeout=30)
        if rc != 0:
            return 502, {"why": "sunshine_unreachable"}
        try:
            v = json.loads(out)
        except ValueError:
            return 502, {"why": "sunshine_bad_answer"}
        return 200, v if isinstance(v, dict) else {"why": "sunshine_bad_answer"}

    def moonlight_list(self, name):
        """Paired devices (name and short id only) and whether a pairing is waiting for its PIN."""
        code, cl = self._sunshine(name, "GET", "/api/clients/list")
        if code != 200:
            return code, cl
        code, pend = self._sunshine(name, "GET", "/api/pin")
        if code != 200:
            return code, pend
        devs = [{"name": str(c.get("name", "?"))[:60], "id": str(c.get("uuid", ""))[:8]} for c in (cl.get("named_certs") or []) if isinstance(c, dict)]
        return 200, {"devices": devs, "waiting": len(pend.get("pairings") or [])}

    def moonlight_pin(self, name, pin):
        """Gives Sunshine the 4 digits Moonlight shows, for the pairing that is waiting (the newest if several)."""
        if not isinstance(pin, str) or not re.fullmatch(r"\d{4}", pin):
            return 400, {"why": "bad_pin"}
        code, pend = self._sunshine(name, "GET", "/api/pin")
        if code != 200:
            return code, pend
        waiting = pend.get("pairings") or []
        if not waiting:
            return 409, {"why": "nothing_waiting"}
        pid = str(waiting[-1].get("id", ""))
        if not re.fullmatch(r"[0-9a-fA-F]{32}", pid):
            return 502, {"why": "sunshine_bad_answer"}
        code, ans = self._sunshine(name, "POST", "/api/pin", {"pin": pin, "name": name, "pairing_id": pid})
        if code != 200:
            return code, ans
        return 200, {"accepted": bool(ans.get("status")), "device": str(waiting[-1].get("name", "?"))[:60]}

    def moonlight_unpair(self, name, which):
        """Revokes one paired device by the name or short id the list gave, or every one ('all'). Returns what was revoked."""
        code, cl = self._sunshine(name, "GET", "/api/clients/list")
        if code != 200:
            return code, cl
        certs = [c for c in (cl.get("named_certs") or []) if isinstance(c, dict)]
        if which == "all":
            code, ans = self._sunshine(name, "POST", "/api/clients/unpair-all", {})
            return (200, {"revoked": len(certs)}) if code == 200 and ans.get("status", True) else (code if code != 200 else 502, ans)
        hit = [c for c in certs if str(c.get("uuid", "")).lower().startswith(str(which).lower()) and len(str(which)) >= 4] \
            or [c for c in certs if str(c.get("name", "")).lower() == str(which).lower()]
        if len(hit) != 1:
            return (404 if not hit else 409), {"why": "no_such_device" if not hit else "ambiguous"}
        code, ans = self._sunshine(name, "POST", "/api/clients/unpair", {"uuid": hit[0].get("uuid")})
        return (200, {"revoked": 1, "device": str(hit[0].get("name", "?"))[:60]}) if code == 200 and ans.get("status", True) else (code if code != 200 else 502, ans)

    # ---- the clock: called every minute by the gate
    def activity(self, name):
        """(seconds since the last touch or None, container CPU % or None). Also keeps self.viewers[name]: how many are watching (web
        connections plus a Moonlight client), None when it cannot be told."""
        rc, out = self.docker("exec", "-i", "-u", self.user(name), "-e", "DISPLAY=:1", container(name), "timeout", "15", "python3", "-I", "-B", "-", stdin=PROBE, timeout=20)
        p = out.split() if rc == 0 else []
        idle = int(p[0]) if p and p[0].isdigit() else None
        if not hasattr(self, "viewers"):
            self.viewers = {}
        self.viewers[name] = int(p[1]) if len(p) > 1 and p[1].isdigit() else None
        if not hasattr(self, "sound"):
            self.sound = {}
        self.sound[name] = len(p) > 2 and p[2].isdigit() and int(p[2]) > 0
        rc, out = self.docker("stats", "--no-stream", "--format", "{{.CPUPerc}}", container(name), timeout=20)
        try:
            cpu = float(out.strip().rstrip("%")) if rc == 0 else None
        except ValueError:
            cpu = None
        return idle, cpu

    def night_orphan(self, name):
        """A place still marked as being prepared at night with no prep running (the gate restarted during it): stopped with no notice when
        nobody watches it and no game is open; otherwise it is the person's, with a fresh idle clock."""
        mark = (self.load().get(name) or {}).get("night_prep")
        if isinstance(mark, dict) and (name, mark.get("since")) in self.__dict__.get("_night_kept", ()):
            now = int(self.now())                        # that run ended by handing the place to its person; only clearing the mark had failed
            self._mark(name, night_prep=None, last_active=now, opened_at=now, warned_at=None, warn_step=None)
            return "night_prep_orphan_kept"
        self.activity(name)
        viewers, game = (getattr(self, "viewers", {}) or {}).get(name), self.game_open(name)
        now = int(self.now())
        try:                                             # its time is measured all the same
            gate_module("night_prep").lost(self, name, (self.load().get(name) or {}).get("night_prep"))
        except Exception:
            pass
        if not viewers and game is False:
            rc, _ = self.docker("stop", "-t", "20", container(name), timeout=60)
            self._mark(name, night_prep=None)
            return "night_prep_orphan_stopped" if rc == 0 else "night_prep_orphan_stop_failed"
        self._mark(name, night_prep=None, last_active=now, opened_at=now, warned_at=None, warn_step=None)
        return "night_prep_orphan_kept"

    def held(self, name):
        """The operator's hold (place.py hold NAME on): a file NAME/.hold that only root writes; the idle clock never closes a held place."""
        return os.path.isfile(os.path.join(self.root, name, ".hold"))

    def game_open(self, name):
        """True when a game runs in the place (GAME_PROCS); None when it cannot be told (then the clock treats the place as before)."""
        rc, out = self.docker("exec", container(name), "pgrep", "-f", GAME_PROCS, timeout=20)   # no `timeout` wrapper: its own command line holds the pattern and pgrep would find it
        return True if rc == 0 and out.strip() else (False if rc == 1 else None)

    def session_ended(self, name):
        """True once the desktop session inside the place (xfce4-session) was replaced or is gone for two ticks while the container runs:
        that is what "Log Out" inside does (the container's supervisor then starts a new, empty session with the game, Steam and every
        window closed). Off by default (a logout restarts the session, with the brand screen meanwhile); PLACE_LOGOUT_STOPS=1 makes it a switch-off. A place whose session cannot be read is left alone."""
        if os.environ.get("PLACE_LOGOUT_STOPS", "0") != "1":
            return False
        rc, out = self.docker("exec", container(name), "pgrep", "-o", "-x", "xfce4-session", timeout=20)
        pid = out.strip() if rc == 0 and out.strip().isdigit() else ("" if rc == 1 else None)
        if pid is None:
            return False
        seen = self.__dict__.setdefault("_session", {})
        prev = seen.get(name)                        # {"pid": first pid seen, "gone": ticks without one}
        if prev is None:
            seen[name] = {"pid": pid, "gone": 0}
            return False
        if pid and prev["pid"] and pid != prev["pid"]:
            seen.pop(name, None)
            return True
        if not pid:
            prev["gone"] += 1
            if prev["gone"] >= 2:
                seen.pop(name, None)
                return True
            return False
        prev.update(pid=pid, gone=0)
        return False

    # ---- the brand screen behind the session: what shows while the desktop session restarts (a Log Out inside) or before it starts, instead of
    # black. The X root window's background, set with xsetroot from a two-colour picture drawn inside the place (PIL is there): white, the
    # door's mountains as line art with its sun, and one line saying what is happening, in the person's language. Redrawn only when the
    # screen size changes (the stream resizes it to the viewer). Nothing leaves the place; it runs as the person.
    BRAND_PY = r"""
import os, re, subprocess, sys
from PIL import Image, ImageDraw, ImageFont
title, line, lang = sys.argv[1:4]                    # already in the person's language (brand_root)
home = os.path.expanduser("~")
os.makedirs(home + "/.bridgeai/mangohud", exist_ok=True)
if not os.path.exists(home + "/.bridgeai/lang") or open(home + "/.bridgeai/lang").read().strip() != lang:
    open(home + "/.bridgeai/lang", "w").write(lang + "\n")             # for place-apagar's question
import time as _t
for f in os.listdir(home + "/.bridgeai/mangohud"):                   # FPS logs: 30 days, like the gate's own logs
    fp = home + "/.bridgeai/mangohud/" + f
    if os.path.isfile(fp) and _t.time() - os.path.getmtime(fp) > 30 * 86400:
        os.remove(fp)
env = dict(os.environ, DISPLAY=":1")
m = re.search(r"dimensions:\s+(\d+)x(\d+)", subprocess.run(["xdpyinfo"], capture_output=True, text=True, env=env).stdout)
if not m:
    sys.exit(3)
W, H = int(m.group(1)), int(m.group(2))
stamp = "/tmp/bridgeai-brand.size"
if os.path.exists(stamp) and open(stamp).read() == f"{W}x{H}:{lang}":
    print("same"); sys.exit(0)
img = Image.new("1", (W, H), 1)
d = ImageDraw.Draw(img)
band = H * 0.3
P = lambda pts: [(x * W / 600, H - band + y * band / 150) for x, y in pts]
lw = max(2, round(H / 360))
d.ellipse([468 * W / 600 - 15 * band / 150, H - band + 37 * band / 150, 468 * W / 600 + 15 * band / 150, H - band + 67 * band / 150], outline=0, width=lw)
d.line(P([(0, 108), (70, 70), (120, 95), (190, 40), (250, 90), (300, 65), (360, 105), (420, 60), (480, 100), (540, 75), (600, 95)]), fill=0, width=max(1, lw // 2))
front = P([(0, 126), (90, 90), (150, 118), (230, 72), (300, 120), (380, 88), (450, 124), (520, 96), (600, 128)])
d.polygon(front + [(W, H), (0, H)], fill=1)
d.line(front, fill=0, width=lw)
for a, b, c in (((216, 80), (230, 72), (244, 81)), ((366, 98), (380, 88), (395, 98)), ((506, 104), (520, 96), (532, 104))):
    d.line(P([a, b, c]), fill=0, width=max(1, lw - 1))
fp = next((f for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf") if os.path.exists(f)), None)
big = ImageFont.truetype(fp, max(18, int(H * 0.045))) if fp else ImageFont.load_default()
small = ImageFont.truetype(fp, max(13, int(H * 0.026))) if fp else ImageFont.load_default()
y = int(H * 0.36)
tw = d.textlength(title, font=big)
r = int(big.size * 0.36)
x = int((W - tw - 2.2 * r) / 2)
d.ellipse([x, y + big.size * 0.55 - r, x + 2 * r, y + big.size * 0.55 + r], outline=0, width=lw)
d.text((x + 2.2 * r + r, y), title, font=big, fill=0)
d.text(((W - d.textlength(line, font=small)) / 2, y + big.size * 1.7), line, font=small, fill=0)
img.save("/tmp/bridgeai-brand.xbm")
ok = subprocess.run(["xsetroot", "-bitmap", "/tmp/bridgeai-brand.xbm", "-fg", "#ffffff", "-bg", "#1c2233"], env=env).returncode == 0
if ok:
    open(stamp, "w").write(f"{W}x{H}:{lang}")
print("set" if ok else "failed")
"""

    def brand_root(self, name):
        """Paint the brand screen behind the session (see BRAND_PY); PLACE_BRAND=0 turns it off. Quiet when it cannot (an old image)."""
        if os.environ.get("PLACE_BRAND", "1") == "0":
            return None
        lang = self.lang(name)
        rc, out = self.docker("exec", "-u", self.user(name), container(name), "timeout", "20", "python3", "-I", "-B", "-c", self.BRAND_PY,
                              L.tr("Restarting your desktop", lang), L.tr("One moment: it comes back by itself.", lang), lang, timeout=30)
        return out.strip() if rc == 0 else None

    def home_path(self, name, *parts):
        """A path in the person's home (the place's /config) as the host sees it."""
        return os.path.join(self.root, name, "desktop", *parts)

    def apagar_requested(self, name):
        """True once per request: place-apagar inside left ~/.bridgeai/apagar after the place was last opened. Read from the host side
        (the home lets others pass through, the file is the person's); nothing inside the place is trusted beyond the file's time."""
        try:
            t = os.lstat(self.home_path(name, ".bridgeai", "apagar"))
        except OSError:
            return False
        if not stat.S_ISREG(t.st_mode) or t.st_size > 64:
            return False
        st = self.load().get(name, {})
        done = self.__dict__.setdefault("_apagar_done", {})
        if t.st_mtime <= float(st.get("opened_at") or 0) or t.st_mtime <= done.get(name, 0):
            return False
        done[name] = t.st_mtime
        return True

    def fps(self, name, since=0.0, tail=400_000):
        """FPS from MangoHud's newest log in the place (Vulkan games; ~/.bridgeai/mangohud): the last 60 s average, this log's average and
        its 1 % low. None when there is no log of this session."""
        d = self.home_path(name, ".bridgeai", "mangohud")
        try:
            logs = [os.path.join(d, f) for f in os.listdir(d) if f.endswith(".csv")]
        except OSError:
            return None
        logs = [f for f in logs if os.path.isfile(f) and not os.path.islink(f) and os.path.getmtime(f) >= since]
        if not logs:
            return None
        newest = max(logs, key=os.path.getmtime)
        try:
            with open(newest, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - tail))
                text = f.read().decode("utf-8", "replace")
                if size > tail:                                  # the header may be cut off: read it from the start
                    f.seek(0)
                    text = f.read(4096).decode("utf-8", "replace") + "\n" + text
        except OSError:
            return None
        lines = text.splitlines()
        hi = next((i for i, l in enumerate(lines) if l.startswith("fps,")), None)
        if hi is None:
            return None
        cols = lines[hi].split(",")
        rows = []
        for l in lines[hi + 1:]:
            v = l.split(",")
            if len(v) == len(cols) and not l.startswith("fps,"):
                try:
                    rows.append(dict(zip(cols, map(float, v))))
                except ValueError:
                    pass
        vals = [r["fps"] for r in rows if r.get("fps", 0) > 0]
        if not vals:
            return None
        lastn = vals[-60:]                                      # one row a second (log_interval=1000)
        low = sorted(vals)[max(0, len(vals) // 100 - 1)] if len(vals) >= 100 else min(vals)
        return {"now": round(sum(lastn) / len(lastn)), "avg": round(sum(vals) / len(vals)), "low1": round(low), "seconds": len(vals),
                "age_s": int(self.now() - os.path.getmtime(newest))}

    def game_id(self, name):
        """Which game runs: "steam:APPID" from Steam's launcher line, "quake3" for the Quake engine, "" when it cannot be told. Only numbers
        and a fixed word leave the place (never a path or a command line)."""
        rc, out = self.docker("exec", container(name), "pgrep", "-af", GAME_PROCS, timeout=20)
        if rc != 0:
            return ""
        m = re.search(r"SteamLaunch AppId=(\d{1,10})", out)
        return f"steam:{m.group(1)}" if m else ("quake3" if re.search(r"(^|[/ ])ioq(uake)?3", out) else "")

    def game_name(self, name, gid):
        """A game's name from the place's own Steam manifests (the installed-games list), kept per place and id."""
        if not gid.startswith("steam:"):
            return {"quake3": "Quake III"}.get(gid, "")
        cache = self.__dict__.setdefault("_game_names", {})
        if (name, gid) not in cache:
            rc, out = self.docker("exec", "-u", self.user(name), container(name), "timeout", "25", "python3", "-I", "-B", "-c", self.GAMES_PY, timeout=30)
            try:
                for g in json.loads(out) if rc == 0 else []:
                    cache[(name, f"{g.get('store')}:{g.get('id')}")] = str(g.get("name") or "")[:120]
            except ValueError:
                pass
            cache.setdefault((name, gid), "")
        return cache[(name, gid)]

    def diag_report(self, name, rows=400_000):
        """The person's diagnostic on request (`gateway desktop diag`): the game, the last sample and this session's averages and peaks, read
        from the metrics log the gate already keeps; plus the place's spec. Numbers only; GPU watts are the whole card's (others_running says
        whether it was shared)."""
        st, cs = self.load().get(name, {}), self.container_state(name)
        out = {"running": cs == "running", "spec": self.place_spec(name) if cs != "missing" else {}}
        for k in ("opened_at", "closed_at"):
            if st.get(k):
                out[k] = st[k]
        since = float(st.get("opened_at") or 0)          # this session, or the last one when the place is closed
        mine = []
        try:
            with open(self.metrics_path(), "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - rows))
                text = f.read().decode("utf-8", "replace")
            head = METRICS_COLUMNS
            for line in text.splitlines()[1:]:
                v = line.split(",")
                if len(v) == len(head) and v[1] == name and re.fullmatch(r"\d+(\.\d+)?", v[0]) and float(v[0]) >= since:
                    mine.append(dict(zip(head, v)))
        except OSError:
            pass
        num = lambda r, k: float(r[k]) if r.get(k) not in (None, "") else None
        if mine:
            last = mine[-1]
            out["now"] = {k: num(last, k) for k in ("cpu_pct", "mem_mb", "net_tx_kbps", "place_vram_mb", "gpu_sm_pct", "gpu_enc_pct", "gpu_power_w",
                                                     "gpu_temp_c", "places_running") if num(last, k) is not None}
            out["now"]["ts"] = int(float(last["ts"]))
            sess = {"samples": len(mine), "minutes": round((float(mine[-1]["ts"]) - float(mine[0]["ts"])) / 60)}
            for k in ("cpu_pct", "gpu_sm_pct", "gpu_power_w", "gpu_temp_c", "net_tx_kbps"):
                vals = [x for x in (num(r, k) for r in mine) if x is not None]
                if vals:
                    sess[k] = {"avg": round(sum(vals) / len(vals), 1), "peak": round(max(vals), 1)}
            wh = 0.0
            for a, b in zip(mine, mine[1:]):
                w, dt = num(a, "gpu_power_w"), float(b["ts"]) - float(a["ts"])
                if w is not None and 0 < dt <= 600:          # a gap (the host slept) is not counted
                    wh += w * dt / 3600
            if self.settings(name).get("show_energy"):     # the energy spent is measured always (silently: the logs, the per-game
                sess["gpu_wh"] = round(wh, 1)                  # profiles) but shown only where the operator turned it on (testers: not)
            sess["shared"] = max((num(r, "places_running") or 1) for r in mine) > 1
            out["session"] = sess
        gid = (getattr(self, "last_game_id", {}) or {}).get(name) or (mine[-1].get("game") if mine else "") or ""
        if gid and cs == "running":
            out["game"] = {"id": gid, "name": self.game_name(name, gid)}
        out["fps"] = self.fps(name, since) if cs == "running" else None   # MangoHud (games image, Vulkan games); None when not measured
        out["shaders"] = gate_module("shader_stats").status(self, name) if cs == "running" else None   # Steam's shader pre-compile now
        out["stream"] = gate_module("stream_stats").status(self, name) if cs == "running" else None    # the browser stream's last minutes
        return 200, out

    # ---- Steam preparing a game's shaders (fossilize_replay): which game, how far, and since when. People never see the word "shader"; the log
    # and the diagnostic mode do. Asked once per tick inside the container, as the person's user; the answer is only numbers and a game's name.
    PREP_PY = r"""
import glob, os, re, subprocess
def libs():
    roots = ["/config/.steam/debian-installation", "/config/.local/share/Steam"]
    out = []
    for r in roots:
        for v in (r + "/steamapps/libraryfolders.vdf", r + "/config/libraryfolders.vdf"):
            try:
                out += re.findall(r'"path"\s+"([^"]*)"', open(v, errors="replace").read())
            except OSError:
                pass
        out.append(r)
    return sorted(set(p for p in out if os.path.isdir(p + "/steamapps")))

r = subprocess.run(["pgrep", "-a", "fossilize_repla"], capture_output=True, text=True).stdout
ids = sorted(set(re.findall(r"shadercache[^/\s]*/(\d+)/", r)))   # also the hostcache folder (shadercache-<hash>/<appid>/, 2026-11-26)
if ids:
    a = ids[0]
    pct, name = "", ""
    try:
        for line in reversed(open("/config/.steam/debian-installation/logs/shader_log.txt", errors="replace").read().splitlines()[-200:]):
            m = re.search(r"Still replaying %s \((\d+)%%" % a, line)
            if m:
                pct = m.group(1); break
    except OSError:
        pass
    for f in [f for lib in libs() for f in glob.glob(lib + "/steamapps/appmanifest_%s.acf" % a)][:1]:
        m = re.search(r'"name"\s+"([^"]*)"', open(f, errors="replace").read())
        name = m.group(1)[:80] if m else ""
    print(a + "|" + pct + "|" + name)
"""

    def prep(self, name):
        """{"appid", "pct", "name"} while Steam prepares a game's shaders in the place, {} when not, None when it cannot be told."""
        rc, out = self.docker("exec", "-u", self.user(name), container(name), "timeout", "15", "python3", "-I", "-B", "-c", self.PREP_PY, timeout=20)
        if rc != 0:
            return None
        p = out.strip().split("|", 2)
        if len(p) != 3 or not p[0].isdigit():
            return {}
        return {"appid": p[0], "pct": int(p[1]) if p[1].isdigit() else None, "name": p[2]}

    def prep_path(self):
        return os.environ.get("PLACE_PREP_FILE") or os.path.join(os.path.dirname(self.state_path), "places-prep.csv")

    def prep_event(self, row):
        """One line per start and end of a shader preparation: when, which place and game, whether a game was open and whether the person was there."""
        path = self.prep_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        new = not os.path.exists(path)
        with open(path, "a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(PREP_COLUMNS)
            w.writerow([row.get(c, "") for c in PREP_COLUMNS])

    def watch_prep(self, name, idle):
        st = self.load().get(name, {})
        p = self.prep(name)
        if p is None:
            return None
        now, was = int(self.now()), st.get("prep") or {}
        if p and not was:
            ev = "prep_start"
            self._mark(name, prep=dict(p, since=now))
        elif p:
            ev = None
            self._mark(name, prep=dict(p, since=was.get("since", now)))
        elif was:
            ev = "prep_end"
            self._mark(name, prep=None)
        else:
            return None
        if ev:
            g = self.game_open(name)
            cur = p or was
            self.prep_event({"ts": now, "place": name, "event": ev, "appid": cur.get("appid"), "game": cur.get("name"), "pct": cur.get("pct", ""),
                             "game_open": "" if g is None else int(g), "in_use": "" if idle is None else int(idle <= self.active_s),
                             "duration_s": now - int(was.get("since", now)) if ev == "prep_end" else ""})
            if self.diag(name):                     # for now the diagnostic mode tells both the desktop and the person's bot
                dur = round((now - int(was.get("since", now))) / 60) if ev == "prep_end" else None
                self.notify(name, ev, dur, "low", 10, bot=True, extra=cur.get("name") or cur.get("appid"))
        return ev

    def host_load(self, gpu=None):
        """The machine's load, the same for every person: CPU % (from /proc/stat since the last call), memory, the card and its memory, how many
        places run (a count only). No names, no processes. Kept from the last tick and handed out with a place's state."""
        try:
            with open("/proc/stat") as f:
                v = [int(x) for x in f.readline().split()[1:]]
            busy, total = sum(v) - v[3] - (v[4] if len(v) > 4 else 0), sum(v)
            pb, pt = getattr(self, "_cpu_prev", (busy, total))
            self._cpu_prev = (busy, total)
            cpu = round(100 * (busy - pb) / (total - pt)) if total > pt else None
            mem = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    k, val = line.split(":", 1)
                    mem[k] = int(val.split()[0])
            out = {"ts": int(self.now()), "cpu_pct": cpu, "cores": os.cpu_count(),
                   "mem_used_gb": round((mem["MemTotal"] - mem["MemAvailable"]) / 1048576, 1), "mem_total_gb": round(mem["MemTotal"] / 1048576, 1)}
        except (OSError, ValueError, KeyError, IndexError):
            out = {"ts": int(self.now())}
        g = gpu or {}
        for k, src in (("gpu_pct", "sm"), ("vram_used_mb", "used"), ("vram_total_mb", "total"), ("gpu_temp_c", "temp")):
            if g.get(src) not in (None, ""):
                out[k] = g[src]
        out["places_running"] = self.running_count()
        self.last_load = out
        return out

    def balance_cpu(self, name, idle, game):
        """CPU shared by weight instead of a fixed slice: every running place may use up to PLACE_CPU_CEIL cores (all but one by default), and
        when places compete the kernel splits by weight: a game running counts most, a person at the screen next, a place nobody touches least.
        Changed live with `docker update` (no restart) and only when it changes; a recreate puts place.py's fixed limit back until the next tick."""
        if os.environ.get("PLACE_DYNAMIC_CPU", "1") == "0":
            return None
        ceil = os.environ.get("PLACE_CPU_CEIL") or str(max(1, (os.cpu_count() or 2) - 1))
        weight = CPU_WEIGHT["game"] if game else CPU_WEIGHT["use"] if idle is not None and idle <= self.active_s else CPU_WEIGHT["idle"]
        want = f"{ceil}/{weight}"
        if (self.load().get(name, {}) or {}).get("cpu") == want:
            return None
        rc, _ = self.docker("update", "--cpus", ceil, "--cpu-shares", str(weight), container(name), timeout=30)
        if rc != 0:
            return "cpu_failed"
        self._mark(name, cpu=want)
        return "cpu " + want

    # ---- the person's own bot acting in their place. Read-only verbs first; verbs that change the place wait for snapshots.
    GAMES_PY = r"""
import glob, json, os, re
def libs():
    roots = ["/config/.steam/debian-installation", "/config/.local/share/Steam"]
    out = []
    for r in roots:
        for v in (r + "/steamapps/libraryfolders.vdf", r + "/config/libraryfolders.vdf"):
            try:
                out += re.findall(r'"path"\s+"([^"]*)"', open(v, errors="replace").read())
            except OSError:
                pass
        out.append(r)
    return sorted(set(p for p in out if os.path.isdir(p + "/steamapps")))
out, seen = [], set()
for acf in [f for lib in libs() for f in glob.glob(lib + "/steamapps/appmanifest_*.acf")]:
    try:
        t = open(acf, errors="replace").read()
    except OSError:
        continue
    a, n, f = (re.findall(r'"%s"\s+"([^"]*)"' % k, t) for k in ("appid", "name", "StateFlags"))
    if a and n and a[0].isdigit() and a[0] not in seen and f and f[0].isdigit() and int(f[0]) & 4 and not re.search(r"^(Proton|Steam Linux Runtime|Steamworks Common)|Redistributable", n[0]):
        seen.add(a[0]); out.append({"store": "steam", "id": a[0], "name": n[0][:120]})
try:
    for k, v in json.load(open("/config/.config/heroic/legendaryConfig/legendary/installed.json")).items():
        out.append({"store": "epic", "id": str(k)[:64], "name": str((v or {}).get("title") or k)[:120]})
except (OSError, ValueError, AttributeError):
    pass
print(json.dumps(sorted(out, key=lambda g: g["name"].lower())))
"""
    SCREEN_ARGS = ["ffmpeg", "-loglevel", "error", "-f", "x11grab", "-i", ":1", "-frames:v", "1", "-vf", "scale='min(1600,iw)':-2", "-q:v", "4", "-f", "mjpeg", "-"]

    def assistant(self, name):
        """The operator's switch for the person's bot acting in this place: "assistant": true in NAME/.settings.json."""
        try:
            with open(os.path.join(self.root, name, ".settings.json")) as f:
                return bool(json.load(f).get("assistant"))
        except (OSError, ValueError):
            return False

    def games(self, name):
        """The games installed in the place: Steam (every library) and Epic through Heroic, as {store, id, name}."""
        if not self.assistant(name):
            return 403, {"why": "assistant_off"}
        if self.container_state(name) != "running":
            return 409, {"why": "not_running"}
        rc, out = self.docker("exec", "-u", self.user(name), container(name), "timeout", "25", "python3", "-I", "-B", "-c", self.GAMES_PY, timeout=30)
        try:
            return (200, {"games": json.loads(out)}) if rc == 0 else (502, {"why": "list_failed"})
        except ValueError:
            return 502, {"why": "list_failed"}

    KILL_GAME = "/usr/local/bin/kill-game"     # the image's own script (also behind the menu entry Games -> Force-close game): one place that knows what a game is

    def kill_game(self, name):
        """Force-closes a hung game in the place: runs the image's `kill-game` as the person's user (Windows programs under Proton/Wine, their Wine servers and
        the Quake engine; Steam, Heroic and the desktop stay open). (200, {"closed": N}) with N the number of programs it ended, 0 when no game was running.
        It touches no file of the place, only running programs, so it does not wait for the snapshots PLACE_ASSISTANT.md asks of the verbs that change the home.
        Only where the operator turned the assistant on; the person sees a desktop notice from kill-game itself, and a closed game counts as use."""
        if not self.assistant(name):
            return 403, {"why": "assistant_off"}
        if self.container_state(name) != "running":
            return 409, {"why": "not_running"}
        rc, out = self.docker("exec", "-u", self.user(name), container(name), "timeout", "30", self.KILL_GAME, timeout=40)
        if rc != 0:                                  # an image from before kill-game answers 126/127
            return 502, {"why": "kill_failed"}
        m = re.match(r"(\d+) game process", out.strip())
        n = int(m.group(1)) if m else 0
        if n:
            self._mark(name, last_active=int(self.now()), warned_at=None, warn_step=None)
        return 200, {"closed": n}

    def screen(self, name):
        """(200, JPEG bytes) of the place's screen right now, or (code, why). The person is told on their desktop that their bot looked."""
        if not self.assistant(name):
            return 403, {"why": "assistant_off"}
        if self.container_state(name) != "running":
            return 409, {"why": "not_running"}
        if not self.shot_lock.acquire(blocking=False):
            return 429, {"why": "busy"}
        try:
            r = subprocess.run(["docker", "exec", "-u", self.user(name), container(name), "timeout", "25", *self.SCREEN_ARGS], capture_output=True, timeout=30)
            img = r.stdout
        except (OSError, subprocess.SubprocessError):
            img = b""
        finally:
            self.shot_lock.release()
        if not img.startswith(b"\xff\xd8") or len(img) > 8 * 1024 * 1024:
            return 502, {"why": "no_picture"}
        self.notify(name, "shot", None, "low", 6, bot=False)
        return 200, img

    # ---- the machine's profile, what is installed where, and which games fit (games are installed per host)
    def host_profile(self, max_age=3600):
        """What this machine has, read from itself, never typed in: the card (model, VRAM, driver, ray tracing from Vulkan's
        VK_KHR_ray_tracing_pipeline, or "RTX" in the name when vulkaninfo is missing), the CPU, the memory and the places disk. Kept an hour."""
        cached = getattr(self, "_profile", None)
        if cached and self.now() - cached.get("ts", 0) < (max_age if cached.get("gpu") else 300):   # a failed card probe is retried in 5 min
            return cached
        prof = {"ts": int(self.now()), "cores": os.cpu_count()}
        rc, out = self.run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"], stdin=None, timeout=20)
        parts = [x.strip() for x in (out.splitlines() or [""])[0].split(",")] if rc == 0 else []
        if len(parts) == 3 and parts[1].isdigit():
            prof.update({"gpu": parts[0][:80], "vram_gb": round(int(parts[1]) / 1024, 1), "driver": parts[2][:20]})
            rc, vk = self.run(["vulkaninfo"], stdin=None, timeout=30)
            rt = vulkan_rt(vk, parts[0]) if rc == 0 and vk else None
            if rt is not None:                       # only the section of THIS card: llvmpipe (software) also lists the extension
                prof["rt"], prof["rt_from"] = rt, "vulkan"
            else:
                prof["rt"], prof["rt_from"] = "RTX" in parts[0], "name"
        try:
            with open("/proc/cpuinfo") as f:
                m = re.search(r"^model name\s*:\s*(.+)$", f.read(), re.M)
            if m:
                prof["cpu"] = m.group(1).strip()[:80]
            with open("/proc/meminfo") as f:
                prof["ram_gb"] = round(int(f.readline().split()[1]) / 1048576)
            st = os.statvfs(self.root)
            prof["disk_gb"], prof["disk_free_gb"] = round(st.f_blocks * st.f_frsize / 1e9), round(st.f_bavail * st.f_frsize / 1e9)
        except (OSError, ValueError, IndexError):
            pass
        self._profile = prof
        return prof

    def inventory(self):
        """PLACES_ROOT/.inventory.json, written by place.py (root) daily and before the host sleeps: {place: [{store, id, name, gb}]}."""
        try:
            with open(os.path.join(self.root, ".inventory.json")) as f:
                v = json.load(f)
            return v if isinstance(v, dict) and isinstance(v.get("places"), dict) else {}
        except (OSError, ValueError):
            return {}

    def game_profiles(self):
        """The game profiles (places/games/*.json): id, name and "needs" (what the game cannot run without)."""
        out = []
        try:
            for f in sorted(os.listdir(GAMES_DIR)):
                if f.endswith(".json"):
                    try:
                        with open(os.path.join(GAMES_DIR, f)) as fh:
                            g = json.load(fh)
                        if isinstance(g, dict) and isinstance(g.get("id"), str):
                            out.append(g)
                    except (OSError, ValueError):
                        continue
        except OSError:
            pass
        return out

    def games_fit(self):
        """Every game profile with whether this machine meets its needs, and why not."""
        prof = getattr(self, "_profile", None)
        if not prof or not prof.get("gpu"):
            return []                                # unknown until the first probe: never "does not fit" by mistake
        return [{"id": g["id"], "name": str(g.get("name") or g["id"])[:80], "fits": not (why := missing_needs(prof, g.get("needs"))), "missing": why}
                for g in self.game_profiles()]

    def refresh_images(self):
        """Build age for the operator's overview: per place, the image its container runs (short id, its dated tag YYYYMMDD-<rev> when it has
        one, when that image was built, since when the container was made on it, since when it runs) and whether its tag (bridgeai-place-*:latest, rebuilt on the host) still names
        that image ("current" False: a newer build is waiting for a recreate). Read at most every IMAGE_TTL into self.place_images."""
        now = self.now()
        if now - self.__dict__.get("_images_at", 0) < IMAGE_TTL:
            return
        self._images_at = now
        out, refs = {}, {}
        for name in self.names():
            rc, o = self.docker("inspect", "-f", "{{.Image}}|{{.Config.Image}}|{{.Created}}|{{.State.Running}}|{{.State.StartedAt}}",
                                container(name), timeout=20)
            parts = (o or "").strip().split("|")
            if rc != 0 or len(parts) != 5 or not parts[0].startswith("sha256:"):
                continue
            iid, tag, created, running, started = parts
            for ref in (tag, iid):
                if ref and ref not in refs:
                    rc2, o2 = self.docker("image", "inspect", "-f", "{{.Id}}|{{.Created}}|{{join .RepoTags \",\"}}", ref, timeout=20)
                    got = (o2 or "").strip().split("|")
                    refs[ref] = got if rc2 == 0 and len(got) in (2, 3) else None
            cur, meta = refs.get(tag), refs.get(iid)
            out[name] = {"image": iid.split(":")[-1][:12], "tag": tag[:80], "created": docker_time(meta[1]) if meta else None,
                         "current": (cur[0] == iid) if cur else None, "since": docker_time(created),
                         "started": docker_time(started) if running == "true" else None, "dated": dated_tag(meta[2] if meta and len(meta) == 3 else "")}
        self.place_images = out

    def overview(self):
        """For the operator only (the host token): the machine's load and every place's state in one answer, from what the clock saw at its last
        tick (no new probe here, so asking often costs nothing). Place names and numbers only: never a file, a window title or a URL."""
        places = []
        for name in self.names():
            i = self.info(name)
            row = (getattr(self, "last_rows", {}) or {}).get(name) or {}
            st = self.load().get(name, {}) or {}
            places.append({
                "place": name, "state": i.get("state"), "running": i.get("running"),
                "closes_in_min": i.get("closes_in_min"), "idle_min": i.get("idle_min"),
                "viewers": self.viewers.get(name) if i.get("running") else 0, "sound": bool(self.sound.get(name)) if i.get("running") else False,
                "game_open": (getattr(self, "last_game", {}) or {}).get(name) if i.get("running") else False,
                "held": self.held(name), "desktop": i.get("desktop"), "prep": i.get("prep"), "cpu_weight": st.get("cpu"),
                "cpu_pct": row.get("cpu_pct") if i.get("running") else None, "mem_mb": row.get("mem_mb") if i.get("running") else None,
                "vram_mb": row.get("place_vram_mb") if i.get("running") else None, "net_kbps": row.get("net_tx_kbps") if i.get("running") else None,
                "warned": bool(i.get("warned_at")), "closed_reason": i.get("closed_reason"), "closed_at": i.get("closed_at"),
                "build": (getattr(self, "place_images", {}) or {}).get(name)})
        inv = self.inventory()
        games = {n: [{"store": g.get("store"), "name": g.get("name"), "gb": g.get("gb")} for g in (inv.get("places", {}).get(n) or []) if isinstance(g, dict)]
                 for n in self.names()}
        return {"ts": int(self.now()), "host": getattr(self, "last_load", None), "profile": getattr(self, "_profile", None), "places": places,
                "running": sum(1 for p in places if p["running"]), "watched": sum(1 for p in places if p["running"] and (p["viewers"] or 0) > 0),
                "installed": games, "installed_ts": inv.get("ts"), "games_fit": self.games_fit()}

    def diag(self, name):
        """The operator's diagnostic mode for a place: "diag": true in NAME/.settings.json. Only then is the person told about shader preparation."""
        try:
            with open(os.path.join(self.root, name, ".settings.json")) as f:
                return bool(json.load(f).get("diag"))
        except (OSError, ValueError):
            return False

    # ---- the log: one row per running place per tick (capacity planning)
    def metrics_path(self):
        return os.environ.get("PLACE_METRICS_FILE") or os.path.join(os.path.dirname(self.state_path), "places-metrics.csv")

    def cgroup_place(self, pid, ids):
        """The place whose container (id prefix in `ids`) holds this pid, from /proc/PID/cgroup; None for the host's own processes."""
        try:
            with open(f"/proc/{pid}/cgroup") as f:
                text = f.read()
        except OSError:
            return None
        for name, cid in ids.items():
            if cid and cid[:12] in text:
                return name
        return None

    LIVE_KEYS = ("ts", "place", "in_use", "game", "cpu_pct", "mem_mb", "net_tx_kbps", "place_vram_mb", "gpu_sm_pct", "gpu_enc_pct", "gpu_power_w",
                 "gpu_temp_c", "places_running")

    def publish_state(self, rows):
        """Each running place's last sample to the LAN event bus, subject state.place.<place> (numbers and the game id only; no person, no
        path). The bus client is a no-op without its config file (~/.config/aibridge-bus/bus.json, from the broker's owner), and never blocks
        or raises: a broker that is down only loses the live view; the metrics log keeps everything."""
        bus = getattr(self, "_bus", None)
        if bus is None:                              # bus.py next to this file (a copy of aibridge/ops/lib/bus.py); python3 -I has no script dir on sys.path
            try:
                import importlib.util
                spec = importlib.util.spec_from_file_location("bus", os.path.join(os.path.dirname(os.path.abspath(__file__)), "bus.py"))
                bus = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(bus)
            except (OSError, ImportError, AttributeError):
                bus = False
            self._bus = bus
        if not bus or not bus.enabled():
            return
        for r in rows:
            name = r.get("place")
            if not name:
                continue
            data = {k: r[k] for k in self.LIVE_KEYS if r.get(k) not in (None, "")}
            data.setdefault("game", (getattr(self, "last_game_id", {}) or {}).get(name, ""))
            bus.publish(f"state.place.{bus.token(name)}", data, msg_id=f"{bus.token(name)}-{int(float(r.get('ts') or self.now()))}")

    INCIDENT_COLUMNS = ["ts", "place", "event", "reason", "program", "game", "rss_mb", "host_available_mb", "place_limit_mb", "killed"]

    def watch_incidents(self, spool=None, now=None):
        """The memory guardian's kills (place_memguard.py, one JSON file each in INCIDENT_SPOOL): for each new one, tell the person on their
        desktop and through their bot (event game_crash, with the game's name), publish it on the bus for the operator (ev.place.<place>.incident),
        and keep it in places-incidents.csv. Files are the guardian's (root); which ones were handled is kept in incidents-seen.json here.
        Returns [(place, event)]. Never raises: a broken file is skipped and remembered as seen."""
        spool = spool or INCIDENT_SPOOL
        now = now or self.now()
        try:
            names = sorted(n for n in os.listdir(spool) if n.endswith(".json"))
        except OSError:
            return []
        seen_path = os.path.join(os.path.dirname(self.state_path), "incidents-seen.json")
        try:
            seen = set(json.load(open(seen_path)))
        except (OSError, ValueError, TypeError):
            seen = set()
        out = []
        for n in names:
            if n in seen:
                continue
            seen.add(n)
            try:
                e = json.load(open(os.path.join(spool, n)))
                place = e["place"]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if not os.path.isdir(os.path.join(self.root, place)) or now - float(e.get("ts") or 0) > 3600:
                continue                                  # a place that is gone, or an old file found after a long stop: logged only by the guardian
            game = str(e.get("game") or e.get("program") or L.trc("closed program", "The game", self.lang(place)))[:60]
            self.notify(place, "game_crash", urgency="critical", show_s=0, bot=True, extra=game)
            self.incident_event({**{k: e.get(k) for k in self.INCIDENT_COLUMNS}, "event": e.get("event") or "memguard_kill"})
            out.append((place, "game_crash"))
        try:
            os.makedirs(os.path.dirname(seen_path), exist_ok=True)
            tmp = seen_path + ".tmp"
            json.dump(sorted(seen)[-500:], open(tmp, "w")); os.replace(tmp, seen_path)
        except OSError:
            pass
        return out

    def incident_event(self, row):
        """One incident: a row in places-incidents.csv (state dir) and ev.place.<place>.incident on the bus (no person, no path)."""
        path = os.path.join(os.path.dirname(self.state_path), "places-incidents.csv")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            new = not os.path.exists(path)
            with open(path, "a", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(self.INCIDENT_COLUMNS)
                w.writerow([row.get(k, "") for k in self.INCIDENT_COLUMNS])
        except OSError:
            pass
        try:
            self.publish_state([])                        # loads the bus client once (no rows: nothing published)
            bus = getattr(self, "_bus", None)
            if bus and bus.enabled():
                bus.publish(f"ev.place.{bus.token(row['place'])}.incident", {k: row.get(k) for k in self.INCIDENT_COLUMNS if k != "place"},
                            msg_id=f"{bus.token(row['place'])}-incident-{int(float(row.get('ts') or self.now()))}")
        except Exception:
            pass

    PROFILE_COLUMNS = ["day", "game", "samples", "cpu_pct_avg", "mem_mb_max", "place_vram_mb_max", "gpu_sm_pct_avg", "gpu_power_w_avg"]

    def retention(self, days=None):
        """Once a day: the logs keep a person's detail (which place played what, when) for PLACE_LOG_DAYS (30) days; older metrics rows
        become one line per game and day in games-profile.csv, with no place and no person (for the per-game resource profiles), and the
        raw rows go. The prep log's old rows go too."""
        days = int(os.environ.get("PLACE_LOG_DAYS", "30")) if days is None else days
        if self.now() - getattr(self, "_retention_ts", 0) < 86400:
            return 0
        self._retention_ts = self.now()
        cutoff = self.now() - days * 86400
        agg, moved = {}, 0
        path = self.metrics_path()
        for f in (path + ".1", path):
            try:
                with open(f, newline="") as fh:
                    rd = csv.DictReader(fh)
                    head, rows = rd.fieldnames, list(rd)
            except OSError:
                continue
            if not head:
                continue
            keep = []
            for r in rows:
                try:
                    ts = float(r.get("ts") or 0)
                except ValueError:
                    continue
                if ts >= cutoff:
                    keep.append(r)
                    continue
                moved += 1
                k = (time.strftime("%Y-%m-%d", time.localtime(ts)), r.get("game") or "")
                a = agg.setdefault(k, {"n": 0, "cpu": [], "mem": [], "vram": [], "sm": [], "w": []})
                a["n"] += 1
                for key, col in (("cpu", "cpu_pct"), ("mem", "mem_mb"), ("vram", "place_vram_mb"), ("sm", "gpu_sm_pct"), ("w", "gpu_power_w")):
                    try:
                        a[key].append(float(r[col]))
                    except (KeyError, TypeError, ValueError):
                        pass
            if len(keep) != len(rows):
                tmp = f + ".tmp"
                with open(tmp, "w", newline="") as fh:
                    w = csv.DictWriter(fh, fieldnames=head, extrasaction="ignore")
                    w.writeheader()
                    w.writerows(keep)
                os.replace(tmp, f)
        if agg:
            prof = os.path.join(os.path.dirname(path), "games-profile.csv")
            new = not os.path.exists(prof)
            avg = lambda v: round(sum(v) / len(v), 1) if v else ""
            with open(prof, "a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(self.PROFILE_COLUMNS)
                for (day, game), a in sorted(agg.items()):
                    w.writerow([day, game, a["n"], avg(a["cpu"]), max(a["mem"]) if a["mem"] else "", max(a["vram"]) if a["vram"] else "",
                                avg(a["sm"]), avg(a["w"])])
        prep = os.path.join(os.path.dirname(path), "places-prep.csv")
        try:
            with open(prep, newline="") as fh:
                rd = csv.DictReader(fh)
                head, rows = rd.fieldnames, list(rd)
            keep = [r for r in rows if float(r.get("ts") or 0) >= cutoff]
            if head and len(keep) != len(rows):
                with open(prep + ".tmp", "w", newline="") as fh:
                    w = csv.DictWriter(fh, fieldnames=head, extrasaction="ignore")
                    w.writeheader()
                    w.writerows(keep)
                os.replace(prep + ".tmp", prep)
        except (OSError, ValueError):
            pass
        return moved

    def write_metrics(self, rows):
        if os.environ.get("PLACE_METRICS", "1") == "0" or not rows:
            return
        path = self.metrics_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            if os.path.getsize(path) > METRICS_MAX:
                os.replace(path, path + ".1")
        except OSError:
            pass
        try:
            with open(path) as f:
                if f.readline().strip() != ",".join(METRICS_COLUMNS):     # the columns changed: start a new file, keep the old one
                    os.replace(path, path + ".1")
        except OSError:
            pass
        new = not os.path.exists(path)
        with open(path, "a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(METRICS_COLUMNS)
            for r in rows:
                r.setdefault("game", (getattr(self, "last_game_id", {}) or {}).get(r.get("place"), ""))
                w.writerow([r.get(c, "") for c in METRICS_COLUMNS])

    def collect(self, running, activity):
        """Rows for the running places: container CPU, memory and network rate, the card's totals and each place's own VRAM, and whether the person is using it."""
        names = list(running)
        rc, out = self.docker("stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.NetIO}}", *[container(n) for n in names], timeout=30)
        stats = {}
        by_container = {container(n): n for n in names}
        for line in out.splitlines():
            p = line.split("|")
            if len(p) == 4:
                n = by_container.get(p[0])
                if n is None:
                    continue
                try:
                    cpu = float(p[1].rstrip("%"))
                except ValueError:
                    cpu = 0.0
                stats[n] = (cpu, to_bytes(p[2].split("/")[0]) / 1e6, to_bytes(p[3].split("/")[-1]))      # NetIO is "rx / tx": the second is what leaves the place
        ids = {}
        for n in names:
            rc, out = self.docker("inspect", "-f", "{{.Id}}", container(n))
            ids[n] = out.strip() if rc == 0 else ""
        rc, xml = self.run(["nvidia-smi", "-q", "-x"], stdin=None, timeout=20)
        g = gpu_snapshot(xml) if rc == 0 else {}
        try:
            self.host_load(g)
        except Exception:
            pass
        vram = {n: 0.0 for n in names}
        for pid, mb in (g.get("procs") or {}).items():
            n = self.cgroup_place(pid, ids)
            if n in vram:
                vram[n] += mb
        try:
            load1 = os.getloadavg()[0]
        except OSError:
            load1 = ""
        now, rows = int(self.now()), []
        prev = getattr(self, "_net", {})
        self._net = {}
        for n in names:
            cpu, mem, tx = stats.get(n, (0.0, 0.0, 0.0))
            self._net[n] = (now, tx)
            kbps = ""
            if n in prev and now > prev[n][0] and tx >= prev[n][1]:
                kbps = round((tx - prev[n][1]) * 8 / 1000 / (now - prev[n][0]), 1)
            idle = activity.get(n)
            rows.append({"ts": now, "place": n, "in_use": 1 if idle is not None and idle <= self.active_s else 0, "idle_s": "" if idle is None else idle,
                         "cpu_pct": round(cpu, 1), "mem_mb": round(mem), "net_tx_kbps": kbps, "place_vram_mb": round(vram[n]),
                         "gpu_sm_pct": g.get("sm", ""), "gpu_enc_pct": g.get("enc", ""), "gpu_dec_pct": g.get("dec", ""), "gpu_vram_used_mb": g.get("used", ""),
                         "gpu_vram_total_mb": g.get("total", ""), "gpu_power_w": g.get("power", ""), "gpu_temp_c": g.get("temp", ""),
                         "places_running": len(names), "load1": round(load1, 2) if load1 != "" else ""})
        return rows

    def tick(self):
        """For every running place: in use -> reset its clock; idle -> warn at idle_s - warn_s, close at idle_s. Returns the events (for the log)."""
        events, self.cpu_events = [], []
        now = int(self.now())
        try:
            self.host_profile()                     # refreshed here, at most hourly: the overview only reads it (vulkaninfo takes seconds)
        except Exception:
            pass
        try:
            self.refresh_images()                   # build age, at most every IMAGE_TTL: the overview only reads it
        except Exception:
            pass
        try:
            self.retention()                        # once a day: 30 days of a person's detail, then per-game lines only
        except Exception as e:                       # logged by the gate with the tick's events, never fatal
            self.cpu_events.append(("-", f"retention failed: {str(e)[:120]}"))
        try:
            with self.__dict__.setdefault("_incident_lock", threading.Lock()):
                events += self.watch_incidents()    # the memory guardian's kills (also checked every 5 s by start_clock)
        except Exception as e:
            self.cpu_events.append(("-", f"incidents failed: {str(e)[:120]}"))
        seen = {}                                   # place -> seconds since its screen was touched, for the metrics log
        for name in self.names():
            cs = self.container_state(name)
            if cs != "running":
                np = gate_module("night_prep")        # a prep cut by a reboot or power cut: recorded while the place is still off
                if cs in np.STOPPED and self.load().get(name, {}).get("night_prep") and np.settle(self, name):
                    events.append((name, "night_prep_lost"))
                continue
            if (self.__dict__.get("_night") or {}).get(name):    # the night prep runs it (night_prep.py): its own rules, never the idle clock or a notice
                seen[name] = None
                continue
            st = self.load().get(name, {})            # read after that check: a prep clears its mark before it stops counting as active
            if st.get("night_prep"):                  # a night prep the gate lost (it restarted meanwhile): closed quietly unless somebody is in it
                events.append((name, self.night_orphan(name)))
                if self.container_state(name) != "running":
                    continue
                st = self.load().get(name, {})
            last = float(st.get("last_active", 0)) or None
            if last is None:                          # started by hand (place.py start): the clock starts when the gate first sees it
                self._mark(name, last_active=now, opened_at=st.get("opened_at") or now)
                continue
            idle, cpu = self.activity(name)
            seen[name] = idle
            if self.apagar_requested(name):         # "Switch off desktop" inside: like the door's Switch off
                code, _ = self.stop(name, "person")
                events.append((name, "closed" if code == 200 else "close_failed"))
                continue
            self.brand_root(name)                   # the brand screen, not black, while the session restarts (redrawn only on a new screen size)
            if self.session_ended(name):            # the person logged out inside: that means "switch off", not a fresh empty session
                code, _ = self.stop(name, "logout")
                events.append((name, "closed" if code == 200 else "close_failed"))
                continue
            viewers, game = self.viewers.get(name), self.game_open(name)
            self.last_game = getattr(self, "last_game", {})
            self.last_game[name] = game
            self.last_game_id = getattr(self, "last_game_id", {})
            self.last_game_id[name] = self.game_id(name) if game else ""
            if viewers is None:                       # cannot tell who watches: the old rule (touch, render, hold, an open game)
                in_use = (idle is not None and idle <= self.active_s) or (cpu is not None and cpu >= self.busy_cpu) or self.held(name) or game
            else:                                     # human activity: somebody watching AND touching or playing; a render only without a game
                in_use = self.held(name) or (viewers > 0 and ((idle is not None and idle <= self.active_s) or game or self.sound.get(name))) or \
                         (not game and cpu is not None and cpu >= self.busy_cpu)
            limit = min(self.idle_s, self.gone_s) if (game and viewers == 0) else self.idle_s     # a game left running alone is freed sooner
            if in_use:
                if st.get("warned_at"):
                    events.append((name, "back"))
                self._mark(name, last_active=now, warned_at=None, warn_step=None)
                continue
            gone = now - last
            if gone >= limit:
                code, _ = self.stop(name, "idle")
                events.append((name, "closed" if code == 200 else "close_failed"))
            elif gone >= limit - self.warn_s:
                left = limit - gone
                done = st.get("warn_step")
                due = [i for i, (before, _, _) in enumerate(WARN_STEPS) if left <= before and (before <= self.warn_s or i == 0)]
                step = due[-1] if due else 0
                if done is None or step > done:
                    first = not st.get("warned_at")
                    self._mark(name, warned_at=st.get("warned_at") or now, warn_step=step)
                    events.append((name, "warned" if first else "warned_again"))
                    _, urgency, show = WARN_STEPS[step]
                    self.notify(name, "warned", max(1, round(left / 60)), urgency, show, bot=first)
        for name, idle in seen.items():
            try:
                ev = self.watch_prep(name, idle)
                if ev:
                    events.append((name, ev))
                if self.container_state(name) == "running":
                    v = self.viewers.get(name)
                    ev = self.balance_cpu(name, idle if v != 0 else None, self.game_open(name) and v != 0)
                    if ev:                          # logged by the clock with the rest, kept apart from the idle-clock events
                        self.cpu_events.append((name, ev))
            except Exception:                       # watching must never stop the clock
                pass
            for mod in ("shader_stats", "stream_stats"):   # shader pre-compile (after watch_prep's answer) and stream minutes, into the history
                try:
                    self.cpu_events += [(name, w) for w in gate_module(mod).tick(self, name)]
                except Exception as e:
                    self.cpu_events.append((name, f"{mod} failed: {type(e).__name__}"))
        try:
            running = [n for n in seen if self.container_state(n) == "running"]
            if running:
                rows = self.collect(running, seen)
                self.last_rows = {r["place"]: r for r in rows}
                self.write_metrics(rows)
                self.publish_state(rows)
            else:                                   # no place open: the machine's load is still shown at the door
                rc, xml = self.run(["nvidia-smi", "-q", "-x"], stdin=None, timeout=20)
                self.host_load(gpu_snapshot(xml) if rc == 0 else {})
        except Exception:                           # the log must never stop the clock
            pass
        return events


def start_clock(places, every_s=60.0, log=print):
    def loop():
        while True:
            time.sleep(every_s)
            try:
                for name, ev in places.tick() + getattr(places, "cpu_events", []):
                    log(f"place {name}: {ev}")
            except Exception as e:                   # the clock must outlive any one bad tick
                log(f"place clock error: {type(e).__name__}")
    threading.Thread(target=loop, daemon=True).start()

    def incidents():                                 # a game killed by the memory guardian is told within seconds, not at the next tick
        while True:
            time.sleep(float(os.environ.get("PLACE_INCIDENT_S", "5")))
            try:
                with places.__dict__.setdefault("_incident_lock", threading.Lock()):
                    for name, ev in places.watch_incidents():
                        log(f"place {name}: {ev}")
            except Exception as e:
                log(f"place incidents error: {type(e).__name__}")
    threading.Thread(target=incidents, daemon=True).start()
