#!/usr/bin/env python3
"""Selftest of router.py's "local_last", offline, fakes on 127.0.0.1 only: python3 -I router_local_last_selftest.py
A cloud_direct stack with "local_last": true keeps its cloud order; only when every cloud entry is unusable for a call does the home model
answer, woken through the gate like lan's, with the ⚓ notice in front and only plain chat allowed (a tool turn gets the wait text).
  1. the flag off (absent, false, or not true): byte-identical answers, the home model never called;
  2. the cloud answers: the cloud's answer, untouched, no home call;
  3. every cloud entry fails: the home model answers with the notice (es / ru), one "local-last" log line, the rest of the turn at home;
  4. every cloud entry cooling (the avoid list): the cloud is not called at all, except once per LOCAL_LAST_RECHECK_S;
  5. the home model asleep: the gate wake path (local_host -> gate_hold) is used;
  6. local_only wins over cloud_direct + local_last (submarine mode);
  7. a tool turn (or a work claim) at home: the wait text, no tool call reaches Hermes;
  8. not taken home: subagents, cron, Hermes's own calls with the home model down; the home model failing too: the usual ⚠️ text."""
import json, os, sys, tempfile, threading, time, urllib.error, urllib.request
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
             "ROUTER_TRABAJOS": "no-trabajos", "ROUTER_JOBPUSH": "no-jobpush.py", "HERMES_HOME": "hermes", "FEATURE_STATUS": "features.json",
             "ROUTER_EXPLORE_STATE": "explore.json", "ROUTER_SPREAD_STATE": "spread.json", "ROUTER_LIMITS_STATE": "limits.json"}.items():
    os.environ[k] = os.path.join(TMP, v)
os.makedirs(os.environ["HERMES_HOME"], exist_ok=True)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import router as r

ES, RU = r.L.data("router_local_last_selftest", "es"), r.L.data("router_local_last_selftest", "ru")

fails, n = [], 0


def check(name, got, want):
    global n
    n += 1
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        fails.append(name)


def log_lines():
    try:
        return [json.loads(x) for x in open(r.LOG) if x.strip()]
    except OSError:
        return []


def ll_logs(since):
    for _ in range(40):                                  # some lines are written after the answer went out
        got = [x for x in log_lines()[since:] if x.get("route") == "local-last"]
        if got:
            return got
        time.sleep(0.05)
    return []


# ================================================================ unit: the flag and the pre-check
for conf, want in (({}, False), ({"local_last": True}, False), ({"cloud_direct": True}, False), ({"cloud_direct": True, "local_last": True}, True),
                   ({"cloud_direct": True, "local_last": "yes"}, False), ({"cloud_direct": True, "local_last": 1}, False),
                   ({"cloud_direct": True, "local_last": True, "local_only": True}, False)):
    check(f"local_last({conf})", r.local_last(conf), want)
check("each notice is matched by the strip pattern, the wait texts are not",
      ([bool(r.LOCAL_LAST_LINE.fullmatch(r.home_notice(c) + "\n\n")) for c in ("es", "ru", "en")],
       [bool(r.LOCAL_LAST_LINE.match(r.home_wait(c))) for c in ("es", "ru", "en")]), ([True] * 3, [False] * 3))
check("es: the notice and the wait text", [r.home_notice("es"), r.home_wait("es")], ES["notice_and_wait"])
check("ru: the notice and the wait text", [r.home_notice("ru"), r.home_wait("ru")], RU["notice_and_wait"])
hist = [{"role": "assistant", "content": r.home_notice("es") + "\n\n" + ES["all_good"]},
        {"role": "assistant", "content": r.home_wait("ru")},
        {"role": "assistant", "content": [{"type": "text", "text": r.home_notice("ru") + "\n\n" + RU["privet"]}]},
        {"role": "assistant", "content": ES["submarine_line"]},
        {"role": "user", "content": r.home_notice("es") + "\n\n" + ES["copied_it"]}]
got = r.strip_notices(hist)
check("strip_notices: the notice goes from earlier replies (text and parts); the wait text, other ⚓ lines and user text stay",
      [got[0]["content"], got[1]["content"], got[2]["content"][0]["text"], got[3]["content"], got[4]["content"]],
      [ES["all_good"], r.home_wait("ru"), RU["privet"], hist[3]["content"], hist[4]["content"]])
