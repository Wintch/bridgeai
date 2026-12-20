#!/usr/bin/env python3
"""Fake a Telegram message to a sleeping TEST bot, so its wake can be tested without anybody typing (a bot cannot write to a bot).

  python3 ops/wake/test_wake.py <stack>               ask the waker, wait and print the outcome (exit 0 = ready or already up)
  python3 ops/wake/test_wake.py <stack> --no-wait     only write the request
  python3 ops/wake/test_wake.py <stack> --timeout 300 seconds to wait for the outcome (default 300)

Run on the waker's host, as the waker's user. Only for a stack with "test_wake": true in ops/wake/stacks.json (a test bot that only
the operator talks to); every other stack is refused here and again by the waker. The waker takes ops/wake/<stack>.test_wake within
~5 s and runs the same path a message from the stack's first allowed person takes (nap notice, boot, "ready after N s (test)", ✅,
hooks) with reason "test", which is never counted as a person's use. Hermes gets no message: nothing is put in Telegram. See "Test
wake" in waker.py.

Exit: 0 ready / already up / already booting, 1 the wake failed, 2 refused or bad usage, 3 a request is already pending,
4 the waker did not take the request or answer in time (is aibridge-waker running?).
"""
import argparse
import json
import os
import secrets
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.environ.get("WAKE_CONFIG", os.path.join(HERE, "stacks.json"))
STATE_DIR = os.environ.get("WAKE_STATE_DIR", HERE)
TAKE_WAIT_S = 60   # the waker looks every ~5 s; a minute without it taking the request means it is not running
FINAL = {"ready": 0, "already_up": 0, "already_booting": 0, "failed": 1, "refused": 2, "dropped": 2}


def opted_in(name):
    """'' when <name> is a stack with "test_wake": true, else why not."""
    try:
        with open(CONFIG) as f:
            cfg = json.load(f)
    except (OSError, ValueError) as exc:
        return f"cannot read {CONFIG} ({type(exc).__name__})"
    for s in cfg.get("stacks") or []:
        if isinstance(s, dict) and s.get("name") == name:
            return "" if s.get("test_wake") is True else f"{name} has no \"test_wake\": true in stacks.json (only a test bot may have it)"
    return f"no stack named {name} in stacks.json"


def write_request(path, rid):
    """Write the request whole, then link it into place: os.link fails when a request is already there (one at a time)."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".test_wake.")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump({"id": rid, "ts": time.time()}, f)
        os.link(tmp, path)
        return True
    except FileExistsError:
        return False
    finally:
        os.unlink(tmp)


def read_result(path, rid):
    try:
        with open(path) as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) and rec.get("id") == rid else None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("stack")
    ap.add_argument("--no-wait", action="store_true", help="only write the request")
    ap.add_argument("--timeout", type=float, default=300, help="seconds to wait for the outcome")
    a = ap.parse_args(argv)
    why = opted_in(a.stack)
    if why:
        print(f"refused: {why}")
        return 2
    req = os.path.join(STATE_DIR, a.stack + ".test_wake")
    res = os.path.join(STATE_DIR, a.stack + ".test_wake.result.json")
    rid = secrets.token_hex(8)
    if not write_request(req, rid):
        print(f"refused: a test wake request for {a.stack} is already pending ({req})")
        return 3
    t0 = time.time()
    print(f"test wake {rid} requested for {a.stack}")
    if a.no_wait:
        return 0
    seen = None
    while time.time() - t0 < a.timeout:
        rec = read_result(res, rid)
        if rec is None and os.path.lexists(req) and time.time() - t0 > TAKE_WAIT_S:
            try:
                os.unlink(req)   # never left behind to be acted on later
            except OSError:
                pass
            print(f"the waker did not take the request in {TAKE_WAIT_S} s: is aibridge-waker running? (request removed)")
            return 4
        if rec and rec.get("outcome") != seen:
            seen = rec.get("outcome")
            took = f" after {rec['took_s']} s" if "took_s" in rec else ""
            nap = "" if "nap_sent" not in rec else (", nap notice sent" if rec["nap_sent"] else ", nap notice NOT sent")
            est = f", estimate {rec['estimate_s']} s" if seen == "waking" and "estimate_s" in rec else ""
            detail = f" ({rec['detail']})" if rec.get("detail") else ""
            print(f"{time.time() - t0:5.1f}s  {seen}{took}{nap}{est}{detail}")
            if seen in FINAL:
                return FINAL[seen]
        time.sleep(0.5)
    print(f"no outcome after {a.timeout:.0f} s (last: {seen or 'not taken'}); see journalctl --user -u aibridge-waker")
    return 4


if __name__ == "__main__":
    sys.exit(main())
