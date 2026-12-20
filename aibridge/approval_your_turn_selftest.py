#!/usr/bin/env python3
"""Self-test for patches/approval_your_turn.py on stand-ins of Hermes's locales/{en,es,ru}.yaml and gateway/run_turn_progress.py
(the anchors, verbatim). The real files are checked at image build time (the patch aborts unless each anchor matches once).
Run: python3 -I approval_your_turn_selftest.py
"""
import asyncio
import atexit
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[:300]))
    if not cond:
        fails.append(name)


sys.path.insert(0, os.path.join(HERE, "patches"))
os.environ.pop("AIBRIDGE_LOCALES_DIR", None)
import approval_your_turn as P  # noqa: E402

spec = importlib.util.spec_from_file_location("aibridge_lang", os.path.join(HERE, "aibridge_lang.py"))
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)
D = {c: L.data("approval_your_turn_selftest", c) for c in ("en", "es", "ru")}   # the expected header of each language
HEADERS = P.headers()
check("the three Hermes locales are patched, each at its upstream header line",
      sorted(HEADERS) == ["en", "es", "ru"] and all(HEADERS[c][0] == f'    header: "{D[c]["upstream"]}"\n' for c in D), HEADERS)

root = tempfile.mkdtemp(prefix="ayt-")
atexit.register(shutil.rmtree, root, True)
os.makedirs(os.path.join(root, "locales")); os.makedirs(os.path.join(root, "gateway"))
for lang, (old, _new) in HEADERS.items():
    open(os.path.join(root, "locales", f"{lang}.yaml"), "w", encoding="utf-8").write(
        "gateway:\n  exec_approval:\n" + old + '    reason_label: "x"\n  clarify:\n    header: "other header"\n')
STANDIN = '''import asyncio


class Progress:
    def __init__(self, ctx):
        self._ctx = ctx

    async def _progress_restore_typing(self, st) -> None:
        ctx = self._ctx
''' + P.TYPING_OLD + '''            await st.adapter.send_typing(ctx.source.chat_id, metadata=None)
'''
prog = os.path.join(root, "gateway", "run_turn_progress.py")
open(prog, "w").write(STANDIN)

patch = os.path.join(HERE, "patches", "approval_your_turn.py")
r = subprocess.run([sys.executable, patch, root], capture_output=True, text=True)
check("the patch applies to the stand-ins", r.returncode == 0 and "approval_your_turn: applied" in r.stdout, r.stdout + r.stderr)
r = subprocess.run([sys.executable, patch, root], capture_output=True, text=True)
check("running it again is a no-op", r.returncode == 0 and "already applied" in r.stdout, r.stdout + r.stderr)
es = open(os.path.join(root, "locales", "es.yaml"), encoding="utf-8").read()
check("the card says whose turn it is (es), other headers untouched",
      f'header: "{D["es"]["header"]}"' in es and 'header: "other header"' in es, es)
check("en and ru too", all(f'header: "{D[c]["header"]}"' in open(os.path.join(root, "locales", f"{c}.yaml"), encoding="utf-8").read()
                           for c in ("en", "ru")))

ns = {}
exec(compile(open(prog).read(), prog, "exec"), ns)
sent = []


class Adapter:
    def __init__(self):
        self._typing_paused = set()

    async def send_typing(self, chat_id, metadata=None):
        sent.append(chat_id)


ad = Adapter()
ctx = types.SimpleNamespace(source=types.SimpleNamespace(chat_id="42"), _run_still_current=lambda: True)
p = ns["Progress"](ctx); st = types.SimpleNamespace(adapter=ad)
asyncio.run(p._progress_restore_typing(st))
check("a progress edit still restores typing while the bot works", sent == ["42"], sent)
ad._typing_paused.add("42")
asyncio.run(p._progress_restore_typing(st))
check("while an approval waits (chat paused) it sends no 'typing...'", sent == ["42"], sent)

bad = tempfile.mkdtemp(prefix="ayt-bad-", dir=root); os.makedirs(os.path.join(bad, "locales"))
open(os.path.join(bad, "locales", "en.yaml"), "w").write("nothing\n")
r = subprocess.run([sys.executable, patch, bad], capture_output=True, text=True)
check("a changed Hermes fails the build loudly", r.returncode != 0 and "patch failed" in r.stderr, r.stderr)

# A miss in the LAST file (run_turn_progress.py) must leave the locales untouched: every anchor is checked before any write.
late = tempfile.mkdtemp(prefix="ayt-late-", dir=root); os.makedirs(os.path.join(late, "locales")); os.makedirs(os.path.join(late, "gateway"))
for lang, (old, _new) in HEADERS.items():
    open(os.path.join(late, "locales", f"{lang}.yaml"), "w", encoding="utf-8").write("gateway:\n  exec_approval:\n" + old)
open(os.path.join(late, "gateway", "run_turn_progress.py"), "w").write("# moved upstream\n")
before = {f: open(os.path.join(late, "locales", f), encoding="utf-8").read() for f in os.listdir(os.path.join(late, "locales"))}
r = subprocess.run([sys.executable, patch, late], capture_output=True, text=True)
after = {f: open(os.path.join(late, "locales", f), encoding="utf-8").read() for f in os.listdir(os.path.join(late, "locales"))}
check("a miss in the last file writes nothing (locales untouched, no temp files)",
      r.returncode != 0 and before == after and not [f for f in os.listdir(os.path.join(late, "locales")) if f.endswith(".aibridge-tmp")],
      r.stderr)

print("\n".join(fails) or "approval_your_turn_selftest: all ok")
sys.exit(1 if fails else 0)
