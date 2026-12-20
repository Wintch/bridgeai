#!/usr/bin/env python3
"""patches/api_max_request.py: applied to a stand-in of Hermes's api_server.py, then the cap is read with several settings. No Hermes, no network: python3 -I api_max_request_selftest.py"""
import importlib.util, os, subprocess, sys, tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

here = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
LINE = "MAX_REQUEST_BYTES = 10_000_000  # 10 MB — accommodates long agent conversations with tool calls\n"
TOO = '_error_response("Request body too large.", 413, code="body_too_large")'
STAND_IN = ("import os, json\nMAX_STORED_RESPONSES = 100\n" + LINE + "CHAT = 10.0\n"
            "def _error_response(message, status, code=None):\n    return (status, code, message)\n"
            "def early():\n    if True:\n        return " + TOO + "\n"
            "def late():\n    return " + TOO + "\n")
src = os.path.join(tmp, "api_server.py")
open(src, "w").write(STAND_IN)

fails = []
def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok: fails.append(name)

patch = os.path.join(here, "patches", "api_max_request.py")
r = subprocess.run([sys.executable, "-I", patch, src], capture_output=True, text=True)
check("the patch applies once", r.returncode == 0 and "patched" in r.stdout)
r2 = subprocess.run([sys.executable, "-I", patch, src], capture_output=True, text=True)
check("applying it again is a no-op", r2.returncode == 0 and "already patched" in r2.stdout and open(src).read().count("aibridge-patch: api_max_request") == 1)
bad = os.path.join(tmp, "other.py"); open(bad, "w").write("import os\nMAX_REQUEST_BYTES = 5\n" + TOO + TOO)
r3 = subprocess.run([sys.executable, "-I", patch, bad], capture_output=True, text=True)
check("a Hermes whose line changed fails the build loudly", r3.returncode != 0 and "expected 1 match, found 0" in (r3.stderr + r3.stdout))
dup = os.path.join(tmp, "dup.py"); open(dup, "w").write(STAND_IN + LINE)
r4 = subprocess.run([sys.executable, "-I", patch, dup], capture_output=True, text=True)
check("two matches fail too", r4.returncode != 0 and "found 2" in (r4.stderr + r4.stdout))
one413 = os.path.join(tmp, "one413.py"); open(one413, "w").write(STAND_IN.replace("def late():\n    return " + TOO, "def late():\n    return None"))
r5 = subprocess.run([sys.executable, "-I", patch, one413], capture_output=True, text=True)
check("a Hermes with only one of the two 413 answers fails loudly", r5.returncode != 0 and "expected 2 matches, found 1" in (r5.stderr + r5.stdout))
check("no English 413 text is left", "Request body too large" not in open(src).read() and open(src).read().count("_aibridge_too_large_response()") == 3)
check("the patched file still compiles", subprocess.run([sys.executable, "-m", "py_compile", src]).returncode == 0)

def cap(value):
    env = dict(os.environ)
    env.pop("AIBRIDGE_API_MAX_REQUEST_MB", None)
    if value is not None:
        env["AIBRIDGE_API_MAX_REQUEST_MB"] = value
    out = subprocess.run([sys.executable, "-I", "-c", "import importlib.util as u;s=u.spec_from_file_location('m',%r);m=u.module_from_spec(s);s.loader.exec_module(m);print(m.MAX_REQUEST_BYTES)" % src],
                         capture_output=True, text=True, env=env)
    return out.stdout.strip()

check("default is 32 MB", cap(None) == "32000000")
check("a number sets it", cap("64") == "64000000")
check("a fraction above 1 works", cap("1.5") == "1500000")
check("not a number falls back", cap("lots") == "32000000")
check("below 1 falls back", cap("0") == "32000000" and cap("-4") == "32000000")
check("the 7.2 MB photo of the 413 fits (base64 + history)", int(cap(None)) > 7_176_157 * 4 // 3 + 1_000_000)

# --- the 413 the person sees: their language, and what to do -------------------------------------------------------------------
LANG_MODULE = os.path.join(here, "aibridge_lang.py")
spec = importlib.util.spec_from_file_location("aibridge_lang", LANG_MODULE)
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)
os.environ.pop("AIBRIDGE_LOCALES_DIR", None)
os.environ.pop("AIBRIDGE_LANGS", None)
ES, RU = (L.data("api_max_request_selftest", c) for c in ("es", "ru"))   # what is expected in a language that is not English


def answer(prefs=None, gw=None, module=LANG_MODULE):
    env = dict(os.environ, AIBRIDGE_PREFS=os.path.join(tmp, "prefs.json"), GATEWAYS_CONFIG=os.path.join(tmp, "gw.json"), AIBRIDGE_LANG_MODULE=module)
    for name, val in (("prefs.json", prefs), ("gw.json", gw)):
        path = os.path.join(tmp, name)
        if val is None:
            if os.path.exists(path): os.remove(path)
        else:
            open(path, "w").write(val)
    out = subprocess.run([sys.executable, "-I", "-c", "import importlib.util as u,json;s=u.spec_from_file_location('m',%r);m=u.module_from_spec(s);s.loader.exec_module(m);"
                          "print(json.dumps([m.early(), m.late()]))" % src], capture_output=True, text=True, env=env)
    return json.loads(out.stdout) if out.returncode == 0 else out.stderr

import json
a = answer('{"lang": "ru"}', '{"lang": "es"}')
check("the person's /settings language wins: Russian", isinstance(a, list) and a[0][0] == 413 and a[0][1] == "body_too_large" and RU["new_chat"] in a[0][2] and a[0] == a[1])
a = answer('{"lang": "auto"}', '{"lang": "en"}')
check("auto falls to the stack's language", isinstance(a, list) and "Open a new chat" in a[0][2])
a = answer(None, '{"lang": "ru"}')
check("no prefs file: the stack's language", isinstance(a, list) and RU["new_chat"] in a[0][2])
a = answer("not json", "[1, 2]")
check("broken files: English (the fallback), still a 413", isinstance(a, list) and a[0][0] == 413 and "Open a new chat" in a[0][2] and "your files are kept" in a[0][2])
a = answer(None, None)
check("nothing set: English", isinstance(a, list) and "new chat" in a[1][2])
a = answer(None, '{"lang": "es"}')
check("a Spanish stack: Spanish, with what to do", isinstance(a, list) and a[0][0] == 413 and ES["new_chat"] in a[0][2] and ES["files_kept"] in a[0][2] and a[0] == a[1])
a = answer('{"lang": "ru"}', '{"lang": "es"}', module=os.path.join(tmp, "no_aibridge_lang.py"))
check("without the language packs it is still a 413, in English", isinstance(a, list) and a[0][0] == 413 and "Open a new chat" in a[0][2])

print("\n".join(fails) or "api_max_request_selftest: all ok")
sys.exit(1 if fails else 0)
