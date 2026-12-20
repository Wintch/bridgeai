#!/usr/bin/env python3
"""Background tasks of one person: the bot leaves a long task in a queue, answers at once, and the person is told when it is done
(an operator decision). Standard library only.

One module, two places use it (the same file, so the rules cannot drift):
- the image, /usr/local/lib/aibridge/background.py: `gateway background add|list|show|cancel` (the bot runs it for the person);
- the always-on machine, beside workers/worker.py: the bridge (background_bridge.py) moves the queued tasks to the isolated task
  worker, brings the results back and asks this module which notices are due. When the person's workdir is not a local folder the
  bridge runs it as `python3 - OP WORKDIR [JSON]` with this source on stdin, in a one-shot container (as avisos.py does): ONE JSON line.

Files, in the person's workdir (/workdir in the stack):
  background/queue.json   {"v": 1, "next": N, "day": "YYYY-MM-DD", "today": N, "tasks": [task]}; written under fcntl.lockf on
                          background/.lock, a temp file, fsync, 0600, os.replace (the owner kept). A file that exists but cannot be read
                          is never replaced.
  background/res/ID.md    the result of a finished task (written by the bridge; the person's bot reads it with `gateway background show`).
background/ and res/ are held open without following a link while anything in them is read or written (_folder): the bridge has more
rights than the person, who can swap either for a link at any moment. A link there is an unreadable queue.
A task: {"id": "bN", "state": queued | sent | done | failed | cancelled, "prompt", "title", "created", "lang", "lote", "push",
         "timeout", "remote" (the opaque id the worker knows it by), "submitted" (the worker has it), "sent_at", "finished_at",
         "secs", "status" (ok | failed | timeout | lost | refused), "notified", "drop" (a cancelled task the worker still holds)}.

Limits per person: 50 tasks waiting or running, 300 new tasks a day (the person's local day), 8000 characters a
prompt. The prompt of a finished task is dropped from the file (the result stays in res/).

When the person is told (the setting `tareas` in .avisos.json, `gateway notices tasks each|at_end`; default al_final):
  al_final  once, when nothing without a lote is waiting or running any more (or the oldest finished one has waited HOLD_MAX_S);
  cada      one notice per finished task.
A task with a lote (`--lote NAME`) is told with the others of its lote when the whole lote has finished, in both modes. The notice
itself goes through the person's notice hours and push (avisos.py, kind `trabajo`): outside the hours it waits for the morning.
"""
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time


class _English:
    """Stands in for aibridge_lang where it is not installed: every text is the English source, a language code is passed on."""
    mark = staticmethod(lambda text: text)
    markc = staticmethod(lambda context, text: text)
    for_person = staticmethod(lambda arg=None, prefs=None, config=None: arg or "en")

    def tr(self, text, code=None, /, **values):
        return re.sub(r"\{([A-Za-z_]\w*)\}", lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)

    def trc(self, context, text, code=None, /, **values):
        return self.tr(text, code, **values)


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

DIR, STATE, LOCK, RES = "background", "queue.json", ".lock", "res"
MAX_QUEUED = 50                  # tasks waiting or running per person
MAX_PER_DAY = 300                # new tasks per person per local day
MAX_PROMPT = 8000                # the worker refuses more
TITLE_CAP = 60
DEFAULT_TIMEOUT, MIN_TIMEOUT, MAX_TIMEOUT = 600, 30, 1800     # seconds the worker gives one task
RES_CAP = 20000                  # characters of a result kept
HOLD_MAX_S = 6 * 3600            # al_final: a finished task is told after this long even if more keep arriving
KEEP_DAYS = 14                   # finished tasks stay listed this long
KEEP_MAX = 200                   # and never more than this many finished ones
READ_MAX = 64 * 1024 * 1024
LOCK_WAIT_S = 5                  # a lock held longer than this (the person's bot may hold it on purpose) is an error, not a hang
LIVE = ("queued", "sent")
MODES = ("cada", "al_final")
PUSH = ("siempre", "horario", "nunca")
LOTE_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
ID_RE = re.compile(r"b\d{1,7}")
DEFAULT_TZ = "America/Argentina/Buenos_Aires"

