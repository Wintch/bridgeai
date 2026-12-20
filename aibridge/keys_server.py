#!/usr/bin/env python3
"""Keys page for a per-person Hermes stack: paste an LLM API key, have it VALIDATED against the provider, stored the
official way (`hermes auth add`), and pick the model Hermes will use from then on. Hermes re-reads its credential pool on
every request (a bad key at priority 0 was tried, got 403, and Hermes rotated to the next one), so a
KEY needs no restart. A MODEL change does: `hermes config set model.*` rewrites config.yaml but the running gateway keeps
the old model until it restarts. An earlier version bounced the gateway
after every change and cut in-flight chats ("Response payload is not completed"), so now the gateway is restarted only
when the model really changed AND gateway_state.json shows no active turn (SIGTERM to /tmp/hermes-gateway.pid; the loop in
start_hermes.sh relaunches it, ~18 s). If a turn is running the answer says so and the change applies at the next restart.
Needs no LLM, which is the point: a new person has no key yet, so Hermes itself cannot help them enter one.

Runs inside the Hermes container (HERMES_KEYS_UI=1, see start_hermes.sh), port 8700, stdlib only. The `web` nginx
container proxies /keys/ here behind the Open WebUI login (auth_request); on top of that this server asks Open WebUI
who the caller is (forwarding the session cookie) and only lets ADMINS through, so a second Open WebUI account can't
touch the keys. State-changing calls also need an `X-Keys: 1` header (a cross-site form post can't set it).

Language: every text this server returns (messages, errors, provider notes) and every text of the page is in the language packs
(locales/README.md), shown in every language whose pack is complete. The page asks for one in the X-Keys-Lang header (its
switch, remembered in the browser); without it the default is the person's language setting (/workdir/.prefs.json, the same
file `gateway pref` writes), else the stack's "lang" in gateways.json, else the browser's Accept-Language, else the first of the
installation's "langs", else English. The page also gets that default injected, so its first paint is already right.

A credential counts as "with key" only if it has a value: `hermes auth list` also lists env-sourced credentials
(env:NVIDIA_API_KEY ...) when the variable exists but is EMPTY, and those used to show as a key on the page.

Nothing here ever logs or returns a key: only the last 4 characters. A key is stored only after BOTH the key check and
a one-token test call to the chosen model succeed.

The page also holds the optional service keys (maps, movies): those are checked and stored by
`gateway services`, so the bot, /health and this page share one list.

It also connects the person's own Telegram bot: token (checked with getMe) and numeric user ID go to
~/.hermes/.env, where Hermes already reads them, and a copy to /workdir/.telegram.env (owner of /workdir, mode 600, or
640 when /workdir is setgid, a folder shared with a host group) that the host's waker reads to wake the stack on a message.
Neither value is ever logged or returned.
"""
import hashlib
import importlib.util
import json
import os
import re
import signal
import stat
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _lang_module():
    """aibridge_lang.py: beside this file (the repo), else where the image installs it."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "aibridge_lang.py"), "/usr/local/lib/aibridge/aibridge_lang.py"):
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("aibridge_lang", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise SystemExit("keys_server: aibridge_lang.py is not installed")


L = _lang_module()

PORT = int(os.environ.get("KEYS_PORT", "8700"))
OWUI = os.environ.get("OWUI_URL", "http://open-webui:8080").rstrip("/")
HERMES_HOME = os.path.expanduser("~/.hermes")
STATUS_FILE = os.path.join("/workdir", ".keys-status.json")  # no secrets: provider -> {ok, at, last4}
TG_ENV = os.path.join(HERMES_HOME, ".env")
TG_HANDOFF = "/workdir/.telegram.env"   # the waker (host) reads it: it cannot read the root-only persisted .env
TG_TOKEN_RE = re.compile(r"\d{8,10}:[A-Za-z0-9_-]{35}")
TG_ID_RE = re.compile(r"\d{5,15}")

PROVIDERS = {
    "openrouter": {
        "label": "OpenRouter", "prefix": "sk-or-",
        "note": L.mark("Has free models (ending in :free) with a daily limit. The simplest way to start."),
        "link": "https://openrouter.ai/settings/keys", "base": "https://openrouter.ai/api/v1", "default": None},
    "gemini": {
        "label": "Google Gemini", "prefix": "AIza",
        "note": L.mark("Free with a low daily quota; enough to try things out."),
        "link": "https://aistudio.google.com/apikey", "base": "https://generativelanguage.googleapis.com/v1beta/openai", "default": None},
    "huggingface": {
        "label": "Hugging Face", "prefix": "hf_",
        "note": L.mark("Paid: free accounts no longer come with inference credits."),
        "link": "https://huggingface.co/settings/tokens", "base": "https://router.huggingface.co/v1", "default": None},
    "nvidia": {
        "label": "NVIDIA NIM", "prefix": "nvapi-",
        "note": L.mark("Free, no card (about 40 requests per minute), the most generous; asks you to verify a phone number by SMS."),
        "link": "https://build.nvidia.com/settings/api-keys", "base": "https://integrate.api.nvidia.com/v1",
        "default": "nvidia/nemotron-3.5-super-vl-120b-a12b"},
}

# ---------- language ----------
# The languages the page can be shown in: every complete pack, in this order in the switch (a new one goes last).
_SWITCH = ("en", "ru", "es")
LANGS = tuple(sorted((code for code, m in L.available().items() if m.get("status") == "complete"),
                     key=lambda code: _SWITCH.index(code) if code in _SWITCH else len(_SWITCH)))
PREFS = os.environ.get("AIBRIDGE_PREFS", "/workdir/.prefs.json")             # the same file gateway.py's language setting writes
GATEWAYS = os.environ.get("GATEWAYS_CONFIG", "/etc/aibridge/gateways.json")  # the stack's "lang" and "langs" live here
_tls = threading.local()   # the language of the request this thread is serving (ThreadingHTTPServer: one thread per request)


def _setting(path, key):
    try:
        d = json.load(open(path))
        return d.get(key) if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def accept_lang(header):
    """The first of LANGS in an Accept-Language header, best q first (None if none of them is there)."""
    ranked = []
    for i, part in enumerate((header or "").split(",")):
        tag, _, params = part.strip().partition(";")
        m = re.search(r"q=([0-9.]+)", params)
        try:
            q = float(m.group(1)) if m else 1.0
        except ValueError:
            q = 0.0
        if tag.strip()[:2].lower() in LANGS and q > 0:
            ranked.append((-q, i, tag.strip()[:2].lower()))
    return min(ranked)[2] if ranked else None


def default_lang(accept=None):
    """The person's language setting, else the stack's language, else the browser's, inside the installation's set."""
    wanted = (_setting(PREFS, "lang"), _setting(GATEWAYS, "lang"), accept_lang(accept))   # "auto" is not a language of its own
    lang = L.choose(*[w for w in wanted if L.normalize(w) in LANGS], langs=_setting(GATEWAYS, "langs"))
    return lang if lang in LANGS else "en"


def set_lang(lang, accept=None):
    """Fix the language of the current thread (an unknown value falls back to default_lang)."""
    _tls.lang = lang if lang in LANGS else default_lang(accept)


def cur_lang():
    return getattr(_tls, "lang", None) or default_lang()


def tr(msg, **kw):
    """A marked text (MSG, a provider note) in the current language, with its {fields} filled in."""
    return L.tr(msg, cur_lang(), **kw)


MSG = {
    "model_set_fail": L.mark("I could not change the model in Hermes. Tell the operator."),
    "model_same": L.mark("Hermes was already using {model}."),
    "model_restart": L.mark("Hermes is restarting to use {model}: it is back in about 20 seconds."),
    "model_busy": L.mark("The model {model} is configured, but Hermes is answering right now: it applies at the next restart (when idle it goes to sleep by "
                         "itself after 10 minutes)."),
    "model_later": L.mark("The model {model} is configured: it applies when Hermes restarts (when idle it goes to sleep by itself after 10 minutes)."),
    "store_fail": L.mark("The key is valid but Hermes could not store it. Tell the operator."),
    "unknown_provider": L.mark("Unknown provider."),
    "key_shape": L.mark("The key is empty or contains spaces: copy it again, whole."),
    "rejected": L.mark("{label} rejected the key (HTTP {code}). Check that you copied it whole and that it has not expired."),
    "unreachable": L.mark("I could not reach {label} (HTTP {code}). Try again in a minute."),
    "no_models": L.mark("I found no models available for that provider."),
    "rejected_nosave": L.mark("{label} rejected the key (HTTP {code}). Check that you copied it whole, without spaces, and that it has not expired. I did not "
                              "save it."),
    "no_answer": L.mark("no response"),
    "confirm_fail": L.mark("I could not confirm that the key works with “{model}” ({why})"),
    "confirm_more": L.mark(" nor with {n} other models I tried"),
    "confirm_tail": L.mark(". Pick another model from the list and tap “Use this model”: the key you pasted is tested with that one. I did not save it."),
    "rate_limited": L.mark("The {label} key is valid and I saved it (…{last4}), but {label} is limiting use right now (HTTP 429): I did not change the model "
                           "in use. Try “Change model” later (free limits usually renew the next day)."),
    "saved": L.mark("{label} key is valid and saved (…{last4})."),
    "saved_keep_model": L.mark(" I did not change the model in use."),
    "no_stored_key": L.mark("I have no stored key for that provider (keys from the environment cannot be read here)."),
    "model_no_reply": L.mark("The model “{model}” did not respond ({why}). I did not change it."),
    "probe_nokey": L.mark("No key stored here."),
    "only_web": L.mark("Only keys added from this page can be removed."),
    "removed": L.mark("Key removed."),
    "source_web": L.mark("added here"),
    "source_env": L.mark("from the environment"),
    "hint": L.mark("starts with {p}"),
    "bad_request": L.mark("Invalid request."),
    "admin_only": L.mark("Only this account's administrator can manage the keys."),
    "svc_unavailable": L.mark("I could not query the services ({kind})."),
    "svc_bad_answer": L.mark("Invalid answer from the services helper."),
    "tg_restart": L.mark(" Hermes is restarting to connect to Telegram: in about 20 seconds you can message the bot."),
    "tg_later": L.mark(" It connects at Hermes's next restart (it sleeps by itself after 10 minutes without use, or message the bot afterwards)."),
    "tg_managed_err": L.mark("The administrator already connected Telegram."),
    "tg_token_shape": L.mark("That token does not look like one from BotFather (digits, a colon and 35 letters or digits). Copy it whole."),
    "tg_id_shape": L.mark("Your Telegram ID is just a number (@userinfobot gives it). It is not your phone number or @username."),
    "tg_bad_token": L.mark("Telegram does not recognise that token: copy it again from BotFather."),
    "tg_unreachable": L.mark("I could not reach Telegram. Try again in a moment."),
    "tg_save_fail": L.mark("The token is valid but I could not store it. Tell the operator."),
    "tg_ok": L.mark("Done: your bot is @{bot}."),
    "tg_remove_managed": L.mark("The administrator connected Telegram: ask them to remove it."),
    "tg_remove_fail": L.mark("I could not remove Telegram. Tell the operator."),
    "tg_removed": L.mark("Telegram is disconnected."),
    "tg_removed_restart": L.mark(" Hermes is restarting (about 20 seconds)."),
    "tg_removed_later": L.mark(" It applies at Hermes's next restart."),
    "svc_saved": L.mark("Saved and checked: {label}{last4}. It is used right away, nothing to restart."),
    "svc_warn": L.mark("Note: the service answered with a warning; check it later."),
    "svc_removed": L.mark("Removed: {label}. It works without a key again."),
    "svc_removed_operator": L.mark("The access the administrator set up stays; to remove it, ask them."),
    "svc_not_saved": L.mark("Not saved: {why}."),
    "svc_not_key": L.mark("That does not look like a key (letters and numbers, no spaces)."),
}

# OpenRouter :free models share ONE small daily cap per key (50 requests/day), each probe call spends it: probe only these
# (ops/lib/providers.py is not in the image, so the short list lives here; keep it in step with providers.MENU).
OR_PROBE = ["google/gemma-4-31b-it:free", "nvidia/nemotron-3.5-super-vl:free"]
PROBE_CAP = {"openrouter": 3, "gemini": 6}   # requests one probe may spend; other providers: PROBE_CAP_DEFAULT
PROBE_CAP_DEFAULT = 16
PROBE_TTL_OK, PROBE_TTL_EMPTY = 4 * 3600, 15 * 60
_probe_cache = {}   # (provider, sha256(key)) -> (expires, result); in memory only, the key itself is never kept

_lock = threading.Lock()


# ---------- helpers ----------
def http_json(url, key=None, body=None, timeout=20):
    headers = {"Content-Type": "application/json", "User-Agent": "hermes-keys/1"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None, headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:  # network, DNS, timeout
        return 0, {"error": str(e)[:200]}


def list_models(pid, key):
    st, d = http_json(PROVIDERS[pid]["base"] + "/models", key)
    if st != 200:
        return st, []
    ids = [m.get("id", "") for m in (d.get("data") or [])]
    ids = [i.split("models/", 1)[-1] if pid == "gemini" else i for i in ids if i]
    return st, sorted(set(ids))


def pick_default(pid, models):
    p = PROVIDERS[pid]["default"]
    if p and p in models:
        return p
    if pid == "openrouter":
        free = [m for m in models if m.endswith(":free")]
        if free:
            return free[0]
    if pid == "gemini":
        flash = [m for m in models if "flash" in m and "image" not in m and "tts" not in m]
        if flash:
            return flash[0]
    return models[0] if models else None


def chat_test(pid, key, model, timeout=60):
    """One-token completion: proves this key can actually run this model. Returns (ok, http_status, reason).
    This, not the model listing, is what validates a key: several providers (NVIDIA, OpenRouter...) serve /models
    publicly, so a garbage key still gets a 200 there."""
    st, d = http_json(PROVIDERS[pid]["base"] + "/chat/completions", key,
                      {"model": model, "messages": [{"role": "user", "content": "Answer only: ok"}], "max_tokens": 8}, timeout=timeout)
    if isinstance(d, list):   # Gemini wraps some errors in a list
        d = {"error": d[0] if d else ""}
    if not isinstance(d, dict):
        d = {"error": d}
    if st == 200 and d.get("choices"):
        return True, st, ""
    err = d.get("error") or d.get("detail") or ""
    if isinstance(err, list):
        err = err[0] if err else ""
    if isinstance(err, dict):
        err = err.get("message") or err
    return False, st, str(err or "")[:160]


def hermes(*args, timeout=60, stdin_text=None):
    p = subprocess.run(["hermes", *args], capture_output=True, text=True, timeout=timeout,
                       **({"input": stdin_text} if stdin_text is not None else {"stdin": subprocess.DEVNULL}))
    return p.returncode, (p.stdout + p.stderr)


def load_status():
    try:
        return json.load(open(STATUS_FILE))
    except Exception:
        return {}


def save_status(s):
    os.makedirs(os.path.dirname(STATUS_FILE), exist_ok=True)
    tmp = STATUS_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATUS_FILE)


def parse_auth_list():
    """{provider: [{id, label, source}]} from `hermes auth list` (no secrets in that output)."""
    rc, out = hermes("auth", "list")
    res, cur = {}, None
    for line in out.splitlines():
        m = re.match(r"^(\S+) \((\d+) credentials?\):", line)
        if m:
            cur = m.group(1)
            res[cur] = []
            continue
        m = re.match(r"^\s+#\d+\s+(\S+)\s+(api_key|oauth)\s+id=(\w+)\s+priority=(\d+)\s*(.*)$", line)
        if m and cur:
            res[cur].append({"label": m.group(1), "type": m.group(2), "id": m.group(3), "priority": int(m.group(4)),
                             "source": m.group(5).replace("←", "").strip()})
    return res


def _env_value(var):
    """Length-checked value of an environment variable as Hermes would see it: this process's environment, else the person's
    ~/.hermes/.env (Hermes loads that file at start). Returns the stripped value; callers only test it for emptiness and
    never print it."""
    clean = lambda v: (v or "").strip().strip("\"'").strip()
    return clean(os.environ.get(var)) or clean(_dotenv_read(TG_ENV).get(var))


def _pool_secret(pid, cid):
    """True / False: does the credential `cid` of provider `pid` hold a value in Hermes's credential pool (auth.json)?
    None when auth.json cannot tell (unreadable file, entry not listed there)."""
    try:
        pool = json.load(open(os.path.join(HERMES_HOME, "auth.json"))).get("credential_pool", {})
    except (OSError, ValueError, AttributeError):
        return None
    for pool_id in (pid, "custom:" + pid):
        for e in pool.get(pool_id, []) if isinstance(pool, dict) and isinstance(pool.get(pool_id), list) else []:
            if isinstance(e, dict) and str(e.get("id")) == cid:
                return bool(str(e.get("api_key") or e.get("access_token") or e.get("key") or "").strip())
    return None


def has_value(pid, cred):
    """Does this credential from `hermes auth list` carry a key? `auth list` also prints env-sourced credentials
    (env:NVIDIA_API_KEY, env:GEMINI_API_KEY ...) when the variable is set but EMPTY: those are not keys. For an env-sourced one
    the variable's value must be non-empty; any other one (added here, manual, oauth) must not be an empty pool entry."""
    src, label = cred.get("source", ""), cred.get("label", "")
    m = re.search(r"env:([A-Za-z0-9_]+)", f"{src} {label}")
    var = m.group(1) if m else label if src.startswith("env") and re.fullmatch(r"[A-Z][A-Z0-9_]{3,}", label) else None
    if var:
        return bool(_env_value(var))
    return _pool_secret(pid, cred.get("id", "")) is not False