plain = [{"role": "assistant", "content": ES["other_anchor_line"]}, {"role": "user", "content": ES["hello"]}]
check("strip_notices: a history without the notice is returned equal (flag off: nothing changes)", r.strip_notices(plain), plain)

# ================================================================ fake upstreams on 127.0.0.1
class Up(BaseHTTPRequestHandler):
    """A scripted model server. server.mode: text | tool | refuse (HTTP 400) | busy (HTTP 500)."""
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        srv = self.server
        srv.bodies.append(body)
        if srv.mode in ("refuse", "busy"):
            self.send_response(400 if srv.mode == "refuse" else 500); self.send_header("Content-Length", "0"); self.end_headers(); return
        tool = srv.mode == "tool"
        if not body.get("stream"):
            msg = {"role": "assistant", "content": None if tool else srv.text}
            if tool:
                msg["tool_calls"] = [{"id": "c1", "type": "function", "function": {"name": srv.tool_name, "arguments": "{\"n\": 5}"}}]
            data = json.dumps({"id": "u", "object": "chat.completion", "model": "u", "choices": [{"index": 0, "message": msg,
                                                                                                 "finish_reason": "tool_calls" if tool else "stop"}],
                               "usage": {"prompt_tokens": 10, "completion_tokens": 5}}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data)))
            self.end_headers(); self.wfile.write(data); return
        self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        steps = ([({"role": "assistant", "tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": {"name": srv.tool_name, "arguments": "{}"}}]}, None),
                  ({}, "tool_calls")] if tool else
                 [({"role": "assistant", "content": srv.text[:5]}, None), ({"content": srv.text[5:]}, None), ({}, "stop")])
        raw = b""
        for delta, fin in steps:
            raw += b"data: " + json.dumps({"id": "u", "object": "chat.completion.chunk", "model": "u",
                                           "choices": [{"index": 0, "delta": delta, "finish_reason": fin}]}).encode() + b"\n\n"
        raw += b"data: [DONE]\n\n"
        srv.raw = raw
        self.wfile.write(raw); self.wfile.flush()


def server(**attrs):
    s = ThreadingHTTPServer(("127.0.0.1", 0), Up)
    s.bodies, s.mode, s.text, s.raw, s.tool_name = [], "text", "hello", b"", "image_generate"
    for k, v in attrs.items():
        setattr(s, k, v)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://127.0.0.1:{s.server_address[1]}"


home, HOME = server(text="HOME-ANSWER")
nv, NVF = server(text="CLOUD-ANSWER")
nxt, NXT = server(text="OTHER-ANSWER")
rt = ThreadingHTTPServer(("127.0.0.1", 0), r.Handler)
threading.Thread(target=rt.serve_forever, daemon=True).start()
ROUTER = f"http://127.0.0.1:{rt.server_address[1]}"

r.key = lambda var: "k"
r.MODEL_EXTRA = {}
r.prewarm_wait = lambda: None
r.cloud_chain = lambda session, msgs, aux=False: ("best", [("Fake cloud", NVF, "cloud-m", "FAKE_KEY"), ("Next cloud", NXT, "next-m", "OTHER_KEY")])
woken, holds, released = [True], [], []
r.up = lambda url: url != HOME or woken[0]
r.host_off = lambda url: False


def fake_hold(url):
    holds.append(url)
    woken[0] = True
    return ("gate", "lease")


r.gate_hold = fake_hold
r.gate_release = lambda hold: released.append(hold) if hold else None
SYS_TG = {"role": "system", "content": "You are Hermes.\nPlatform: telegram\n"}
TOOLS = [{"type": "function", "function": {"name": "image_generate"}}]


def gw(conf):
    json.dump(dict({"llm": [{"url": HOME, "model": "home-m", "name": "gpu-a"}], "lang": "es"}, **conf), open(r.GATEWAYS, "w"))   # a Spanish stack


