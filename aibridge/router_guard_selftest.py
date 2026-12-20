#!/usr/bin/env python3
"""Selftest of three router.py rules, offline, fakes on 127.0.0.1 only: python3 -I router_guard_selftest.py
  1. MODEL_EXTRA: a turn to nemotron-3.5-super goes with thinking on and reasoning_budget (aux calls, vision and every other model unchanged);
     a refusal of the fields is retried once without them and they stay off for EXTRA_OFF_S; the eval log row carries "rb".
  2. lan (local-first): a home-model answer that is a tool call or claims work goes the 🔒 way with TOOLS_REASON, nothing reaches Hermes;
     plain chat passes unchanged; submarine and aux calls are not probed.
  3. claims_work(): the shared phrase table (the aibridge-jobs work guard uses it too), positives and negatives in es / en / ru."""
import json, os, sys, tempfile, threading, time, urllib.request
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TMP = tempfile.mkdtemp()
for k, v in {"GATEWAY_LOG": "log.jsonl", "GATEWAYS_CONFIG": "gateways.json", "AIBRIDGE_PREFS": "prefs.json", "ROUTER_CONSENT_FILE": "consent.json",
             "ROUTER_EVAL_LOG": "eval.jsonl", "ROUTER_EARLY_SIGNALS": "signals.jsonl", "ROUTER_IDLE_NOTICE": "idle", "ROUTER_LAST_HUMAN": "human",
             "ROUTER_LAST_MODEL_CALL": "call", "ROUTER_LAST_REPLY": "reply", "ROUTER_RELEASE_FILE": "release.txt", "ROUTER_RELEASE_SEEN": "seen",
             "ROUTER_SHARE_FILE": "share.json", "ROUTER_SUGGEST_LOG": "sug.jsonl", "ROUTER_UPDATE_NOTE": "upd.json", "ROUTER_UPDATE_NOTE_STATE": "upds.json",
             "TRABAJOS_DIR": "trabajos", "PAQUETES_STATE": "paq.json", "JOBPUSH_ROOT": "jobfinder", "ROUTER_DB_LOGS": "none.log",
             "ROUTER_TRABAJOS": "no-trabajos", "ROUTER_JOBPUSH": "no-jobpush.py", "HERMES_HOME": "hermes"}.items():
    os.environ[k] = os.path.join(TMP, v)
os.makedirs(os.environ["HERMES_HOME"], exist_ok=True)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import router as r

ES, RU = r.L.data("router_guard_selftest", "es"), r.L.data("router_guard_selftest", "ru")

fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        fails.append(name)


def gw(conf):
    json.dump(conf, open(r.GATEWAYS, "w"))


def log_lines():
    try:
        return [json.loads(x) for x in open(r.LOG) if x.strip()]
    except OSError:
        return []


# ================================================================ 3. claims_work()
POS = {
    "es": ES["claims"],
    "en": ["The video is being rendered, I'll send it once it's ready.", "I'm generating the images now.", "Your pictures are in progress.",
           "I've started the render.", "I've already sent it.", "It has been sent.", "You'll get them in a few minutes.", "I'll send them shortly.",
           "The job is queued.", "I'm sending it now.", "They're queued.", "I have kicked off the job.", "I sent them to you.",
           "The images are being generated.", "I'll share it when it's done.", "Generating your images now!", "I'll generate them now.",
           "I'm generating the 5 images now.", "🎨 I'm generating your images now, I'll send them when they're ready.", "I'll make your pictures now."],
    "ru": RU["claims"],
}
NEG = {
    "es": ES["not_claims"] + [r.consent_prefix("es") + ES["needs_tools_line"]],
    "en": ["If you want, I'll send them.", "When you confirm, I'll send them.", "Would you like me to generate them?", "I can make the images.",
           "I haven't sent it yet.", "Here is the picture.", "The weather is nice.", "Let me know and I'll render it.", "You sent me a photo.",
           "Did you get it?", "The job failed.", "I'm not generating anything.", "It was not sent.", "Do you want them now?", "Hello there.", "I'm making sure the link works.",
           "Your package is on its way.", "Your application is in progress at the company.", "The job application is in progress.",
           "It's in progress at the company.", "Your order is being prepared.", "I'll make the case for both options.",
           "The images aren't being generated.", "If you want, I'll generate them now."],
    "ru": RU["not_claims"],
}
for lang in POS:
    check(f"claims_work {lang}: every claim is found, in its language", [t for t in POS[lang] if r.claims_work(t) != lang], [])
    check(f"claims_work {lang}: offers, questions, negations, quotes, code and the router's own texts are not claims",
          [t for t in NEG[lang] if r.claims_work(t)], [])
