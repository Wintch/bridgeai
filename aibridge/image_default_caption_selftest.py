#!/usr/bin/env python3
"""Selftest for a picture sent with no words: the text Hermes gives the model is plainly automatic and decides no reply language
(patches/image_default_caption.py, router.py, hermes_plugins/aibridge-jobs/replylang.py and its use in the plugin).

The patch runs on the pinned Hermes files (read with `git show` from HERMES_SRC_REPO, default /var/lib/bridgeai-build/hermes-src, or
from a tree in HERMES_SRC_TREE), or on a stand-in holding the anchors when no Hermes source is on this machine. The message the model
gets is built with the patched Hermes function and then judged by the router and the plugin. Offline: python3 -I <this file>
"""
import __future__
import ast, importlib.util, json, os, re, subprocess, sys, tempfile
from pathlib import Path
import atexit as _a, shutil as _s, signal as _g
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_a.register(_s.rmtree, tempfile.tempdir, True)
_g.signal(_g.SIGTERM, lambda *_: sys.exit(143))
HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "image_default_caption.py")
FILES = ["agent/image_routing.py", "gateway/session_api_media.py", "tui_gateway/session_history.py"]
TMP = tempfile.tempdir
PREFS, GW = os.path.join(TMP, "prefs.json"), os.path.join(TMP, "gateways.json")
os.environ.update(AIBRIDGE_PREFS=PREFS, GATEWAYS_CONFIG=GW, ROUTER_EARLY_SIGNALS=os.path.join(TMP, "signals.jsonl"),
                  TRABAJOS_DIR=os.path.join(TMP, "ledger"), TRABAJOS_MODULE=os.path.join(HERE, "trabajos.py"),
                  ROUTER_LOG=os.path.join(TMP, "router.log"))
os.environ.pop("AIBRIDGE_LANG_GUARD", None)
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[-300:]), flush=True)
    if not cond:
        fails.append(name)


OLD = "What do you see in this image?"
STANDIN = {
    FILES[0]: '''from __future__ import annotations


def build_native_content_parts(user_text, image_paths, image_urls=None):
    skipped = []
    attached = [(p, f"[Image attached at: {p}]") for p in image_paths]
    text = (user_text or "").strip()
    combined_text = f"{text or 'What do you see in this image?'}\\n\\n" + "\\n".join(h for _, h in attached)
    image_parts = [{"type": "image_url", "image_url": {"url": u}} for u, _ in attached]
    return [{"type": "text", "text": combined_text}, *image_parts], skipped


_DEFAULT_IMAGE_CAPTION = "What do you see in this image?"


def split_image_notes(text):
    rest, paths = text, []
    if "\\n\\n[Image attached at: " in rest:
        rest, hints = rest.split("\\n\\n", 1)
        paths = [hints]
        if rest.strip() == _DEFAULT_IMAGE_CAPTION:
            rest = ""
    return (rest, paths) if paths else (text, [])
''',
    FILES[1]: '''def restore_api_images(content, media):
    parts = [dict(part) for part in content]
    text = next((part for part in parts if part.get('type') == 'text'), None)
    if text is None:
        text = {'type': 'text', 'text': 'What do you see in this image?'}
        parts.insert(0, text)
    return parts
''',
    FILES[2]: '''def _user_image_display_text(content):
    caption = content[0]["text"].split("\\n\\n[Image attached at: ", 1)[0]
    if True:
        if not caption or caption == "What do you see in this image?":
            return None
    return caption
''',
}


def pinned_sources():
    tree = os.environ.get("HERMES_SRC_TREE")
    if tree and all(os.path.isfile(os.path.join(tree, p)) for p in FILES):
        return {p: open(os.path.join(tree, p), encoding="utf-8").read() for p in FILES}, "tree " + tree
    m = re.search(r"--commit ([0-9a-f]{40})", open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read())
    repo = os.environ.get("HERMES_SRC_REPO", "/var/lib/bridgeai-build/hermes-src")
    if not m or not os.path.isdir(repo):
        return None, "no Hermes source here"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    out = {}
    for p in FILES:
        r = subprocess.run(["git", "-C", repo, "show", f"{m.group(1)}:{p}"], capture_output=True, text=True, env=env)
        if r.returncode != 0:
            return None, f"commit {m.group(1)[:9]} not in {repo}"
        out[p] = r.stdout
    return out, f"pinned {m.group(1)[:9]} from {repo}"


