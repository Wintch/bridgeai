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
fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


cyr, letters, words, fused, odd = b.measure("Остальные вакансии ещё вing в обработке.")
check("a Latin tail fused to a Cyrillic word is counted", (fused, odd), (["вing"], 0))
check("clean Russian: no fused word, all letters Cyrillic", b.measure("Привет! Как дела?")[:2] + (b.measure("Привет! Как дела?")[3],), (13, 13, []))
check("PDF-файл and an apostrophe form are not fused words", b.measure("Отправь PDF-файл и iPhone'а тоже.")[3], [])
check("a link, an e-mail and a code block are left out", b.measure("Смотри https://exаmple.com/a и a@b.com\n```\nприветhello\n```\nготово")[3], [])
check("odd script letters are counted", b.measure("Это слово 한어 тут")[4], 2)
check("a whole Latin word is not fused", b.measure("Это Cloudflare Pages и Netlify")[3], [])
s = b.summary({"model": "m", "errors": [{"prompt": 0, "run": 0, "error": "HTTP 429"}],
               "answers": [{"prompt": 1, "run": 0, "secs": 2.0, "finish": "stop", "text": "Привет вing мир"},
                           {"prompt": 2, "run": 0, "secs": 4.0, "finish": "length", "text": "Привет"}]})
check("summary: fused rate, failures (an error and a cut answer) and the median", (s["fused_per_1000w"], s["fail"], s["median_s"], s["fused_examples"]), (250.0, 2, 3.0, ["вing"]))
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
    def read(self, *a): return json.dumps({"choices": [{"message": {"content": "привет"}, "finish_reason": "stop"}]}).encode()
_orig = b.urllib.request.urlopen
b.urllib.request.urlopen = lambda req, timeout=0: (_seen.append((req.full_url, req.get_header("Authorization"))), _Resp())[1]
os.environ["CLOUDFLARE_ACCOUNT_ID"] = "abc123"
os.environ["CLOUDFLARE_API_TOKEN"] = "tok-secret"
_ans, _s, _err = b.ask(b.TRIALS[-1], "hola")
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

print("\n".join(fails) or "bench_russian_selftest: all checks passed")
sys.exit(1 if fails else 0)