check("claims_work: a claim far before the last 4 sentences is not looked at",
      r.claims_work(ES["being_made_then_four"]), None)
check("claims_work: a reply over 2000 characters is not looked at", r.claims_work(ES["long_explanation"] * 120 + ES["being_made"]), None)
check("claims_work: the router's cloud line in front does not hide the model's claim",
      r.claims_work(ES["cloud_line_then_claim"]), "es")
PAST = {"es": ES["sent_claims"],
        "en": ["I've already sent it.", "It has been sent."], "ru": RU["sent_claims"]}
for lang, texts in PAST.items():
    check(f"claims_work {lang}: 'already sent' counts for the probe, not with past=False (the guard)",
          [(r.claims_work(x), r.claims_work(x, past=False)) for x in texts], [(lang, None)] * len(texts))
check("claims_work past=False still sees work under way and promises", [r.claims_work(x, past=False) for x in (POS["es"][0], POS["en"][1], POS["ru"][0])],
      ["es", "en", "ru"])
check("claims_work: nonsense never raises", [r.claims_work(x) for x in (None, 5, "", "   ", b"bytes")], [None] * 5)

# ================================================================ probe helpers (unit)
check("probe_verdict: a work tool", r.probe_verdict(["image_generate"], ""), "tool")
check("probe_verdict: an unnamed call counts as a tool", r.probe_verdict([None], ""), "tool")
check("probe_verdict: bookkeeping tools stay home", r.probe_verdict(["memory", "clarify", "todo_list", "skill_view", "session_search"], "Ok."), None)
check("probe_verdict: a bookkeeping tool with a work claim in the text", r.probe_verdict(["memory"], ES["photos_being_made"]), "claim")
check("probe_verdict: memory plus a work tool", r.probe_verdict(["memory", "terminal"], ""), "tool")
check("probe_verdict: plain chat", r.probe_verdict([], ES["hello_all_good"]), None)
_chunks = [b"data: " + json.dumps({"choices": [{"delta": {"tool_calls": d}}]}).encode() for d in
           ([{"index": 0, "function": {"name": "memory", "arguments": ""}}], [{"index": 0, "function": {"arguments": "{}"}}],
            [{"index": 1, "function": {"name": "web_search"}}])] + [b"data: [DONE]"]
