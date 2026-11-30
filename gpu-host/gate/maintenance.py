#!/usr/bin/env python3
"""Operator maintenance of the GPU host (B29): while it is on, the gate refuses every new GPU wake and every desktop place start with
409 {"why": "maintenance", "until": <epoch or null>}, and /state says so; what already runs is left alone (it ends at its own idle).

  python3 maintenance.py on [MINUTES] [WHY...]   on for MINUTES (default 30; 0 = until turned off by hand), WHY a short note (no person data)
  python3 maintenance.py off
  python3 maintenance.py status                  "on until HH:MM (why)" / "off"; rc 0 on, 1 off
(run_services.sh maint on|off|status calls this.)

Why a file with an end time and not a timer: on 2026-11-30 the cleaning of the host was guarded by the busy switch plus a timer to turn
it off; the reboot after the cleaning lost the timer and the switch stayed on by hand. The end time is in the file itself: the switch
turns off on its own at that time, across reboots, with nothing else running. The busy switch stays as it was (GPU only, no end time).

The file is $GATE_STATE_DIR/maintenance: {"until": epoch or null, "why": "..."}. A file that cannot be read or parsed counts as ON with no
end (fail closed: an operator who wrote it wanted the host closed); an end time in the past turns it off and removes the file.
The bot and the door are told only when somebody asks for the machine (the operator's rule: no notice to anyone otherwise).
"""
import contextlib
import fcntl
import json
import os
import sys
import time

FILE = "maintenance"
WHY_MAX = 120
# who put it on: the operator (by hand, run_services.sh maint) or the power budget (ops/power/power_budget.py, through POST /host/maintenance).
# The power budget never overwrites nor lifts the operator's; the operator's `off` lifts either.
OWNERS = ("operator", "power")


def state_dir():
    return os.environ.get("GATE_STATE_DIR") or os.path.join(os.path.expanduser("~"), ".local", "state", "bridgeai-gate")


def info(sdir=None, now=None):
    """None (off), or {"until": epoch int or None, "why": str}. Never raises."""
    p = os.path.join(sdir or state_dir(), FILE)
    try:
        with open(p) as f:
            raw = f.read(4096)
    except FileNotFoundError:
        return None
    except OSError:
        return {"until": None, "why": "", "owner": "operator"}      # unreadable: on, the operator's (nothing else may replace or lift it)
    try:
        d = json.loads(raw) if raw.strip() else {}
    except ValueError:
        d = {}
    if not isinstance(d, dict):
        d = {}
    until = d.get("until")
    until = int(until) if isinstance(until, (int, float)) and not isinstance(until, bool) and until > 0 else None
    if until is not None and until <= (time.time() if now is None else now):
        try:                                       # removed under the writers' lock, and only if nobody wrote a new one meanwhile
            with _locked(os.path.dirname(p)):
                with open(p) as f:
                    if f.read(4096) == raw:
                        os.unlink(p)
        except OSError:
            pass
        return None
    why = d.get("why") if isinstance(d.get("why"), str) else ""
    owner = d.get("owner") if d.get("owner") in OWNERS else "operator"
    return {"until": until, "why": "".join(c for c in why if c.isprintable())[:WHY_MAX], "owner": owner}


def refusal(m):
    """The 409 body for a refused wake or place start while maintenance M (from info) is on. "owner": "power" lets the bot and the door
    say "waiting for power" instead of "the operator's maintenance"."""
    return {"why": "maintenance", "until": m.get("until") if m else None, "owner": (m or {}).get("owner", "operator")}


@contextlib.contextmanager
def _locked(sdir):
    """One writer at a time (the operator's run_services.sh and the gate's power endpoint): check the owner and write under one lock."""
    os.makedirs(sdir, exist_ok=True)
    with open(os.path.join(sdir, f".{FILE}.lock"), "a") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def turn_on(minutes=30, why="", sdir=None, now=None, owner="operator"):
    """Write the maintenance file; returns what is on now. The power budget's request does not replace an operator's maintenance."""
    sdir = sdir or state_dir()
    with _locked(sdir):
        cur = info(sdir, now)
        if owner != "operator" and cur and cur.get("owner") == "operator":
            return cur
        now = time.time() if now is None else now
        d = {"until": int(now + minutes * 60) if minutes and minutes > 0 else None,
             "why": "".join(c for c in (why or "") if c.isprintable())[:WHY_MAX], "owner": owner if owner in OWNERS else "operator"}
        tmp = os.path.join(sdir, f".{FILE}.{os.getpid()}.tmp")
        with open(tmp, "w") as f:
            json.dump(d, f)
        os.replace(tmp, os.path.join(sdir, FILE))
        return d


def turn_off(sdir=None, owner=None):
    """Lift it. With owner="power" only a maintenance the power budget put on is lifted (an operator's stays): False then."""
    sdir = sdir or state_dir()
    with _locked(sdir):
        if owner is not None and owner != "operator":
            cur = info(sdir)
            if not cur or cur.get("owner") != owner:
                return False
        try:
            os.unlink(os.path.join(sdir, FILE))
            return True
        except FileNotFoundError:
            return False


def describe(m):
    if not m:
        return "off"
    end = time.strftime("%H:%M", time.localtime(m["until"])) if m.get("until") else "turned off by hand"
    return f"on until {end}" + (f" ({m['why']})" if m.get("why") else "")


def main(argv):
    if not argv or argv[0] not in ("on", "off", "status"):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    if argv[0] == "on":
        try:
            minutes = int(argv[1]) if len(argv) > 1 else 30
        except ValueError:
            print("MINUTES must be a whole number (0 = until turned off by hand)", file=sys.stderr)
            return 2
        if minutes < 0 or minutes > 24 * 60:
            print("MINUTES between 0 and 1440", file=sys.stderr)
            return 2
        m = turn_on(minutes, " ".join(argv[2:]))
        print("maintenance: " + describe(m) + ": the gate refuses new GPU wakes and desktop starts; what runs is left alone")
        return 0
    if argv[0] == "off":
        print("maintenance: off" if turn_off() else "maintenance: was already off")
        return 0
    m = info()
    print("maintenance: " + describe(m))
    return 0 if m else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
