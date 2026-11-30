#!/usr/bin/env python3
"""Patch Hermes so a command approval reads as "your turn, I am waiting", and the chat does not say "typing..." while it waits.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: approval_your_turn.py <Hermes root, e.g. /root/.hermes/hermes-agent>

Why (review of 2026-11-28, K13): the approval card ("Hermes wants to run a command that needs your OK") did wait for the
person, but it looked like one more line of the bot's work narration, and Telegram kept showing "typing...", so the person
read it as progress and the bot stood still for minutes. Hermes already pauses its typing keep-alive while an approval
waits, but the tool-progress bubble restores typing 0.3 s after each edit without looking at that pause, and the bubble
for the very command being approved is edited just before the card goes out.

What it does:
  1. locales/{en,es,ru}.yaml: the card's header (gateway.exec_approval.header) says whose turn it is:
     "⏸ Your turn: I won't go on until you choose" / "⏸ Te toca: no sigo hasta que elijas" / "⏸ Ваш ход: не продолжу, пока вы
     не выберете". The rest of the card (the command, why it was flagged, the buttons, "if you do not answer in 5 minutes it
     will NOT run") is unchanged.
  2. gateway/run_turn_progress.py: _progress_restore_typing does nothing while the chat is paused for an approval (the same
     _typing_paused set the keep-alive loop reads), so no "typing..." shows under a card that waits for the person.

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the
build loudly. Re-running on already-patched files is a no-op.
"""
import os
import sys

MARK = "# aibridge-patch: approval_your_turn"

HEADERS = {
    "en": ('    header: "Hermes wants to run a command that needs your OK"\n',
           '    header: "⏸ Your turn: I won\'t go on until you choose"\n'),
    "es": ('    header: "Hermes quiere ejecutar un comando que necesita tu aprobación"\n',
           '    header: "⏸ Te toca: no sigo hasta que elijas"\n'),
    "ru": ('    header: "Hermes хочет выполнить команду, требующую вашего одобрения"\n',
           '    header: "⏸ Ваш ход: не продолжу, пока вы не выберете"\n'),
}

TYPING_OLD = """        await asyncio.sleep(0.3)
        if ctx._run_still_current():
            # On this turn's own message, as its refresh: the chat's latest may be a newer one.
"""
TYPING_NEW = """        await asyncio.sleep(0.3)
        if ctx.source.chat_id in getattr(st.adapter, "_typing_paused", ()):  # aibridge-patch: approval_your_turn
            return   # an approval waits for the person: no "typing..." under its card
        if ctx._run_still_current():
            # On this turn's own message, as its refresh: the chat's latest may be a newer one.
"""


def patched_text(path, old, new, what):
    """The file's new text, or None when it is already patched. Aborts on a missed anchor; writes nothing."""
    src = open(path, encoding="utf-8").read()
    if new in src:
        return None
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


def write_atomic(path, text):
    tmp = path + ".aibridge-tmp"
    open(tmp, "w", encoding="utf-8").write(text)
    os.replace(tmp, path)


def main(root):
    # Every anchor is checked before any file is written: a miss in the last file used to leave the three locales
    # already patched (found by the v0.23.5 scan's write-safety probe, 2026-11-30).
    jobs = [(os.path.join(root, "locales", f"{lang}.yaml"), old, new, f"{lang} approval header")
            for lang, (old, new) in HEADERS.items()]
    jobs.append((os.path.join(root, "gateway", "run_turn_progress.py"), TYPING_OLD, TYPING_NEW, "progress typing restore"))
    pending = [(path, patched_text(path, old, new, what)) for path, old, new, what in jobs]
    changed = [(path, text) for path, text in pending if text is not None]
    for path, text in changed:
        write_atomic(path, text)
    print(f"approval_your_turn: {'applied' if changed else 'already applied'}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