def stored_key(pid):
    """Highest-priority API key stored for a provider (read from Hermes's own credential pool)."""
    try:
        pool = json.load(open(os.path.join(HERMES_HOME, "auth.json"))).get("credential_pool", {}).get(pid, [])
    except Exception:
        pool = []
    for e in sorted(pool, key=lambda e: e.get("priority", 99)):
        k = e.get("api_key") or e.get("access_token") or e.get("key")
        if k and e.get("auth_type", "api_key") in ("api_key", "api-key"):
            return k
    return None


def active_model():
    out = {}
    for k in ("model.provider", "model.default"):
        rc, o = hermes("config", "get", k)
        out[k.split(".")[1]] = (o.strip().splitlines() or [""])[-1] if rc == 0 else ""
    return out


def caller_role(cookie, auth):
    headers = {}
    if cookie:
        headers["Cookie"] = cookie
    if auth:
        headers["Authorization"] = auth
    try:
        req = urllib.request.Request(OWUI + "/api/v1/auths/", headers=headers)
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read()).get("role")
    except Exception:
        return None


# ---------- actions ----------
def web_date(label):
    """'2026-10-12' from a 'web-YYYYMMDD-HHMMSS' label ('' if it does not parse)."""
    m = re.match(r"^web-(\d{4})(\d{2})(\d{2})-", label or "")
    return "-".join(m.groups()) if m else ""


