#!/usr/bin/env python3
"""Integration smoke test of the router as shipped in the image: idle note, release notice, subagent, streaming,
the "no" to the cloud, /btw, cloud_direct, local_only (submarine mode) and a hung cloud model.

Runs in a throwaway container, so it touches no person's data and needs no model or key (the home model is a fake):

  ssh <vm> "docker run --rm -i --entrypoint python3 aibridge-hermes-agent:latest -" < router_smoke.py

Exit 0 and "router_smoke: all ok" when every check passes. Stdlib only.
"""
import json, os, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmp = tempfile.mkdtemp()
STUB = os.path.join(tmp, "opinion-stub.sh")
open(STUB, "w").write("#!/bin/sh\necho \"OPINION:$*\"\n")
os.chmod(STUB, 0o755)
LLM, ROUTER, CLOUD = 18700, 18650, 18701
os.environ.update(
    ROUTER_LONG_TURN_CALLS="4", ROUTER_EARLY_SIGNALS=f"{tmp}/signals.jsonl", ROUTER_OPINION=STUB, ROUTER_PORT=str(ROUTER), GATEWAYS_CONFIG=f"{tmp}/gateways.json", GATEWAY_LOG=f"{tmp}/log.jsonl",
    ROUTER_CONSENT_FILE=f"{tmp}/consent.json", ROUTER_RELEASE_FILE=f"{tmp}/release.txt",
    ROUTER_RELEASE_SEEN=f"{tmp}/seen", HERMES_HOME=tmp, ROUTER_IDLE_ASK_HOURS="5", AIBRIDGE_PREFS=f"{tmp}/prefs.json")
json.dump({"llm": [{"name": "fake", "url": f"http://127.0.0.1:{LLM}"}]}, open(f"{tmp}/gateways.json", "w"))

