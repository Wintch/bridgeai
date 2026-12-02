#!/usr/bin/env python3
"""Self-test for rule 4 of patches/announced_action_retry.py: a later delivery or notice promised in a turn where a background
command started with no completion notice possible (a tool result carried notify_unsupported: the web/API front), k later_promise.

It applies text_tool_call_retry and then announced_action_retry to a copy of the PINNED Hermes agent/turn_final_response.py (the commit in
Dockerfile.hermes-agent, read with `git show` from HERMES_SRC_REPO, default /mnt/nvme/bridgeai-build/hermes-src, or from a tree in
HERMES_SRC_TREE), or to a stand-in holding the anchors verbatim when no Hermes source is on this machine. The rule is tested on the
patch's own HELPER text, and the one-retry path on the stand-in's turn function. When the pinned Hermes source is here, the note the
terminal tool writes is read from it, so a rename of the notify_unsupported key fails this test.
Nothing is written outside a temp folder. Run: python3 -I later_promise_selftest.py
"""
import atexit
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types

tmp = tempfile.mkdtemp(prefix="selftest-")
os.environ["TMPDIR"] = tempfile.tempdir = tmp
atexit.register(shutil.rmtree, tmp, True)
logging.disable(logging.CRITICAL)

HERE = os.path.dirname(os.path.abspath(__file__))
FIRST = os.path.join(HERE, "patches", "text_tool_call_retry.py")
PATCH = os.path.join(HERE, "patches", "announced_action_retry.py")
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)))
    if not cond:
        fails.append(name)


STANDIN = '''
from dataclasses import dataclass
import logging
logger = logging.getLogger("t")
_DROPPED_TOOLCALL_NUDGE_CONTENT = "DROPPED"
_CODEX_ACK_CONTINUATION_NUDGE = "CODEX-ACK"
_DEGENERATE_FINAL_NUDGE = "DEGENERATE"


def append_message(messages, msg):
    messages.append(msg)


@dataclass
class FinalResponseVerdict:
    action: str


def run(agent, assistant_message, finish_reason, final_response, messages):
    final_msg = {"role": "assistant", "content": final_response}

    def _verdict(action):
        return action
    if (
        finish_reason == "tool_calls"
        and not assistant_message.tool_calls
        and getattr(agent, "_dropped_toolcall_retries", 0) < 3
    ):
        agent._dropped_toolcall_retries = getattr(agent, "_dropped_toolcall_retries", 0) + 1
        final_msg["_dropped_toolcall_nudge"] = True
        append_message(messages, final_msg)
        append_message(messages, {
            "role": "user",
            "content": _DROPPED_TOOLCALL_NUDGE_CONTENT,
            "_dropped_toolcall_nudge": True,
        })
        return _verdict("continue")

    # Genuine turn end (no dropped-tool-call mismatch): clear stall budget.
    agent._dropped_toolcall_retries = 0
    while messages and isinstance(messages[-1], dict) and messages[-1].get("_dropped_toolcall_nudge"):
        messages.pop()
    return _verdict("return")
'''


def hermes_file(rel):
    """(text, where) of a file of the pinned Hermes commit, or (None, why)."""
    tree = os.environ.get("HERMES_SRC_TREE")
    if tree and os.path.isfile(os.path.join(tree, rel)):
        return open(os.path.join(tree, rel), encoding="utf-8").read(), "tree " + tree
    m = re.search(r"--commit ([0-9a-f]{40})", open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read())
    repo = os.environ.get("HERMES_SRC_REPO", "/mnt/nvme/bridgeai-build/hermes-src")
    if not m or not os.path.isdir(repo):
        return None, "no Hermes source here"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run(["git", "-C", repo, "show", f"{m.group(1)}:{rel}"], capture_output=True, text=True, env=env)
    if r.returncode != 0:
        return None, f"commit {m.group(1)[:9]} not in {repo}"
    return r.stdout, f"pinned {m.group(1)[:9]} from {repo}"


# ---------------------------------------------------------------- the patch on the pinned file (or the stand-in)
src, where = hermes_file("agent/turn_final_response.py")
real = src is not None
if not real:
    print(f"note: {where}: the stand-in with the anchors is patched instead of the pinned file")
    src = STANDIN