TXT = {   # what the person reads, in their language (locales/)
    "one_ok": L.mark("✅ Done in the background ({id}): “{title}”"),
    "one_bad": L.mark("⚠️ I could not finish task {id}: “{title}” ({why})"),
    "more": L.mark("Ask me to “show {id}” to see it in full."),
    "many": L.mark("✅ Your background tasks are done: {ok} ready{bad}. ({ids})"),
    "many_bad": L.mark(", {n} with problems"),
    "lote": L.mark("✅ Batch “{batch}” finished: {ok} ready{bad}. ({ids})"),
    "ask": L.mark("Tell me which one you want to see (for example “show {id}”)."),
}
WHY = {"failed": L.markc("task", "it failed"), "timeout": L.markc("task", "it took too long"),
       "lost": L.markc("task", "it got lost on the way"), "refused": L.markc("task", "it was refused")}


# ---------------------------------------------------------------- small helpers
def _zone(tz):
    import zoneinfo
    try:
        if isinstance(tz, str) and re.fullmatch(r"[A-Za-z_]+(?:/[A-Za-z0-9_+-]+){0,2}", tz):
            return zoneinfo.ZoneInfo(tz)
    except Exception:
        pass
    return zoneinfo.ZoneInfo(DEFAULT_TZ)


def _day(now, tz):
    return datetime.datetime.fromtimestamp(now, _zone(tz)).date().isoformat()


def _read_file(path, cap):
    """The bytes of a regular file opened WITHOUT following a link (the person's bot owns these folders and may swap a file for a link
    to something the reader can see but the person cannot): None when missing, a link, not a regular file, or bigger than `cap`."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks, left = [], cap + 1
        while left > 0:
            b = os.read(fd, min(65536, left))
            if not b:
                break
            chunks.append(b)
            left -= len(b)
        data = b"".join(chunks)
        return data if len(data) <= cap else None
    except OSError:
        return None
    finally:
        os.close(fd)


def _json(path, cap):
    """A JSON object from a file, or None (missing, too big, not JSON, not an object, a link)."""
    raw = _read_file(path, cap)
    if raw is None:
        return None
    try:
        d = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        return None
    return d if isinstance(d, dict) else None


def _tag(value):
    """A stored language code that looks like one ("es", "pt-BR"), else None."""
    return value if isinstance(value, str) and re.fullmatch(r"[a-z]{2,3}(-[A-Za-z0-9]{2,4})?", value) else None


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 7258118400 else None


def mode(wd, base=None):
    """`tareas` in the person's .avisos.json, else the operator's (`base`: the always-on runner passes workers.json's; else the file
    .avisos-base.json it keeps), else al_final."""
    v = (_json(os.path.join(wd, ".avisos.json"), 4096) or {}).get("tareas")
    if v in MODES:
        return v
    if base in MODES:
        return base
    v = (_json(os.path.join(wd, ".avisos-base.json"), 4096) or {}).get("tareas")
    return v if v in MODES else "al_final"


def _paths(wd):
    d = os.path.join(wd, DIR)
    return d, os.path.join(d, STATE), os.path.join(d, LOCK), os.path.join(d, RES)


def _own(target, st):
    """The workdir's owner for what root creates (a one-shot container, the bridge); a no-op for anyone else. target: a path (a link
    itself is changed, not what it points at) or an open file descriptor."""
    if os.getuid() == 0 and (st.st_uid, st.st_gid) != (0, 0):
        if isinstance(target, int):
            os.fchown(target, st.st_uid, st.st_gid)
        else:
            os.lchown(target, st.st_uid, st.st_gid)


@contextlib.contextmanager
def _folder(wd, res=False):
    """background/ (or background/res/) of the workdir held open, neither of them a link -> "/proc/self/fd/<n>": what is done through
    that path stays in the folder that was opened, whatever its name points at afterwards. OSError when missing or a link."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(os.path.join(wd, DIR), flags)
    try:
        if res:
            below = os.open(RES, flags, dir_fd=fd)
            os.close(fd)
            fd = below
        yield f"/proc/self/fd/{fd}"
    finally:
        os.close(fd)