def write_tree(files):
    root = tempfile.mkdtemp()
    for rel, text in files.items():
        os.makedirs(os.path.join(root, os.path.dirname(rel)), exist_ok=True)
        open(os.path.join(root, rel), "w", encoding="utf-8").write(text)
    return root


def run_patch(root):
    return subprocess.run([sys.executable, "-I", PATCH] + [os.path.join(root, p) for p in FILES], capture_output=True, text=True)


def read(root, rel):
    return open(os.path.join(root, rel), encoding="utf-8").read()


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


sources, where = pinned_sources()
if sources is None:
    print(f"note: {where}: the stand-in with the anchors is patched instead of the pinned files")
    sources = STANDIN
pinned = sources is not STANDIN

# ---------------------------------------------------------------- the patch itself
root = write_tree(sources)
r1 = run_patch(root)
check(f"the patch applies ({'pinned files, ' + where if pinned else 'stand-in'})", r1.returncode == 0 and r1.stdout.count("patched:") == 3,
      r1.stdout + r1.stderr)
patched = {p: read(root, p) for p in FILES}
for p in FILES:
    check(f"the patched {p} compiles", compile(patched[p], p, "exec") is not None)
r2 = run_patch(root)
check("a second run is a no-op", r2.returncode == 0 and r2.stdout.count("already patched") == 3
      and all(read(root, p) == patched[p] for p in FILES), r2.stdout + r2.stderr)
bad = dict(sources)
bad[FILES[1]] = bad[FILES[1]].replace("text = {'type': 'text'", "text = {'kind': 'text'")
broot = write_tree(bad)
r3 = run_patch(broot)
check("it aborts and writes nothing when Hermes changed", bad[FILES[1]] != sources[FILES[1]] and r3.returncode != 0
      and all(read(broot, p) == bad[p] for p in FILES), r3.stdout + r3.stderr)
dockerfile = open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read()
run_line = re.search(r"RUN python3 /tmp/image_default_caption\.py((?:\s*\\?\s*\S+\.py){3})", dockerfile)
check("the Dockerfile applies it to the three files, after vision_native_first",
      run_line is not None and [a.split("hermes-agent/")[1] for a in re.findall(r"\S+\.py", run_line.group(1))] == FILES
      and dockerfile.index("RUN python3 /tmp/image_default_caption.py") > dockerfile.index("RUN python3 /tmp/vision_native_first.py"))


# ---------------------------------------------------------------- the message the model gets for a picture alone
def hermes(files):
    tree = ast.parse(files[FILES[0]])
    want = ("build_native_content_parts", "split_image_notes")
    consts = ("_DEFAULT_IMAGE_CAPTION", "_AIBRIDGE_OLD_IMAGE_CAPTION", "_IMAGE_NOTE_RE", "_NATIVE_HINTS_RE", "_NATIVE_HINT_RE")
    nodes = [n for n in tree.body if getattr(n, "name", "") in want
             or (isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id in consts)]
    ns = {"Path": Path, "re": re, "Any": object, "Optional": object, "_file_to_data_url": lambda p: "data:image/png;base64,eA=="}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), FILES[0], "exec", flags=__future__.annotations.compiler_flag), ns)
    return ns


picture = os.path.join(TMP, "img_1.png")
open(picture, "wb").write(b"x")
before, after = hermes(sources), hermes(patched)
old_text = before["build_native_content_parts"]("", [picture])[0][0]["text"]
parts = after["build_native_content_parts"]("", [picture])[0]
new_text = parts[0]["text"]
check("unpatched Hermes writes an English question in the person's name", old_text.startswith(OLD + "\n\n[Image attached at: "), old_text)
check("patched: a bracketed note that says it is automatic",
      new_text.startswith("[Automatic note, not written by the person:") and OLD not in new_text and "[Image attached at: " in new_text, new_text)