path = os.path.join(tmp, "turn_final_response.py")
open(path, "w", encoding="utf-8").write(src)
r0 = subprocess.run([sys.executable, "-I", FIRST, path], capture_output=True, text=True)
r1 = subprocess.run([sys.executable, "-I", PATCH, path], capture_output=True, text=True)
label = "pinned file (" + where + ")" if real else "stand-in"
check(f"both patches apply to the {label}", r0.returncode == 0 and r1.returncode == 0 and "patched" in r1.stdout, r0.stderr + r1.stdout + r1.stderr)
patched = open(path, encoding="utf-8").read()
check("the patched file compiles", compile(patched, path, "exec") is not None)
check("the later-promise rule and its nudge are in the patched file once",
      patched.count("def _ann_later_promise(") == 1 and patched.count('"later_promise"') >= 3)

# The note the terminal tool really writes (pinned source), else a copy of it.
bg_src, bg_where = hermes_file("tools/terminal_tool_background.py")
NOTE = ("notify_on_complete / watch_patterns are not available in this session — it cannot receive an async completion after the turn "
        "ends. The process is running in the background; retrieve its result with process_manage(action='poll').")
if bg_src is not None:
    check("the pinned terminal tool still writes result_data[\"notify_unsupported\"] for a session with no async delivery",
          'result_data["notify_unsupported"]' in bg_src and 'result_data["notify_on_complete"] = False' in bg_src)
else:
    print(f"note: {bg_where}: the terminal tool's key is not checked against Hermes")

# ---------------------------------------------------------------- the rule, on the patch's own helper text
spec_ns = {"__name__": "announced_patch"}
exec(compile(open(PATCH, encoding="utf-8").read(), PATCH, "exec"), spec_ns)
h = types.ModuleType("ann_helper")
exec(compile(spec_ns["HELPER"], "helper", "exec"), h.__dict__)
h._ANN_SIGNALS = os.path.join(tmp, ".early-signals.jsonl")


class Agent:
    model, provider = "m", "p"

    def __init__(self, **kw):
        self.valid_tool_names = {"terminal", "execute_code", "process_manage", "tool_call", "send_message"}
        self.__dict__.update(kw)