def _dirs(wd):
    d = _paths(wd)[0]
    st = os.stat(wd)
    if not os.path.lexists(d):
        os.mkdir(d, 0o700)
        _own(d, st)
    with _folder(wd) as held:
        res = os.path.join(held, RES)
        if not os.path.lexists(res):
            os.mkdir(res, 0o700)
            _own(res, st)
    with _folder(wd, res=True):
        return st


def _valid_task(t):
    if not (isinstance(t, dict) and isinstance(t.get("id"), str) and ID_RE.fullmatch(t["id"]) and t.get("state") in
            ("queued", "sent", "done", "failed", "cancelled") and isinstance(t.get("prompt", ""), str)):
        return False
    try:                                  # a lone surrogate is valid JSON but cannot be written back as UTF-8: a hand-edited entry, dropped
        json.dumps(t, ensure_ascii=False).encode("utf-8")
    except (ValueError, TypeError):
        return False
    return True


def _norm(t):
    t["title"] = str(t.get("title") or "")[:TITLE_CAP]
    t["lang"] = _tag(t.get("lang"))
    t["lote"] = t.get("lote") if isinstance(t.get("lote"), str) and LOTE_RE.fullmatch(t["lote"]) else None
    t["push"] = t.get("push") if t.get("push") in PUSH else None
    t["timeout"] = t["timeout"] if isinstance(t.get("timeout"), int) and MIN_TIMEOUT <= t["timeout"] <= MAX_TIMEOUT else DEFAULT_TIMEOUT
    t["remote"] = t.get("remote") if isinstance(t.get("remote"), str) and re.fullmatch(r"w[0-9a-f]{16}", t["remote"]) else None
    for k in ("created", "sent_at", "finished_at"):
        t[k] = _num(t.get(k))
    t["secs"] = t["secs"] if isinstance(t.get("secs"), (int, float)) and not isinstance(t.get("secs"), bool) else None
    t["submitted"], t["notified"], t["drop"] = bool(t.get("submitted")), bool(t.get("notified")), bool(t.get("drop"))
    t["status"] = t.get("status") if isinstance(t.get("status"), str) else None
    return t


def _empty():
    return {"v": 1, "next": 1, "day": None, "today": 0, "tasks": []}


def _queue(wd):
    """queue.json as a JSON object, or None; no link followed, the folder's included."""
    try:
        with _folder(wd) as held:
            return _json(os.path.join(held, STATE), READ_MAX)
    except OSError:
        return None


def read(wd):
    d = _queue(wd)
    if d is None or not isinstance(d.get("tasks"), list):
        return _empty()
    d["tasks"] = [_norm(t) for t in d["tasks"] if _valid_task(t)]
    d["next"] = d["next"] if isinstance(d.get("next"), int) and d["next"] >= 1 else 1
    d["today"] = d["today"] if isinstance(d.get("today"), int) and d["today"] >= 0 else 0
    d["day"] = d.get("day") if isinstance(d.get("day"), str) else None
    return d


def unreadable(wd):
    try:
        with _folder(wd) as held:
            os.lstat(os.path.join(held, STATE))
    except FileNotFoundError:
        return False
    except OSError:
        return True                       # background/ is a link or not a folder
    d = _queue(wd)
    return d is None or not isinstance(d.get("tasks"), list)


def mutate(wd, fn):
    """Read, fn(queue dict) -> (result, changed), write when changed; under a POSIX lock held only for this. A queue file that exists but
    cannot be read raises OSError instead of being replaced by an empty one (what waits in it would be lost)."""
    st = _dirs(wd)
    with _folder(wd) as d:
        return _mutate(wd, fn, st, d)


