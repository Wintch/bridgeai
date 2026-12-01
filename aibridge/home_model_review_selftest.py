#!/usr/bin/env python3
"""Self-test for patches/home_model_review.py on a stand-in of Hermes's run_agent.py (_review_should_defer and
AIAgent._spawn_background_review of the pinned commit a428f53, verbatim) with stub modules for what they import. The real file is
checked at image build time (the patch aborts unless each anchor matches once). With HERMES_SRC set to a Hermes checkout, the patch is
also applied to a copy of the real run_agent.py. Run: python3 -I home_model_review_selftest.py
"""
import importlib
import json
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "home_model_review.py")
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[:600]))
    if not cond:
        fails.append(name)


RUN_AGENT = '''import json
import logging
logger = logging.getLogger(__name__)
import os
from typing import List, Dict, Any, Optional, Callable


def _review_should_defer(agent: Any, task_cfg: Optional[dict[str, Any]]) -> bool:
    """True when an automatic background review targets the managed local runtime under ``defer: auto``."""
    from agent.review_idle_queue import defer_mode, review_targets_managed_local
    return defer_mode(task_cfg) == "auto" and review_targets_managed_local(agent, task_cfg)


def _review_queue_key(agent: Any) -> str:
    return str(getattr(agent, "session_id", None) or id(agent))


class AIAgent:
    def __init__(self, provider, model, base_url):
        self.provider, self.model, self.base_url = provider, model, base_url
        self.spawned = []

    def _spawn_background_review_now(self, **kwargs):
        self.spawned.append(kwargs)

''' + '''    def _spawn_background_review(self, messages_snapshot: list[dict], review_memory: bool = False,
                                 review_skills: bool = False, focus: Optional[str] = None, explicit: bool = False) -> None:
        """Post-turn review entry point: decide WHEN, then spawn.

        A review whose runtime is the MANAGED LOCAL llama-server is queued for machine idle (``defer: auto``)
        instead of hitting the user's GPU mid-session; everything else spawns immediately. ``explicit``
        (/refine, with or without focus) is user-initiated: it bypasses the automatic-only delegate,
        ``enabled`` and idle-defer gates (#87250: ``enabled: false`` stops only automatic forks).
        """
        from tools.hosted_tool_policy import host_feature_enabled
        if not host_feature_enabled("background_review"):
            return  # hosted: the review fork writes the profile's memory and skills on this host
        # Automatic-review gates run at enqueue/spawn time; the idle dispatcher re-checks `enabled` at dispatch time.
        if not explicit and focus is None and getattr(self, "_delegate_depth", 0) > 0:
            return
        task_cfg = None
        if not explicit and focus is None:
            from agent.background_review import load_background_review_settings
            enabled, task_cfg = load_background_review_settings()
            if not enabled:
                return

        # Structural clone at the single chokepoint: the fork sanitizes in place, and a shallow copy would
        # alias the live history's nested tool_calls/content.
        # Structural clone at the single chokepoint every review path (automatic, /refine, idle-queue
        # deferral) goes through. See #100795.
        from agent.turn_finalizer import _clone_background_review_messages
        kwargs = dict(messages_snapshot=_clone_background_review_messages(messages_snapshot),
                      review_memory=review_memory, review_skills=review_skills, focus=focus, task_cfg=task_cfg,
                      explicit=explicit)
        if focus is None and not explicit and _review_should_defer(self, task_cfg):
            from agent.review_idle_queue import QUEUE
            QUEUE.enqueue(self, _review_queue_key(self), kwargs)
            return
        self._spawn_background_review_now(**kwargs)
'''

STUBS = {
    "tools/__init__.py": "",
    "tools/hosted_tool_policy.py": "def host_feature_enabled(name):\n    return True\n",
    "agent/__init__.py": "",
    "agent/background_review.py": ("TASK = {}\nRESOLVED = {}\n\ndef load_background_review_settings():\n    return True, dict(TASK)\n\n"
                                   "def _resolve_review_runtime(agent, task_cfg=None):\n    if RESOLVED.get('raise'):\n        raise RuntimeError('x')\n"
                                   "    return dict(RESOLVED)\n"),
    "agent/turn_finalizer.py": "def _clone_background_review_messages(m):\n    return list(m)\n",
    "agent/review_idle_queue.py": "def defer_mode(task_cfg):\n    return 'off'\n\ndef review_targets_managed_local(agent, task_cfg):\n    return False\n",
}

work = tempfile.mkdtemp()
for rel, text in STUBS.items():
    os.makedirs(os.path.join(work, os.path.dirname(rel)), exist_ok=True)
    open(os.path.join(work, rel), "w").write(text)
target = os.path.join(work, "run_agent.py")
open(target, "w").write(RUN_AGENT)


def patch(path):
    return subprocess.run([sys.executable, "-I", PATCH, path], capture_output=True, text=True)


