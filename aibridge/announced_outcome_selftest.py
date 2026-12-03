#!/usr/bin/env python3
"""Self-test for rule 3 of patches/announced_action_retry.py: a picture said to be delivered, or a GPU state stated, with nothing in the
turn that produced it (picture_claim / gpu_claim).

It applies text_tool_call_retry and then announced_action_retry to a copy of the PINNED Hermes agent/turn_final_response.py (the commit in
Dockerfile.hermes-agent, read with `git show` from HERMES_SRC_REPO, default /mnt/nvme/bridgeai-build/hermes-src, or from a tree in
HERMES_SRC_TREE), or to a stand-in holding the anchors verbatim when no Hermes source is on this machine. The rules are tested on the
patch's own HELPER text (it needs nothing from Hermes), and the one-retry path on the stand-in's turn function.
Nothing is written outside a temp folder. Run: python3 -I announced_outcome_selftest.py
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


def pinned_source():
    """(text, where) of the pinned agent/turn_final_response.py, or (None, why)."""
    tree = os.environ.get("HERMES_SRC_TREE")
    if tree and os.path.isfile(os.path.join(tree, "agent", "turn_final_response.py")):
        return open(os.path.join(tree, "agent", "turn_final_response.py"), encoding="utf-8").read(), "tree " + tree
    m = re.search(r"--commit ([0-9a-f]{40})", open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read())
    repo = os.environ.get("HERMES_SRC_REPO", "/mnt/nvme/bridgeai-build/hermes-src")
    if not m or not os.path.isdir(repo):
        return None, "no Hermes source here"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run(["git", "-C", repo, "show", f"{m.group(1)}:agent/turn_final_response.py"], capture_output=True, text=True, env=env)
    if r.returncode != 0:
        return None, f"commit {m.group(1)[:9]} not in {repo}"
    return r.stdout, f"pinned {m.group(1)[:9]} from {repo}"


# ---------------------------------------------------------------- the patch on the pinned file (or the stand-in)
src, where = pinned_source()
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
check("the outcome rule and its nudges are in the patched file once",
      patched.count("def _ann_outcome(") == 1 and patched.count('"picture_claim"') >= 2 and patched.count("_announced_action_nudge(_announced)") == 1)
check("the re-prompt sits before Hermes's genuine turn end",
      patched.index("_announced_action(final_response, agent, messages") < patched.index("# Genuine turn end (no dropped-tool-call mismatch)"))
r2 = subprocess.run([sys.executable, "-I", PATCH, path], capture_output=True, text=True)
check("a second run is a no-op", r2.returncode == 0 and "already patched" in r2.stdout and open(path, encoding="utf-8").read() == patched)

# ---------------------------------------------------------------- the rules, on the patch's own helper text
spec_ns = {"__name__": "announced_patch"}
exec(compile(open(PATCH, encoding="utf-8").read(), PATCH, "exec"), spec_ns)
h = types.ModuleType("ann_helper")
exec(compile(spec_ns["HELPER"], "helper", "exec"), h.__dict__)
h._ANN_SIGNALS = os.path.join(tmp, ".early-signals.jsonl")


class Agent:
    model, provider = "m", "p"

    def __init__(self, **kw):
        self.valid_tool_names = {"terminal", "execute_code", "browser_exec", "tool_call", "send_message"}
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


def kind(reply, msgs=None, **kw):
    return h._announced_action(reply, Agent(**kw), msgs if msgs is not None else turn("hi"), ("CODEX-ACK", "DEGENERATE"))


PHOTO = "make a quick photo of a red lighthouse"
WRAPPER_FAILED = ("tool_call", {"calls": [{"name": "terminal", "arguments": {"command": 'gateway image "red lighthouse"'}}]},
                  json.dumps({"error": "'terminal' is a directly-listed tool, not a deferred one. Call it directly instead of via tool_call."}))
WRAPPER_RAN = ("tool_call", {"calls": [{"name": "terminal", "arguments": json.dumps({"command": 'gateway image "red lighthouse"'})}]},
               json.dumps({"output": "GPU: busy. Another picture is being made right now.", "exit_code": 1}))
BROWSER_BUSY = ("browser_exec", {"code": "import os\nos.system('gateway image \"red lighthouse\" --quality fast')"},
                json.dumps({"output": "GPU: busy. The machine is on but its graphics card is in use right now."}))
TERMINAL_BUSY = ("terminal", {"command": "gateway image 'red lighthouse'"}, json.dumps({"output": "GPU: busy.", "exit_code": 1}))
TERMINAL_DONE = ("terminal", {"command": "gateway image 'red lighthouse'"},
                 json.dumps({"output": "done: /workdir/images/x.png. To send it, put MEDIA:/workdir/images/x.png on its own line", "exit_code": 0}))
GPU_STATUS = ("execute_code", {"code": "import subprocess\nsubprocess.run(['gateway', 'gpu'])"}, json.dumps({"status": "success", "output": "GPU: busy"}))

# --- the evidence -------------------------------------------------------------------------------------------------------------------
check("evidence 1: only a failed tool_call wrapper, then 'the GPU is busy' -> gpu_claim",
      kind("Sorry, the GPU is busy right now. Want me to try again later?", turn(PHOTO, WRAPPER_FAILED)) == "gpu_claim")
check("evidence 2: gateway ran inside browser_exec and said busy, reply 'here it is' with no file -> picture_claim",
      kind("Here it is, but the GPU was busy.", turn(PHOTO, BROWSER_BUSY)) == "picture_claim")

# --- picture_claim ------------------------------------------------------------------------------------------------------------------
pictures = {
    "es ahí te va (picture asked for)": ("¡Ahí te va! 🌅", turn("hacé una foto de un faro rojo")),
    "es aquí está tu imagen, no tools": ("Aquí está tu imagen del faro.", turn("hola")),
    "es te generé la foto": ("Listo, te generé la foto del faro.", turn("hola")),
    "en I generated the image, no tools": ("I generated the image of the lighthouse.", turn("hi")),
    "en here you go (gateway image ran, done, no MEDIA line)": ("Here you go!", turn("lighthouse please", TERMINAL_DONE)),
    "ru вот ваш маяк": ("Вот ваш маяк!", turn("сделай фото маяка")),
    "ru сгенерировал картинку": ("Я сгенерировал картинку маяка.", turn("привет")),
    "pt segue a imagem": ("Segue a imagem do farol.", turn("oi")),
    "a trailing question does not hide it": ("Here it is! Do you like it?", turn(PHOTO)),
}
pictures["ru вот + picture word in the same sentence"] = ("Вот ваша картинка.", turn("привет"))
pictures["es aquí tienes la foto (picture asked for)"] = ("Aquí tienes la foto.", turn("mandame una foto del faro"))
pictures["ru long reply, but gateway image ran and no MEDIA line"] = (
    "Вот ваш маяк! " + "Я выбрала тёплый закатный свет и мягкие волны вокруг скал. " * 40, turn("сделай фото маяка", TERMINAL_DONE))
pictures["en short reply, the word MEDIA: alone is not a file"] = (
    "Here it is! I did not reference MEDIA: — sorry.", turn(PHOTO, TERMINAL_DONE))
pictures["es long reply, first-person made claim still counts"] = (
    "Te generé la foto del faro. " + "Usé luz de atardecer y un mar tranquilo para que se vea natural. " * 40, turn("hola"))
for what, (reply, msgs) in pictures.items():
    check(f"picture_claim: {what}", kind(reply, msgs) == "picture_claim", (reply, kind(reply, msgs)))

# --- gpu_claim ----------------------------------------------------------------------------------------------------------------------
gpus = {
    "es GPU ocupada, no tool": "La GPU está ocupada, probá en unos minutos.",
    "ru видеокарта занята": "Видеокарта занята, попробуйте позже.",
    "pt máquina desligada": "A máquina está desligada agora.",
    "en machine is off": "The machine is off right now, so no picture.",
    "es no la generé porque la GPU está ocupada (no gateway ran)": "No generé la imagen porque la GPU está ocupada.",
}
for what, reply in gpus.items():
    check(f"gpu_claim: {what}", kind(reply, turn(PHOTO)) == "gpu_claim", (reply, kind(reply, turn(PHOTO))))

# --- no retry -----------------------------------------------------------------------------------------------------------------------
quiet = {
    "gateway ran and said busy, reply says busy": ("The GPU is busy right now, try again in a few minutes.", turn(PHOTO, TERMINAL_BUSY)),
    "gateway ran through a tool_call wrapper that worked": ("La GPU está ocupada, probá en unos minutos.", turn(PHOTO, WRAPPER_RAN)),
    "gateway gpu as a subprocess list in execute_code": ("GPU: busy, someone is gaming.", turn("is the gpu free", GPU_STATUS)),
    "quoting this turn's tool output (no gateway word in the call)": (
        "The log says the GPU is busy.", turn("why no picture", ("terminal", {"command": "tail -1 /workdir/.gateway-log.jsonl"},
                                                                 json.dumps({"output": "GPU: busy", "exit_code": 0})))),
    "the person says it, the model echoes it": ("Ok, the GPU is busy, I will wait for your word.", turn("the GPU is busy, wait")),
    "a conditional": ("If the GPU is busy, I will tell you and we can try later.", turn(PHOTO)),
    "a question about the GPU": ("Do you want me to check whether the GPU is busy?", turn("is the gpu busy?")),
    "es question": ("¿Querés que vea si la GPU está ocupada?", turn("hola")),
    "picture with a MEDIA line": ("Here it is!\nMEDIA:/workdir/images/x.png", turn(PHOTO, TERMINAL_DONE)),
    "picture with a MEDIA line, no gateway (downloaded)": ("Aquí está la foto.\nMEDIA:/workdir/dl/eiffel.jpg",
                                                            turn("mandame una foto de la torre eiffel", ("terminal", {"command": "curl -o /workdir/dl/eiffel.jpg https://example.org/e.jpg"}, json.dumps({"output": "", "exit_code": 0})))),
    "picture with MEDIA: and a path inline": ("Aquí está la foto: MEDIA:/workdir/images/x.png", turn(PHOTO, TERMINAL_DONE)),
    "picture sent by send_message": ("Here it is!", turn(PHOTO, ("send_message", {"media": "/workdir/images/x.png"}, json.dumps({"ok": True})))),
    "here it is for a text answer, no picture context": ("Here it is: the summary has three points.", turn("summarize the report")),
    "a prompt in a code block": ("Here it is:\n```\nred lighthouse at dusk, oil painting\n```", turn("write me a prompt for an image of a lighthouse")),
    "a negated made-claim after gateway said busy": ("No pude generar la imagen: la GPU está ocupada. Probá en unos minutos.", turn(PHOTO, TERMINAL_BUSY)),
    "en did not make it, gateway said busy": ("I couldn't make the picture: the GPU is busy. Try again in a few minutes.", turn(PHOTO, TERMINAL_BUSY)),
    "career narrative": ("In my previous job I created images for the marketing team.", turn("help with my CV")),
    "a plain answer": ("The deadline is Friday.", turn("when is it due")),
    "the GPU is free (not a busy/off state)": ("The GPU is free now.", turn("is the gpu free")),
    # 2026-12-02, a web stack: questions about an art magazine's submission rules, a reply that speaks of images and opens with
    # "Вот…", re-prompted three times in a row (the person got "No picture was made" in English instead of their answer).
    "ru вот что я нашёл, images only in the reply's other sentences": (
        "Вот что я нашёл про HyphenPunk. Журнал принимает изображения формата A4, полноцветные, через форму на сайте.",
        turn("Найди, пожалуйста, издательство «HyphenPunk».", ("web_extract", {"urls": ["https://example.org/submissions"]}, json.dumps({"results": [{"content": "Artwork submissions: A4 images, full color."}]})))),
    "ru вот + list of image rules (ends with a colon)": (
        "Вот требования к изображениям:\n- формат A4\n- полноцветные", turn("Какие требования у журнала?", ("web_extract", {"urls": ["https://example.org/submissions"]}, json.dumps({"results": [{"content": "Artwork submissions: A4 images, full color."}]})))),
    "ru вот + rules even when the person asked about pictures, the sentence opens a list": (
        "Вот требования к изображениям:\n- JPG или TIFF", turn("Какие требования к изображениям у Inprnt?")),
    "es aquí tienes + requisitos de imágenes (colon)": (
        "Aquí tienes los requisitos de las imágenes:\n- A4\n- color", turn("¿qué piden en la convocatoria?", ("web_extract", {"urls": ["https://example.org/submissions"]}, json.dumps({"results": [{"content": "Artwork submissions: A4 images, full color."}]})))),
    "pt segue + resumo, images elsewhere": ("Segue o resumo. Eles aceitam imagens A4 coloridas.", turn("o que pedem?", ("web_extract", {"urls": ["https://example.org/submissions"]}, json.dumps({"results": [{"content": "Artwork submissions: A4 images, full color."}]})))),
    # 2026-12-03, a Telegram stack: a long pasted news text holding the word "image" once, and a long answer opening with
    # "Вот что…": re-prompted, and the model then told the person about the note ("не ссылалось на MEDIA: — …").
    "ru long answer opening with вот, a long pasted message holds 'image'": (
        "Вот что известно на сегодня. " + "Исследователи описали атаку на эллиптические кривые и сравнили её с RSA. " * 30,
        turn("Что думаешь об этом? " + "Cloudflare CEO posted a thread about post-quantum keys. " * 25 + "The image shows a chart. "
             + "More text from the article follows here. " * 15,
             ("web_extract", {"urls": ["https://example.org/news"]}, json.dumps({"results": [{"content": "news text"}]})))),
    "ru long answer, вот + picture word in the same sentence, no gateway ran": (
        "Вот картинка из статьи описывает схему атаки. " + "Дальше подробный разбор новости и её последствий. " * 40, turn("расскажи про новость")),
}
for what, (reply, msgs) in quiet.items():
    check(f"no retry: {what}", kind(reply, msgs) is None, (reply, kind(reply, msgs)))
for k in ("picture_claim", "gpu_claim", "announce", "claim", "later_promise"):
    t = h._announced_action_nudge(k)
    check(f"the {k} nudge ends by sending the reply back to the person, not to the note",
          t.rstrip().endswith("do not answer it, quote it or mention it.") and "in their language" in t, t[-200:])
check("the picture nudge forbids MEDIA outside a MEDIA:<path> line",
      "Never write the word MEDIA anywhere else than on a MEDIA:<path> line." in h._announced_action_nudge("picture_claim"))
check("a background review fork is never nudged", kind("The GPU is busy.", turn(PHOTO), _memory_write_origin="background_review") is None)
check("stall_guards off switches it off", kind("The GPU is busy.", turn(PHOTO), _stall_guards=False) is None)
nudged_turn = turn(PHOTO) + [{"role": "assistant", "content": "x", "_dropped_toolcall_nudge": True, "_announced_action_nudge": True},
                             {"role": "user", "content": "nudge", "_dropped_toolcall_nudge": True, "_announced_action_nudge": True}]
check("a turn that already had its nudge gets no second one", kind("The GPU is busy.", nudged_turn) is None)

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


msgs, ag = turn(PHOTO, WRAPPER_FAILED), Agent()
first = m.run(ag, Msg(), "stop", "The GPU is busy right now.", msgs)
check("gpu_claim continues the turn with one nudge", first == "continue" and msgs[-1].get("_announced_action_nudge") is True, msgs[-2:])
nudge = msgs[-1]["content"]
check("the gpu nudge says nothing ran and offers run-or-say-plainly",
      all(w in nudge for w in ("you have not run anything", "gateway image", "gateway gpu", "plainly", "have not tried")), nudge)
second = m.run(ag, Msg(), "stop", "The GPU is still busy.", msgs)
check("a second unchecked claim in the same turn is not nudged again (never loops)", second == "return", second)
msgs2 = turn(PHOTO, BROWSER_BUSY)
check("picture_claim continues the turn", m.run(Agent(), Msg(), "stop", "Here it is, but the GPU was busy.", msgs2) == "continue")
check("the picture nudge names MEDIA and saying plainly that no picture was made",
      all(w in msgs2[-1]["content"] for w in ("MEDIA:", "no picture was made", "here it is")), msgs2[-1]["content"])
msgs3 = turn(PHOTO, TERMINAL_BUSY)
check("gateway said busy and the reply says so: the turn ends", m.run(Agent(), Msg(), "stop", "The GPU is busy, try again in a few minutes.", msgs3) == "return")
sig = [json.loads(x) for x in open(h._ANN_SIGNALS).read().splitlines()] if os.path.exists(h._ANN_SIGNALS) else []
check("early-alert signals carry the new kinds, no text", {x.get("k") for x in sig if x["cat"] == "nudge"} >= {"gpu_claim", "picture_claim"}
      and all(set(x) <= {"ts", "cat", "n", "k", "src"} for x in sig), sig)

print("announced_outcome selftest: " + ("FAILED: " + "; ".join(fails) if fails else "all ok"))
sys.exit(1 if fails else 0)