def do_status():
    st, auth = load_status(), parse_auth_list()
    provs = []
    for pid, p in PROVIDERS.items():
        creds = [c for c in auth.get(pid, []) if has_value(pid, c)]   # an empty variable is not a key (see has_value)
        has_web = any(c["label"].startswith("web-") for c in creds)
        v = st.get(pid)
        provs.append({"id": pid, "label": p["label"], "note": tr(p["note"]), "link": p["link"], "hint": tr(MSG["hint"], p=p["prefix"]),
                      "credentials": [{"id": c["id"], "from_web": c["label"].startswith("web-"), "date": web_date(c["label"]),
                                       "source": tr(MSG["source_web"]) if c["label"].startswith("web-") else tr(MSG["source_env"])} for c in creds],
                      # "validated" only from a real check of a key saved on this page, and only while that key is still there
                      "validated": {"last4": v["last4"]} if has_web and isinstance(v, dict) and v.get("ok") and v.get("last4") else None})
    return {"providers": provs, "active": active_model()}


def set_model(pid, model):
    """`hermes config set` both keys; True only if both succeeded (their rc used to be ignored)."""
    ok = True
    for k, v in (("model.provider", pid), ("model.default", model)):
        rc, _ = hermes("config", "set", k, v)
        if rc != 0:
            print(f"keys_server: hermes config set {k} failed rc={rc}", flush=True)
            ok = False
    return ok


