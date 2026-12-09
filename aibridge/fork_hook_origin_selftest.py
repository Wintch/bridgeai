#!/usr/bin/env python3
"""patches/fork_hook_origin.py: applied to a stand-in of Hermes's agent/turn_finalizer.py (the exact payload lines, a hook dispatcher that records
what it was called with), then the patched function is run for a person's turn and for a fork. No Hermes, no network: python3 -I fork_hook_origin_selftest.py"""
import importlib.util, os, subprocess, sys, tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

here = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
STAND_IN = '''
from typing import Any, Optional

CALLS = []


def _invoke_hook_safely(name, logger, **payload):
    CALLS.append((name, payload))
    return [None]


def apply_llm_output_transform(
    agent, final_response, *, turn_id, platform=None, logger=None,
) -> tuple[Any, bool, Optional[Any]]:
    """Fire ``transform_llm_output`` once per turn."""
    if not final_response:
        return final_response, False, None
    if platform is None:
        platform = getattr(agent, "platform", None) or ""
    transformed, pre_transform = False, None
    payload = dict(response_text=final_response, session_id=agent.session_id or "", model=agent.model,
                   platform=platform, turn_id=turn_id)  # turn_id: per-turn identity for the hook callback gate
    held = getattr(agent, "_held_transforms", None) if getattr(agent, "_hold_stream", False) else None
    rewrite = next((r for r in _invoke_hook_safely("transform_llm_output", logger, **payload)
                    if isinstance(r, str) and r), None)
    return final_response, transformed, pre_transform
'''
src = os.path.join(tmp, "turn_finalizer.py")
open(src, "w").write(STAND_IN)
os.chmod(src, 0o640)

fails = []
def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok: fails.append(name)

patch = os.path.join(here, "patches", "fork_hook_origin.py")
r = subprocess.run([sys.executable, "-I", patch, src], capture_output=True, text=True)
check("the patch applies once", r.returncode == 0 and "patched" in r.stdout, r.stdout + r.stderr)
patched = open(src).read()
check("the file keeps its mode", (os.stat(src).st_mode & 0o7777) == 0o640)
r2 = subprocess.run([sys.executable, "-I", patch, src], capture_output=True, text=True)
check("applying it again is a no-op", r2.returncode == 0 and "already patched" in r2.stdout and open(src).read() == patched and patched.count("aibridge-patch: fork_hook_origin") == 1)
check("the patched file still compiles", subprocess.run([sys.executable, "-m", "py_compile", src]).returncode == 0)

bad = os.path.join(tmp, "other.py"); open(bad, "w").write("def something(): pass\n")
r3 = subprocess.run([sys.executable, "-I", patch, bad], capture_output=True, text=True)
check("a Hermes that no longer has the payload fails the build loudly", r3.returncode != 0 and "expected 1 match, found 0" in (r3.stderr + r3.stdout))
check("and the file it did not match is untouched", open(bad).read() == "def something(): pass\n")
dup = os.path.join(tmp, "dup.py"); open(dup, "w").write(STAND_IN + STAND_IN)
r4 = subprocess.run([sys.executable, "-I", patch, dup], capture_output=True, text=True)
check("two matches fail too, and write nothing", r4.returncode != 0 and "found 2" in (r4.stderr + r4.stdout) and open(dup).read() == STAND_IN + STAND_IN)
empty = os.path.join(tmp, "empty.py"); open(empty, "w").write("")
r5 = subprocess.run([sys.executable, "-I", patch, empty], capture_output=True, text=True)
check("an empty file fails and stays as it was", r5.returncode != 0 and open(empty).read() == "")
check("no temp file is left behind", not [f for f in os.listdir(tmp) if f.endswith(".tmp")])

spec = importlib.util.spec_from_file_location("tf", src)
tf = importlib.util.module_from_spec(spec); spec.loader.exec_module(tf)


class Agent:
    session_id, model, platform = "sess-1", "m", "telegram"


person = Agent()
tf.apply_llm_output_transform(person, "Hola", turn_id="t1")
name, pl = tf.CALLS[-1]
check("a person's turn: detached False and an empty turn_origin, the old keys unchanged",
      name == "transform_llm_output" and pl["detached"] is False and pl["turn_origin"] == ""
      and (pl["response_text"], pl["session_id"], pl["model"], pl["platform"], pl["turn_id"]) == ("Hola", "sess-1", "m", "telegram", "t1"), str(pl))
review = Agent(); review._persist_disabled = True; review._turn_origin = "background_review"
tf.apply_llm_output_transform(review, "Saved to memory.", turn_id="t2")
pl = tf.CALLS[-1][1]
check("a memory-review fork: detached True, turn_origin background_review", pl["detached"] is True and pl["turn_origin"] == "background_review", str(pl))
side = Agent(); side._persist_disabled = True; side._turn_origin = "side_question"
tf.apply_llm_output_transform(side, "An answer.", turn_id="t3")
pl = tf.CALLS[-1][1]
check("a /btw fork: detached True, turn_origin side_question", pl["detached"] is True and pl["turn_origin"] == "side_question", str(pl))
none_origin = Agent(); none_origin._turn_origin = None
tf.apply_llm_output_transform(none_origin, "x", turn_id="t4")
check("a None turn_origin becomes an empty string", tf.CALLS[-1][1]["turn_origin"] == "")

if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("all ok")
