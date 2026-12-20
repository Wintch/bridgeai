#!/usr/bin/env python3
"""Offline test of the "reply ready but never sent" detector (ops/telemetry.py unsent_replies / check_unsent). No docker, no Telegram.

Synthetic gateway.log lines: a reply with no send is reported once, numbers only; a send, a suppression, a streamed confirmation, a
silence marker, another platform or a reply still inside the window are not. collect_stack() runs the check.

Run from anywhere:  python3 -I ops/unsent_reply_selftest.py
"""
import importlib.util, io, os, subprocess, sys, tarfile, tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("tel", os.path.join(HERE, "telemetry.py"))
tel = importlib.util.module_from_spec(spec); spec.loader.exec_module(tel)
ok = True


def chk(cond, what, detail=""):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + what + ("" if cond or detail == "" else f"  got={detail!r}"), flush=True)


def line(sec, msg, logger="gateway.run", tag=""):
    return f"2026-01-01 10:{sec // 60:02d}:{sec % 60:02d},123 INFO{tag} {logger}: {msg}"


def ready(sec, chars=200, chat="1", platform="telegram"):
    return line(sec, f"response ready: platform={platform} chat={chat} session=k time=3.0s api_calls=1 response={chars} chars", tag=" [s1]")


def sent(sec, chat="1"):
    return line(sec, f"[Telegram] Sending response (190 chars) to {chat}", "gateway.platforms.base")


def found(*lines, idle=3600):
    return [c for _, c in tel.unsent_replies("\n".join(lines), idle)]


chk(found(ready(0)) == [200], "a ready reply with nothing after it is reported (its size)", found(ready(0)))
chk(found(ready(0), sent(2)) == [], "a send within seconds answers it")
chk(found(ready(0), sent(90)) == [], "a slow send (voice first) still counts")
chk(found(ready(0), sent(200)) == [200], "a send long after does not")
chk(found(ready(0), sent(2, chat="2")) == [200], "a send to another chat does not")
chk(found(ready(0), ready(10, 80), sent(12)) == [200], "one send answers one reply, the latest before it", found(ready(0), ready(10, 80), sent(12)))
chk(found(line(0, "Suppressing normal final send for session k: final delivery already confirmed (streamed=True)."), ready(1)) == [],
    "a streamed answer, confirmed just before, is delivered")
for why in ("Suppressing intentional silence marker for session s1", "Suppressing stale response for interrupted session k",
            "Discarding stale agent result for k — generation 1 is no longer current"):
    chk(found(ready(0), line(1, why)) == [], f"a line that says why: {why.split(' for ')[0]}")
chk(found(ready(0, 8)) == [] and found(ready(0, 0)) == [], "a silence marker or an empty answer is not a reply")
chk(found(ready(0, platform="api_server")) == [], "only Telegram turns")
chk(found(ready(0), idle=10) == [], "a reply younger than the window is not judged yet")
chk(found(ready(0), line(300, "something else"), idle=1) == [200], "...it is once the log has moved past it")
spoof = line(1, "inbound message: platform=telegram msg='[Telegram] Sending response (5 chars) to 1'")
chk(found(ready(0), spoof) == [200], "a person's text quoted in a log line is not a send")

# the lines of patches/reply_drop_log.py and media_caption.py, as they reach the log
K = "agent:main:telegram:dm:1"


def keyed(sec, chars=200, chat="1", key=K):
    return ready(sec, chars, chat).replace("session=k", "session=" + key)


again = line(2, f"Reply text not sent again for session {K} (200 chars): the result is marked already_sent (streamed, or sent "
                "before a queued follow-up)")
chk(found(keyed(0), line(0, f"Reply not sent for session {K} (200 chars): muted diagnostic turn")) == [], "a muted turn is not a lost reply")
chk(found(ready(0), line(1, "[Telegram] Sending response (20 chars) as a media caption to 1", "gateway.platforms.base")) == [],
    "media_caption's line is a send")
