#!/usr/bin/env python3
"""Notice hours and push per notice type (an operator decision): when something may write to a person on its own, and what
waits for their morning or for their next message instead. Standard library only.

One module, three places use it (the same file everywhere, so the rules cannot drift):
- the image, /usr/local/lib/aibridge/avisos.py: `gateway notices` (the person changes hours and push by talking; the bot runs it),
  `gateway notice` (shows when a reminder will really arrive), jobwatch (a finished job outside the hours waits), and the aibridge-jobs
  plugin (what waits for the next message goes in front of the next answer);
- the always-on machine, beside workers/worker.py (install.sh puts it there): the agenda runner decides each reminder and follow-up,
  the revista, and sends the held ones at the window start as ONE message;
- as `python3 - OP WORKDIR [JSON]` with this source on stdin, in a one-shot container as root (the files belong to the stack's root),
  as workers/agenda_file.py runs. It prints ONE JSON line (ops at the bottom: run_op).

Notice types and their default push (DEFAULT_PUSH; the person changes them with `gateway notices push TYPE VALUE`):
  recordatorio  a reminder at a time the person asked for            siempre: goes out at its time, even outside the hours
  seguimiento   a follow-up the bot decided ("check in a while")     horario: inside the hours; outside, checked at its time, sent at
                                                                     the window start
  trabajo       a long job finished (image, video, subtitles)        horario
  novedades     periodic news (jobs found, revista, news)            resumen: no push; one daily digest inside the window, or with the
                                                                     person's next message, whichever comes first
  problema      a problem with something the person asked            siempre (a failed send, a failed job)
Push values: siempre | horario | resumen | nunca (nunca = only with the next message). A task may carry its own `push`
(siempre | horario | nunca), set when it is created ("tell me even at night" = siempre, "don't tell me, I'll look" = nunca);
it wins over the type's value.

Files, all in the person's workdir (/workdir in the stack; the same folder on the always-on machine):
  .avisos.json       the person's settings, written by `gateway notices` only: {"v": 1, "desde": "HH:MM" (the window's start),
                     "hasta": "HH:MM" (its end), "resumen": "HH:MM" (optional), "push": {type: value}, "tz": zone,
                     "tareas": cada | al_final (background tasks,
                     background.py: one notice per task, or one when all are done; default al_final), "updated": ts}. Validated on every read;
                     a bad key falls back to the default, a bad file is ignored as a whole.
  .avisos-base.json  the operator's default for this stack (workers.json people.<stack>.avisos and its zone), written by the runner
                     with its heartbeat; read by the stack side so both sides decide the same. Person > base > built-in defaults.
  .avisos-cola.json  what waits: {"v": 1, "next": N, "digest_last": "YYYY-MM-DD", "items": [item]}; item = {"id": "qN", "kind",
                     "push", "state": esperando_horario | resumen | proximo_mensaje, "at": ts when it goes out (null: only with the
                     next message), "text", "label", "hm", "checked": ts it was ready or checked, "src": who put it (an idempotency
                     key), "lang", "tries", "lease": ts}. Every change is a read-modify-write under fcntl.lockf on
                     .avisos-cola.lock (POSIX: excludes both the local process and the NFS client), a temp file, fsync, 0600,
                     os.replace (the owner kept). Nothing is dropped from it but by delivery (or the cap on next-message items:
                     news first, never a problem); a file that exists but cannot be read is never replaced (mutate raises).

The window: [start, end) in the person's zone, wall clock, so a DST change moves nothing (a start in a skipped hour is the
first moment after the jump). start == end = always open; start > end wraps midnight (22:00-06:00); end "24:00" = midnight.

The words of a notice are in the reader's language (locales/README.md; English when there is none); the words a person or the bot types
for a type or a push value are those of every installed language (locales/<tag>/avisos.data.json).
"""
import datetime
import fcntl
import json
import os
import re
import stat
import sys
import tempfile
import time


class _English:
    """Stands in for aibridge_lang where it is not installed: every text is the English source, a language code is passed on."""
    markc = staticmethod(lambda context, text: text)
    words = staticmethod(lambda area, key: [])
    for_person = staticmethod(lambda arg=None, prefs=None, config=None: arg or "en")

    def trc(self, context, text, code=None, /, **values):
        return re.sub(r"\{([A-Za-z_]\w*)\}", lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)