check("stream_tool_names: one name per call index", r.stream_tool_names(_chunks), ["memory", "web_search"])
check("stream_tool_names: a call that never names its tool", r.stream_tool_names([b'data: {"choices": [{"delta": {"tool_calls": [{"index": 0}]}}]}']), [None])
SYS_CRON = {"role": "system", "content": "You are Hermes.\nPlatform: cron\n"}
SYS_TG = {"role": "system", "content": "You are Hermes.\nPlatform: telegram\n"}
for name, msgs, want in (
        ("a person's telegram turn", [SYS_TG, {"role": "user", "content": ES["hello"]}], False),
        ("a person's turn with Hermes's time stamp", [SYS_TG, {"role": "user", "content": ES["stamped_hello"]}], False),
        ("a cron run", [SYS_CRON, {"role": "user", "content": "scan the job boards"}], True),
        ("a delegated subagent", [{"role": "system", "content": "Platform: subagent"}, {"role": "user", "content": "x"}], True),
        ("an idle-time work run", [{"role": "user", "content": r.OCIO_TAG + " started by the waker]\nwork"}], True),
        ("a board task run", [{"role": "user", "content": "[SYSTEM: board task run started by the waker, not a message from the person]\ngo"}], True),
        ("a board task run inside a person's session (last user message)",
         [SYS_TG, {"role": "user", "content": ES["hello"]}, {"role": "assistant", "content": ES["hello"]},
          {"role": "user", "content": "[2026-12-01 10:00:00] [SYSTEM: board task run started by the waker, not a message from the person]\ngo"}], True),
        ("a restart replay note is still the person's turn", [SYS_TG, {"role": "user", "content": ES["restart_note_photos"]}], False)):
    check(f"automated_run: {name}", r.automated_run(msgs), want)

# ================================================================ 1. MODEL_EXTRA (unit)
NV = "https://integrate.api.nvidia.com/v1"
gw({})
SUPER = r.CLOUD[0]
check("the super entry is the one MODEL_EXTRA names", (SUPER[0] in r.MODEL_EXTRA, r.MODEL_EXTRA[SUPER[0]]["host"]), (True, "integrate.api.nvidia.com"))
base = {"model": SUPER[2], "messages": [{"role": "user", "content": ES["hello"]}], "tools": [{"type": "function"}]}
req, rb = r.with_model_extra(SUPER[0], SUPER[1], dict(base), False)
check("a turn to super: reasoning_budget 512 and thinking on", (req.get("reasoning_budget"), req.get("chat_template_kwargs"), rb), (512, {"enable_thinking": True}, 512))
check("the request is a copy: the caller's dict is untouched", "reasoning_budget" in base, False)
check("an aux call to super: unchanged", r.with_model_extra(SUPER[0], SUPER[1], {"messages": []}, True), ({"messages": []}, None))
check("the super name on another host: unchanged", r.with_model_extra(SUPER[0], "https://example.com/v1", dict(base), False), (base, None))
check("the caller's own thinking setting wins", r.with_model_extra(SUPER[0], NV, dict(base, chat_template_kwargs={"enable_thinking": False}), False)[0]["chat_template_kwargs"],
      {"enable_thinking": False})
for conf, want in (({"reasoning_budget": 768}, 768), ({"reasoning_budget": 0}, 0), ({"reasoning_budget": "x"}, 512), ({"reasoning_budget": -5}, 512),
                   ({"reasoning_budget": 99999}, 512), ({"reasoning_budget": True}, 512), ({}, 512)):
    check(f"reasoning_budget from gateways.json {conf}", r.reasoning_budget(conf), want)
gw({"reasoning_budget": 768})
check("gateways.json 768 reaches the request", r.with_model_extra(SUPER[0], NV, dict(base), False)[0].get("reasoning_budget"), 768)
gw({"reasoning_budget": 0})
check("gateways.json 0: no extra at all (provider default)", r.with_model_extra(SUPER[0], NV, dict(base), False), (base, None))
gw({})


class SentBody(r.Handler):
    def __init__(self):
        self.said = []

    def assistant(self, text, stream):
        self.said.append(text)

    def forward(self, url, body, headers, notice, turn=None, **kw):
        self.sent = body
        self.meter = None
        return True


def cloud_body(entry, aux, body):
    """The request cloud() sends to `entry` (the old composition for comparison is computed by the caller)."""
    sv = r.cloud_chain, r.key
    r.cloud_chain, r.key = (lambda session, msgs, aux=False: ("direct", [entry])), (lambda var: "k")
    try:
        h = SentBody()
        h.scrub = type("S", (), {"runs": 0})()
        h.cloud(body, [{"role": "user", "content": ES["hello"]}], r.DIRECT, None, aux, 0)
        return h.sent
    finally:
        r.cloud_chain, r.key = sv