def _mutate(wd, fn, st, d):
    path, lock = os.path.join(d, STATE), os.path.join(d, LOCK)
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        end = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= end:
                    raise OSError("background queue locked: " + _paths(wd)[1])
                time.sleep(0.05)
        if unreadable(wd):
            raise OSError("background queue unreadable: " + _paths(wd)[1])
        q = read(wd)
        out, changed = fn(q)
        if changed:
            fdt, tmp = tempfile.mkstemp(prefix=".queue-", dir=d)
            try:
                with os.fdopen(fdt, "w", encoding="utf-8") as f:
                    json.dump(q, f, ensure_ascii=False, indent=1)
                    f.flush()
                    os.fsync(f.fileno())
                    os.fchmod(f.fileno(), 0o600)
                    _own(f.fileno(), st)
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


def _prune(q, now):
    """Old finished tasks go (KEEP_DAYS, KEEP_MAX); one the person was never told about stays until it is told, or 4 times as long."""
    def prunable(t):
        return t["state"] in ("done", "failed", "cancelled") and not t["drop"] and (t["notified"] or t["state"] == "cancelled" or
                                                                                  (t.get("finished_at") or t.get("created") or now) < now - 4 * KEEP_DAYS * 86400)
    done = [t for t in q["tasks"] if prunable(t)]
    old = {t["id"] for t in done if (t.get("finished_at") or t.get("created") or now) < now - KEEP_DAYS * 86400}
    extra = sorted(done, key=lambda t: t.get("finished_at") or t.get("created") or 0)[:-KEEP_MAX] if len(done) > KEEP_MAX else []
    old |= {t["id"] for t in extra}
    if old:
        q["tasks"] = [t for t in q["tasks"] if t["id"] not in old]
    return old


def _unlink_res(wd, ids):
    for i in ids:
        try:
            with _folder(wd, res=True) as res:
                os.unlink(os.path.join(res, i + ".md"))
        except OSError:
            pass


# ---------------------------------------------------------------- the person's side (gateway background)
def add(wd, prompt, now=None, lang=None, lote=None, push=None, title=None, tz=None, timeout=DEFAULT_TIMEOUT):
    """Queue one task. -> {"ok": True, "id", "ahead": tasks waiting or running before it, "waiting": all of them, "today": N, "dup": bool}
    or {"ok": False, "why": empty | long | lote | push | timeout | limit_queue | limit_day, ...}. The same prompt and lote already
    waiting is that task (a command run twice adds nothing)."""
    now = int(now or time.time())
    if not isinstance(prompt, str) or not prompt.strip():
        return {"ok": False, "why": "empty"}
    prompt = prompt.strip()
    if len(prompt) > MAX_PROMPT:
        return {"ok": False, "why": "long", "n": len(prompt), "max": MAX_PROMPT}
    if lote is not None and not LOTE_RE.fullmatch(str(lote)):
        return {"ok": False, "why": "lote"}
    if push is not None and push not in PUSH:
        return {"ok": False, "why": "push"}
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not MIN_TIMEOUT <= timeout <= MAX_TIMEOUT:
        return {"ok": False, "why": "timeout", "min": MIN_TIMEOUT, "max": MAX_TIMEOUT}
    title = " ".join((title or prompt).split())[:TITLE_CAP]

    def go(q):
        live = [t for t in q["tasks"] if t["state"] in LIVE]
        same = next((t for t in live if t["prompt"] == prompt and t["lote"] == lote), None)
        if same:
            return {"ok": True, "id": same["id"], "ahead": live.index(same), "waiting": len(live), "today": q["today"], "dup": True}, False
        if len(live) >= MAX_QUEUED:
            return {"ok": False, "why": "limit_queue", "n": len(live), "max": MAX_QUEUED}, False
        day = _day(now, tz)
        if q["day"] != day:
            q["day"], q["today"] = day, 0
        if q["today"] >= MAX_PER_DAY:
            return {"ok": False, "why": "limit_day", "n": q["today"], "max": MAX_PER_DAY}, False
        tid = f"b{q['next']}"
        q["next"] += 1
        q["today"] += 1
        q["tasks"].append(_norm({"id": tid, "state": "queued", "prompt": prompt, "title": title, "created": now, "lang": lang, "lote": lote,
                                 "push": push, "timeout": timeout}))
        _unlink_res(wd, _prune(q, now))
        return {"ok": True, "id": tid, "ahead": len(live), "waiting": len(live) + 1, "today": q["today"], "dup": False}, True
    return mutate(wd, go)