def gateway_busy():
    """True / False from gateway_state.json's active_agents; None if the file is unreadable (then do not touch the gateway)."""
    try:
        return bool(json.load(open(os.path.join(HERMES_HOME, "gateway_state.json"))).get("active_agents"))
    except Exception:
        return None


def restart_gateway_if_idle():
    """SIGTERM the gateway when no turn is running (start_hermes.sh relaunches it, ~20 s). True = restarted,
    False = a turn is running, None = could not tell / could not signal. Never touches a busy gateway."""
    busy = gateway_busy()
    if busy is False:
        try:
            with open("/tmp/hermes-gateway.pid") as f:
                os.kill(int(f.read().strip()), signal.SIGTERM)
            return True
        except Exception as e:
            print(f"keys_server: gateway restart failed: {type(e).__name__}", flush=True)
            return None
    return False if busy else None


def apply_model(pid, model):
    """Set the model, then make the running gateway pick it up (it keeps the old model until restarted). Returns
    (ok, sentence for the person). The gateway is restarted only if the model changed and no turn is running."""
    before = active_model()
    if not set_model(pid, model):
        return False, tr(MSG["model_set_fail"])
    if (before.get("provider"), before.get("default")) == (pid, model):
        return True, tr(MSG["model_same"], model=model)
    restarted = restart_gateway_if_idle()
    if restarted:
        return True, tr(MSG["model_restart"], model=model)
    busy = restarted is False
    if busy:
        return True, tr(MSG["model_busy"], model=model)
    return True, tr(MSG["model_later"], model=model)


