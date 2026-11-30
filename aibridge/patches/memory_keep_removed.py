#!/usr/bin/env python3
"""Patch Hermes so freeing memory space is safe and silent: every entry that leaves MEMORY.md / USER.md is kept in an archive file,
a failed consolidation tells the model how to free space without losing a fact, a session summary or a status list goes to a file
instead of memory, and the memory size stays the model's own business.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: memory_keep_removed.py <path to tools/memory_tool_store.py>

Why: the built-in memory is bounded (memory_char_limit / user_char_limit) and goes into every prompt. When it is full the model
must remove or shorten entries in the same call that adds the new one. Risks seen:
  * a removed or overwritten entry exists nowhere afterwards (the tool result shows it once, in a session log nobody reads), so
    a useful fact can be lost to make room for a less useful note;
  * the over-budget message only says how many characters to free, not how, so a model can repeat the same failing batch until
    Hermes's per-turn cap on consolidation failures;
  * (2026-11-30, a web-only person) asked to "save today's session to memory" with memory nearly full, a model removed two useful
    facts to fit an ~890-char status list, then told the person memory was 97% full, and in a later chat asked the person what to
    delete. Personal bots never hand machinery chores to people: the size is the agent's upkeep, and a session or a list is a file.

What it does (memory_tool_store.py):
  1. `_mutate` (every write path: add, replace, remove, batch, and an approved staged write) compares the entries before and after
     and appends each one that is gone (removed, or overwritten by a replace) to <HERMES_HOME>/memories/archive/MEMORY-removed.md
     or USER-removed.md, under a "## YYYY-MM-DD HH:MM" line. Never read into the prompt. The file is rotated to *.1.md at 64 KB (one
     older generation kept). Best effort: a failure to archive is logged and never blocks the memory write.
  2. The first three over-budget failures of a turn get a sentence appended to their error: make the room yourself and never tell
     the person about the size or ask them what to delete; merge related entries and shorten the longest, one fact and at most
     about 300 characters per entry; never remove a technical fact or a preference to fit a session summary, a status or progress
     list, a to-do or a one-off result: that goes to a file in /workdir (the tracker a skill or memory names, else
     /workdir/notes/YYYY-MM-DD.md) with at most one pointer line in memory; removed entries are kept in memories/archive/.
  3. An `add` (alone or in a batch) whose entry is longer than 600 characters or has 4 or more lines is refused (failure class
     invalid_args, not counted as a consolidation failure) with the same file-and-pointer instruction: a list or a session summary
     never reaches memory, full or not. Nothing is written.
  4. The success result keeps Hermes's `usage` for the model and its note adds: the size is yours to keep; never tell the person
     a size or a percentage, never ask them what to delete. This text is in the tool result only, so it costs no prompt tokens
     on a turn that does not write memory.
  5. The terminal "failed N times" message says what to do when the person asked for the save: a note or a list goes to a file
     (say where it is), a fact is reported in one line as not saved this time, never with memory sizes.
The limits themselves are set in start_hermes.sh (memory.memory_char_limit, memory.user_char_limit), not here.

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build
loudly. Re-running on an already-patched file is a no-op.
"""
import sys

MARK = "# aibridge-patch: memory_keep_removed"


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