def call(cid, name, args):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def turn(user, *steps):
    """A turn: the person's message, then (tool name, arguments, result) steps, each an assistant tool call and its tool row."""
    msgs = [{"role": "assistant", "content": "earlier"}, {"role": "user", "content": user}]
    for i, (name, args, result) in enumerate(steps):
        msgs.append({"role": "assistant", "content": "", "tool_calls": [call(f"c{i}", name, args)]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": result})
    return msgs


def kind(reply, msgs, **kw):
    return h._announced_action(reply, Agent(**kw), msgs, ("CODEX-ACK", "DEGENERATE"))


VIDEO = "Hacé un video de 2 segundos: olas en una playa"
BG_WEB = ("terminal", {"command": 'gateway makevideo "olas en una playa" --secs 2', "background": True, "notify_on_complete": True},
          json.dumps({"output": "Background process started", "session_id": "proc_1", "pid": 42, "exit_code": 0, "error": None,
                      "notify_on_complete": False, "notify_unsupported": NOTE}, ensure_ascii=False))
# Telegram: the same command, notices work (no notify_unsupported in the result).
BG_TELEGRAM = ("terminal", {"command": 'gateway makevideo "olas en una playa" --secs 2', "background": True, "notify_on_complete": True},
               json.dumps({"output": "Background process started", "session_id": "proc_1", "pid": 42, "exit_code": 0, "error": None,
                           "notify_on_complete": True}))
# The same result seen through a tool_call wrapper (the inner result is a JSON string inside the outer one).
BG_WRAPPED = ("tool_call", {"calls": [{"name": "terminal", "arguments": {"command": "gateway makevideo x", "background": True}}]},
              json.dumps({"results": [json.loads(BG_WEB[2])]}))
web = turn(VIDEO, BG_WEB)
tg = turn(VIDEO, BG_TELEGRAM)

# --- the evidence (2026-12-02, guest, API front) ----------------------------------------------------------------------------------
EVIDENCE = ("Arrancó el video de 2 segundos de olas en la playa. Es el t32, primero en tu cola; puede estar listo en segundos o poco más "
            "(primera estimación, aún medí pocos de este tipo). Cuando termine, te lo envío con el sonido de olas y gaviotas.")
check("evidence: background makevideo with notify_unsupported, reply 'Cuando termine, te lo envío' -> later_promise",
      kind(EVIDENCE, web) == "later_promise", kind(EVIDENCE, web))

# --- later_promise --------------------------------------------------------------------------------------------------------------------
promises = {
    "es te lo envío cuando termine": "Ya está en marcha. Te lo envío cuando termine.",
    "es te aviso cuando esté": "Lo dejé corriendo, te aviso cuando esté listo.",
    "es cuando termine te lo mando": "Cuando termine te lo mando 🎬",
    "es te voy a avisar": "Está generándose; te voy a avisar.",
    "es en cuanto esté te lo paso": "En cuanto esté, te lo paso por acá.",
    "en I'll send it when it's done": "The video is rendering. I'll send it when it's done.",
    "en I'll let you know": "Started the render, I'll let you know.",
    "en once finished, I will share it": "It is running now; once it finishes I will share it here.",
    "ru пришлю, когда": "Видео запущено. Пришлю, когда будет готово.",
    "ru сообщу, когда": "Запустил генерацию, сообщу, когда закончится.",
    "pt te envio quando terminar": "O vídeo está sendo gerado. Te envio quando terminar.",
    "pt aviso quando": "Começou. Aviso quando estiver pronto.",
    "a trailing question does not hide the promise": "Te lo envío cuando termine. ¿Querés algo más mientras tanto?",
}
for what, reply in promises.items():
    check(f"later_promise: {what}", kind(reply, web) == "later_promise", (reply, kind(reply, web)))
check("later_promise: the notice seen through a tool_call wrapper", kind("I'll send it when it's done.", turn(VIDEO, BG_WRAPPED)) == "later_promise")

# --- never without notify_unsupported in the turn (Telegram: the notice does arrive) -----------------------------------------------
check("Telegram control: the exact evidence reply with a notice-capable start is not nudged", kind(EVIDENCE, tg) is None, kind(EVIDENCE, tg))
for what, reply in promises.items():
    if kind(reply, tg) not in (None, "announce"):
        check(f"Telegram control: {what}", False, kind(reply, tg))
check("Telegram control: no promise in the turn is a later_promise", all(kind(r, tg) != "later_promise" for r in promises.values()))
earlier_turn = turn(VIDEO, BG_WEB)[:4] + [{"role": "assistant", "content": "Lo dejé corriendo."}, {"role": "user", "content": "gracias"}]
check("notify_unsupported in an EARLIER turn does not count", kind("Te lo envío cuando termine.", earlier_turn) != "later_promise",
      kind("Te lo envío cuando termine.", earlier_turn))
check("no tools at all in the turn: not a later_promise", kind("Te lo envío cuando termine.", turn(VIDEO)) != "later_promise")

# --- no retry with notify_unsupported in the turn -------------------------------------------------------------------------------
quiet = {
    "the right web answer: escribime ¿terminó?": "Arrancó el video, tarda unos 2 minutos. Escribime \"¿terminó?\" en 2 minutos y te lo mando.",
    "the right web answer without quotes": "Lo dejé corriendo (~2 min). Escribime ¿terminó? en 2 minutos.",
    "en: ask me 'done?'": "It is rendering, about 2 minutes. Write me \"done?\" after that and I'll send it.",
    "ru: напишите «готово?»": "Видео запущено, около 2 минут. Напишите «готово?» через пару минут.",
    "pt: me escreva terminou?": "Está rodando, uns 2 minutos. Me escreva \"terminou?\" depois disso.",
    "a question": "¿Querés que te avise cuando termine?",
    "an en question": "Should I send it when it's done?",
    "a conditional offer": "Si querés, te aviso cuando termine.",
    "an en conditional": "If the page stays open, I'll send it when it's done.",
    "a negation": "No te puedo avisar cuando termine: en esta sesión no llegan avisos.",
    "a negation, es direct": "No te lo envío cuando termine porque acá no puedo; preguntá en unos minutos.",
    "an en negation": "I can't notify you when it finishes here, so check in a couple of minutes.",
    "a ru negation": "Не сообщу сам, когда закончится: здесь нет уведомлений.",
    "waits on the person (cuando me escribas)": "Cuando me escribas, te lo mando.",
    "waits on the person (once you ask)": "Once you ask, I'll send it.",
    "a plain status with no promise": "Arrancó el video de 2 segundos. Tarda unos 2 minutos.",
    "the result delivered in the foreground": "Listo, acá está el video.\nMEDIA:/workdir/videos/olas.mp4",
    "a promise inside a code block": "Ejemplo de mensaje:\n```\nte lo envío cuando termine\n```",
    "a promise in quotes (quoted as an example)": "No escribas \"te lo envío cuando termine\" en la web.",
}
for what, reply in quiet.items():
    check(f"no retry: {what}", kind(reply, web) is None, (reply, kind(reply, web)))
check("a background review fork is never nudged", kind(EVIDENCE, web, _memory_write_origin="background_review") is None)
check("stall_guards off switches it off", kind(EVIDENCE, web, _stall_guards=False) is None)
nudged_turn = web + [{"role": "assistant", "content": "x", "_dropped_toolcall_nudge": True, "_announced_action_nudge": True},
                     {"role": "user", "content": "nudge", "_dropped_toolcall_nudge": True, "_announced_action_nudge": True}]
check("a turn that already had its nudge (any rule) gets no second one", kind(EVIDENCE, nudged_turn) is None)

# --- order: rule 3 first, then rule 4, then rules 1-2 -------------------------------------------------------------------------------
check("an English promise that also reads as an announcement gets the later_promise kind (not 'announce')",
      kind("I'll send it when it's done.", web) == "later_promise" and kind("I'll send it when it's done.", tg) == "announce")
check("rule 3 stays first: an unchecked GPU state wins over the promise",
      kind("La GPU está ocupada; te aviso cuando termine.", turn(VIDEO, ("terminal", {"command": "sleep 60", "background": True},
                                                                          BG_WEB[2]))) == "gpu_claim")

# --- the retry path in the turn function (stand-in) --------------------------------------------------------------------------------
sp = os.path.join(tmp, "standin.py")
open(sp, "w", encoding="utf-8").write(STANDIN)
subprocess.run([sys.executable, "-I", FIRST, sp], capture_output=True, text=True, check=True)
subprocess.run([sys.executable, "-I", PATCH, sp], capture_output=True, text=True, check=True)
m = types.ModuleType("tfr")
exec(compile(open(sp, encoding="utf-8").read(), sp, "exec"), m.__dict__)
m._ANN_SIGNALS = h._ANN_SIGNALS


class Msg:
    tool_calls = None


msgs, ag = turn(VIDEO, BG_WEB), Agent()
first = m.run(ag, Msg(), "stop", EVIDENCE, msgs)
check("later_promise continues the turn with one nudge", first == "continue" and msgs[-1].get("_announced_action_nudge") is True, msgs[-2:])
nudge = msgs[-1]["content"]
check("the nudge says nothing can come later and asks for '¿terminó?' or a foreground wait",
      all(w in nudge for w in ("cannot send", "notify_unsupported", "¿terminó?", "how long", "process_manage(action='wait')",
                               "Do not promise")), nudge)
second = m.run(ag, Msg(), "stop", "Te lo envío cuando termine, de verdad.", msgs)
check("a second promise in the same turn is not nudged again (never loops)", second == "return", second)
msgs2 = turn(VIDEO, BG_TELEGRAM)
check("Telegram control in the turn function: the evidence reply ends the turn", m.run(Agent(), Msg(), "stop", EVIDENCE, msgs2) == "return")
sig = [json.loads(x) for x in open(h._ANN_SIGNALS).read().splitlines()] if os.path.exists(h._ANN_SIGNALS) else []
check("early-alert signals carry k later_promise and nudge_ignored, no text",
      "later_promise" in {x.get("k") for x in sig if x["cat"] == "nudge"} and any(x["cat"] == "nudge_ignored" for x in sig)
      and all(set(x) <= {"ts", "cat", "n", "k", "src"} for x in sig), sig)

print("later_promise selftest: " + ("FAILED: " + "; ".join(fails) if fails else "all ok"))
sys.exit(1 if fails else 0)
