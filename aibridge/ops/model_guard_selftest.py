#!/usr/bin/env python3
"""Self-test for ops/model_guard.py's home model at the end of the fallback chain: a host behind a GPU gate goes through the
stack's router (/home/<name>/v1), so the gate starts the model before each call; a host without a gate stays direct. No docker:
dexec is replaced. Run: python3 -I ops/model_guard_selftest.py
"""
import json
import os
import re
import sys
import tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model_guard as g  # noqa: E402

fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


def gateways(conf, rc=0):
    g.dexec = lambda c, cmd, inp=None: (rc, conf if isinstance(conf, str) else json.dumps(conf), "")


gateways({"stack": "invitado",
          "llm": [{"name": "aishur", "url": "http://192.0.2.71:8630/", "model": "gemma-4-e4b"},
                  {"name": "pve4", "url": "http://192.0.2.4:8630", "model": "qwen3.5-4b"}],
          "gates": {"aishur": {"url": "http://192.0.2.71:8770", "token": "tok"}}})
check("a gated host goes through the router by name; a host without a gate stays direct",
      g.local_llms("c"), [("gemma-4-e4b", "http://127.0.0.1:8650/home/aishur/v1"), ("qwen3.5-4b", "http://192.0.2.4:8630/v1")])
gateways({"llm": [{"name": "pve4", "url": "http://192.0.2.4:8630", "model": "qwen3.5-4b"}]})
check("no gates at all: direct, as before", g.local_llms("c"), [("qwen3.5-4b", "http://192.0.2.4:8630/v1")])
gateways({"llm": [{"url": "http://192.0.2.4:8630", "model": "m"}], "gates": {"x": {}}})
check("an entry without a name: direct", g.local_llms("c"), [("m", "http://192.0.2.4:8630/v1")])
gateways({"llm": [{"name": "a", "url": "http://192.0.2.4:8630", "model": "m"}], "gates": []})
check("gates of the wrong shape: direct", g.local_llms("c"), [("m", "http://192.0.2.4:8630/v1")])
gateways({"llm": [{"name": "a b/..", "url": "http://192.0.2.4:8630", "model": "m"}], "gates": {"a b/..": {"url": "http://192.0.2.4:8770", "token": "t"}}})
check("a gated host whose name the router's /home/ path does not take: direct (never a dead URL)", g.local_llms("c"), [("m", "http://192.0.2.4:8630/v1")])
gateways("", rc=1)
check("no gateways file: no home model", g.local_llms("c"), [])
gateways("{broken")
check("a broken gateways file: no home model", g.local_llms("c"), [])
gateways({"llm": [{"name": "a"}]})
check("an entry without url or model: no home model (never a half entry)", g.local_llms("c"), [])

# the chain block written to config.yaml reads back the same (read_config's own parser)
chain = [("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", ""), ("custom", "gemma-4-e4b", "http://127.0.0.1:8650/home/aishur/v1")]
text = "model:\n  provider: nvidia\n  default: nvidia/nemotron-3.5-super-vl-120b-a12b\n" + g.chain_block(chain)
g.dexec = lambda c, cmd, inp=None: (0, text, "")
check("the router's /home/<name>/v1 base_url survives the write and the read back", g.read_config("c")[3], chain)
check("the block names the base_url only for the home row",
      re.findall(r"base_url: (\S+)", g.chain_block(chain)), ["http://127.0.0.1:8650/home/aishur/v1"])

print(("FAIL: " + ", ".join(fails)) if fails else "all ok")
sys.exit(1 if fails else 0)