def run_tests(pid, key, models, timeout=40):
    """chat_test every model in parallel; {model: (ok, status, why)} (a model missing from the result timed out)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    res = {}
    with ThreadPoolExecutor(max_workers=max(1, min(8, len(models)))) as ex:
        futs = {ex.submit(chat_test, pid, key, m, 25): m for m in models}
        try:
            for f in as_completed(futs, timeout=timeout):
                try:
                    res[futs[f]] = f.result()
                except Exception:
                    pass
        except Exception:
            pass
    return res


def store_key(pid, key, model, activate):
    """Add the key (stdin, never argv), replace the earlier web- credentials of this provider, record the status, and
    optionally switch the model. Returns (ok, error text or sentence about the model)."""
    with _lock:
        old = [c["id"] for c in parse_auth_list().get(pid, []) if c["label"].startswith("web-")]
        label = "web-" + time.strftime("%Y%m%d-%H%M%S")
        # The key goes in on stdin (`hermes auth add` reads it when --api-key is absent): on argv it was visible in
        # /proc/<pid>/cmdline to every process in the container while the command ran.
        rc, out = hermes("auth", "add", pid, "--type", "api-key", "--label", label, "--priority", "0", stdin_text=key + "\n")
        if rc != 0:
            # never echo provider/CLI output to the browser: it can carry a (masked) key
            print(f"keys_server: hermes auth add failed rc={rc}", flush=True)
            return False, tr(MSG["store_fail"])
        for cid in old:   # the new one is in: drop the previous one(s) so a dead key does not pile up
            rc, _ = hermes("auth", "remove", pid, cid)
            if rc != 0:
                print(f"keys_server: hermes auth remove (replaced credential) failed rc={rc}", flush=True)
        st = load_status()
        st[pid] = {"ok": True, "at": int(time.time()), "last4": key[-4:], "model": model if activate else None}
        save_status(st)
        if activate:
            return apply_model(pid, model)
    return True, ""


def do_save(pid, key, model, activate):
    if pid not in PROVIDERS:
        return 400, {"ok": False, "error": tr(MSG["unknown_provider"])}
    key = (key or "").strip()
    if not key or len(key) < 12 or any(c.isspace() for c in key):
        return 400, {"ok": False, "error": tr(MSG["key_shape"])}
    label = PROVIDERS[pid]["label"]
    code, models = list_models(pid, key)
    if code in (400, 401, 403):  # Gemini answers 400 (not 401) for a bad key
        return 200, {"ok": False, "error": tr(MSG["rejected"], label=label, code=code)}
    if code != 200:
        return 200, {"ok": False, "error": tr(MSG["unreachable"], label=label, code=code)}
    chosen = bool(model)
    if chosen:
        tests = [model]
    else:
        default = pick_default(pid, models)
        if not default:
            return 200, {"ok": False, "error": tr(MSG["no_models"])}
        # the default may be a model this account cannot run: try a few more in parallel instead of giving up
        tests = [default] + [m for m in candidates(pid, models) if m != default][:3]
    res = run_tests(pid, key, tests)
    good = [m for m in tests if res.get(m, (False,))[0]]
    codes = [res[m][1] for m in tests if m in res]
    if not good and any(c in (401, 403) for c in codes):
        return 200, {"ok": False, "error": tr(MSG["rejected_nosave"], label=label, code=[c for c in codes if c in (401, 403)][0])}
    if good:
        model, activate = good[0], bool(activate)
    elif 429 in codes:
        # a 429 means the provider recognised the key: it is valid, only rate-limited right now. Keep it, do not switch.
        model, activate = None, False
    else:
        first = res.get(tests[0], (False, 0, tr(MSG["no_answer"])))
        return 200, {"ok": False, "models": models[:200], "model": tests[0],
                     "error": tr(MSG["confirm_fail"], model=tests[0], why=first[2] or "HTTP " + str(first[1]))
                              + (tr(MSG["confirm_more"], n=len(tests) - 1) if len(tests) > 1 else "")
                              + tr(MSG["confirm_tail"])}
    ok, note = store_key(pid, key, model, activate)
    if not ok:
        return 200, {"ok": False, "error": note}
    if model is None:
        return 200, {"ok": True, "model": None, "models": models[:200], "last4": key[-4:], "activated": False,
                     "message": tr(MSG["rate_limited"], label=label, last4=key[-4:])}
    return 200, {"ok": True, "model": model, "models": models[:200], "last4": key[-4:], "activated": bool(activate),
                 "message": tr(MSG["saved"], label=label, last4=key[-4:])
                            + (f" {note}" if activate else tr(MSG["saved_keep_model"]))}


def do_use(pid, model):
    key = stored_key(pid) if pid in PROVIDERS else None
    if not key:
        return 200, {"ok": False, "error": tr(MSG["no_stored_key"])}
    ok, status, why = chat_test(pid, key, model)
    if not ok:
        return 200, {"ok": False, "error": tr(MSG["model_no_reply"], model=model, why=why or "HTTP " + str(status))}
    ok, note = apply_model(pid, model)
    return 200, {"ok": ok, **({"message": note} if ok else {"error": note})}


SKIP = re.compile(r"embed|guard|safety|reward|parse|rerank|retriev|clip|vila|fuyu|paligemma|neva|kosmos|riva|tts|asr|whisper|"
                  r"image|diffusion|stable|flux|sdxl|translat|moderation|audio|vision|ocr|bge|nv-|-vl|/vl", re.I)


def candidates(pid, models, cap=16):
    """Chat-looking models worth testing: providers list far more than a free account can actually call."""
    ms = [m for m in models if not SKIP.search(m)]
    if pid == "openrouter":
        ms = [m for m in ms if m.endswith(":free")]
    elif pid == "gemini":
        ms = [m for m in ms if "gemini" in m]
    # house models first (they are the ones that tend to be enabled on free tiers)
    ms.sort(key=lambda m: (not m.startswith("nvidia/"), m))
    return ms[:cap]


def do_probe(pid):
    """Which models can THIS key really run? One-token test each, in parallel, bounded in time. Every test is a real
    request that counts against the provider's quota (OpenRouter :free: 50/day per key), so the list is capped per
    provider and the result is cached per (provider, key hash)."""
    key = stored_key(pid) if pid in PROVIDERS else None
    if not key:
        return 200, {"verified": [], "error": tr(MSG["probe_nokey"])}
    ck = (pid, hashlib.sha256(key.encode()).hexdigest())
    hit = _probe_cache.get(ck)
    if hit and hit[0] > time.time():
        return 200, dict(hit[1], cached=True)
    models = list_models(pid, key)[1]
    if pid == "openrouter":
        cands = [m for m in OR_PROBE if m in models] or candidates(pid, models, 2)
    else:
        cands = candidates(pid, models, PROBE_CAP.get(pid, PROBE_CAP_DEFAULT))
    res = run_tests(pid, key, cands)
    ok = sorted(m for m in cands if res.get(m, (False,))[0])
    out = {"verified": ok, "tested": len(cands)}
    _probe_cache[ck] = (time.time() + (PROBE_TTL_OK if ok else PROBE_TTL_EMPTY), out)
    return 200, out


def do_remove(pid, cid):
    with _lock:
        auth = parse_auth_list().get(pid, [])
        tgt = [c for c in auth if c["id"] == cid and c["label"].startswith("web-")]
        if not tgt:
            return 200, {"ok": False, "error": tr(MSG["only_web"])}
        rc, out = hermes("auth", "remove", pid, cid)
        st = load_status()
        st.pop(pid, None)
        save_status(st)
    return 200, {"ok": rc == 0, "message": tr(MSG["removed"]) if rc == 0 else out.strip()[-160:]}


# ---------- telegram ----------
# The Telegram card: what is a list or a marked text is translated; "label" and "link" are the same everywhere.
TG_TEXT = {"label": "Telegram", "link": "https://t.me/BotFather",
    "how": L.mark("Talk to Hermes from Telegram (text, voice, photos). It is your own bot and answers only you."),
    "steps": [L.mark("In Telegram open @BotFather, send /newbot, pick a name and a username ending in “bot”."),
              L.mark("BotFather gives you a token (digits, a colon and letters): copy it."),
              L.mark("Open @userinfobot, tap Start and copy the number after Id."),
              L.mark("Paste both below and tap Validate and save.")],
    "token": L.mark("Bot token"),
    "uid": L.mark("Your Telegram ID (number)"),
    "linktext": L.mark("Open @BotFather ↗"),
    "on": L.mark("connected"),
    "off": L.mark("not connected"),
    "managed": L.mark("The administrator connected Telegram.")}


def _dotenv_read(path):
    out = {}
    try:
        for line in open(path, encoding="utf-8"):
            line = line.rstrip("\n")
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k] = v
    except OSError:
        pass
    return out


def _env_rewrite_unlocked(path, updates):
    """Write PATH's new content to a temporary file and return its name: every other line is kept (comments and blank lines
    too), a None value removes the variable, mode 600. The caller holds the lock. A file that exists but cannot be read
    raises OSError and is never rewritten (a failed read used to rewrite the .env with nothing else in it)."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = []
    out, done = [], set()
    for line in lines:
        k = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if k in updates:
            if k not in done and updates[k] is not None:
                out.append(f"{k}={updates[k]}")
            done.add(k)
            continue
        out.append(line)
    out += [f"{k}={v}" for k, v in updates.items() if k not in done and v is not None]
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + ("\n" if out else ""))
    os.chmod(tmp, 0o600)
    return tmp


