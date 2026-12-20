#!/usr/bin/env python3
"""Patch Hermes so a picture sent with no words carries a note that is plainly automatic, not an English question in the person's name.

Applied at image build time (see Dockerfile.hermes-agent), after the other patches of agent/image_routing.py, against the pinned
Hermes commit.
Usage: image_default_caption.py <agent/image_routing.py> <gateway/session_api_media.py> <tui_gateway/session_history.py>

Why: Hermes wrote "What do you see in this image?" as the message text of a picture sent alone. Everything downstream read it as the
person's own English: the router appended " [reply in English]" to it (and kept English for their next unclear messages), and the
model answered in English to someone who writes another language. The text is now a bracketed note that says it is automatic;
router.py and replylang.py do not count it as the person's words (they also still recognise the old question in stored histories).

Each replacement must match exactly once; anything else aborts before any file is written, so a Hermes commit bump that changes this
code fails the build loudly. Re-running on already-patched files is a no-op.
"""
import sys

MARK = "# aibridge-patch: image_default_caption"
# The same text as AUTO_CAPTION in router.py and AUTO_NOTE in replylang.py (image_default_caption_selftest.py checks it).
NOTE = ("[Automatic note, not written by the person: they sent only a picture. Respond about what it shows, "
        "in the language of their earlier messages.]")
OLD = "What do you see in this image?"


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


def write_atomic(path: str, text: str) -> None:
    """Write via a temp file in the same directory + os.replace, so a crash never leaves a half-written target."""
    import os
    import shutil
    tmp = path + ".aibridge-tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def patch_routing(src: str) -> str:
    src = replace_once(
        src,
        "    combined_text = f\"{text or 'What do you see in this image?'}\\n\\n\" + \"\\n\".join(h for _, h in attached)\n",
        "    combined_text = f\"{text or _DEFAULT_IMAGE_CAPTION}\\n\\n\" + \"\\n\".join(h for _, h in attached)\n",
        "native default caption",
    )
    src = replace_once(
        src,
        f"_DEFAULT_IMAGE_CAPTION = \"{OLD}\"\n",
        f"{MARK}\n"
        f"_DEFAULT_IMAGE_CAPTION = \"{NOTE}\"\n"
        f"_AIBRIDGE_OLD_IMAGE_CAPTION = \"{OLD}\"   # rows stored before this patch\n",
        "default caption constant",
    )
    return replace_once(
        src,
        "        if rest.strip() == _DEFAULT_IMAGE_CAPTION:\n",
        "        if rest.strip() in (_DEFAULT_IMAGE_CAPTION, _AIBRIDGE_OLD_IMAGE_CAPTION):\n",
        "hidden in displayed history",
    )


def patch_api_media(src: str) -> str:
    return replace_once(
        src,
        f"        text = {{'type': 'text', 'text': '{OLD}'}}\n",
        f"        from agent.image_routing import _DEFAULT_IMAGE_CAPTION  {MARK}\n"
        "        text = {'type': 'text', 'text': _DEFAULT_IMAGE_CAPTION}\n",
        "web chat default caption",
    )


def patch_history(src: str) -> str:
    return replace_once(
        src,
        f"        if not caption or caption == \"{OLD}\":\n",
        f"        from agent.image_routing import _AIBRIDGE_OLD_IMAGE_CAPTION, _DEFAULT_IMAGE_CAPTION  {MARK}\n"
        "        if not caption or caption in (_DEFAULT_IMAGE_CAPTION, _AIBRIDGE_OLD_IMAGE_CAPTION):\n",
        "hidden in the session view",
    )


def main(paths: list) -> None:
    todo = []
    for path, patch in zip(paths, (patch_routing, patch_api_media, patch_history)):   # all in memory first
        src = open(path, encoding="utf-8").read()
        if MARK in src:
            print("already patched, nothing to do:", path)
            continue
        todo.append((path, patch(src)))
    for path, text in todo:
        write_atomic(path, text)
        print("patched:", path)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(sys.argv[1:])