TURN = {"tools": [{"type": "function", "function": {"name": "f"}}], "stream": False}
got = cloud_body(SUPER, False, TURN)
check("cloud(): a turn to super carries both fields", (got.get("reasoning_budget"), got.get("chat_template_kwargs")), (512, {"enable_thinking": True}))
got = cloud_body(SUPER, True, {})
check("cloud(): an aux call to super keeps thinking off and has no budget", (got.get("reasoning_budget"), got.get("chat_template_kwargs")),
      (None, {"enable_thinking": False}))
by_name = {c[0]: c for c in r.CANDIDATES}
for nm in ("NVIDIA nemotron-3-ultra", "Token Harbor deepseek-v4.1-flash", "Gemini flash-lite"):
    e = by_name[nm]
    out = [{"role": "user", "content": ES["hello"]}]
    for aux in (False, True):
        body = {} if aux else TURN
        got = cloud_body(e, aux, body)
        pk = {kk: v for kk, v in body.items() if kk in r.PASS_KEYS}
        old = r.with_provider_prefs(e[1], r.with_output_cap(e[1], r.aux_no_reasoning(e[1], e[2], dict(pk, model=e[2], messages=r.with_reply_note(out, aux)), aux)))
        check(f"cloud(): {nm} ({'aux' if aux else 'turn'}) gets the same request as before", json.dumps(got, sort_keys=True), json.dumps(old, sort_keys=True))


class Pic(SentBody):
    def reply(self, code, obj):
        pass


h = Pic()
sv_key = r.key
r.key = lambda var: "k"
h.vision({"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:,"}}]}], "stream": False}, r.DIRECT, time.time())
r.key = sv_key
check("vision(): super-vl keeps thinking off and gets no budget", (h.sent.get("chat_template_kwargs"), "reasoning_budget" in h.sent),
      ({"enable_thinking": False}, False))
m = r.Meter()
m.rb = 512
m.chunk({"usage": {"completion_tokens": 90, "completion_tokens_details": {"reasoning_tokens": 60}}})
rec = m.record()
check("the meter record carries rb and rtok", (rec.get("rb"), rec.get("rtok")), (512, 60))
check("no rb, no rtok: the record has neither key", sorted(k for k in r.Meter().record() if k in ("rb", "rtok")), [])

# ================================================================ fake upstreams on 127.0.0.1
class Up(BaseHTTPRequestHandler):
    """A scripted model server. server.mode: text | tool | claim | cut | refuse_extra; server.text: the answer text."""
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        srv = self.server
        srv.bodies.append(body)
        if (srv.mode in ("refuse_extra", "refuse_then_busy") and "reasoning_budget" in body) or srv.mode == "refuse_all":
            self.send_response(400); self.send_header("Content-Length", "0"); self.end_headers(); return
        if srv.mode == "refuse_then_busy":
            self.send_response(429); self.send_header("Content-Length", "0"); self.end_headers(); return
        tool = srv.mode == "tool"
        text = srv.text
        if not body.get("stream"):
            msg = {"role": "assistant", "content": srv.tool_text if tool else text}
            if tool:
                msg["tool_calls"] = [{"id": "c1", "type": "function", "function": {"name": srv.tool_name, "arguments": "{\"n\": 5}"}}]
            data = json.dumps({"id": "u", "object": "chat.completion", "model": "u", "choices": [{"index": 0, "message": msg,
                                                                                                 "finish_reason": "tool_calls" if tool else "stop"}],
                               "usage": {"prompt_tokens": 10, "completion_tokens": 5}}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data)))
            self.end_headers(); self.wfile.write(data); return
        self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        steps = ([({"role": "assistant", "content": srv.tool_text}, None)] if tool and srv.tool_text else []) + \
                ([({"role": "assistant", "tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": {"name": srv.tool_name, "arguments": "{\"n\""}}]}, None),
                  ({"tool_calls": [{"index": 0, "function": {"arguments": ": 5}"}}]}, None), ({}, "tool_calls")] if tool else
                 [({"role": "assistant", "content": text[:5]}, None), ({"content": text[5:]}, None), ({}, "stop")])
        raw = b""
        for delta, fin in steps:
            raw += b"data: " + json.dumps({"id": "u", "object": "chat.completion.chunk", "model": "u",
                                           "choices": [{"index": 0, "delta": delta, "finish_reason": fin}]}).encode() + b"\n\n"
        if srv.mode != "cut":
            raw += b"data: [DONE]\n\n"
        srv.raw = raw
        self.wfile.write(raw); self.wfile.flush()