def _dotenv_write(path, updates, owner_of=None):
    """Atomic rewrite under an flock on PATH.lock (gateway.py's env_rewrite takes the same lock), keeping every other line.
    Mode 600, and the owner of `owner_of` when given, so a host user can read it. A setgid `owner_of` is a folder shared with a
    host group (S7, ops/stack_nonroot.sh: the agent is not root and the host user reads as a member): then 640. Raises OSError
    (callers report it)."""
    import fcntl
    with open(path + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        tmp = _env_rewrite_unlocked(path, updates)
        if owner_of:
            try:
                st = os.stat(owner_of)
                os.chown(tmp, st.st_uid, st.st_gid)
                if st.st_mode & stat.S_ISGID:
                    os.chmod(tmp, 0o640)
            except OSError as e:
                print(f"keys_server: chown of the telegram handoff failed ({type(e).__name__})", flush=True)
        os.replace(tmp, path)


def tg_base():
    """The Bot API base this stack's Hermes uses: its own Local Bot API server when start_hermes.sh set platforms.telegram.extra.base_url
, else the public API. A bot moved to the local server must never be asked through the cloud again (that logs it back
    into the cloud and the local server stops getting its messages)."""
    try:
        m = re.search(r"base_url:\s*[\"']?(https?://[^\s\"']+/bot)[\"']?", open(os.path.join(HERMES_HOME, "config.yaml")).read())
        if m:
            return m.group(1).rstrip("/")
    except OSError:
        pass
    return "https://api.telegram.org/bot"


def tg_get_me(token):
    """(bot username, None) or (None, reason: 'bad_token' | 'unreachable'). The token is in the URL: never print the URL."""
    try:
        with urllib.request.urlopen(f"{tg_base()}{token}/getMe", timeout=15) as r:
            j = json.loads(r.read())
    except urllib.error.HTTPError as e:
        return None, ("bad_token" if e.code in (401, 404) else "unreachable")
    except (OSError, ValueError):
        return None, "unreachable"
    res = j.get("result") or {}
    return (res.get("username"), None) if j.get("ok") and res.get("is_bot") and res.get("username") else (None, "bad_token")


def tg_managed():
    """True when the compose env carries the token (the administrator's): start_hermes would put it back on every boot."""
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN"))


def tg_card(lang):
    """TG_TEXT in `lang`."""
    card = {k: L.tr(v, lang) for k, v in TG_TEXT.items() if k not in ("label", "link", "steps")}
    return {**card, "label": TG_TEXT["label"], "link": TG_TEXT["link"], "steps": [L.tr(s, lang) for s in TG_TEXT["steps"]]}


def do_telegram(lang=None):
    t = tg_card(lang if lang in LANGS else cur_lang())
    env = _dotenv_read(TG_ENV)
    st = load_status().get("telegram") or {}
    on = bool(env.get("TELEGRAM_BOT_TOKEN"))
    return 200, {"telegram": {**t, "connected": on, "is_managed": tg_managed(),  # "managed" is the translated sentence in TG_TEXT
                              "bot": st.get("bot") if on else None,
                              "uid_last": (env.get("TELEGRAM_ALLOWED_USERS") or "")[-3:] if on else None}}


def _tg_restart_sentence(restarted):
    return tr(MSG["tg_restart"] if restarted else MSG["tg_later"])


def do_telegram_save(token, uid):
    token = token.strip() if isinstance(token, str) else ""
    uid = uid.strip() if isinstance(uid, str) else ""
    if tg_managed():
        return 200, {"ok": False, "error": tr(MSG["tg_managed_err"])}
    if not TG_TOKEN_RE.fullmatch(token):
        return 200, {"ok": False, "error": tr(MSG["tg_token_shape"])}
    if not TG_ID_RE.fullmatch(uid):
        return 200, {"ok": False, "error": tr(MSG["tg_id_shape"])}
    bot, why = tg_get_me(token)
    if not bot:
        return 200, {"ok": False, "error": tr(MSG["tg_bad_token"] if why == "bad_token" else MSG["tg_unreachable"])}
    with _lock:
        try:
            _dotenv_write(TG_ENV, {"TELEGRAM_BOT_TOKEN": token, "TELEGRAM_ALLOWED_USERS": uid})
            _dotenv_write(TG_HANDOFF, {"TELEGRAM_BOT_TOKEN": token, "TELEGRAM_ALLOWED_USERS": uid}, owner_of=os.path.dirname(TG_HANDOFF))
        except OSError as e:
            print(f"keys_server: telegram write failed ({type(e).__name__})", flush=True)
            return 200, {"ok": False, "error": tr(MSG["tg_save_fail"])}
        s = load_status()
        s["telegram"] = {"ok": True, "at": int(time.time()), "bot": bot}
        save_status(s)
    return 200, {"ok": True, "message": tr(MSG["tg_ok"], bot=bot) + _tg_restart_sentence(restart_gateway_if_idle())}


def do_telegram_remove():
    if tg_managed():
        return 200, {"ok": False, "error": tr(MSG["tg_remove_managed"])}
    with _lock:
        try:
            _dotenv_write(TG_ENV, {"TELEGRAM_BOT_TOKEN": None, "TELEGRAM_ALLOWED_USERS": None})
            if os.path.exists(TG_HANDOFF):
                os.remove(TG_HANDOFF)
        except OSError as e:
            print(f"keys_server: telegram remove failed ({type(e).__name__})", flush=True)
            return 200, {"ok": False, "error": tr(MSG["tg_remove_fail"])}
        s = load_status()
        s.pop("telegram", None)
        save_status(s)
    restarted = restart_gateway_if_idle()
    return 200, {"ok": True, "message": tr(MSG["tg_removed"]) + tr(MSG["tg_removed_restart"] if restarted else MSG["tg_removed_later"])}


# ---------- http ----------
def gateway_services(*args, key=None):
    """Optional services (maps, movies...) live in `gateway services`, the one list the bot, /health and this page share
. The key goes on stdin, never in argv (ps would show it)."""
    try:
        p = subprocess.run(["gateway", "services", *args], input=(key or "") + "\n", capture_output=True, text=True, timeout=90)
        return p.returncode, p.stdout.strip() or p.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, tr(MSG["svc_unavailable"], kind=type(e).__name__)


def do_services(lang=None):
    rc, out = gateway_services("--json", lang if lang in LANGS else cur_lang())
    try:
        return 200, {"services": json.loads(out)} if rc == 0 else {"error": out}
    except ValueError:
        return 500, {"error": tr(MSG["svc_bad_answer"])}


def _svc_result(rc, out):
    """`gateway services save|remove ... --json` answers one line of data with a code. The page says the outcome with its own texts
    (service name and the key's last 4 only; never the key); on the Spanish page it shows the gateway's own sentence, which names
    the warning and the expected shape of a value."""
    try:
        r = json.loads(out.strip().splitlines()[-1])
        ok, code = bool(r["ok"]), r["code"]
        if cur_lang() == "es":
            text = r["message"]
        elif code == "saved":
            last4 = f" (\u2026{r['last4']})" if r.get("last4") else ""
            text = " ".join(x for x in (tr(MSG["svc_saved"], label=r["label"], last4=last4), r.get("after"),
                                        tr(MSG["svc_warn"]) if r.get("warn") else "") if x)
        elif code == "removed":
            text = tr(MSG["svc_removed"], label=r["label"]) + (f" {tr(MSG['svc_removed_operator'])}" if r.get("operator") else "")
        elif code == "not_key":
            text = tr(MSG["svc_not_key"])
        elif code == "not_saved":
            text = tr(MSG["svc_not_saved"], why=r["why"])
        else:
            text = r["message"]
    except (ValueError, IndexError, KeyError, TypeError):
        ok, text = rc == 0, out     # not an answer with a code (a usage line, a crash): shown as it is rather than hidden
    return 200, {"ok": ok, ("message" if ok else "error"): text}


def do_service_save(svc, key):
    if not isinstance(svc, str) or not re.fullmatch(r"[a-z]{2,20}", svc) or not isinstance(key, str):
        return 400, {"ok": False, "error": tr(MSG["bad_request"])}
    return _svc_result(*gateway_services("save", svc, cur_lang(), "--json", key=key.strip()))


def do_service_remove(svc):
    if not isinstance(svc, str) or not re.fullmatch(r"[a-z]{2,20}", svc):
        return 400, {"ok": False, "error": tr(MSG["bad_request"])}
    return _svc_result(*gateway_services("remove", svc, cur_lang(), "--json"))


PAGE = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "keys_page.html"), encoding="utf-8").read()
# Every text the page's script shows, by the key it uses. A {field} in it is filled by the script.
PAGE_TEXT = {
    "pageTitle": L.mark("API keys · Hermes"),
    "title": L.mark("Your keys"),
    "subtitle": L.mark("Free, no card. Each one is tested against its service before it is saved."),
    "back": L.mark("← Back to the chat"),
    "howTitle": L.mark("How it works (2 minutes each)"),
    "how1": L.mark("Tap <b>Get the key ↗</b>: the service’s site opens. Create the account and copy the key."),
    "how2": L.mark("Come back to this tab, paste it in the field next to it and tap <b>Validate and save</b>."),
    "how3": L.mark("Done: Hermes uses it right away, nothing to restart."),
    "howNote": L.mark("If Hermes already answers you, these keys make it work better and with your own quota, without depending on the shared one. If it "
                      "does not answer yet, an AI key is needed: Token Harbor, NVIDIA, OpenRouter, Gemini or Hugging Face (Groq, maps and movies alone "
                      "are not enough to chat)."),
    "loading": L.mark("Loading…"),
    "recommended": L.mark("Recommended"),
    "moreProviders": L.mark("More AI providers"),
    "moreNote": L.mark("Optional: each one adds models and quota. One per provider is enough."),
    "servicesTitle": L.mark("Optional services"),
    "servicesNote": L.mark("You do not need them: everything works without them. With your own free key (just an email, no card) Hermes can do more. If none "
                           "interests you, ignore this part."),
    "footer": L.mark("Your key is stored only in your own Hermes instance and does not go through the chat history. Do not share it with anyone. If you "
                     "stop using it, revoke it on the provider’s site."),
    "noConnect": L.mark("I could not connect to Hermes. Check your connection and try again."),
    "sessionExpired": L.mark("Your session expired: reload the page and sign in again."),
    "adminOnly": L.mark("Only the administrator can manage the keys."),
    "asleep": L.mark("Hermes went to sleep: reload the page in a moment."),
    "timeout": L.mark("Hermes took too long to answer. The action may have been done: reload the page and check before repeating it."),
    "badAnswer": L.mark("Hermes did not answer properly (error {n}). Try again in a moment."),
    "noState": L.mark("I could not load the status."),
    "modelInUse": L.mark("Model in use"),
    "modelLine": L.mark("{m}  ·  provider: {p}"),
    "noModel": L.mark("No model is configured yet: add a key below."),
    "withKey": L.mark(" ✔ with a key"),
    "validated": L.mark(" (validated …{x})"),
    "noKey": L.mark(" no key"),
    "inUse": L.mark("in use"),
    "getKey": L.mark("Get the key ↗"),
    "pasteHere": L.mark("Paste your key here"),
    "pasteHint": L.mark("Paste your key here ({h})"),
    "save": L.mark("Validate and save"),
    "validating": L.mark("Validating…"),
    "checking": L.mark("Checking the key and testing a model…"),
    "notSaved": L.mark("It could not be saved."),
    "removeHere": L.mark("Remove the key added here"),
    "confirmRemove": L.mark("Remove this key?"),
    "change": L.mark("Change model"),
    "costOr": L.mark("up to 3 test requests (OpenRouter’s free models share a cap of about 50 per day)"),
    "costOther": L.mark("up to 16 test requests from your quota"),
    "confirmProbe": L.mark("Finding the models your account can use costs {c}. The result is remembered for a few hours. Continue?"),
    "searching": L.mark("Finding the models your account can really use… (it can take up to a minute)"),
    "noneResponded": L.mark("None of the models tried answered with this key. Try again later."),
    "useModel": L.mark("Use this model"),
    "testingModel": L.mark("Testing the model…"),
    "modelFail": L.mark("The model could not be changed."),
    "byAdmin": L.mark(" ✔ set up by the administrator"),
    "withYourKey": L.mark(" ✔ with your key (…{x})"),
    "svcWith": L.mark("With a key: "),
    "svcWithout": L.mark("Without a key: "),
    "svcHow": L.mark("How: "),
    "checkingSvc": L.mark("Checking the key with the service…"),
    "removeMine": L.mark("Remove my key"),
    "confirmSvc": L.mark("Remove this key? The service goes back to working without it."),
    "noServices": L.mark("I could not load the services."),
    "tgSave": L.mark("Validate and save"),
    "tgRm": L.mark("Disconnect Telegram"),
    "tgAsk": L.mark("Disconnect Telegram? The bot stops answering."),
    "error": L.mark("Error."),
}