def _lang_module():
    """aibridge_lang.py: beside this file (the repo, the always-on machine, the image). Run from stdin (Python then names __file__
    "<stdin>") only the image's installed one: the current folder may be the person's. Without it, English."""
    paths = ["/usr/local/lib/aibridge/aibridge_lang.py"]
    here = globals().get("__file__")
    if here and not here.startswith("<"):
        paths.insert(0, os.path.join(os.path.dirname(os.path.abspath(here)), "aibridge_lang.py"))
    for path in paths:
        if os.path.isfile(path):
            try:
                import importlib.util
                spec = importlib.util.spec_from_file_location("aibridge_lang", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module
            except Exception:          # a broken install must not stop a notice
                break
    return _English()


L = _lang_module()

KINDS = ("recordatorio", "seguimiento", "trabajo", "novedades", "problema")
PUSH = ("siempre", "horario", "resumen", "nunca")
TAREAS = ("cada", "al_final")                             # background tasks (background.py): one notice per task, or one when all are done
DEFAULT_TAREAS = "al_final"                               # operator decision
TASK_PUSH = ("siempre", "horario", "nunca")              # what a single task may carry (gateway notice --push)
DEFAULT_PUSH = {"recordatorio": "siempre", "seguimiento": "horario", "trabajo": "horario", "novedades": "resumen", "problema": "siempre"}
DEFAULT_WINDOW = ("08:00", "22:00")                       # operator decision
DEFAULT_TZ = "America/Argentina/Buenos_Aires"            # gateway.py AGENDA_TZ
STATES = ("esperando_horario", "resumen", "proximo_mensaje")
SETTINGS, BASE, QUEUE, QLOCK = ".avisos.json", ".avisos-base.json", ".avisos-cola.json", ".avisos-cola.lock"
SETTINGS_MAX = 4096
TEXT_CAP = {"novedades": 16000}                          # a magazine; everything else is a line or two
TEXT_CAP_DEFAULT = 1500
QUEUE_READ_MAX = 64 * 1024 * 1024                        # QUEUE_MAX items at their text caps fit well inside this
QUEUE_MAX = 200                                          # past this the oldest next-message-only item goes first (never a held one)
LEASE_S = 10 * 60                                        # an item being sent; a runner that dies leaves it for the next tick after this
RETRY_S = 5 * 60                                         # a send that failed is tried again after this
PUSH_TRIES = 12                                          # after this many failed sends it waits only for the next message (never lost)

# The stored keys of the window's two ends and of the digest time.
FROM = "desde"
UNTIL = "hasta"
DIGEST = "resumen"
# What the person or the bot may type, in every installed language (gateway notices).
KIND_WORDS = {kind: tuple(L.words("avisos", kind)) for kind in KINDS}
PUSH_WORDS = {value: tuple(L.words("avisos", value)) for value in PUSH}

TXT = {   # the words of a notice, in the reader's language (locales/)
    "sched": L.markc("notice", "🕖 Scheduled"), "checked": L.markc("notice", "checked"), "ready": L.markc("notice", "ready"),
    "sent": L.markc("notice", "sent"), "group": L.markc("notice", "🕖 {n} held notices · sent {sent}"),
    "next": L.markc("notice", "🕖 Kept for you meanwhile:"),
}


def _say(key, lang, **values):
    return L.trc("notice", TXT[key], lang, **values)


def _tag(value):
    """A stored language code that looks like one ("es", "pt-BR"), else None."""
    return value if isinstance(value, str) and re.fullmatch(r"[a-z]{2,3}(-[A-Za-z0-9]{2,4})?", value) else None


# ---------------------------------------------------------------- settings
def hm_minutes(s, end=False):
    """'8', '08', '8:30', '08.30', '8h30' -> minutes after midnight; '24:00' (only as an end) -> 0. None when it is not a time."""
    m = re.fullmatch(r"\s*(\d{1,2})(?:[:.h](\d{2}))?\s*(?:h|hs)?\s*", str(s or ""))
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if end and h == 24 and mi == 0:
        return 0
    return h * 60 + mi if h <= 23 and mi <= 59 else None


def hm_text(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def zone_ok(tz):
    if not isinstance(tz, str) or not re.fullmatch(r"[A-Za-z_]+(?:/[A-Za-z0-9_+-]+){0,2}", tz):
        return False
    try:
        import zoneinfo
        zoneinfo.ZoneInfo(tz)
        return True
    except Exception:
        return False


def zone(tz):
    import zoneinfo
    return zoneinfo.ZoneInfo(tz if zone_ok(tz) else DEFAULT_TZ)


def clean(d):
    """(the valid part of a settings dict, [problems]): only the window's ends, resumen, push, tz; times normalized to HH:MM."""
    out, errs = {}, []
    if not isinstance(d, dict):
        return out, (["not an object"] if d is not None else [])
    for k in (FROM, UNTIL, DIGEST):
        if k in d:
            v = hm_minutes(d[k], end=(k == UNTIL))
            if v is None:
                errs.append(f"{k}: not a time (HH:MM)")
            else:
                out[k] = hm_text(v)
    if "push" in d:
        p = d["push"]
        if not isinstance(p, dict):
            errs.append("push: not an object")
        else:
            out["push"] = {}
            for k, v in p.items():
                if k in KINDS and v in PUSH:
                    out["push"][k] = v
                else:
                    errs.append(f"push.{str(k)[:20]}: want a type of {', '.join(KINDS)} and one of {', '.join(PUSH)}")
    if "tz" in d:
        if zone_ok(d["tz"]):
            out["tz"] = d["tz"]
        else:
            errs.append("tz: not a zone")
    if "tareas" in d:
        if d["tareas"] in TAREAS:
            out["tareas"] = d["tareas"]
        else:
            errs.append(f"tareas: want one of {', '.join(TAREAS)}")
    return out, errs


def read_json(path, cap=SETTINGS_MAX):
    """A small JSON object from a file, or None (missing, too big, not JSON, not an object, a link, not a regular file). Opened without
    following a link and without blocking: the folder is the person's, and the always-on runner reads it with more rights than theirs."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > cap:
                return None
            raw = f.read(cap + 1)
        if len(raw) > cap:
            return None
        d = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def effective(person=None, base=None, fallback_tz=None):
    """The settings in force: built-in defaults, then the operator's base, then the person's own (each cleaned). Always complete:
    the stored keys of the window's start and end and of the digest time (FROM, UNTIL, DIGEST), "push": {every type}, "tz", "tareas",
    "from": {"window": default|base|person, ...}."""
    eff = {FROM: DEFAULT_WINDOW[0], UNTIL: DEFAULT_WINDOW[1], DIGEST: None, "push": dict(DEFAULT_PUSH),
           "tz": fallback_tz if zone_ok(fallback_tz) else DEFAULT_TZ, "tareas": DEFAULT_TAREAS, "from": {"window": "default", "tz": "default"}}
    for name, src in (("base", base), ("person", person)):
        c, _ = clean(src)
        for k in (FROM, UNTIL, DIGEST):
            if k in c:
                eff[k] = c[k]
                eff["from"]["window"] = name
        if "tz" in c:
            eff["tz"] = c["tz"]
            eff["from"]["tz"] = name
        if "tareas" in c:
            eff["tareas"] = c["tareas"]
            eff["from"]["tareas"] = name
        for k, v in (c.get("push") or {}).items():
            eff["push"][k] = v
            eff["from"][k] = name
    return eff


def load(workdir, base=None, fallback_tz=None):
    """effective() from the person's .avisos.json and (unless `base` is given: the runner passes workers.json's) .avisos-base.json."""
    if base is None:
        base = read_json(os.path.join(workdir, BASE))
    return effective(read_json(os.path.join(workdir, SETTINGS)), base, fallback_tz)


def save_person(workdir, d, now=None):
    """Write the person's settings (already cleaned) atomically, 0600. -> the path."""
    c, errs = clean(d)
    if errs:
        raise ValueError("; ".join(errs))
    c.update(v=1, updated=int(now or time.time()))
    path = os.path.join(workdir, SETTINGS)
    fd, tmp = tempfile.mkstemp(prefix=".avisos-", dir=workdir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
            os.fchmod(f.fileno(), 0o600)      # on the file, not its name: the folder is the person's
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


# ---------------------------------------------------------------- the window (wall clock in the person's zone)
def _at(day, minutes, z):
    """Epoch seconds of `minutes` after midnight on `day` in zone z. A time skipped by a DST jump maps to the moment after it."""
    h, mi = divmod(minutes, 60)
    return int(datetime.datetime(day.year, day.month, day.day, h, mi, tzinfo=z).timestamp())


def minute_in_window(m, eff):
    a, b = hm_minutes(eff[FROM]), hm_minutes(eff[UNTIL], end=True)
    if a == b:
        return True
    return a <= m < b if a < b else (m >= a or m < b)


def in_window(now, eff):
    loc = datetime.datetime.fromtimestamp(now, zone(eff["tz"]))
    return minute_in_window(loc.hour * 60 + loc.minute, eff)


def next_start(now, eff):
    """The next window start strictly after `now` (epoch seconds)."""
    z = zone(eff["tz"])
    a = hm_minutes(eff["desde"])
    today = datetime.datetime.fromtimestamp(now, z).date()
    return min(t for t in (_at(today + datetime.timedelta(days=k), a, z) for k in range(-1, 3)) if t > now)


def digest_at(now, eff, digest_last=None):
    """When the next daily digest goes out: at most one a day (`digest_last`, the local date of the last one), inside the window.
    Not sent yet today and the digest time has come and we are inside the window: now. Else the next digest time on a day without one."""
    z = zone(eff["tz"])
    r = hm_minutes(eff.get("resumen") or eff["desde"])
    if r is None or not minute_in_window(r, eff):
        r = hm_minutes(eff["desde"])                      # a digest time outside the hours (a base, hours changed later): the start
    loc = datetime.datetime.fromtimestamp(now, z)
    for k in range(0, 4):
        day = loc.date() + datetime.timedelta(days=k)
        if day.isoformat() == digest_last:
            continue
        t = _at(day, r, z)
        if t > now:
            return t
        if k == 0 and in_window(now, eff):
            return int(now)
    return next_start(now, eff)


def decide(kind, task_push, eff, now, digest_last=None):
    """What to do with one notice now. -> {"action": "send"|"hold"|"next", "at": ts|None, "push": the value used, "state": queue
    state or None}. `task_push` (the task's own) wins over the type's value; a value it may not carry is ignored, and on a problem
    only "siempre" counts (the person's own setting for problems still applies)."""
    kind = kind if kind in KINDS else "problema"
    if kind == "problema" and task_push != "siempre":
        task_push = None                                  # a task's "horario"/"nunca" is about its result, never about its failure
    p = task_push if task_push in TASK_PUSH else eff["push"].get(kind, DEFAULT_PUSH[kind])
    if p == "siempre" or (p == "horario" and in_window(now, eff)):
        return {"action": "send", "at": None, "push": p, "state": None}
    if p == "horario":
        return {"action": "hold", "at": next_start(now, eff), "push": p, "state": "esperando_horario"}
    if p == "resumen":
        return {"action": "hold", "at": digest_at(now, eff, digest_last), "push": p, "state": "resumen"}
    return {"action": "next", "at": None, "push": p, "state": "proximo_mensaje"}


def window_text(eff):
    return "24 h" if eff[FROM] == eff[UNTIL] else f"{eff[FROM]}-{'24:00' if eff[UNTIL] == '00:00' else eff[UNTIL]}"


# ---------------------------------------------------------------- the queue
def _qpaths(workdir):
    return os.path.join(workdir, QUEUE), os.path.join(workdir, QLOCK)


def _empty():
    return {"v": 1, "next": 1, "digest_last": None, "items": []}


def _valid_item(it):
    return (isinstance(it, dict) and isinstance(it.get("id"), str) and it.get("kind") in KINDS and it.get("state") in STATES
            and isinstance(it.get("text"), str))


def _norm_item(it):
    """The fields the runner and the plugin use, coerced to their types: the stack's side can write this file, and one odd value
    (a text "checked", a number as label) must not crash the always-on runner's tick for every person."""
    for k in ("at", "checked", "created", "lease"):
        it[k] = _int(it.get(k))
    for k, cap in (("label", 60), ("hm", 11), ("src", 80)):
        it[k] = str(it.get(k) or "")[:cap]
    it["lang"] = _tag(it.get("lang"))
    it["tz"] = it.get("tz") if zone_ok(it.get("tz")) else None
    it["push"] = it.get("push") if isinstance(it.get("push"), str) and it["push"] in PUSH else None
    it["tries"] = it["tries"] if isinstance(it.get("tries"), int) and not isinstance(it.get("tries"), bool) and it["tries"] >= 0 else 0
    it["done"] = [str(x)[:16] for x in it.get("done") or [] if isinstance(x, (str, int))][:50] if isinstance(it.get("done"), list) else []
    return it


def read_queue(workdir):
    """The queue as it is (no lock: every writer replaces it atomically); missing or unreadable = empty."""
    d = read_json(_qpaths(workdir)[0], cap=QUEUE_READ_MAX)
    if d is None or not isinstance(d.get("items"), list):
        return _empty()
    d["items"] = [_norm_item(it) for it in d["items"] if _valid_item(it)]
    d["next"] = _int(d.get("next")) or 1
    d["digest_last"] = d.get("digest_last") if isinstance(d.get("digest_last"), str) else None
    return d


def queue_unreadable(workdir):
    """True when a queue file exists but cannot be read as one (a link, too big, not JSON): it is never overwritten then."""
    path = _qpaths(workdir)[0]
    if not os.path.lexists(path):
        return False
    d = read_json(path, cap=QUEUE_READ_MAX)
    return d is None or not isinstance(d.get("items"), list)


def mutate(workdir, fn):
    """Read, fn(queue dict) -> (result, changed), write when changed. Under a POSIX lock on .avisos-cola.lock, held only for this.
    A new file gets the workdir's owner when root writes it (a one-shot container): the stack's root and the runner share it.
    A queue file that exists but cannot be read raises OSError instead of being replaced by an empty one (what waits in it would be
    lost): callers then push at once (put) or leave it for the operator (take, pop_next)."""
    path, lock = _qpaths(workdir)
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.lockf(fd, fcntl.LOCK_EX)
        if queue_unreadable(workdir):
            raise OSError("notice queue unreadable: " + path)
        try:
            st = os.lstat(path)
        except OSError:
            st = os.stat(workdir)
        d = read_queue(workdir)
        out, changed = fn(d)
        if changed:
            fdt, tmp = tempfile.mkstemp(prefix=".avisos-cola-", dir=workdir)
            try:
                with os.fdopen(fdt, "w", encoding="utf-8") as f:
                    json.dump(d, f, ensure_ascii=False, indent=1)
                    f.flush()
                    os.fsync(f.fileno())
                    os.fchmod(f.fileno(), 0o600)
                    if os.getuid() == 0 and (st.st_uid, st.st_gid) != (0, 0):
                        os.fchown(f.fileno(), st.st_uid, st.st_gid)
                os.replace(tmp, path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        return out
    finally:
        os.close(fd)


def _int(v):
    """A positive epoch-like number as int (up to the year 2200: a bigger one breaks every date call), else None."""
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 7258118400 else None


def make_item(kind, state, text, at=None, push=None, label="", hm="", checked=None, src="", lang=None, tz=None, now=None):
    now = int(now or time.time())
    return {"kind": kind, "state": state, "text": str(text or ""), "at": _int(at), "push": push, "label": str(label or "")[:60],
            "hm": str(hm or "")[:11], "checked": _int(checked) or now, "src": str(src or "")[:80],
            "lang": _tag(lang), "tz": tz if zone_ok(tz) else None}


def put(workdir, item, now=None):
    """Add one waiting notice. The same `src` already waiting = that one (a run retried after a crash adds nothing). -> its id."""
    now = int(now or time.time())
    it = dict(item)
    if it.get("kind") not in KINDS or it.get("state") not in STATES or not str(it.get("text") or "").strip():
        raise ValueError("bad item")
    it["text"] = str(it["text"])[:TEXT_CAP.get(it["kind"], TEXT_CAP_DEFAULT)]
    it["at"] = None if it["state"] == "proximo_mensaje" else (_int(it.get("at")) or now)
    it["created"], it["tries"], it["lease"] = now, 0, None

    def go(d):
        if it.get("src"):
            same = next((x for x in d["items"] if x.get("src") == it["src"]), None)
            if same:
                return same["id"], False
        it["id"] = f"q{int(d.get('next') or 1)}"
        d["next"] = int(d.get("next") or 1) + 1
        d["items"].append(it)
        while len(d["items"]) > QUEUE_MAX:                # news first, then any next-message item; never a held one
            old = (next((x for x in d["items"] if x["state"] == "proximo_mensaje" and x["kind"] == "novedades"), None)
                   or next((x for x in d["items"] if x["state"] == "proximo_mensaje" and x["kind"] != "problema"), None))
            if old is None:
                break
            d["items"].remove(old)
        return it["id"], True
    return mutate(workdir, go)


def _leased(it, now):
    return isinstance(it.get("lease"), int) and it["lease"] > now


def next_at(d, now):
    """The earliest time a held item goes out (None when nothing is held). A leased one counts at its lease end."""
    ts = [max(it["at"], it["lease"] if _leased(it, now) else 0) for it in d["items"]
          if it["state"] != "proximo_mensaje" and isinstance(it.get("at"), int)]
    return min(ts) if ts else None


def take(workdir, now=None, eff=None):
    """The held items due now, leased (LEASE_S) so no second tick sends them meanwhile. -> [items].
    `eff` (the person's settings in force now): when `now` is outside their hours, the due ones move to the next window start instead
    (a runner that was down until the night, retries that ran past the end, hours or zone changed since the item was held): every
    held item is a "horario" or "resumen" one, so none of them may push outside the hours."""
    now = int(now or time.time())

    def go(d):
        due = [it for it in d["items"] if it["state"] != "proximo_mensaje" and isinstance(it.get("at"), int) and it["at"] <= now
               and not _leased(it, now)]
        if due and eff is not None and not in_window(now, eff):
            at = next_start(now, eff)
            for it in due:
                it["at"] = at
            return [], True
        for it in due:
            it["lease"] = now + LEASE_S
        return [dict(it) for it in due], bool(due)
    return mutate(workdir, go)


def finish(workdir, ids, ok, now=None, done=None):
    """After a send: ok = the items leave the queue (and the digest of today is marked when one was a digest item); not ok = tried
    again after RETRY_S, and after PUSH_TRIES failures they wait only for the next message. `done`: chat marks already sent (a retry
    skips them). -> {"removed", "retry_at", "gave_up"}."""
    now = int(now or time.time())
    ids = set(ids or [])

    def go(d):
        mine = [it for it in d["items"] if it["id"] in ids]
        res = {"removed": 0, "retry_at": None, "gave_up": 0}
        if not mine:
            return res, False
        if ok:
            dig = [it for it in mine if it["state"] == "resumen"]
            if dig:                                       # today's digest went out (the person's local date)
                d["digest_last"] = datetime.datetime.fromtimestamp(now, zone(dig[0].get("tz"))).date().isoformat()
            d["items"] = [it for it in d["items"] if it["id"] not in ids]
            res["removed"] = len(mine)
            return res, True
        for it in mine:
            it["tries"] = int(it.get("tries") or 0) + 1
            it["lease"] = None
            it["done"] = sorted(set(it.get("done") or []) | set(done or []))[:50]
            if it["tries"] >= PUSH_TRIES:
                it["state"], it["at"] = "proximo_mensaje", None
                res["gave_up"] += 1
            else:
                it["at"] = now + RETRY_S
                res["retry_at"] = it["at"]
        return res, True
    return mutate(workdir, go)


def pop_next(workdir, now=None):
    """Everything waiting that is not being sent right now, for the person's next message (they are here: nothing to hold back).
    Removed under the lock in the same step, so a runner tick cannot send it too. -> [items]."""
    now = int(now or time.time())
    path = _qpaths(workdir)[0]
    if not os.path.exists(path) or not read_queue(workdir)["items"]:
        return []                                         # the common case: no lock, no write

    def go(d):
        mine = [it for it in d["items"] if not _leased(it, now)]
        if not mine:
            return [], False
        d["items"] = [it for it in d["items"] if _leased(it, now)]
        return [dict(it) for it in mine], True
    return mutate(workdir, go)


def set_digest_day(workdir, day):
    def go(d):
        if d.get("digest_last") == day:
            return False, False
        d["digest_last"] = day
        return True, True
    return mutate(workdir, go)


# ---------------------------------------------------------------- the text
def _hm(ts, z, now):
    d, n = datetime.datetime.fromtimestamp(ts, z), datetime.datetime.fromtimestamp(now, z)
    return d.strftime("%d/%m %H:%M" if d.date() != n.date() else "%H:%M")


def _head(it, lang, z, now, sent=None):
    """(line with the label, or None; the marks)."""
    word = _say("checked" if it["kind"] in ("recordatorio", "seguimiento") else "ready", lang)
    marks = f"{word} {_hm(it.get('checked') or now, z, now)}" + (f" · {_say('sent', lang)} {_hm(sent, z, now)}" if sent else "")
    label = (it.get("label") or "").strip()
    line = f"{_say('sched', lang)} · {label}" + (f" {it['hm']}" if it.get("hm") else "") if label else None
    return line, marks


def render(items, lang=None, now=None, tz=None, mode="push"):
    """The ONE message for these items. mode "push": sent at the window start, each item marked "checked 03:10 · sent 08:00"
    (one item) or the send time once on top (several); mode "next": in front of the person's next answer, no send time."""
    now = int(now or time.time())
    lang = L.for_person(_tag(lang))
    z = zone(tz)
    items = sorted(items, key=lambda it: (it.get("checked") or 0, it.get("id") or ""))
    if not items:
        return ""
    if len(items) == 1 and mode == "push":
        it = items[0]
        line, marks = _head(it, lang, z, now, sent=now)
        return f"{line} · {marks}\n\n{it['text'].strip()}" if line else f"{it['text'].strip()}\n({marks})"
    top = _say("group", lang, n=len(items), sent=_hm(now, z, now)) if mode == "push" else _say("next", lang)
    out = [top]
    for it in items:
        line, marks = _head(it, lang, z, now)
        out.append(f"• {line} · {marks}\n{it['text'].strip()}" if line else f"• {it['text'].strip()} ({marks})")
    return "\n\n".join(out)


# ---------------------------------------------------------------- one operation (imported, or in a one-shot container)
def lang_of(workdir):
    """The language the person chose, else None (render then takes the stack's, else English)."""
    return _tag((read_json(os.path.join(workdir, ".prefs.json"), cap=64 * 1024) or {}).get("lang"))


def _arg(args, i):
    try:
        v = json.loads(args[i]) if len(args) > i else None
    except ValueError:
        return None
    return v


def run_op(op, wd, args):
    """settings WORKDIR [BASE]       {"settings": effective, "digest_last": D, "lang": L}
       put WORKDIR ITEM NOW           {"id": "qN"}
       take WORKDIR NOW [BASE]        {"items": [...], "lang": L, "digest_last": D} (BASE given: nothing outside the hours)
       finish WORKDIR {"ids","ok","now","done"}   {"removed", "retry_at", "gave_up"}
       peek WORKDIR NOW               {"next_at": TS|null, "digest_last": D, "count": N, "unreadable": bool}
       digest WORKDIR DAY             {"set": bool}"""
    if op == "settings":
        base = _arg(args, 0)
        q = read_queue(wd)
        return {"settings": load(wd, base if isinstance(base, dict) else None, (base or {}).get("tz") if isinstance(base, dict) else None),
                "digest_last": q.get("digest_last"), "lang": lang_of(wd)}
    if op == "put":
        return {"id": put(wd, _arg(args, 0) or {}, int(args[1]) if len(args) > 1 else None)}
    if op == "take":
        q = read_queue(wd)
        base = _arg(args, 1)
        # no zone from the operator: the one the held items were decided in (the stack's, when they were held), not the built-in one
        fb = next((it.get("tz") for it in q["items"] if zone_ok(it.get("tz"))), None)
        eff = load(wd, base, base.get("tz") or fb) if isinstance(base, dict) else None
        return {"items": take(wd, int(args[0]) if args else None, eff), "lang": lang_of(wd), "digest_last": q.get("digest_last")}
    if op == "finish":
        a = _arg(args, 0) or {}
        return finish(wd, a.get("ids"), bool(a.get("ok")), a.get("now"), a.get("done"))
    if op == "peek":
        now = int(args[0]) if args else int(time.time())
        q = read_queue(wd)
        return {"next_at": next_at(q, now), "digest_last": q.get("digest_last"), "count": len(q["items"]),
                "unreadable": queue_unreadable(wd)}
    if op == "digest":
        return {"set": set_digest_day(wd, str(args[0])[:10])}
    raise ValueError(op)


def main(argv):
    try:
        out = run_op(argv[0], argv[1], argv[2:])
    except (ValueError, IndexError, OSError):
        return 2
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
