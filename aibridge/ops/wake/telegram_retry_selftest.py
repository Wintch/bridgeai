#!/usr/bin/env python3
"""Offline test of two waker fixes from a review (no docker, no Telegram):

  4.2  read_env_file never follows a symlink and reads only a small regular file (the workdir .telegram.env is agent-writable)
  1.0  a failed Telegram wake puts tg_seen back and schedules a retry (60 s, 120 s, then 300 s) instead of consuming the message

Run from anywhere:  python3 ops/wake/telegram_retry_selftest.py
"""
import importlib.util, json, os, sys, tempfile, threading, time
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

spec = importlib.util.spec_from_file_location("waker", os.path.join(os.path.dirname(os.path.abspath(__file__)), "waker.py"))
w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
w.log = lambda *a, **k: None
tmp = tempfile.mkdtemp()
ok = True


def chk(cond, what):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + what)


# 4.2 ---------------------------------------------------------------------------------------------------------------
mine = os.path.join(tmp, "mine.env"); open(mine, "w").write("TELEGRAM_BOT_TOKEN=111:mine\nTELEGRAM_ALLOWED_USERS=1,2\n")
other = os.path.join(tmp, "other.env"); open(other, "w").write("TELEGRAM_BOT_TOKEN=222:other\n")
link = os.path.join(tmp, "link.env"); os.symlink("other.env", link)
big = os.path.join(tmp, "big.env"); open(big, "w").write("TELEGRAM_BOT_TOKEN=333:big\n" + "#" * (70 * 1024))
fifo = os.path.join(tmp, "fifo.env"); os.mkfifo(fifo)
chk(w.read_env_file(mine).get("TELEGRAM_BOT_TOKEN") == "111:mine", "a regular env file is read")
chk(w.read_env_file(link) == {}, "a symlink (to another stack's .env) is not followed")
chk(w.read_env_file(big) == {}, "a file over 64 KB is ignored")
t0 = time.time()
chk(w.read_env_file(fifo) == {} and time.time() - t0 < 2, "a FIFO is ignored without blocking")
chk(w.read_env_file(os.path.join(tmp, "missing.env")) == {}, "a missing file gives nothing")


# 1.0 ---------------------------------------------------------------------------------------------------------------
class S:
    name = "x"
    state_file = os.path.join(tmp, "x.state.json")
    state_lock = threading.Lock()
    tg_seen, wake_failed, tg_retry_at, tg_retry_n = 0, False, 0.0, 0


for m in ("wake_for_telegram", "load_state", "save_state"):
    setattr(S, m, getattr(w.Stack, m))
s = S()
outcome = {"fail": True}


def fake_wake(reason, want_web=False, chat_id=None):
    s.wake_failed = outcome["fail"]


s.wake = fake_wake
s.tg_seen = 105                                   # the sentinel already moved it to the message that triggered the wake
s.wake_for_telegram(chat=7, update_id=105, prev_seen=100)
chk(s.tg_seen == 100 and s.load_state().get("tg_seen") == 100, "failed wake: tg_seen goes back (the same message wakes it again)")
chk(55 < s.tg_retry_at - time.time() <= 60 and s.tg_retry_n == 1, "first retry in 60 s")
s.tg_seen = 105
s.wake_for_telegram(chat=7, update_id=105, prev_seen=100)
chk(115 < s.tg_retry_at - time.time() <= 120, "second retry in 120 s")
for _ in range(3):
    s.tg_seen = 105
    s.wake_for_telegram(chat=7, update_id=105, prev_seen=100)
chk(295 < s.tg_retry_at - time.time() <= 300 and s.tg_retry_n == 3, "later retries every 300 s")
s.tg_seen = 110                                   # a newer message arrived meanwhile: it owns the retry
s.wake_for_telegram(chat=7, update_id=105, prev_seen=100)
chk(s.tg_seen == 110, "a newer message is never rolled back")
outcome["fail"] = False
s.tg_seen = 110
s.wake_for_telegram(chat=7, update_id=110, prev_seen=105)
chk(s.tg_seen == 110 and s.tg_retry_n == 0, "a good wake keeps tg_seen and resets the back-off")

# ignored senders: the numeric id of a private message from somebody not allowed is recorded (a wrong TELEGRAM_USER_ID) -----
class Stop(BaseException):
    """Ends sentinel_loop: its own `except Exception` must not swallow it."""


def msg(n, sender, chat_type="private", is_bot=False, key="message"):
    m = {"from": {"id": sender, "is_bot": is_bot, "first_name": "Nameless"}, "chat": {"id": sender, "type": chat_type},
         "text": "secret words", "date": 1}
    return {"update_id": n, key: {"data": "x", "from": m["from"], "message": m} if key == "callback_query" else m}


def sentinel(updates, allowed, polls=1, seen=0):
    """The real sentinel_loop, no network: getUpdates hands out `updates` `polls` times. -> (state, log lines, confirms)"""
    lines, confirms, asked, naps = [], [], [0], [0]

    def tg(self, method, params=None, timeout=20):
        assert method == "getUpdates"
        if "offset" in params:
            confirms.append(params["offset"])
            return {"ok": True, "result": []}
        asked[0] += 1
        if asked[0] > polls:
            raise Stop
        return {"ok": True, "result": updates}

    def nap(_):
        naps[0] += 1
        if naps[0] > 20:
            raise Stop   # the loop is failing over and over: do not spin

    cls = type("T", (S,), {"tg_on": True, "booting": False, "tg_paused": False, "tg_api": "", "tg_full_warned": 0.0,
                           "tg_allowed": allowed, "tg_seen": seen, "tg": tg, "brain_up": lambda self: False,
                           "state_file": os.path.join(tmp, "t.state.json"), "sentinel_loop": w.Stack.sentinel_loop,
                           "note_ignored": w.Stack.note_ignored})
    if os.path.exists(cls.state_file):
        os.remove(cls.state_file)
    t = cls()
    real_sleep, w.time.sleep = w.time.sleep, nap
    w.log = lambda line, *a, **k: lines.append(line)
    try:
        t.sentinel_loop()
    except Stop:
        pass
    finally:
        w.time.sleep = real_sleep
        w.log = lambda *a, **k: None
    return t.load_state(), lines, confirms


batch = [msg(1, 100000003), msg(2, 100000005, chat_type="group"), msg(3, 100000006, is_bot=True),
         msg(4, 100000007, key="callback_query"), msg(5, 100000008, key="edited_message")]
state, lines, confirms = sentinel(batch, {"100000002"}, polls=2)
chk(state.get("tg_ignored") == [100000003], "only the private sender of a message is recorded (not a group, a bot, a button or an edit)")
mine = [x for x in lines if "100000003" in x]
chk(len(mine) == 1 and "TELEGRAM_ALLOWED_USERS" in mine[0] and not any("secret words" in x or "Nameless" in x for x in lines),
    "one log line with the id, once per process, no name and no text")
chk(confirms == [6, 6], "junk at the head of the queue is confirmed as before")
state, lines, confirms = sentinel([msg(1, 100000002)], {"100000002"}, seen=1)
chk("tg_ignored" not in state and not confirms and not any("sentinel error" in x for x in lines), "an allowed sender is never recorded")
state, lines, confirms = sentinel([msg(n, 100000020 + n) for n in range(12)], {"100000002"})
chk(state.get("tg_ignored") == [100000020 + n for n in range(2, 12)], "the last ten ids are kept")

print("all ok" if ok else "FAILED")
sys.exit(0 if ok else 1)