check("patched: a typed caption is left as typed", after["build_native_content_parts"]("what is this", [picture])[0][0]["text"]
      .startswith("what is this\n\n[Image attached at: "))
for label, text in (("new rows", new_text), ("rows stored before", old_text)):
    check(f"patched: the displayed history hides the automatic text ({label})", after["split_image_notes"](text)[0] == "",
          after["split_image_notes"](text))

# ---------------------------------------------------------------- the router
sys.path.insert(0, HERE)
router = load("router_under_test", os.path.join(HERE, "router.py"))
router.PREFS, router.GATEWAYS = PREFS, GW
SYSTEM = {"role": "system", "content": "You are on Telegram."}
import aibridge_lang as L
RU = L.data("image_default_caption_selftest", "ru")   # what a Russian writer types
RUSSIAN = RU["history"]


def notes(msgs):
    return [router.text_of(m) for m in router.with_reply_note(msgs) if m.get("role") == "user"]


for label, content in (("new note", parts), ("old question in a stored row", old_text)):
    json.dump({"lang": "es"}, open(GW, "w"))
    router._lang_cache.clear()
    check(f"router: the automatic text is in no language ({label})", router.message_lang(router.text_of({"content": content})) is None,
          router.message_lang(router.text_of({"content": content})))
    got = notes([SYSTEM, {"role": "user", "content": RUSSIAN}, {"role": "assistant", "content": RU["yes"]},
                 {"role": "user", "content": content}, {"role": "assistant", "content": RU["yes"]}, {"role": "user", "content": "ok"}])
    check(f"router: a Russian writer's picture keeps Russian, and so does the next short message ({label})",
          got[1].rstrip().endswith("[reply in Russian]") and got[2].endswith("[reply in Russian]") and "[reply in English]" not in "".join(got), got)
    check(f"router: it is not counted as the person's words ({label})",
          OLD not in router.person_text({"content": content}) and "Automatic note" not in router.person_text({"content": content}))
    check(f"router: its own messages stay in the person's language after a picture ({label})",
          router.lang_of([{"role": "user", "content": RUSSIAN}, {"role": "user", "content": content}], 1) == "ru")
check("router: the text description of a picture decides no language either",
      router.message_lang("[The user sent an image~ Here's what I can see:\nThis is a photo of the sea and you can see the sand]\n"
                          "[If you need a closer look, use vision_analyze with image_url: /tmp/x.png ~]") is None)
check("router: the person's own English is still English", router.message_lang("What can you see in this picture?") == "en"
      and router.message_lang(OLD) == "en")

# ---------------------------------------------------------------- the plugin's line for the turn
PLUGIN = os.path.join(HERE, "hermes_plugins", "aibridge-jobs")
rl = load("replylang_under_test", os.path.join(PLUGIN, "replylang.py"))
plugin = load("jobs_plugin_under_test", os.path.join(PLUGIN, "__init__.py"))
json.dump({"lang": "auto"}, open(PREFS, "w"))
for label, text in (("new note", new_text), ("stamped", "[Mon 2026-01-05 10:00:00] " + new_text), ("old question", old_text)):
    check(f"plugin: a picture alone is recognised ({label})", rl.caption_only(text), text)
check("plugin: words typed with it are the person's", not rl.caption_only(rl.AUTO_NOTE + " " + RU["what_is_this"]))
history = [{"role": "user", "content": RUSSIAN}, {"role": "assistant", "content": RU["yes"]}, {"role": "user", "content": parts}]
line = plugin.language_line("s-1", parts, history)     # Hermes hands a turn with pictures to the hook as a list of parts
check("plugin: a turn with a picture alone names the language of the earlier messages",
      line.startswith("Reply language: Russian.") and "automatic caption" in line, line)

# ---------------------------------------------------------------- one text in the three places
check("the patch, the router and the plugin hold the same note",
      after["_DEFAULT_IMAGE_CAPTION"] == rl.AUTO_NOTE and router.AUTO_CAPTION.fullmatch(rl.AUTO_NOTE) is not None,
      after.get("_DEFAULT_IMAGE_CAPTION"))

print("FAILED: " + ", ".join(fails) if fails else "all ok")
sys.exit(1 if fails else 0)