def page_texts():
    """{language: {key: text}}, the script's dictionary."""
    return {lang: {k: L.tr(v, lang) for k, v in PAGE_TEXT.items()} for lang in LANGS}


def _script_json(value, **how):
    return json.dumps(value, ensure_ascii=False, **how).replace("</", "<\\/")   # nothing in it may end the <script>


def render_page(lang):
    """The page with its texts, its switch and the default language injected (the page lets a choice saved in the browser
    override the default)."""
    lang = lang if lang in LANGS else "en"
    buttons = "".join(f'<button type="button" data-l="{code}" aria-pressed="false">{code}</button>' for code in LANGS)
    return (PAGE.replace("__SERVER_LANG__", lang).replace('<html lang="en">', f'<html lang="{lang}">')
            .replace("__SWITCH__", buttons).replace("__LANGS__", _script_json(list(LANGS))).replace("__I18N__", _script_json(page_texts(), indent=2)))


class Handler(BaseHTTPRequestHandler):
    server_version = "keys/1"

    def log_message(self, fmt, *args):  # never log bodies/paths with data
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'self'")
        self.end_headers()
        self.wfile.write(data)

    def _lang(self):
        """This request's language: ?lang=, else the X-Keys-Lang header the page sends, else the default (see default_lang)."""
        q = re.search(r"(?:^|&)lang=(%s)(?:&|$)" % "|".join(map(re.escape, LANGS)), self.path.partition("?")[2])
        h = (self.headers.get("X-Keys-Lang") or "").strip().lower()
        set_lang(q[1] if q else h, self.headers.get("Accept-Language"))
        return cur_lang()

    def _authed(self):
        role = caller_role(self.headers.get("Cookie"), self.headers.get("Authorization"))
        if role != "admin":
            self._send(403, {"error": tr(MSG["admin_only"])})
            return False
        return True

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        lang = self._lang()
        if path in ("/keys", "/keys/"):
            return self._send(200, render_page(lang).encode(), "text/html") if self._authed() else None
        if path == "/keys/api/status":
            return self._send(200, do_status()) if self._authed() else None
        if path == "/keys/api/services":
            return self._send(*do_services(lang)) if self._authed() else None
        if path == "/keys/api/telegram":
            return self._send(*do_telegram(lang)) if self._authed() else None
        self._send(404, {"error": "not found"})

    def do_POST(self):
        self._lang()
        if self.headers.get("X-Keys") != "1":
            return self._send(400, {"error": "missing X-Keys header"})
        if not self._authed():
            return
        try:
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(min(n, 20000)) or b"{}")
        except Exception:
            return self._send(400, {"error": "bad json"})
        path = self.path.split("?", 1)[0]
        if path == "/keys/api/save":
            return self._send(*do_save(body.get("provider"), body.get("key"), body.get("model"), body.get("activate", True)))
        if path == "/keys/api/use":
            return self._send(*do_use(body.get("provider"), body.get("model") or ""))
        m = re.match(r"^/keys/api/probe/([a-z]+)$", path)
        if m:
            return self._send(*do_probe(m.group(1)))
        if path == "/keys/api/remove":
            return self._send(*do_remove(body.get("provider"), body.get("id") or ""))
        if path == "/keys/api/service_save":
            return self._send(*do_service_save(body.get("service"), body.get("key")))
        if path == "/keys/api/service_remove":
            return self._send(*do_service_remove(body.get("service")))
        if path == "/keys/api/telegram_save":
            return self._send(*do_telegram_save(body.get("token"), body.get("uid")))
        if path == "/keys/api/telegram_remove":
            return self._send(*do_telegram_remove())
        self._send(404, {"error": "not found"})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