def post(msgs, stream=True, tools=True, model="local-first", code_ok=True):
    body = {"model": model, "messages": msgs, "stream": stream, **({"tools": TOOLS} if tools else {})}
    req = urllib.request.Request(ROUTER + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw, code = resp.read(), resp.status
    except urllib.error.HTTPError as e:
        raw, code = e.read(), e.code
    if code != 200:
        return raw, "", False, code
    if not stream:
        d = json.loads(raw)
        msg = d["choices"][0]["message"]
        return raw, msg.get("content") or "", bool(msg.get("tool_calls")), code
    text, tool = "", False
    for ln in raw.split(b"\n"):
        if ln.startswith(b"data: {"):
            for c in json.loads(ln[6:]).get("choices", []):
                d = c.get("delta") or {}
                text += d.get("content") or ""
                tool = tool or bool(d.get("tool_calls"))
    return raw, text, tool, code


_seq = [0]


def turn(said, stream=True, tools=True, system=SYS_TG):
    _seq[0] += 1                                       # every turn is a new message: its own turn key
    msgs = ([system] if system else []) + [{"role": "user", "content": f"{said} (#{_seq[0]})"}]
    raw, text, tool, code = post(msgs, stream=stream, tools=tools)
    return msgs, raw, text, tool


def counts():
    return len(home.bodies), len(nv.bodies), len(nxt.bodies)


def delta(c0):
    return tuple(a - b for a, b in zip(counts(), c0))


def strip_ids(raw):
    """A router-made answer carries the second it was made: compare the rest."""
    try:
        d = json.loads(raw)
        d.pop("created", None)
        return d
    except ValueError:
        return raw


# ================================================================ 1. flag off: byte-identical, home never called
nv.mode = nxt.mode = "refuse"
outs = {}
for label, conf in (("absent", {"cloud_direct": True}), ("false", {"cloud_direct": True, "local_last": False}),
                    ("not true", {"cloud_direct": True, "local_last": "yes"})):
    gw(conf)
    for stream in (False,):
        c0 = counts()
        msgs = [SYS_TG, {"role": "user", "content": ES["same_question"]}]
        raw, text, tool, code = post(msgs, stream=stream)
        outs[label] = strip_ids(raw)
        check(f"flag {label}: every cloud fails: home never called, both clouds tried once", delta(c0), (0, 1, 1))
        check(f"flag {label}: the usual ⚠️ text, no ⚓", (text.startswith(ES["no_model_head"]), "⚓" in text), (True, False))
check("flag off: the three answers are the same bytes (apart from the second they were made)",
      (outs["absent"] == outs["false"], outs["absent"] == outs["not true"]), (True, True))
nv.mode = nxt.mode = "text"
gw({"cloud_direct": True})
c0 = counts()
_, raw_off, text, _ = turn(ES["tell_me"])
check("flag off, cloud ok: the cloud's stream passes straight through", (raw_off, delta(c0)), (nv.raw, (0, 1, 0)))

# ================================================================ 2. flag on, the cloud answers: untouched
gw({"cloud_direct": True, "local_last": True})
for stream in (True, False):
    c0, l0 = counts(), len(log_lines())
    _, raw, text, tool = turn(ES["tell_me_cloud_up"], stream=stream)
    check(f"flag on, cloud ok ({'stream' if stream else 'whole'}): the cloud answers, home not called, no ⚓, no local-last line",
          (text, delta(c0), [x for x in log_lines()[l0:] if x.get("route") == "local-last"]), ("CLOUD-ANSWER", (0, 1, 0), []))
c0 = counts()
_, raw, _, _ = turn(ES["and_another"])
check("flag on, cloud ok (stream): the same bytes as the cloud sent", raw, nv.raw)

# ================================================================ 3. every cloud entry fails: home with the notice
nv.mode = nxt.mode = "refuse"
for stream in (True, False):
    c0, l0 = counts(), len(log_lines())
    _, raw, text, tool = turn(ES["how_are_you"], stream=stream)
    check(f"cloud down ({'stream' if stream else 'whole'}): both clouds tried, then the home model once",
          delta(c0), (1, 1, 1))
    check(f"cloud down ({'stream' if stream else 'whole'}): the answer starts with the Spanish notice, then the home text",
          text, r.home_notice("es") + "\n\nHOME-ANSWER")
    lines = ll_logs(l0)
    check(f"cloud down ({'stream' if stream else 'whole'}): one local-last line, reason home, the failures listed",
          [(x.get("reason"), len(x.get("failed") or [])) for x in lines], [("home", 2)])
check("cloud down: the home request carries the tools (probed, like lan) and the home model's name",
      (bool(home.bodies[-1].get("tools")), home.bodies[-1].get("model")), (True, "home-m"))
c0 = counts()
msgs = [SYS_TG, {"role": "user", "content": RU["tagged_how_are_you"]}]
_, text, _, _ = post(msgs)
check("cloud down, Russian: the notice in Russian", text.startswith(r.home_notice("ru")), True)

# the rest of a turn goes straight home: a bookkeeping tool call (memory) first, then the same turn's next call
home.mode, home.tool_name = "tool", "memory"
msgs, raw, text, tool = turn(ES["remember_name"])
check("cloud down: a memory call (HOME_TOOLS) passes through to Hermes, no notice on a tool call", (tool, "⚓" in text), (True, False))
home.mode, home.tool_name = "text", "image_generate"
c0 = counts()
follow = msgs + [{"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "memory", "arguments": "{}"}}]},
                 {"role": "tool", "tool_call_id": "c1", "content": "saved"}]
_, text, _, _ = post(follow)
check("cloud down: the same turn's next call goes straight home (no cloud walk), the notice on its final answer",
      (delta(c0), text), ((1, 0, 0), r.home_notice("es") + "\n\nHOME-ANSWER"))

# ================================================================ 7. a tool turn at home: the wait text, nothing reaches Hermes
for stream in (True, False):
    home.mode, l0 = "tool", len(log_lines())
    _, raw, text, tool = turn(ES["five_cat_photos"], stream=stream)
    check(f"home tool turn ({'stream' if stream else 'whole'}): no tool call reaches Hermes, the wait text instead",
          (tool, b"image_generate" in raw, text), (False, False, r.home_wait("es")))
    check(f"home tool turn ({'stream' if stream else 'whole'}): logged needs-tools k=tool, not queued",
          [(x.get("reason"), x.get("k"), x.get("queued")) for x in ll_logs(l0)], [("needs-tools", "tool", False)])
home.mode, home.text, l0 = "text", ES["claim_answer"], len(log_lines())
_, _, text, _ = turn(ES["make_five"])
check("home work claim: the wait text, the claim never reaches the person", (text, [x.get("k") for x in ll_logs(l0)]), (r.home_wait("es"), ["claim"]))
home.mode, home.text = "tool", "HOME-ANSWER"
msgs = [SYS_TG, {"role": "user", "content": RU["tagged_make_five"]}]
_, text, _, _ = post(msgs)
check("home tool turn, Russian: the wait text in Russian", text, r.home_wait("ru"))
home.mode = "text"

# ================================================================ 4. every cloud entry cooling: the cloud is not called
nv.mode = nxt.mode = "text"
json.dump({"avoid": [{"host": "127.0.0.1", "until": time.time() + 3600}]}, open(r.PROVIDER_STATUS, "w"))
r._local_last_try[0] = time.time()
c0 = counts()
_, _, text, _ = turn(ES["hello_avoid_list"])
check("all cooling (avoid list): the cloud is not called, home answers with the notice", (delta(c0), text.startswith(r.home_notice("es"))), ((1, 0, 0), True))
r._local_last_try[0] = time.time() - r.LOCAL_LAST_RECHECK_S - 1
c0 = counts()
_, _, text, _ = turn(ES["try_cloud_sometimes"])
check("all cooling, recheck due: the chain is walked once (the cloud is back, it answers)", (delta(c0), text), ((0, 1, 0), "CLOUD-ANSWER"))
c0 = counts()
_, _, text, _ = turn(ES["another_right_away"])
check("all cooling, the recheck answered: the next call walks the cloud again (an answer beats the avoid list), not home",
      (delta(c0), text), ((0, 1, 0), "CLOUD-ANSWER"))
nv.mode = nxt.mode = "refuse"
r._local_last_try[0] = time.time() - r.LOCAL_LAST_RECHECK_S - 1
c0 = counts()
_, _, text, _ = turn(ES["cloud_fails_again"])
check("all cooling, recheck due and the cloud fails: walked once, then home", (delta(c0)[0], sum(delta(c0)[1:]) >= 1, text.startswith(r.home_notice("es"))),
      (1, True, True))
nv.mode = nxt.mode = "text"
c0 = counts()
_, _, text, _ = turn(ES["another_right_away"])
check("all cooling, recheck just failed: home again, the cloud not called", (delta(c0), text.startswith(r.home_notice("es"))), ((1, 0, 0), True))
os.remove(r.PROVIDER_STATUS)
sv = r.key
r.key = lambda var: ""
c0 = counts()
_, _, text, _ = turn(ES["no_keys"])
check("no key at all: home answers, the notice plus the key line", (delta(c0), text.startswith(r.home_notice("es") + "\n🔑")), ((1, 0, 0), True))
r.key = sv

# ================================================================ 5. the home model asleep: the gate wake path
nv.mode = nxt.mode = "refuse"
woken[0], h0, rel0 = False, len(holds), len(released)
_, _, text, _ = turn(ES["are_you_there"])
check("home asleep: local_host woke it through the gate, the call took (and gave back) its own lease",
      (len(holds) - h0 >= 2, len(released) - rel0 >= 1, text.startswith(r.home_notice("es")), text.endswith("HOME-ANSWER")), (True, True, True, True))
woken[0] = True

# ================================================================ 6. local_only wins
gw({"cloud_direct": True, "local_last": True, "local_only": True})
home.mode, c0 = "tool", counts()
_, _, text, tool = turn(ES["photos_submarine"])
check("local_only wins: submarine mode, the home tool call passes through, no cloud, no notice", (tool, delta(c0), ES["home_mode_head"] in text), (True, (1, 0, 0), False))
home.mode = "text"
gw({"cloud_direct": True, "local_last": True})

# ================================================================ 8. not taken home
c0, l0 = counts(), len(log_lines())
_, _, text, _ = turn(ES["search_something"], system={"role": "system", "content": "You are Hermes.\nPlatform: subagent\n"})
check("subagent: never home, the usual failure text", (delta(c0), text.startswith("⚠️"), [x.get("reason") for x in ll_logs(l0)]), ((0, 1, 1), True, ["subagent"]))
c0, l0 = counts(), len(log_lines())
_, _, text, _ = turn(ES["search_offers"], system={"role": "system", "content": "You are Hermes.\nPlatform: cron\n"})
check("cron: the GPU host is not woken, the usual failure text", (delta(c0), text.startswith("⚠️"), [x.get("reason") for x in ll_logs(l0)]), ((0, 1, 1), True, ["automated"]))
c0 = counts()
raw, text, _, code = post([{"role": "user", "content": ES["title_chat"]}], tools=False, stream=False)
check("aux with the home model up: answered at home, no notice", (delta(c0), text), ((1, 1, 1), "HOME-ANSWER"))
ll_logs(len(log_lines()) - 1)                          # the aux answer's own line is written after it went out: wait for it first
woken[0], h0, l0 = False, len(holds), len(log_lines())
c0 = counts()
raw, text, _, code = post([{"role": "user", "content": ES["title_other_chat"]}], tools=False, stream=False)
check("aux with the home model asleep: no wake (no gate call), the usual 503", (delta(c0), len(holds) - h0, code, [x.get("reason") for x in ll_logs(l0)]),
      ((0, 1, 1), 0, 503, ["aux-asleep"]))
woken[0] = True
home.mode, l0 = "busy", len(log_lines())
_, _, text, _ = turn(ES["hello_again"])
check("home fails too: the usual ⚠️ text naming the home model; logged home-failed",
      (text.startswith(ES["no_model_head"]), ES["home_failed_500"] in text, [x.get("reason") for x in ll_logs(l0)]), (True, True, ["home-failed"]))
home.mode = "text"

# ================================================================ /router/state
with urllib.request.urlopen(ROUTER + "/router/state", timeout=5) as resp:
    st = json.load(resp)
gw({"cloud_direct": True})
with urllib.request.urlopen(ROUTER + "/router/state", timeout=5) as resp:
    st_off = json.load(resp)
check("/router/state: local_last shown only when on", (st.get("local_last"), "local_last" in st_off), (True, False))

for s in (home, nv, nxt, rt):
    s.shutdown()
print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print(f"router_local_last_selftest: all ok ({n} checks)")