p = patch(target)
check("the patch applies to the stand-in", p.returncode == 0 and "patched" in p.stdout, p.stdout + p.stderr)
p2 = patch(target)
check("a second run is a no-op", p2.returncode == 0 and "already patched" in p2.stdout, p2.stdout + p2.stderr)
src = open(target).read()
check("the helper and the gate are each in once", (src.count("def _aibridge_home_review_mode"), src.count("_home = _aibridge_home_review_mode(self, task_cfg)")) == (1, 1))
py_compile.compile(target, doraise=True)

bad = os.path.join(work, "bad_run_agent.py")
open(bad, "w").write(RUN_AGENT.replace("            if not enabled:\n                return\n", "            if not enabled:\n                pass\n"))
p3 = patch(bad)
check("a changed anchor fails the build loudly", p3.returncode != 0 and "expected 1 match" in (p3.stderr + p3.stdout), p3.stdout + p3.stderr)

gw = os.path.join(work, "gateways.json")
json.dump({"llm": [{"name": "casa", "url": "http://192.0.2.10:8630", "model": "gemma"}]}, open(gw, "w"))
os.environ["GATEWAYS_CONFIG"] = gw
os.environ.pop("ROUTER_PORT", None)
sys.path.insert(0, work)
ra = importlib.import_module("run_agent")
br = importlib.import_module("agent.background_review")


def run(provider, model, base_url, task=None, env=None, **kw):
    """The kwargs the stand-in spawned (None when the review was skipped)."""
    br.TASK = task or {}
    saved = os.environ.get("AIBRIDGE_HOME_REVIEW")
    if env is None:
        os.environ.pop("AIBRIDGE_HOME_REVIEW", None)
    else:
        os.environ["AIBRIDGE_HOME_REVIEW"] = env
    try:
        a = ra.AIAgent(provider, model, base_url)
        a._spawn_background_review([{"role": "user", "content": "hola"}], **kw)
        return a.spawned[0] if a.spawned else None
    finally:
        if saved is None:
            os.environ.pop("AIBRIDGE_HOME_REVIEW", None)
        else:
            os.environ["AIBRIDGE_HOME_REVIEW"] = saved


HOME = ("custom", "gemma", "http://192.0.2.10:8630/v1")
CLOUD = ("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", "https://integrate.api.nvidia.com/v1")

k = run(*CLOUD, review_memory=True, review_skills=True)
check("a cloud model's review is unchanged (memory and skills)", k and (k["review_memory"], k["review_skills"]) == (True, True), k)
k = run(*HOME, review_memory=True, review_skills=True)
check("a home model (a gateways.json llm host): the skill part is dropped, memory stays", k and (k["review_memory"], k["review_skills"]) == (True, False), k)
check("a home model, a skills-only review: nothing runs", run(*HOME, review_skills=True) is None)
k = run("custom", "local-first", "http://127.0.0.1:8650/v1", review_memory=True, review_skills=True)
check("the router as main model counts as home", k and k["review_skills"] is False, k)
k = run("custom", "gemma", "http://127.0.0.1:8650/home/casa/v1", review_memory=True, review_skills=True)
check("the router's /home/<name>/v1 counts as home", k and k["review_skills"] is False, k)
k = run(*CLOUD, task={"provider": "custom", "model": "local-only", "base_url": "http://127.0.0.1:8650/v1"}, review_memory=True, review_skills=True)
check("a cloud turn whose review is routed to the router (local-first stacks): home", k and k["review_skills"] is False, k)
k = run(*HOME, task={"provider": "nvidia", "model": "nvidia/nemotron-3.5-super-vl-120b-a12b"}, review_memory=True, review_skills=True)
check("a home turn whose review is routed to a cloud model: unchanged", k and k["review_skills"] is True, k)
k = run(*HOME, task={"provider": "auto", "model": ""}, review_memory=True, review_skills=True)
check("auxiliary.background_review provider auto: the turn's own model decides (home)", k and k["review_skills"] is False, k)
k = run(*HOME, task={"provider": "custom", "model": "gemma"}, review_memory=True, review_skills=True)
check("a review block naming the same model as the turn: the turn's base_url decides (home)", k and k["review_skills"] is False, k)
check("AIBRIDGE_HOME_REVIEW=off: no review at all on a home model", run(*HOME, env="off", review_memory=True, review_skills=True) is None)
k = run(*HOME, env="on", review_memory=True, review_skills=True)
check("AIBRIDGE_HOME_REVIEW=on: as upstream", k and k["review_skills"] is True, k)
k = run(*CLOUD, env="off", review_memory=True, review_skills=True)
check("AIBRIDGE_HOME_REVIEW=off does not touch a cloud model", k and k["review_skills"] is True, k)
k = run(*HOME, review_skills=True, explicit=True)
check("an explicit /refine is never touched", k and k["review_skills"] is True and k["explicit"] is True, k)
k = run(*HOME, review_skills=True, focus="the image skill")
check("a /refine with focus is never touched", k and k["review_skills"] is True, k)
k = run("custom", "gemma", "http://192.0.2.10:8631/v1", review_memory=True, review_skills=True)
check("another port on the same host is not the home model", k and k["review_skills"] is True, k)
os.environ["ROUTER_PORT"] = "8700"
k = run("custom", "local-first", "http://127.0.0.1:8650/v1", review_memory=True, review_skills=True)
check("ROUTER_PORT moves the router: the old port is not home", k and k["review_skills"] is True, k)
k = run("custom", "local-first", "http://localhost:8700/v1", review_memory=True, review_skills=True)
check("ROUTER_PORT: the router on its port (localhost) is home", k and k["review_skills"] is False, k)
os.environ.pop("ROUTER_PORT")

