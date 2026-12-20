#!/usr/bin/env python3
"""Offline checks for ops/bench_russian.py: the counts on made-up answers, and that its model table is the router's CANDIDATES.
Run: python3 -I ops/bench_russian_selftest.py"""
import importlib.util, json, os, subprocess, sys, tempfile
import atexit as _a, shutil as _s, signal as _g
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_a.register(_s.rmtree, tempfile.tempdir, True)
_g.signal(_g.SIGTERM, lambda *_: sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
spec = importlib.util.spec_from_file_location("bench_russian", os.path.join(HERE, "bench_russian.py"))
b = importlib.util.module_from_spec(spec); spec.loader.exec_module(b)
RU = b.L.data("ops.bench_russian_selftest", "ru")   # the Russian samples the counts are checked on
fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


cyr, letters, words, fused, odd = b.measure(RU["fused_line"])
check("a Latin tail fused to a Cyrillic word is counted", (fused, odd), ([RU["fused"]], 0))
check("clean Russian: no fused word, all letters Cyrillic", b.measure(RU["clean"])[:2] + (b.measure(RU["clean"])[3],), (13, 13, []))
check("a hyphen or apostrophe form is not a fused word", b.measure(RU["hyphen"])[3], [])
check("a link, an e-mail and a code block are left out", b.measure(RU["link"])[3], [])
check("odd script letters are counted", b.measure(RU["odd"])[4], 2)
check("a whole Latin word is not fused", b.measure(RU["latin_word"])[3], [])
s = b.summary({"model": "m", "errors": [{"prompt": 0, "run": 0, "error": "HTTP 429"}],
               "answers": [{"prompt": 1, "run": 0, "secs": 2.0, "finish": "stop", "text": RU["answer1"]},
                           {"prompt": 2, "run": 0, "secs": 4.0, "finish": "length", "text": RU["answer2"]}]})
check("summary: fused rate, failures (an error and a cut answer) and the median", (s["fused_per_1000w"], s["fail"], s["median_s"], s["fused_examples"]), (250.0, 2, 3.0, [RU["fused"]]))
check("no key for a model: nothing is called", b.ask(("x", "http://127.0.0.1:9", "m", "NO_SUCH_KEY_VAR_FOR_BENCH"), "p")[2], "no key")

# the table is the router's CANDIDATES, same names, urls, ids and key variables (and the router's extra fields for nemotron-3.5-super)
env = {k: v for k, v in os.environ.items() if not k.startswith("CLOUDFLARE_")}
env["GATEWAY_LOG"] = os.path.join(tempfile.gettempdir(), "bench-ru-selftest.jsonl")
r = subprocess.run([sys.executable, "-I", "-c", "import sys, json; sys.path.insert(0, %r); import router; print(json.dumps(router.CANDIDATES))" % ROOT],
                   env=env, capture_output=True, text=True, timeout=60)
try:
    cand = [tuple(c) for c in json.loads(r.stdout.strip().splitlines()[-1])]
except (ValueError, IndexError):
    cand = None
    fails.append("could not load router.CANDIDATES: " + (r.stderr or r.stdout)[-300:])
if cand is not None:
    check("the bench's models are the router's CANDIDATES", sorted(b.MODELS), sorted(cand))
check("eight Russian prompts, every one in Russian", (len(b.PROMPTS), all(b.CYR.search(p) for p in b.PROMPTS)), (8, True))

# --trials providers: names that are not the router's, a key variable each, and {VAR} in an address is filled from the environment
check("TRIALS names are not router candidates and each has a key variable",
      all(t[0] not in [m[0] for m in b.MODELS] and t[3] for t in b.TRIALS), True)
_seen = []
class _Resp:
    def read(self, *a): return json.dumps({"choices": [{"message": {"content": RU["hello"]}, "finish_reason": "stop"}]}).encode()
_orig = b.urllib.request.urlopen
b.urllib.request.urlopen = lambda req, timeout=0: (_seen.append((req.full_url, req.get_header("Authorization"))), _Resp())[1]
os.environ["CLOUDFLARE_ACCOUNT_ID"] = "abc123"
os.environ["CLOUDFLARE_API_TOKEN"] = "tok-secret"
_ans, _s, _err = b.ask(b.TRIALS[-1], "hello")
b.urllib.request.urlopen = _orig
check("the account id is filled into the Cloudflare address and the key goes in the header only",
      (_seen[0][0], _seen[0][1], _err), ("https://api.cloudflare.com/client/v4/accounts/abc123/ai/v1/chat/completions", "Bearer tok-secret", None))

# the .env line wins over the process environment (a key saved after the container started is only in the file)
_d = tempfile.mkdtemp()
with open(os.path.join(_d, ".env"), "w") as _f:
    _f.write("GROQ_API_KEY=file-key\nOTHER='quoted'\n")
os.environ["HERMES_HOME"] = _d; os.environ["GROQ_API_KEY"] = "old-process-key"
check("key_of: the .env line wins, quotes are stripped, a missing name falls back to the environment",
      (b.key_of("GROQ_API_KEY"), b.key_of("OTHER"), b.key_of("NOPE_X") is None), ("file-key", "quoted", True))
__import__("shutil").rmtree(_d, ignore_errors=True)

# without the language packs (a container of an older image; also piped to `python3 -`, with no __file__) it says so and calls nothing
nopacks = dict(env, AIBRIDGE_LOCALES_DIR=os.path.join(tempfile.gettempdir(), "no-packs"))
for how, kw in (("run as a file", {"args": [os.path.join(HERE, "bench_russian.py")]}),
                ("piped in", {"args": ["-"], "input": open(os.path.join(HERE, "bench_russian.py"), encoding="utf-8").read()})):
    r = subprocess.run([sys.executable, "-I", *kw["args"]], input=kw.get("input"), env=nopacks, capture_output=True, text=True, timeout=60)
    check(f"no language packs, {how}: exit 2 with a line saying why", (r.returncode, "no Russian prompts here" in r.stderr), (2, True))

print("\n".join(fails) or "bench_russian_selftest: all checks passed")
sys.exit(1 if fails else 0)