def _light(t):
    return {k: t.get(k) for k in ("id", "state", "title", "lote", "created", "finished_at", "secs", "status", "push", "lang")}


def listing(wd, tz=None):
    q = read(wd)
    today = q["today"] if q["day"] == _day(time.time(), tz) else 0       # the counter resets inside `add`: do not show yesterday's
    return {"tasks": [_light(t) for t in q["tasks"]], "mode": mode(wd), "today": today,
            "max_queued": MAX_QUEUED, "max_day": MAX_PER_DAY}


def result_text(wd, tid):
    if not ID_RE.fullmatch(str(tid)):
        return None
    try:
        with _folder(wd, res=True) as res:
            raw = _read_file(os.path.join(res, tid + ".md"), RES_CAP * 4 + 4096)
    except OSError:
        return None
    return None if raw is None else raw.decode("utf-8", "replace")


def get(wd, tid):
    t = next((x for x in read(wd)["tasks"] if x["id"] == tid), None)
    if t is None:
        return None
    return {"task": _light(t), "result": result_text(wd, tid) if t["state"] in ("done", "failed") else None}


def cancel(wd, tid, now=None):
    """queued -> cancelled at once; sent -> cancelled too (the worker may already run it: its result is dropped, `drop` stays until the
    bridge has told the worker to forget it). -> "cancelled" | "unknown" | "finished"."""
    now = int(now or time.time())

    def go(q):
        t = next((x for x in q["tasks"] if x["id"] == tid), None)
        if t is None:
            return "unknown", False
        if t["state"] not in LIVE:
            return "finished", False
        t["drop"] = bool(t["remote"])
        t["state"], t["finished_at"], t["prompt"], t["notified"] = "cancelled", now, "", True
        return "cancelled", True
    return mutate(wd, go)


# ---------------------------------------------------------------- the bridge's side
BEAT = "bridge.json"
BEAT_FRESH_S = 10 * 60           # the bridge ticks every minute; older than this = nobody carries the tasks, and `add` says so


def beat(wd, now=None):
    """The bridge says it is alive for this person (written every tick, owner kept). -> True."""
    now = int(now or time.time())
    st = _dirs(wd)
    with _folder(wd) as d:
        fdt, tmp = tempfile.mkstemp(prefix=".beat-", dir=d)
        try:
            with os.fdopen(fdt, "w", encoding="utf-8") as f:
                json.dump({"t": now}, f)
                os.fchmod(f.fileno(), 0o600)
                _own(f.fileno(), st)
            os.replace(tmp, os.path.join(d, BEAT))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    return True


def alive(wd, now=None):
    try:
        with _folder(wd) as d:
            t = _num((_json(os.path.join(d, BEAT), 256) or {}).get("t"))
    except OSError:
        return False
    return t is not None and 0 <= int(now or time.time()) - t <= BEAT_FRESH_S


def view(wd):
    """What the bridge works on: the live tasks (with their prompt) and the remote ids of cancelled tasks the worker may still hold."""
    if unreadable(wd):
        raise OSError("background queue unreadable: " + _paths(wd)[1])
    q = read(wd)
    keep = ("id", "state", "prompt", "timeout", "remote", "submitted", "sent_at", "created", "lote")
    return {"tasks": [{k: t.get(k) for k in keep} for t in q["tasks"] if t["state"] in LIVE],
            "drop": [t["remote"] for t in q["tasks"] if t["drop"] and t["remote"]]}