# a review block naming a provider without base_url: Hermes's own resolution says where it runs
k = run(*CLOUD, task={"provider": "custom", "model": "gemma"}, review_memory=True, review_skills=True)
check("a routed review without base_url, nothing resolved: unchanged", k and k["review_skills"] is True, k)
br.RESOLVED = {"base_url": "http://192.0.2.10:8630/v1"}
k = run(*CLOUD, task={"provider": "custom", "model": "gemma"}, review_memory=True, review_skills=True)
check("a routed review without base_url that Hermes resolves to the home host: home", k and k["review_skills"] is False, k)
br.RESOLVED = {"raise": True}
k = run(*CLOUD, task={"provider": "custom", "model": "gemma"}, review_memory=True, review_skills=True)
check("the resolution failing never stops the review", k and k["review_skills"] is True, k)
br.RESOLVED = {}

# a cloud_direct stack: its router sends every call to the cloud (router.py), the review too (nemotron must keep its skill review)
json.dump({"cloud_direct": True, "llm": [{"name": "casa", "url": "http://192.0.2.10:8630", "model": "gemma"}]}, open(gw, "w"))
k = run("custom", "local-first", "http://127.0.0.1:8650/v1", review_memory=True, review_skills=True)
check("cloud_direct: the router as main model is a cloud review (unchanged)", k and k["review_skills"] is True, k)
k = run(*CLOUD, task={"provider": "custom", "model": "local-only", "base_url": "http://127.0.0.1:8650/v1"}, review_memory=True, review_skills=True)
check("cloud_direct: a review routed to the router as local-only is a cloud review (unchanged)", k and k["review_skills"] is True, k)
k = run("custom", "gemma", "http://127.0.0.1:8650/home/casa/v1", review_memory=True, review_skills=True)
check("cloud_direct: the router's /home/<name>/v1 is still home", k and k["review_skills"] is False, k)
k = run(*HOME, review_memory=True, review_skills=True)
check("cloud_direct: a direct home host is still home", k and k["review_skills"] is False, k)
json.dump({"cloud_direct": True, "local_only": True, "llm": []}, open(gw, "w"))
k = run("custom", "local-first", "http://127.0.0.1:8650/v1", review_memory=True, review_skills=True)
check("cloud_direct and local_only both set: local_only wins (home), as in router.py", k and k["review_skills"] is False, k)
json.dump({"cloud_direct": "yes", "llm": []}, open(gw, "w"))
k = run("custom", "local-first", "http://127.0.0.1:8650/v1", review_memory=True, review_skills=True)
check("cloud_direct not exactly true: the router is home (router.py reads `is True` too)", k and k["review_skills"] is False, k)
json.dump([1, 2], open(gw, "w"))
k = run("custom", "local-first", "http://127.0.0.1:8650/v1", review_memory=True, review_skills=True)
check("a gateways file that is not an object: the router is still home, nothing breaks", k and k["review_skills"] is False, k)
json.dump({"llm": [{"name": "casa", "url": "http://192.0.2.10:8630", "model": "gemma"}]}, open(gw, "w"))

os.environ["GATEWAYS_CONFIG"] = os.path.join(work, "missing.json")
k = run(*HOME, review_memory=True, review_skills=True)
check("no gateways file: a direct host is not known as home (unchanged)", k and k["review_skills"] is True, k)
open(gw, "w").write("{not json")
os.environ["GATEWAYS_CONFIG"] = gw
k = run(*HOME, review_memory=True, review_skills=True)
check("a broken gateways file never stops the review", k and k["review_skills"] is True, k)
k = run("custom", "x", "not a url", review_memory=True, review_skills=True)
check("a base_url that is not a URL: unchanged", k and k["review_skills"] is True, k)

src_dir = os.environ.get("HERMES_SRC")
if src_dir and os.path.exists(os.path.join(src_dir, "run_agent.py")):
    real = os.path.join(work, "real_run_agent.py")
    shutil.copy(os.path.join(src_dir, "run_agent.py"), real)
    p = patch(real)
    check("HERMES_SRC: the patch applies to the real run_agent.py", p.returncode == 0 and "patched" in p.stdout, p.stdout + p.stderr)
    py_compile.compile(real, doraise=True)
    check("HERMES_SRC: the patched file compiles", True)
else:
    print("skip HERMES_SRC not set: the real run_agent.py is checked at image build time")

print(("FAIL: " + ", ".join(fails)) if fails else "all ok")
sys.exit(1 if fails else 0)