def server(handler, **attrs):
    s = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    s.bodies, s.mode, s.text, s.raw, s.tool_name, s.tool_text = [], "text", ES["hello"], b"", "image_generate", None
    for k, v in attrs.items():
        setattr(s, k, v)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://127.0.0.1:{s.server_address[1]}"


home, HOME = server(Up)
nv, NVF = server(Up, text="CLOUD-ANSWER")
nxt, NXT = server(Up, text="OTHER-ANSWER")
rt = ThreadingHTTPServer(("127.0.0.1", 0), r.Handler)
threading.Thread(target=rt.serve_forever, daemon=True).start()
ROUTER = f"http://127.0.0.1:{rt.server_address[1]}/v1/chat/completions"


def post(msgs, stream=True, tools=True):
    body = {"model": "local-first", "messages": msgs, "stream": stream, **({"tools": [{"type": "function", "function": {"name": "image_generate"}}]} if tools else {})}
    req = urllib.request.Request(ROUTER, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
    if not stream:
        d = json.loads(raw)
        msg = d["choices"][0]["message"]
        return raw, msg.get("content") or "", bool(msg.get("tool_calls"))
    text, tool = "", False
    for ln in raw.split(b"\n"):
        if ln.startswith(b"data: {"):
            for c in json.loads(ln[6:]).get("choices", []):
                d = c.get("delta") or {}
                text += d.get("content") or ""
                tool = tool or bool(d.get("tool_calls"))
    return raw, text, tool


r.key = lambda var: "k"
r.cold_eta = lambda tokens: None
r.gate_hold = lambda url: None
r.prewarm_wait = lambda: None
r.classify = lambda url, model, msgs, u: "local"
r.up = lambda url: True

# ================================================================ 1. MODEL_EXTRA end to end (cloud_direct stack, fake NVIDIA on 127.0.0.1)
gw({"cloud_direct": True})
r.MODEL_EXTRA = {SUPER[0]: {"host": "127.0.0.1", "budget": True}}
chain = [(SUPER[0], NVF, SUPER[2], "NVIDIA_API_KEY"), ("Next model", NXT, "next", "OTHER_KEY")]
r.cloud_chain = lambda session, msgs, aux=False: ("direct", list(chain))
open(r.EVAL_LOG, "w").close()


def turn_rows(n):
    """The eval log's turn rows once there are n of them (the handler writes its row after the answer went out)."""
    for _ in range(60):
        rows = [json.loads(x) for x in open(r.EVAL_LOG) if x.strip()]
        rows = [x for x in rows if not x.get("aux")]
        if len(rows) >= n:
            return rows
        time.sleep(0.05)
    return rows


_, text, _ = post([{"role": "user", "content": ES["weather_today"]}], stream=True)
check("e2e: the fake NVIDIA got both fields", (nv.bodies[-1].get("reasoning_budget"), nv.bodies[-1].get("chat_template_kwargs")), (512, {"enable_thinking": True}))
check("e2e: the answer came back", text, "CLOUD-ANSWER")
check("e2e: the eval log row has rb 512", [x.get("rb") for x in turn_rows(1)][-1:], [512])
nv.mode, n0, x0 = "refuse_extra", len(nv.bodies), len(nxt.bodies)
_, text, _ = post([{"role": "user", "content": ES["another_question"]}], stream=False)
sent = nv.bodies[n0:]
check("e2e: a 400 with the extra: the same model is asked again without it", [("reasoning_budget" in b) for b in sent], [True, False])
check("e2e: no failover to the next model, the answer is the first model's", (len(nxt.bodies) - x0, text), (0, "CLOUD-ANSWER"))
for _ in range(40):                                   # the handler logs it after the answer went out
    if any(x.get("route") == "extra-off" for x in log_lines()):
        break
    time.sleep(0.05)
check("e2e: the refusal is logged", [x.get("provider") for x in log_lines() if x.get("route") == "extra-off"][-1:], [SUPER[0]])
n0 = len(nv.bodies)
post([{"role": "user", "content": ES["third_question"]}], stream=False)
check("e2e: within the hour the next turn goes without the extra, one request", [("reasoning_budget" in b) for b in nv.bodies[n0:]], [False])
check("e2e: a call without the extra has no rb in its row", "rb" in turn_rows(3)[-1], False)
r._extra_off[SUPER[0]] -= r.EXTRA_OFF_S + 1
check("e2e: after EXTRA_OFF_S the extra comes back", r.with_model_extra(SUPER[0], NVF, {"messages": []}, False)[1], 512)
r._extra_off.clear()
nv.mode, n0 = "refuse_all", len(nv.bodies)
post([{"role": "user", "content": ES["fourth_question"]}], stream=False)
check("e2e: refused with and without the extra: the fields are not blamed (no hour off), the next model answers",
      ([("reasoning_budget" in b) for b in nv.bodies[n0:]], SUPER[0] in r._extra_off, nxt.bodies[-1]["messages"][-1]["content"].endswith(ES["fourth_question"])),
      ([True, False], False, True))
r._extra_off.clear()
nv.mode, n0 = "refuse_then_busy", len(nv.bodies)
post([{"role": "user", "content": ES["fifth_question"]}], stream=False)
check("e2e: refused with the extra, then a 429 without it: the fields are not blamed (no hour off), the next model answers",
      ([("reasoning_budget" in b) for b in nv.bodies[n0:]], SUPER[0] in r._extra_off, nxt.bodies[-1]["messages"][-1]["content"].endswith(ES["then_429"])),
      ([True, False], False, True))
nv.mode = "text"
r._extra_off.clear()

# ================================================================ 2. lan: the home model's tool turns go the 🔒 way
gw({})
r.local_host = lambda: (HOME, "m")
r.cloud_chain = lambda session, msgs, aux=False: ("direct", [("Fake cloud", NVF, "cloud-m", "FAKE_KEY")])
r.MODEL_EXTRA = {}


def turn(said, history=(), stream=True, tools=True):
    msgs = list(history) + [{"role": "user", "content": said}]
    raw, text, tool = post(msgs, stream=stream, tools=tools)
    return msgs, raw, text, tool


def lan_logs(k=None):
    return [x.get("k") for x in log_lines() if x.get("route") == "lan-tools"]


for stream in (True, False):
    home.mode, c0, l0 = "tool", len(nv.bodies), len(lan_logs())
    _, raw, text, tool = turn(ES["five_cat_photos"] + f"{'stream' if stream else 'whole'})", stream=stream)
    check(f"lan ({'stream' if stream else 'whole'}): a local tool call never reaches Hermes", (tool, b"image_generate" in raw), (False, False))
    check(f"lan ({'stream' if stream else 'whole'}): the person gets the 🔒 question with the tools reason",
          (text.startswith(r.consent_prefix("es")), r.say(r.TOOLS_REASON, "es") in text), (True, True))
    check(f"lan ({'stream' if stream else 'whole'}): the cloud was not called, the log says lan-tools k=tool", (len(nv.bodies) - c0, lan_logs()[l0:]), (0, ["tool"]))

home.mode, home.text = "text", ES["home_answer"]
if os.path.exists(r.LAST_REPLY):
    os.remove(r.LAST_REPLY)
r._epoch_at.clear()
_, raw, text, tool = turn(ES["how_are_you"])
check("lan: plain chat comes back byte for byte as the home model sent it", raw, home.raw)
check("lan: plain chat: no question, the text unchanged", text, ES["home_answer"])
for _ in range(40):                                   # written after the answer went out
    if os.path.exists(r.LAST_REPLY):
        break
    time.sleep(0.05)
check("lan: plain chat touches .last_reply", os.path.exists(r.LAST_REPLY), True)
_, raw, text, _ = turn(ES["hello_again"], stream=False)
check("lan: plain chat, not streamed: unchanged", text, ES["home_answer"])

home.mode, home.text, l0 = "text", ES["claim_answer"], len(lan_logs())
_, raw, text, _ = turn(ES["make_five"])
check("lan: a home answer that claims work is a tools turn too (k=claim)", (text.startswith(r.consent_prefix("es")), lan_logs()[l0:]), (True, ["claim"]))
check("lan: the claim never reaches the person", ES["being_made_part"] in text, False)

home.mode, home.text = "text", RU["claim_answer"]
_, raw, text, _ = turn(RU["make_five"])
check("lan: Russian: the question in Russian with the tools reason", (text.startswith(r.consent_prefix("ru")), RU["needs_tools"] in text), (True, True))

# "yes, always": the next tools turn goes straight to the cloud with the ☁️ line, and the rest of that turn stays there
home.mode = "tool"
q = ES["dollar_price"]
msgs, _, text, _ = turn(q)
check("lan always: first the 🔒 question", text.startswith(r.consent_prefix("es")), True)
c0 = len(nv.bodies)
msgs = msgs + [{"role": "assistant", "content": text}]
msgs, _, text, _ = turn(ES["yes_always"], msgs)
check("lan always: the yes sends the turn to the cloud, with the original question", (text.endswith("CLOUD-ANSWER"), q in json.dumps(nv.bodies[-1]["messages"], ensure_ascii=False)),
      (True, True))
msgs = msgs + [{"role": "assistant", "content": text}]
h0, c0 = len(home.bodies), len(nv.bodies)
msgs, _, text, _ = turn(ES["weather_tomorrow"], msgs)
check("lan always: a new tools turn: home asked once, then the cloud with tools, the ☁️ line in front",
      (len(home.bodies) - h0, len(nv.bodies) - c0, bool(nv.bodies[-1].get("tools")), text.startswith(ES["answered_by_fake"] + r.say(r.TOOLS_REASON, "es"))),
      (1, 1, True, True))
h0 = len(home.bodies)
raw, text, _ = post(msgs + [{"role": "assistant", "content": None, "tool_calls": [{"id": "c9", "type": "function", "function": {"name": "web_search", "arguments": "{}"}}]},
                               {"role": "tool", "tool_call_id": "c9", "content": ES["sun"]}])
check("lan always: the next call of the same turn goes straight to the cloud", (len(home.bodies) - h0, text), (0, "CLOUD-ANSWER"))

# a "no" to the cloud: the home model gets the question, needs tools, and the note says so (the PC is fine)
home.mode = "tool"
q = ES["download_video"]
msgs, _, text, _ = turn(q)
msgs = msgs + [{"role": "assistant", "content": text}]
msgs, _, text, _ = turn("no", msgs)
check("lan no: the note starts with the declined prefix and names the tools, not the PC",
      (text.startswith(r.declined_prefix("es")), r.say(r.TOOLS_REASON, "es") in text, ES["when_pc_answers"] in text), (True, True, False))
c0 = len(nv.bodies)
msgs = msgs + [{"role": "assistant", "content": text}]
_, _, text, _ = turn(ES["yes"], msgs)
check("lan no: a later yes to the note sends the turn", (len(nv.bodies) - c0, text.endswith("CLOUD-ANSWER")), (1, True))

# Hermes asks again in the same turn (same key): every local call of the turn is probed
home.mode, home.text = "text", "Ok, entendido."
msgs, _, text, _ = turn(ES["note_doctor"])
check("lan same turn: the first answer is plain chat", text, "Ok, entendido.")
home.mode = "tool"
_, text, tool = post(msgs)
check("lan same turn: the second call of that turn is a tool call: still the 🔒 question", (tool, text.startswith(r.consent_prefix("es"))), (False, True))

# the stream is cut before [DONE] while probing: nothing was sent, the usual failure question
home.mode, home.text = "cut", ES["half_answer"]
_, _, text, _ = turn(ES["short_joke"])
check("lan cut: a stream cut before [DONE] is a local failure (the 🔒 question), nothing half sent",
      (text.startswith(r.consent_prefix("es")), ES["local_failed_cut"] in text, ES["half_answer"] in text), (True, True, False))

# not probed: Hermes's own calls (no tools)
home.mode, home.text = "text", ES["titles_being_made"]
_, raw, text, _ = turn(ES["title_this_chat"], tools=False)
check("lan aux: Hermes's own call is passed through unprobed", (raw, text), (home.raw, ES["titles_being_made"]))

# bookkeeping tools stay home; with a work claim in the text, or next to a work tool, they do not
for stream in (True, False):
    home.mode, home.tool_name, home.tool_text, c0 = "tool", "memory", None, len(nv.bodies)
    _, raw, text, tool = turn(ES["remember_my_name"] + f"{'stream' if stream else 'whole'})", stream=stream)
    check(f"lan ({'stream' if stream else 'whole'}): a memory call passes through to Hermes, no question, no cloud",
          (tool, text.startswith(r.consent_prefix("es")), len(nv.bodies) - c0), (True, False, 0))
home.tool_text = ES["noted_and_claim"]
_, raw, text, tool = turn(ES["note_and_photos"])
check("lan: a memory call whose text claims work: the 🔒 question", (tool, text.startswith(r.consent_prefix("es"))), (False, True))
home.tool_name, home.tool_text = "image_generate", None

# not probed: runs no person answers (cron, idle-time work, board tasks): they keep the home model's tools, nothing goes to the cloud
home.mode = "tool"
for name, msgs in (("cron", [{"role": "system", "content": "You are Hermes.\nPlatform: cron\n"}, {"role": "user", "content": ES["search_offers"]}]),
                   ("ocio", [{"role": "user", "content": "[SYSTEM: idle-time work run started by the waker, not a message from the person]\nwork with your tools"}]),
                   ("board", [{"role": "user", "content": "[SYSTEM: board task run started by the waker, not a message from the person]\nYou have new tasks."}])):
    for stream in (True, False):
        c0, l0 = len(nv.bodies), len(lan_logs())
        raw, text, tool = post(msgs, stream=stream)
        check(f"lan {name} ({'stream' if stream else 'whole'}): the home tool call reaches Hermes, no 🔒 question, no cloud, no lan-tools log",
              (tool, text.startswith(r.consent_prefix("es")), len(nv.bodies) - c0, lan_logs()[l0:]), (True, False, 0, []))

# not probed: submarine mode keeps the home model's tools
gw({"local_only": True})
home.mode, c0 = "tool", len(nv.bodies)
_, raw, text, tool = turn(ES["photos_submarine"])
check("submarine: a local tool call passes through to Hermes, no cloud", (tool, len(nv.bodies) - c0), (True, 0))
gw({})

check("lan: the TOOLS_REASON has its Russian phrase", r.say(r.TOOLS_REASON, "ru") != str(r.TOOLS_REASON), True)
for s in (home, nv, nxt, rt):
    s.shutdown()
print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("router_guard_selftest: all ok")