def claim(wd, tid, remote, now=None):
    """queued -> sent, with the opaque worker id, BEFORE the submit (a crash in between is repeated with the same id). -> bool."""
    now = int(now or time.time())

    def go(q):
        t = next((x for x in q["tasks"] if x["id"] == tid), None)
        if t is None or t["state"] != "queued" or not re.fullmatch(r"w[0-9a-f]{16}", str(remote)):
            return False, False
        t["state"], t["remote"], t["sent_at"], t["submitted"] = "sent", remote, now, False
        return True, True
    return mutate(wd, go)


def submitted(wd, tid):
    def go(q):
        t = next((x for x in q["tasks"] if x["id"] == tid and x["state"] == "sent"), None)
        if t is None:
            return False, False
        t["submitted"] = True
        return True, True
    return mutate(wd, go)


def _res_write(wd, tid, text, st):
    with _folder(wd, res=True) as res:
        fdt, tmp = tempfile.mkstemp(prefix=".res-", dir=res)
        try:
            with os.fdopen(fdt, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
                os.fchmod(f.fileno(), 0o600)
                _own(f.fileno(), st)
            os.replace(tmp, os.path.join(res, tid + ".md"))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def finish(wd, tid, status, secs=None, output="", now=None):
    """The worker's answer for task `tid`: status ok -> done, anything else -> failed (failed | timeout | lost | refused). Writes
    res/ID.md. A task the person cancelled (or that is already finished) is left as it is. -> "done" | "failed" | "skipped"."""
    now = int(now or time.time())
    ok = status == "ok"
    if not ok and status not in ("failed", "timeout", "lost", "refused"):
        status = "failed"
    output = str(output or "")[-RES_CAP:]

    def go(q):
        t = next((x for x in q["tasks"] if x["id"] == tid), None)
        if t is None or t["state"] not in LIVE:
            return "skipped", False
        head = f"# {t['id']} · {t['title']}\nstatus: {status}" + (f" · {round(float(secs), 1)} s" if isinstance(secs, (int, float)) else "")
        _res_write(wd, tid, f"{head}\n\n{output}\n", os.stat(wd))
        t.update(state="done" if ok else "failed", status=status, secs=round(float(secs), 1) if isinstance(secs, (int, float)) else None,
                 finished_at=now, prompt="", submitted=True)
        _unlink_res(wd, _prune(q, now))
        return t["state"], True
    return mutate(wd, go)


def dropped(wd, remotes):
    """The worker forgot these cancelled tasks: they are plain cancelled ones now."""
    rs = set(remotes or [])

    def go(q):
        n = 0
        for t in q["tasks"]:
            if t["drop"] and t["remote"] in rs:
                t["drop"] = False
                n += 1
        return n, n > 0
    return mutate(wd, go)


def _push_of(tasks):
    ps = {t["push"] for t in tasks}
    if "siempre" in ps:
        return "siempre"
    return next(iter(ps)) if len(ps) == 1 and None not in ps else None


def notice_text(tasks, lang, lote=None, first_result=None):
    """The ONE message for these finished tasks (the same lote, or the ones that finish together)."""
    lang = L.for_person(_tag(lang))

    def say(key, **values):
        return L.tr(TXT[key], lang, **values)
    ok = [x for x in tasks if x["state"] == "done"]
    bad = [x for x in tasks if x["state"] != "done"]
    if len(tasks) == 1 and not lote:
        x = tasks[0]
        if x["state"] == "done":
            body = (first_result or "").strip()
            return say("one_ok", id=x["id"], title=x["title"]) + ("\n" + body[:400] + ("…" if len(body) > 400 else "") if body else "") + "\n" + say("more", id=x["id"])
        status = x.get("status")
        why = L.trc("task", WHY[status if status in WHY else "failed"], lang)
        return say("one_bad", id=x["id"], title=x["title"], why=why)
    ids = ", ".join(x["id"] for x in tasks)
    badtxt = say("many_bad", n=len(bad)) if bad else ""
    head = (say("lote", batch=lote, ok=len(ok), bad=badtxt, ids=ids) if lote
            else say("many", ok=len(ok), bad=badtxt, ids=ids))
    if not ok:
        head = head.replace("✅", "⚠️", 1)                 # nothing succeeded: not a check mark
    return head + "\n" + say("ask", id=(ok or tasks)[0]["id"])


def notices(wd, now=None, base=None):
    """The notices due now, one per group: [{"key", "ids", "lote", "text", "push", "lang"}] (not marked: `notified` does that once the
    notice was sent or held). Mode `cada`: one per finished task; `al_final`: all the finished ones together when nothing without a
    lote is waiting or running (or the oldest has waited HOLD_MAX_S). A lote is told whole, once all of it has finished."""
    now = int(now or time.time())
    q, m = read(wd), mode(wd, base)
    fin = [t for t in q["tasks"] if t["state"] in ("done", "failed") and not t["notified"]]
    live = [t for t in q["tasks"] if t["state"] in LIVE]
    groups = []
    for name in sorted({t["lote"] for t in fin if t["lote"]}):
        if not any(t["lote"] == name for t in live):
            groups.append((name, [t for t in fin if t["lote"] == name]))
    free = [t for t in fin if not t["lote"]]
    if free:
        if m == "cada":
            groups += [(None, [t]) for t in free]
        elif not any(not t["lote"] for t in live) or now - min(t["finished_at"] or now for t in free) >= HOLD_MAX_S:
            groups.append((None, free))
    out = []
    for name, ts in groups:
        ts = sorted(ts, key=lambda x: int(x["id"][1:]))
        lang = L.for_person(ts[0]["lang"], os.path.join(wd, ".prefs.json"))
        first = result_text(wd, ts[0]["id"]) if len(ts) == 1 and ts[0]["state"] == "done" else None
        if first:
            first = first.split("\n\n", 1)[1] if "\n\n" in first else first
        ids = [x["id"] for x in ts]
        digest = hashlib.sha1(",".join(ids).encode()).hexdigest()[:12]          # a name used again for a later wave is another group
        out.append({"key": ("lote:" + name + ":" + digest if name else "b:" + digest), "ids": ids, "lote": name,
                    "text": notice_text(ts, lang, name, first), "push": _push_of(ts), "lang": lang})
    return out


def notified(wd, ids):
    ids = set(ids or [])

    def go(q):
        n = 0
        for t in q["tasks"]:
            if t["id"] in ids and not t["notified"]:
                t["notified"] = True
                n += 1
        return n, n > 0
    return mutate(wd, go)


# ---------------------------------------------------------------- one operation (imported, or in a one-shot container)
def _arg(args, i):
    try:
        return json.loads(args[i]) if len(args) > i else None
    except ValueError:
        return None


def run_op(op, wd, args):
    """beat WD [{"now"}] | view WD | claim WD {"id","remote","now"} | submitted WD {"id"} | finish WD {"id","status","secs","output","now"} |
       dropped WD {"remotes"} | notices WD [{"now", "base": the operator's `tareas`} | NOW] | notified WD {"ids"}    -> a JSON-able value"""
    a = _arg(args, 0)
    a = a if isinstance(a, dict) else {}
    if op == "beat":
        return {"ok": beat(wd, a.get("now"))}
    if op == "view":
        return view(wd)
    if op == "claim":
        return {"ok": claim(wd, a.get("id"), a.get("remote"), a.get("now"))}
    if op == "submitted":
        return {"ok": submitted(wd, a.get("id"))}
    if op == "finish":
        return {"state": finish(wd, a.get("id"), a.get("status"), a.get("secs"), a.get("output"), a.get("now"))}
    if op == "dropped":
        return {"n": dropped(wd, a.get("remotes"))}
    if op == "notices":
        now = a.get("now") if isinstance(a.get("now"), int) else (int(args[0]) if args and str(args[0]).isdigit() else None)
        return {"notices": notices(wd, now, a.get("base"))}
    if op == "notified":
        return {"n": notified(wd, a.get("ids"))}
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