seen = []                                                  # the messages the fake home model received (not the classifier)


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(503 if getattr(self.server, "down", False) else 200); self.send_header("Content-Length", "2")
        self.end_headers(); self.wfile.write(b"ok")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        time.sleep(getattr(self.server, "hang", 0))
        if getattr(self.server, "down", False) or getattr(self.server, "limit", False):
            self.send_response(429 if getattr(self.server, "limit", False) else 503)
            self.send_header("Content-Length", "0"); self.end_headers(); return
        text = "LOCAL" if body.get("max_tokens") == 4 else getattr(self.server, "answer", "LOCAL-ANSWER")
        if text != "LOCAL":
            seen.append(body["messages"])
        if body.get("stream"):
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
            for _ in range(int(getattr(self.server, "dribble", 0) / 0.2)):   # a proxy that queues the request sends keepalives meanwhile
                try:
                    self.wfile.write(b"\n: keepalive\n\n"); self.wfile.flush()
                except OSError:
                    return
                time.sleep(0.2)
            args = getattr(self.server, "tool_args", None)    # a streamed tool call, its arguments in two pieces
            steps = ([({"role": "assistant", "tool_calls": [{"index": 0, "id": "c1", "type": "function",
                                                              "function": {"name": "x", "arguments": args[:3]}}]}, None),
                      ({"tool_calls": [{"index": 0, "function": {"arguments": args[3:]}}]}, None), ({}, "tool_calls")]
                     if args is not None else [({"role": "assistant", "content": text}, None), ({}, "stop")])
            for delta, fin in steps:
                self.wfile.write(b"data: " + json.dumps({"id": "f", "object": "chat.completion.chunk", "model": "fake",
                                 "choices": [{"index": 0, "delta": delta, "finish_reason": fin}]}).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")
        else:
            data = json.dumps({"id": "f", "object": "chat.completion", "model": "fake", "choices": [
                {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


sys.path.insert(0, os.environ.get("ROUTER_DIR", "/app"))
import router  # noqa: E402

ES, RU = router.L.data("router_smoke", "es"), router.L.data("router_smoke", "ru")
open(f"{tmp}/release.txt", "w", encoding="utf-8").write(f"id: t1\nes: {ES['update_line']}\nru: {RU['update_line']}\n")

home, cloud = ThreadingHTTPServer(("127.0.0.1", LLM), Fake), ThreadingHTTPServer(("127.0.0.1", CLOUD), Fake)
cloud.answer = "CLOUD-VISION-ANSWER"                    # a stand-in for the cloud vision model (no network, no key)
router.VISION_CLOUD = [("fake", f"http://127.0.0.1:{CLOUD}", "m", "FAKE_VISION_KEY")]
os.environ["FAKE_VISION_KEY"] = "x"
for srv in (home, cloud, ThreadingHTTPServer(("127.0.0.1", ROUTER), router.Handler)):
    threading.Thread(target=srv.serve_forever, daemon=True).start()
time.sleep(0.5)

TOOLS = [{"type": "function", "function": {"name": "x", "parameters": {"type": "object", "properties": {}}}}]
fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


def stamp(hours_ago):
    return time.strftime("[%a %Y-%m-%d %H:%M:%S +00]", time.gmtime(time.time() - hours_ago * 3600))


def user(hours_ago, text):
    return {"role": "user", "content": f"{stamp(hours_ago)} {text}"}


def ask(msgs, stream=False, system="Platform: telegram"):
    body = {"model": "local-first", "messages": [{"role": "system", "content": system}] + msgs, "tools": TOOLS, "stream": stream}
    req = urllib.request.Request(f"http://127.0.0.1:{ROUTER}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read().decode()
    if not stream:
        return json.loads(raw)["choices"][0]["message"]["content"]
    return "".join(json.loads(ln[6:])["choices"][0]["delta"].get("content") or ""
                   for ln in raw.splitlines() if ln.startswith("data: {"))


# 0. the notice is opt-in: a person without "verbose" in the prefs hears nothing about an update, and it is not marked as seen
a = ask([user(3, ES["before_all"])])
check("no release notice by default", a, "LOCAL-ANSWER")
check("not remembered when not shown", os.path.exists(f"{tmp}/seen"), False)
json.dump({"verbose": True}, open(f"{tmp}/prefs.json", "w"))

# 1. release notice (for a person who asked for the detailed level): once, in front of the first final answer (plain, then not again)
a = ask([user(1, ES["hello"])])
check("release notice shown first", a.startswith(ES["update_line"]) and a.endswith("LOCAL-ANSWER"), True)
check("release notice remembered", open(f"{tmp}/seen").read(), "t1")
check("release notice not repeated", ask([user(1, ES["hello"]), {"role": "assistant", "content": a}, user(0.9, ES["again"])]), "LOCAL-ANSWER")

# 2. streaming carries a new release notice too
open(f"{tmp}/release.txt", "w", encoding="utf-8").write(f"id: t2\nes: {ES['second_update']}\n")
a = ask([user(1, ES["other"])], stream=True)
check("release notice in a stream", a, ES["second_update"] + "\n\nLOCAL-ANSWER")

# 3. nine idle hours: the model answers at once and the note goes in front of the answer (never instead of it)
n = len(seen)
old = [user(9, ES["old_question"]), {"role": "assistant", "content": ES["old_answer"]}]
q = ask(old + [user(0, "buenas!")])
check("idle note in front of the answer", (q.startswith(ES["idle_head"]), q.endswith("\n\nLOCAL-ANSWER")), (True, True))
check("idle: the model answered the message at once", len(seen), n + 1)
check("idle note in Russian", ask(old + [user(0, RU["privet"])]).startswith(RU["idle_head_ru"]), True)

# 4. the next turn: the model never sees the note, but sees its own answer; no second note
a = ask(old + [user(0, "buenas!"), {"role": "assistant", "content": q}, user(0, ES["go_on"])])
check("next turn answered without a note", a, "LOCAL-ANSWER")
sent = [m.get("content") if isinstance(m.get("content"), str) else "" for m in seen[-1]]
check("model never saw the note", any("🕓" in c for c in sent), False)
check("model saw its own earlier answer", "LOCAL-ANSWER" in sent, True)
check("model saw the next message", any(c.endswith(ES["go_on"]) for c in sent), True)

# 5. the note through a stream
a = ask([user(9, ES["old"]), {"role": "assistant", "content": "r"}, user(0, ES["urgent_help"])], stream=True)
check("idle note in a stream", (a.startswith(ES["idle_head"]), a.endswith("\n\nLOCAL-ANSWER")), (True, True))

# 5b. a person at the critical level gets the answer only
json.dump({"verbose": True, "verbosity": "critical"}, open(f"{tmp}/prefs.json", "w"))
check("critical level: no idle note", ask([user(9, ES["old"] + "2"), {"role": "assistant", "content": "r"}, user(0, ES["quick"])]), "LOCAL-ANSWER")
json.dump({"verbose": True}, open(f"{tmp}/prefs.json", "w"))

# 6. a delegated subagent is never held, and a recent message is not asked about
sub = ask([user(9, ES["task"])] + [user(0, ES["goes_on"])], system="Platform: subagent")
check("subagent not held", sub, "LOCAL-ANSWER")
check("no gap, no question", ask([user(1, "a"), {"role": "assistant", "content": "b"}, user(0.5, "c")]), "LOCAL-ANSWER")

# 7. an image with the home model out: the cloud only on the person's earlier consent, never for a text-only call
IMG = [{"role": "user", "content": [{"type": "text", "text": ES["what_do_you_see"]}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]}]


def aux(messages):
    req = urllib.request.Request(f"http://127.0.0.1:{ROUTER}/v1/chat/completions",
                                 json.dumps({"model": "local-only", "messages": messages}).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)["error"]["message"]


check("image, home up: the home model reads it", aux(IMG), (200, "LOCAL-ANSWER"))
home.down = True
code, msg = aux(IMG)
check("image, home out, no consent: 503 that says how to agree", (code, "use the cloud" in msg), (503, True))
router._last_cloud[0] = time.time()                        # the person said yes to the cloud a moment ago
check("image, home out, consent: a cloud vision model", aux(IMG), (200, "CLOUD-VISION-ANSWER"))
empty = ThreadingHTTPServer(("127.0.0.1", CLOUD + 1), Fake)   # 200 with no text, as the reasoning omni model did
empty.answer = ""
threading.Thread(target=empty.serve_forever, daemon=True).start()
router.VISION_CLOUD = [("empty", f"http://127.0.0.1:{CLOUD + 1}", "m", "FAKE_VISION_KEY")] + router.VISION_CLOUD
check("image, first vision model answers empty: the next one", aux(IMG), (200, "CLOUD-VISION-ANSWER"))
router.VISION_CLOUD = router.VISION_CLOUD[1:]
check("text-only aux call never goes to the cloud", aux([{"role": "user", "content": ES["hello"]}])[0], 503)
router._last_cloud[0] = time.time() - router.SUBAGENT_GRACE - 1
check("image, consent expired: 503 again", aux(IMG)[0], 503)
home.down = False

# 8. a "no" to the cloud: home out, a short note instead of the question again; home back, it answers the question
router.CLOUD = [("fake", f"http://127.0.0.1:{CLOUD}", "m", "FAKE_VISION_KEY")]
home.down = True
conv = [user(0.2, ES["question_to_try_no"])]
q = ask(conv)
check("no: home out, the consent question", q.startswith(router.consent_prefix("es")), True)
conv += [{"role": "assistant", "content": q}, user(0.1, "no")]
note = ask(conv)
check("no: a short note, not the question again", (note.startswith(router.declined_prefix("es")), len(note) < len(q)), (True, True))
conv += [{"role": "assistant", "content": note}, user(0, ES["one_more_thing"])]
check("no: the next message gets the note too", ask(conv, stream=True).startswith(router.declined_prefix("es")), True)
home.down = False
n = len(seen)
conv = [user(0.2, ES["other_chat_question"]), {"role": "assistant", "content": q}, user(0.1, ES["no_thanks"])]
check("no, home up: the home model answers", ask(conv), "LOCAL-ANSWER")
sent = [m.get("content") if isinstance(m.get("content"), str) else "" for m in seen[-1]] if len(seen) > n else []
check("no, home up: the model saw the question last, without the 🔒 or the no", sent[-1:] and sent[-1].endswith(ES["other_chat_question"]), True)

# 9. /btw: a side question cannot answer a 🔒, so with home out it gets a note, or the cloud on a fresh yes
FORK = "The user asked a quick SIDE question with /btw while the main work continues in the original session.\nRules: x"
side = [user(0.2, ES["main_chat"]), {"role": "assistant", "content": "ok"}, user(0, FORK + ES["side_what_did_we_say"])]
home.down = True
router._last_cloud[0] = 0
a = ask(side)
check("btw, home out: a note, not the 🔒 question", (a.startswith("🔒 /btw:"), a.startswith(router.ASKED)), (True, False))
router._last_cloud[0] = time.time()
check("btw, home out, a yes a moment ago: the cloud answers", ask(side[:2] + [user(0, FORK + ES["side_and_another"])])[-len(cloud.answer):], cloud.answer)
router._last_cloud[0] = 0


def oneshot(question):        # Hermes's /btw without a live agent: no tools, the rules in the system prompt
    body = {"model": "local-first", "messages": [{"role": "system", "content": "You are the same AI assistant ... has asked "
            "a quick SIDE question with /btw while the main work continues."}, {"role": "user", "content": question}]}
    req = urllib.request.Request(f"http://127.0.0.1:{ROUTER}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status, json.loads(r.read())["choices"][0]["message"]["content"]


code, a = oneshot("transcript... Side question: y eso?")
check("btw one-shot, home out: a 200 note, not a 503", (code, a.startswith("🔒 /btw:")), (200, True))
code, a = oneshot(RU["side_ru"])
check("btw one-shot in Russian", RU["without_btw_ru"] in a, True)
home.down = False
check("btw, home up: the home model answers", ask(side), "LOCAL-ANSWER")

# 10. cloud_direct: home out, no question, no cloud line; every kind of call goes to the cloud
json.dump({"llm": [{"name": "fake", "url": f"http://127.0.0.1:{LLM}"}], "cloud_direct": True}, open(f"{tmp}/gateways.json", "w"))
home.down, cloud.answer, router._last_cloud[0] = True, "CLOUD-ANSWER", 0
n, still = -1, 0
while still < 3:              # the previous section's last line can land after its reply: count once the log is quiet
    m = sum(1 for _ in open(f"{tmp}/log.jsonl"))
    still, n = (still + 1, m) if m == n else (0, m)
    time.sleep(0.1)
check("direct: a turn, no 🔒 and no cloud line", ask([user(0.1, ES["direct_question"])]), "CLOUD-ANSWER")
check("direct: streaming", ask([user(0.1, ES["another_direct"])], stream=True), "CLOUD-ANSWER")
check("direct: a subagent", ask([user(0.1, ES["direct_task"])], system="Platform: subagent"), "CLOUD-ANSWER")
check("direct: /btw", ask(side[:2] + [user(0, FORK + "\n\nSide question: direct?")]), "CLOUD-ANSWER")
check("direct: a title call (no tools)", aux([{"role": "user", "content": ES["hello"]}]), (200, "CLOUD-ANSWER"))
check("direct: an image without any consent", aux(IMG), (200, "CLOUD-ANSWER"))
want = [("nube", "cloud direct"), ("nube", "image, cloud direct")]
for _ in range(30):           # the router logs after the reply is sent, so the last line can trail the client a little
    got = sorted({(e["route"], e["reason"]) for e in map(json.loads, list(open(f"{tmp}/log.jsonl"))[n:])})
    if got == want:
        break
    time.sleep(0.1)
check("direct: logged as cloud direct", got, want)
hung = ThreadingHTTPServer(("127.0.0.1", CLOUD + 2), Fake)   # silent past the idle window, as nemotron-3.5-super was
hung.hang = 3
threading.Thread(target=hung.serve_forever, daemon=True).start()
router.CLOUD, router.IDLE_CLOUD = [("hung", f"http://127.0.0.1:{CLOUD + 2}", "m", "FAKE_VISION_KEY")] + router.CLOUD, 1
check("direct: first model hangs, the next one answers", ask([user(0.1, ES["stuck"])]), "CLOUD-ANSWER")
t = time.time()
check("direct: the hung model goes last for a while", (ask([user(0.1, ES["stuck_again"])]), time.time() - t < 0.8), ("CLOUD-ANSWER", True))
check("direct: the failover is logged", any(e.get("failed") == ["hung: TimeoutError"] for e in map(json.loads, open(f"{tmp}/log.jsonl"))), True)
check("direct: the timeout itself is logged", any(e.get("route") == "colgado" and e.get("strikes") == 1 for e in map(json.loads, open(f"{tmp}/log.jsonl"))), True)
router._hung["hung"] = (time.time() - router.COOLDOWN - 1, 1)   # the 10 min are over: tried again, still hung
t = time.time()
check("direct: after the cooldown the hung model is tried again", (ask([user(0.1, ES["stuck_third"])]), time.time() - t >= 1), ("CLOUD-ANSWER", True))
check("direct: a second timeout in a row doubles the wait", (router._hung["hung"][1], router.cooldown(router._hung["hung"][1])), (2, 2 * router.COOLDOWN))
router._hung["hung"] = (time.time() - router.COOLDOWN - 1, 2)   # 10 min later: still cooling down (20 min)
t = time.time()
check("direct: inside the doubled wait it stays last", time.time() - t < 0.8 and ask([user(0.1, ES["stuck_fourth"])]) == "CLOUD-ANSWER" and time.time() - t < 0.8, True)
check("direct: the wait stops growing at COOLDOWN_MAX", router.cooldown(10), router.COOLDOWN_MAX)
router.CLOUD, router.IDLE_CLOUD = router.CLOUD[1:], 90
router._hung.clear()
# a model that only sends keepalives (blank and ": comment" lines) keeps the socket alive but says nothing: Token Harbor held one turn
# for 18 min that way and Hermes gave up first. The router must count only data lines as life, and fall over to the next model.
dribble = ThreadingHTTPServer(("127.0.0.1", CLOUD + 20), Fake)
dribble.dribble = 5
threading.Thread(target=dribble.serve_forever, daemon=True).start()
router.CLOUD, router.IDLE_CLOUD = [("dribble", f"http://127.0.0.1:{CLOUD + 20}", "m", "FAKE_VISION_KEY")] + router.CLOUD, 1
t = time.time()
check("direct: keepalives only, a stream falls over to the next model", ask([user(0.1, ES["drip"])], stream=True), "CLOUD-ANSWER")
check("direct: keepalives only, cut near the idle window", time.time() - t < 3, True)
check("direct: keepalives only, logged as a timeout", any(e.get("failed") == ["dribble: TimeoutError"] for e in map(json.loads, open(f"{tmp}/log.jsonl"))), True)
router.CLOUD, router.IDLE_CLOUD = router.CLOUD[1:], 90
router._hung.clear()
cloud.down = True
check("direct: cloud out, an aux call gets a 503, not a text", aux([{"role": "user", "content": ES["hello"]}])[0], 503)
check("direct: cloud out, a turn says so", ask([user(0.1, ES["and_now"])]).startswith(ES["no_model_head"]), True)
cloud.down = False

# 10b. local_only (submarine mode): home or nowhere. No 🔒, no cloud, not even a picture on an earlier consent,
# and it wins over cloud_direct when both are set
json.dump({"llm": [{"name": "fake", "url": f"http://127.0.0.1:{LLM}"}], "local_only": True, "cloud_direct": True},
          open(f"{tmp}/gateways.json", "w"))
home.down = False
check("submarine: home up, the home model answers (over cloud_direct)", ask([user(0.1, ES["submarine_question"])]), "LOCAL-ANSWER")
check("submarine: streaming", ask([user(0.1, ES["another_submarine"])], stream=True), "LOCAL-ANSWER")
with urllib.request.urlopen(f"http://127.0.0.1:{ROUTER}/router/state", timeout=5) as r:
    st = json.loads(r.read())
check("submarine: /router/state says local_only, not direct", (st.get("local_only"), st.get("direct")), (True, False))
home.down = True
n_seen = len(seen)                         # the home model is down, so anything added to `seen` from now on came from a cloud
a = ask([user(0.1, ES["and_without_home"])])
check("submarine: home out, a plain busy note and no 🔒", (a.startswith(ES["submarine_head"]), router.CONSENT_MARK in a), (True, False))
check("submarine: the note in Russian", ask([user(0.1, RU["without_home_ru"])]).startswith(RU["submarine_head_ru"]), True)
check("submarine: streaming note", ask([user(0.1, ES["and_streamed"])], stream=True).startswith(ES["submarine_head"]), True)
try:
    ask([user(0.1, ES["submarine_task"])], system="Platform: subagent")
    code = 200
except urllib.error.HTTPError as e:
    code = e.code
check("submarine: a subagent with home out gets a 503", code, 503)
check("submarine: a title call with home out gets a 503", aux([{"role": "user", "content": ES["hello"]}])[0], 503)
router._last_cloud[0] = time.time()        # a fresh cloud consent: outside submarine mode a picture would go to cloud vision
check("submarine: a picture with home out gets a 503, never cloud vision", aux(IMG)[0], 503)
check("submarine: no cloud was called", len(seen), n_seen)
check("submarine: logged as submarino", any(e.get("route") == "submarino" for e in map(json.loads, open(f"{tmp}/log.jsonl"))), True)
router._last_cloud[0] = 0
json.dump({"llm": [{"name": "fake", "url": f"http://127.0.0.1:{LLM}"}]}, open(f"{tmp}/gateways.json", "w"))
check("direct off again: the 🔒 question is back", ask([user(0.1, ES["without_direct"])]).startswith(router.consent_prefix("es")), True)
home.down = False

# 11. explore and best-first modes: each new conversation on the least used candidate, kept for the whole
# conversation; cloud_order puts the evaluated best in front; every call leaves a metadata line in the evaluation log
servers = {}
for i, name in enumerate(("A", "B")):
    servers[name] = ThreadingHTTPServer(("127.0.0.1", CLOUD + 3 + i), Fake)
    servers[name].answer = "MODEL-" + name
    threading.Thread(target=servers[name].serve_forever, daemon=True).start()
saved = router.CLOUD, router.CANDIDATES
router.CANDIDATES = [(n, f"http://127.0.0.1:{CLOUD + 3 + i}", "m", "FAKE_VISION_KEY") for i, n in enumerate(("A", "B"))]
router.CLOUD = router.CANDIDATES[:]                      # the best order is the fallback of the model under test
json.dump({"cloud_direct": True, "cloud_mode": "explore"}, open(f"{tmp}/gateways.json", "w"))
c1, c2, c3 = [user(0.3, ES["chat_one"])], [user(0.3, ES["chat_two"])], [user(0.3, ES["chat_three"])]
check("explore: first conversation on the first candidate", ask(c1), "MODEL-A")
check("explore: a new conversation (/new) on the other one", ask(c2), "MODEL-B")
check("explore: the first one keeps its model on the next turn",
      ask(c1 + [{"role": "assistant", "content": "MODEL-A"}, user(0.2, ES["we_go_on"])]), "MODEL-A")
check("explore: the third conversation evens the count", ask(c3), "MODEL-A")
compacted = [user(0.1, ES["compaction_summary"]), {"role": "assistant", "content": "ok"}, user(0, "y?")]
check("explore: a compacted conversation keeps the last pick", ask(compacted), "MODEL-A")
check("explore: a title call takes the best order and is not counted", aux([{"role": "user", "content": ES["hello"]}]), (200, "MODEL-A"))
check("explore: counts", json.load(open(f"{tmp}/.router-explore.json"))["counts"], {"A": 2, "B": 1})
servers["A"].down = True
check("explore: the picked model fails, the next one answers", ask(c1 + [{"role": "assistant", "content": "x"}, user(0.1, ES["other"])]), "MODEL-B")
servers["A"].down = False
# The router records the answering model after the last byte went to the client, so the state can lag the reply by a moment
# (a race of the test, not of the router: the state command reads it seconds later). Wait for it, at most 3 s.
for _ in range(30):
    with urllib.request.urlopen(f"http://127.0.0.1:{ROUTER}/router/state", timeout=5) as r:
        st = json.load(r)
    if st.get("current") == "B":
        break
    time.sleep(0.1)
check("state: mode, order and the model that answered last", (st["mode"], st["order"], st["current"]), ("explore", ["A", "B"], "B"))
json.dump({"cloud_direct": True, "cloud_mode": "explore", "explore_skip": ["B"]}, open(f"{tmp}/gateways.json", "w"))
check("explore: a model in explore_skip is never picked for a new conversation",
      [ask([user(0.3, ES["chat_skip"] + str(i))]) for i in range(3)], ["MODEL-A"] * 3)
json.dump({"cloud_direct": True, "cloud_order": ["B"]}, open(f"{tmp}/gateways.json", "w"))
check("best: cloud_order goes first", ask([user(0.1, ES["chat_four"])]), "MODEL-B")
def eval_after(n, wait=3):
    """The eval lines once there are more than n: the router writes a call's line just after it answers."""
    t0 = time.time()
    while True:
        ev = [json.loads(l) for l in open(f"{tmp}/.model-eval.jsonl")]
        if len(ev) > n or time.time() - t0 > wait:
            return ev
        time.sleep(0.05)


servers["B"].tool_args = '{"q": "a'                         # cut short, as the truncated tool calls
n = len(open(f"{tmp}/.model-eval.jsonl").readlines())
ask([user(0.1, ES["chat_five"])], stream=True)
servers["B"].tool_args = None
ev = eval_after(n)
check("eval: one line per call with model, mode and result", {(e["model"], e["mode"], e["result"]) for e in ev} >=
      {("A", "explore", "ok"), ("B", "explore", "ok"), ("A", "explore", "HTTP 503"), ("B", "best", "ok")}, True)
check("eval: a cut tool call counts as bad arguments", [(e["tools"], e["bad_args"], e["finish"]) for e in ev][-1], (1, 1, "tool_calls"))
servers["B"].limit = True                                   # a free allowance used up: 429
check("best: the first model answers 429, the next one answers", ask([user(0.1, ES["chat_six"])]), "MODEL-A")
with urllib.request.urlopen(f"http://127.0.0.1:{ROUTER}/router/state", timeout=5) as r:
    check("best: after a 429 that model goes last for a while", json.load(r)["order"], ["A", "B"])
servers["B"].limit = False
router._limited.clear()
check("eval: never the text", any("MODEL" in json.dumps(e) or ES["chat_word"] in json.dumps(e) for e in ev), False)

# 12. signs of a bad answer read off the text, and the person's 👍/👎: counts only, never the text
json.dump({"cloud_direct": True}, open(f"{tmp}/gateways.json", "w"))
servers["A"].answer = RU["leaked_arguments_ru"]
n = len(open(f"{tmp}/.model-eval.jsonl").readlines())
ask([user(0.1, ES["chat_seven"])])
last = eval_after(n)[-1]
check("eval: stray-script characters and leaked tool arguments are counted", (last["model"], last["odd"], last["leak"]), ("A", 4, 1))
servers["A"].answer = ES["json_in_fence"]
n = len(open(f"{tmp}/.model-eval.jsonl").readlines())
ask([user(0.1, ES["chat_eight"])], stream=True)
last = eval_after(n)[-1]
check("eval: JSON inside a code block is not a leak", (last["odd"], last["leak"]), (0, 0))
servers["A"].answer = "MODEL-A"


def vote(v):
    req = urllib.request.Request(f"http://127.0.0.1:{ROUTER}/router/feedback", json.dumps({"vote": v, "message_id": "77"}).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return e.code


check("feedback: a 👍 counts for the model that answered the last turn", vote(1), {"counted": True, "model": "A"})
last = [json.loads(l) for l in open(f"{tmp}/.model-eval.jsonl")][-1]
check("feedback: one eval line, vote and message id only", sorted(last), ["feedback", "mode", "model", "msg", "session", "ts"])
check("feedback: a vote outside -1/0/1 is refused", vote(7), 400)
router._current["ts"] -= 4000
check("feedback: no turn in the last hour, nothing counted", vote(-1), {"counted": False})
check("eval: still never the text", any(w in l for l in open(f"{tmp}/.model-eval.jsonl") for w in (RU["privet_word"], "urls", ES["done_word"])), False)
router.CLOUD, router.CANDIDATES = saved
json.dump({"llm": [{"name": "fake", "url": f"http://127.0.0.1:{LLM}"}]}, open(f"{tmp}/gateways.json", "w"))

# 12. people use only their own keys: a refused key gets one clear line, never another key; no key at all gets one line too
class Refuse(BaseHTTPRequestHandler):
    auth = []                                              # the Authorization headers the fake provider received

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        Refuse.auth.append(self.headers.get("Authorization"))
        self.send_response(401); self.send_header("Content-Length", "0"); self.end_headers()


refuser = ThreadingHTTPServer(("127.0.0.1", CLOUD + 10), Refuse)
threading.Thread(target=refuser.serve_forever, daemon=True).start()
json.dump({"llm": [{"name": "fake", "url": f"http://127.0.0.1:{LLM}"}], "cloud_direct": True}, open(f"{tmp}/gateways.json", "w"))
home.down = True
saved_cloud, saved_key = router.CLOUD, os.environ.get("NVIDIA_API_KEY")
router.CLOUD = [("fake-nvidia", f"http://127.0.0.1:{CLOUD + 10}", "m", "NVIDIA_API_KEY")]
os.environ.pop("NVIDIA_API_KEY", None)
router._own_failed.clear()
check("keys: none at all, one line pointing at the keys page", ask([user(0.1, ES["how_are_you_today"])]).startswith(ES["no_key_head"]), True)
check("keys: none at all, in Russian", "/keys/" in ask([user(0.1, RU["how_are_you_ru"])], stream=True), True)
os.environ["NVIDIA_API_KEY"] = "operator-leftover"
json.dump({"credential_pool": {"custom:nvidia": [{"api_key": "person-key"}]}}, open(f"{tmp}/auth.json", "w"))
a = ask([user(0.1, ES["how_is_all"])])
check("keys: a refused key of the person: one line, names the provider, keys page",
      (a.startswith(ES["refused_nvidia_head"]), "/keys/" in a, "\n" not in a), (True, True, True))
check("keys: only the person's key was sent (custom:nvidia counts), never the operator's leftover", Refuse.auth, ["Bearer person-key"])
a = ask([user(0.1, ES["and_now_what"])])
check("keys: the next turn: the same line, and the refused key is not sent again", (a.startswith(ES["refused_head_short"]), Refuse.auth), (True, ["Bearer person-key"]))
json.dump({"credential_pool": {"custom:nvidia": [{"api_key": "person-key-2"}]}}, open(f"{tmp}/auth.json", "w"))
ask([user(0.1, ES["try_again"])])
check("keys: a newly pasted key is used at once", Refuse.auth[-1], "Bearer person-key-2")
os.remove(f"{tmp}/auth.json")
router.CLOUD, router._own_failed = saved_cloud, {}
if saved_key is None:
    os.environ.pop("NVIDIA_API_KEY", None)
else:
    os.environ["NVIDIA_API_KEY"] = saved_key
home.down = False
json.dump({"llm": [{"name": "fake", "url": f"http://127.0.0.1:{LLM}"}]}, open(f"{tmp}/gateways.json", "w"))

# 10. reply language on the web chat path: the stack's lang reaches the model as a note on the person's messages, never on Hermes's own prompts
json.dump({"llm": [{"name": "fake", "url": f"http://127.0.0.1:{LLM}"}], "lang": "ru"}, open(f"{tmp}/gateways.json", "w"))
REVIEW = "Review the conversation above and consider saving to memory if appropriate."
n = len(seen)
ask([{"role": "user", "content": ES["hello"]}], system="You are an assistant.\nPlatform: api_server")
check("web path: the person's message carries the stack's reply language", (len(seen) > n and seen[-1][-1]["content"]), ES["hello"] + " [reply in Russian]")
ask([{"role": "user", "content": ES["hello"]}, {"role": "assistant", "content": "ok"}, {"role": "user", "content": REVIEW}],
    system="You are an assistant.\nPlatform: api_server")
check("web path: a background review prompt gets no note, the person's message does",
      [m["content"] for m in seen[-1] if m["role"] == "user"], [ES["hello"] + " [reply in Russian]", REVIEW])
ask([{"role": "user", "content": "[reply in English] hi"}], system="Platform: api_server")
check("web path: an explicit tag is left alone", seen[-1][-1]["content"], "[reply in English] hi")
json.dump({"llm": [{"name": "fake", "url": f"http://127.0.0.1:{LLM}"}]}, open(f"{tmp}/gateways.json", "w"))

# idle-time work: a run opens with the waker's tag; with a cap of 0 tokens a day it is refused (503), with room it is answered
OCIO_MSG = [{"role": "user", "content": "[SYSTEM: idle-time work run started by the waker, not a message from the person]\nThere may be idle-time work."}]
json.dump({"llm": [{"name": "fake", "url": f"http://127.0.0.1:{LLM}"}], "ocio_daily_tokens": 0}, open(f"{tmp}/gateways.json", "w"))
try:
    ask(OCIO_MSG, system="Platform: api_server"); code = 200
except urllib.error.HTTPError as e:
    code = e.code
check("idle-time run over its daily budget is refused", code, 503)
json.dump({"llm": [{"name": "fake", "url": f"http://127.0.0.1:{LLM}"}], "ocio_daily_tokens": 1000000}, open(f"{tmp}/gateways.json", "w"))
try:
    ask(OCIO_MSG, system="Platform: api_server"); code = 200
except urllib.error.HTTPError as e:
    code = e.code
check("idle-time run with budget left is answered", code, 200)
json.dump({"llm": [{"name": "fake", "url": f"http://127.0.0.1:{LLM}"}]}, open(f"{tmp}/gateways.json", "w"))

# the sharing level typed in the web chat is carried out by the router, never by the model (a model can print the memory back)
WEBSYS = "You are an assistant.\nPlatform: api_server"
n = len(seen)
check("web /feedback data (its older name): the router runs opinion, the model is not called",
      (ask([{"role": "user", "content": ES["share_all"]}], system=WEBSYS), len(seen)), ("OPINION:data " + ES["all_word"], n))
check("web sharing command in a stream", ask([{"role": "user", "content": ES["share_all"]}], stream=True, system=WEBSYS), "OPINION:data " + ES["all_word"])
check("web sharing command alone shows the level", ask([{"role": "user", "content": user(0, ES["share"])["content"]}], system=WEBSYS), "OPINION:data")
check("web /feedback data none is the same command", ask([{"role": "user", "content": "/feedback data none"}], system=WEBSYS), "OPINION:data none")
check("web: the command with the reply-language tail the stack adds is still the command",
      ask([{"role": "user", "content": ES["share_usage"] + "\n\nReply language: Russian. Write this whole reply in Russian."}], system=WEBSYS), "OPINION:data " + ES["usage_word"])
check("web: the model's own history does not matter (an earlier wrong answer is in it)",
      ask([{"role": "user", "content": ES["share_all"]}, {"role": "assistant", "content": RU["memory_dump_ru"]}, {"role": "user", "content": ES["share_all"]}],
          system=WEBSYS), "OPINION:data " + ES["all_word"])
n = len(seen)
for said in (ES["please_share_all"], ES["share_all_and_more"], ES["feedback_i_like_it"], ES["sleep_command"]):
    check(f"web: {said!r} is not the command, the model answers", ask([{"role": "user", "content": said}], system=WEBSYS), "LOCAL-ANSWER")
check("telegram: its plugin handles the sharing command before the router, so the router leaves it alone",
      ask([{"role": "user", "content": ES["share_all"]}], system="Platform: telegram"), "LOCAL-ANSWER")
check("web: a tool result after the command is not the person's line",
      ask([{"role": "user", "content": ES["share_all"]}, {"role": "assistant", "content": "", "tool_calls": [{"id": "c", "type": "function", "function": {"name": "x", "arguments": "{}"}}]},
           {"role": "tool", "tool_call_id": "c", "content": ES["share_all"]}], system=WEBSYS), "LOCAL-ANSWER")

# a turn with very many model calls (here 4: the tool loop of one question) is signalled once to the early alert, counts only
LT = [{"role": "user", "content": ES["long_question_tools"]}]
for _ in range(5):
    ask(LT, system=WEBSYS)
sig = [json.loads(l) for l in open(f"{tmp}/signals.jsonl")] if os.path.exists(f"{tmp}/signals.jsonl") else []
lt = [s for s in sig if s.get("cat") == "long_turn"]
check("a turn with 4+ model calls writes one long_turn line (k calls), nothing else in it", (len(lt), lt[0].get("k"), sorted(lt[0])) if lt else None,
      (1, "calls", ["cat", "k", "n", "src", "ts", "v"]))

print("\n".join(fails) or "router_smoke: all ok")
sys.exit(1 if fails else 0)