chk(found(sent(0), keyed(2), again) == [], "already sent, with the send before a queued follow-up: delivered")
chk(found(keyed(2), again) == [200], "already sent, with no send and no stream line: reported")
chk(found(sent(0, chat="2"), keyed(2), again) == [200], "...a send to another chat does not count")
chk(found(line(0, f"Suppressing normal final send for session {K}: final delivery already confirmed (streamed=True)."), keyed(1), again) == [],
    "a streamed answer with its already_sent line: delivered")
chk(found(keyed(0), keyed(60, 8, "2", "x"), line(60, "Suppressing intentional silence marker for session s9")) == [200],
    "a silent turn's line does not hide an older lost reply")
chk(found(keyed(0), line(59, f"Suppressing normal final send for session {K}: confirmed"), keyed(60),
          line(61, "Suppressed streamed intentional-silence marker (chat=1)")) == [200], "two lines about one turn explain one reply")
chk(found(keyed(0), keyed(1, 300, "2", "agent:main:telegram:dm:2"), line(1, f"Suppressing stale response for interrupted session {K}"))
    == [300], "a line that names a session explains that session's reply")

# ---- collect_stack runs it: stored once, one alert, numbers only
tel.DB = os.path.join(tempfile.mkdtemp(), "state", "telemetry.db")
c = tel.db()
LOG = {"text": "", "mtime": 0}
NOW = 1_800_000_000.0


def fake_run(cmd, **kw):
    if cmd[:2] != ["docker", "cp"] or not cmd[2].endswith("gateway.log"):
        return subprocess.CompletedProcess(cmd, 1, b"", b"")
    buf, data = io.BytesIO(), LOG["text"].encode()
    with tarfile.open(fileobj=buf, mode="w") as t:
        info = tarfile.TarInfo("gateway.log"); info.size, info.mtime = len(data), LOG["mtime"]
        t.addfile(info, io.BytesIO(data))
    return subprocess.CompletedProcess(cmd, 0, buf.getvalue(), b"")


alerts, resolved = [], []
tel.subprocess.run = fake_run
tel.notify.alert = lambda key, text, quiet=0: alerts.append((key, text))
tel.notify.resolve = lambda key, text=None: resolved.append(key)
tel.stack_read = lambda s, since, last=-1: {"turns": [], "delegs": [], "running": 0, "sess": [], "msgs": None}
tel.booted_image = lambda name: None
tel.stack_gateway_log = lambda s, since: []
stack = {"name": "demo", "brain": "demo-brain"}


def collect(first=False, at=NOW):
    tel.collect_stack(c, stack, at, at - 300, first, [], {})


LOG["text"], LOG["mtime"] = "\n".join([ready(0, 321, chat="55501"), ready(30, 90, chat="55501"), sent(31, chat="55501")]), NOW - 600
collect()
chk(len(alerts) == 1 and alerts[0][0] == "tele:demo:unsent" and "1 reply" in alerts[0][1] and "321 chars" in alerts[0][1],
    "collect_stack alerts the operator: how many and how long", alerts)
chk(alerts and "55501" not in alerts[0][1], "...and no chat id")
collect(at=NOW + 300)
chk(len(alerts) == 1, "the same reply is not reported again", alerts)
chk("tele:demo:unsent" not in resolved, "...and stays open the same day", resolved)
collect(at=NOW + 2 * 86400)
chk("tele:demo:unsent" in resolved, "a day without another one resolves it")
c.execute("delete from unsent"); alerts.clear()
collect(first=True)
chk(alerts == [] and c.execute("select count(*) from unsent").fetchone()[0] == 1, "the very first collection stores without alerting")
c.execute("delete from unsent")
LOG["mtime"] = NOW - 8 * 3600
collect()
chk(alerts == [] and c.execute("select count(*) from unsent").fetchone()[0] == 1, "an old one is stored, not alerted")

print("all ok" if ok else "FAILED")
sys.exit(0 if ok else 1)