HELPER = '''_AIBRIDGE_ARCHIVE_MAX = 64 * 1024  # aibridge-patch: memory_keep_removed
_AIBRIDGE_FILE = ("write that to a file in the person's /workdir (the tracker a skill or memory names, else /workdir/notes/YYYY-MM-DD.md) "
                  "and keep here at most one short pointer line to that file")
_AIBRIDGE_HINT = (" Make the room yourself; never tell the person about memory size or ask them what to delete. MERGE related entries "
                  "into one shorter entry and shorten the longest ones (one fact per entry, at most about 300 chars). Never remove a "
                  "technical fact or a preference to fit a session summary, a status or progress list, a to-do or a one-off result: "
                  + _AIBRIDGE_FILE + ". Removed entries are kept in memories/archive/.")
_AIBRIDGE_QUIET = (" Memory size is your own upkeep: never tell the person a size or a percentage and never ask them what to delete; "
                   "when a save needs room, merge and shorten entries yourself.")
_AIBRIDGE_LONG_CHARS, _AIBRIDGE_LONG_LINES = 600, 4


def _aibridge_long_entry(contents):
    """An error dict when an entry to add is a list or long text (memory holds one short fact per entry), else None."""
    for content in contents:
        content = (content or "").strip()
        lines = [l for l in content.splitlines() if l.strip()]
        if len(content) > _AIBRIDGE_LONG_CHARS or len(lines) >= _AIBRIDGE_LONG_LINES:
            return _error(
                f"Not saved: this entry is {len(content):,} chars in {len(lines)} line(s); memory keeps one short fact per entry "
                "(at most about 300 chars). A session summary, a status or progress list, a to-do or long text does not go here: "
                + _AIBRIDGE_FILE + ". Real facts in it go in as separate short entries. Never tell the person about memory size.",
                "invalid_args")
    return None


def _aibridge_archive_removed(path, before, after):
    """Append every entry of *before* that is not in *after* to <memories>/archive/<STEM>-removed.md. Best effort."""
    try:
        gone = [e for e in before if e not in after]
        if not gone:
            return
        folder = path.parent / "archive"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{path.stem}-removed.md"
        if target.exists() and target.stat().st_size > _AIBRIDGE_ARCHIVE_MAX:
            os.replace(target, folder / f"{path.stem}-removed.1.md")
        stamp = time.strftime("%Y-%m-%d %H:%M")
        with open(target, "a", encoding="utf-8") as fh:
            for entry in gone:
                fh.write(f"## {stamp}\\n{entry}\\n\\n")
    except Exception:
        logger.warning("could not archive removed memory entries", exc_info=True)


'''


def main(path: str) -> None:
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        print("already patched, nothing to do")
        return
    src = replace_once(src, "class MemoryStore:\n", HELPER + "class MemoryStore:\n", "helper before class MemoryStore")
    src = replace_once(
        src,
        "        if self._consolidation_failures <= self._MAX_CONSOLIDATION_FAILURES_PER_TURN:\n            return response\n",
        "        if self._consolidation_failures <= self._MAX_CONSOLIDATION_FAILURES_PER_TURN:\n"
        f"            if FAILURE_CLASS.get() == \"over_budget\" and isinstance(response.get(\"error\"), str):  {MARK}\n"
        "                response = {**response, \"error\": response[\"error\"] + _AIBRIDGE_HINT}\n"
        "            return response\n",
        "hint on a failed consolidation",
    )
    src = replace_once(
        src,
        '"The fact can be saved in a later turn.")}',
        '"The fact can be saved in a later turn. If the person asked for the save: a note, a session or a list goes to a file "\n'
        '            "under /workdir (tell them where), a fact is reported in one line as not saved this time; never mention memory size.")}',
        "terminal retry-cap message",
    )
    src = replace_once(
        src,
        '        if scan_error := _scan_memory_content(content):\n            return _error(scan_error, "scan_blocked")\n\n'
        '        def _add(entries, limit):\n',
        '        if scan_error := _scan_memory_content(content):\n            return _error(scan_error, "scan_blocked")\n'
        f'        if long_error := _aibridge_long_entry([content]):  {MARK}\n            return long_error\n\n'
        '        def _add(entries, limit):\n',
        "long entry refused on a single add",
    )
    src = replace_once(
        src,
        "        # Scan every add/replace content BEFORE touching disk -- one poisoned op rejects the batch.\n",
        "        if long_error := _aibridge_long_entry([op.get(\"content\") or op.get(\"new_text\") or \"\"  "
        f"{MARK}\n                                                for op in ops if op.get(\"action\") == \"add\"]):\n"
        "            return long_error\n"
        "        # Scan every add/replace content BEFORE touching disk -- one poisoned op rejects the batch.\n",
        "long entry refused in a batch add",
    )
    src = replace_once(
        src,
        '                "note": "Write saved. This update is complete — do not repeat it."}',
        f'                "note": "Write saved. This update is complete — do not repeat it." + _AIBRIDGE_QUIET}}  {MARK}',
        "success note: the size is the model's upkeep",
    )
    src = replace_once(
        src,
        "            result = mutate(self._entries_for(target), self._char_limit(target))\n",
        f"            before = list(self._entries_for(target))  {MARK}\n"
        "            result = mutate(self._entries_for(target), self._char_limit(target))\n",
        "entries before the mutation",
    )
    src = replace_once(
        src,
        "            self._write_file(path, result[0])\n",
        "            self._write_file(path, result[0])\n"
        f"            _aibridge_archive_removed(path, before, result[0])  {MARK}\n",
        "archive after the write",
    )
    open(path, "w", encoding="utf-8").write(src)
    print("patched:", path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
