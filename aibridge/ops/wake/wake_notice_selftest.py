#!/usr/bin/env python3
"""Offline test of what the waker says while a wake is held up (waker.py WAKE_NOTICE, say_once). No docker, no Telegram.

A host with no memory to give: the person hears it in their own language (the stack's /workdir/.prefs.json), with the time of the next
automatic attempt, and once per pending message: the retries of the same message say nothing again, not even after a waker restart. A
new message is told again; a send that failed is tried again; a wake that is not a Telegram message still says "try again".

Run from anywhere:  python3 -I ops/wake/wake_notice_selftest.py
"""
import importlib.util, json, os, sys, tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("waker", os.path.join(HERE, "waker.py"))
w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
ES, RU, EN = (w.L.data("ops.wake.wake_notice_selftest", code) for code in ("es", "ru", "en"))   # what is expected, per language
ok = True


def chk(cond, what, detail=""):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + what + ("" if cond or not detail else f"  got={detail!r}"), flush=True)


w.log = lambda msg: None
w.ops = lambda *a, **k: None
w.mem_available_mb = lambda: 100
w.tell_wake_service = lambda chat: None
w.CFG = {"max_awake": 4, "reserve_mb": 1500, "evict_min_idle_seconds": 120}
w.running = lambda name: False
w.evict_one = lambda exclude=None, last_resort=False: False
tmp = tempfile.mkdtemp()
w.STATE_DIR = os.path.join(tmp, "state"); os.makedirs(w.STATE_DIR)


class Clock:   # admit() waits 5 minutes for memory: the test's clock jumps instead
    now = 1_000_000.0

    def time(self):
        return self.now

    def sleep(self, s):
        self.now += s

    def __getattr__(self, name):
        import time
        return getattr(time, name)


w.time = Clock()


def make(name, lang):
    wd = os.path.join(tmp, name, "workdir"); os.makedirs(wd, exist_ok=True)
    if lang:
        json.dump({"lang": lang}, open(os.path.join(wd, ".prefs.json"), "w"))
    s = w.Stack({"name": name, "brain": name, "persist_dir": os.path.join(tmp, name, "persist")}, 0)
    s.said = []
    s.say = lambda chat, text, silent=True: s.said.append(text) or 1
    s.boot_estimate = lambda: 25
    return s


def attempt(s, update_id, chat=7):
    """What the sentinel does with the pending message: the nap line, then wake_for_telegram()."""
    before = len(s.said)
    s.pending_update = update_id
    s.announce_nap(chat)
    s.tg_seen = update_id
    s.wake_for_telegram(chat, update_id, update_id - 1)
    return s.said[before:]


# ---- the person's language, something useful, said once
for name, lang, said in (("es-person", "es", ES), ("ru-person", "ru", RU), ("en-person", "en", EN)):
    words, eta = said["no_memory"], said["eta"]
    s = make(name, lang)
    first = attempt(s, 100)
    chk(len(first) == 3 and words in first[1], f"{name}: nap, then the memory wait in their language", first)
    chk(len(first) == 3 and eta in first[2], f"{name}: the give-up line says when it tries again", first[-1:])
    if lang != "es":
        chk(all(ES["memory_word"] not in t for t in first), f"{name}: nothing in another language", first)
    again = attempt(s, 100) + attempt(s, 100)
    chk(again == [], f"{name}: the retries of the same message say nothing again", again)

s = make("es-person2", "es")
attempt(s, 100)
chk(len(attempt(s, 101)) == 3, "another message is told again")
r = make("es-person2", "es")   # a waker restart: the record is in the state file
chk(attempt(r, 101) == [], "a waker restart between two retries says nothing again")

s = make("flaky", "es")
s.say = lambda chat, text, silent=True: s.said.append(text) and False
attempt(s, 100)
chk(len(attempt(s, 100)) == 3, "a send Telegram did not take is tried again on the next attempt")

# ---- a wake that is not a Telegram message
s = make("web-person", "en")
s.pending_update = None
s.chats.add(7)
s.wake("web", False, None)
chk(len(s.said) == 1 and "Try again" in s.said[0], "a web wake that gives up says 'try again', in their language", s.said)

# ---- the back-off the line announces is the one wake_for_telegram applies
s = make("delays", "es")
seen = []
for _ in range(4):
    attempt(s, 100)
    seen.append(round(s.tg_retry_at - w.time.time()))
chk(seen == [60, 120, 300, 300], "retries after 60, 120, then 300 s", seen)
chk(w.retry_delay(1) == 60 and w.retry_delay(9) == 300, "retry_delay() is that same list")

print("all ok" if ok else "FAILED")
sys.exit(0 if ok else 1)
