#!/usr/bin/env python3
"""Self-test for patches/memory_keep_removed.py.

Runs the patch on a stand-in of Hermes's tools/memory_tool_store.py (the eight anchors verbatim, around a small working store),
checks apply / idempotence / abort, then uses the patched module: an entry that leaves the store (remove, replace, merge batch)
is archived, an add changes nothing, a failed over-budget consolidation carries the hint, the archive is rotated, and a broken
archive folder never blocks the write; the size stays the model's business (hint, success note, terminal message) and a status
list or a long text is refused with the file-and-pointer instruction (2026-11-30 case). Set MEMORY_STORE_REAL=<path to a copy of the real tools/memory_tool_store.py> to also apply
the patch to the real source and run the same behaviour checks on it (its imports are stubbed), e.g. a copy read out of the image
with `docker run --rm --network none --entrypoint sh IMAGE -c "cat /root/.hermes/hermes-agent/tools/memory_tool_store.py"`.
Run: python3 -I memory_keep_removed_selftest.py
"""
import importlib.util
import logging
import os
import subprocess
import sys
import tempfile
import types
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "memory_keep_removed.py")
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)))
    if not cond:
        fails.append(name)


STANDIN = '''import logging
import os
import time
from contextvars import ContextVar
from pathlib import Path

logger = logging.getLogger("tools.memory_tool")
ENTRY_DELIMITER = "\\n§\\n"
FAILURE_CLASS: ContextVar[str] = ContextVar("memory_failure_class", default="other")


def _error(message, failure_class, **extra):
    FAILURE_CLASS.set(failure_class)
    return {"success": False, "error": message, **extra}


def _scan_memory_content(content):
    return None


class MemoryStore:
    _MAX_CONSOLIDATION_FAILURES_PER_TURN = 3

    def __init__(self, directory, limit=100):
        self.dir, self.limit, self.entries, self._consolidation_failures = Path(directory), limit, [], 0

    def _consolidation_failure(self, response):
        self._consolidation_failures += 1
        if self._consolidation_failures <= self._MAX_CONSOLIDATION_FAILURES_PER_TURN:
            return response
        FAILURE_CLASS.set("retry_cap")
        return {"success": False, "done": True, "error": (
            f"Memory consolidation failed {self._consolidation_failures} times this turn. Stop retrying "
            "memory calls — leave memory unchanged for now and continue with your reply to the user. "
            "The fact can be saved in a later turn.")}

    def _path_for(self, target):
        return self.dir / ("USER.md" if target == "user" else "MEMORY.md")

    def _write_file(self, path, entries):
        path.write_text(ENTRY_DELIMITER.join(entries), encoding="utf-8")

    def _mutate(self, target, mutate):
        path = self._path_for(target)
        raw = path.read_text(encoding="utf-8") if path.exists() else ""
        self.entries = [e for e in raw.split(ENTRY_DELIMITER) if e]
        if True:
            result = mutate(self.entries, self.limit)
            if isinstance(result, dict):
                return result
            self.entries = result[0]
            path.parent.mkdir(parents=True, exist_ok=True)
            self._write_file(path, result[0])
            return self._success_response(target, result[1])

    def _success_response(self, target, message=None):
        return {"success": True, "done": True, "message": message,
                "note": "Write saved. This update is complete — do not repeat it."}

    def add(self, target, content):
        if scan_error := _scan_memory_content(content):
            return _error(scan_error, "scan_blocked")

        def _add(entries, limit):
            if len(ENTRY_DELIMITER.join(entries + [content])) > limit:
                return self._consolidation_failure(_error("over", "over_budget"))
            return entries + [content], "added"
        return self._mutate(target, _add)

    def batch(self, target, ops):
        ops = [{"action": act, "content": text if act == "add" else None, "raw": text} for act, text in ops]
        # Scan every add/replace content BEFORE touching disk -- one poisoned op rejects the batch.

        def _apply(entries, limit):
            working = list(entries)
            for op in ops:
                act, text = op["action"], op["raw"]
                if act == "add":
                    working.append(text)
                elif act == "remove":
                    working = [e for e in working if text not in e]
                elif act == "replace":
                    old, new = text
                    working = [new if old in e else e for e in working]
            if len(ENTRY_DELIMITER.join(working)) > limit:
                return self._consolidation_failure(_error("over batch", "over_budget"))
            return working, "batch"
        return self._mutate(target, _apply)

    def no_match(self):
        return self._consolidation_failure(_error("no entry matches", "no_match"))
'''
# the stand-in uses the real names for the five anchors; only the two accessors below are added to it
STANDIN = STANDIN.replace("result = mutate(self.entries, self.limit)", "result = mutate(self._entries_for(target), self._char_limit(target))")
STANDIN = STANDIN.replace("    def _path_for(self, target):",
                          "    def _entries_for(self, target):\n        return self.entries\n\n    def _char_limit(self, target):\n        return self.limit\n\n    def _path_for(self, target):")
for anchor in ("class MemoryStore:\n",
               "        if self._consolidation_failures <= self._MAX_CONSOLIDATION_FAILURES_PER_TURN:\n            return response\n",
               '"The fact can be saved in a later turn.")}',
               "            result = mutate(self._entries_for(target), self._char_limit(target))\n",
               "            self._write_file(path, result[0])\n",
               '        if scan_error := _scan_memory_content(content):\n            return _error(scan_error, "scan_blocked")\n\n'
               '        def _add(entries, limit):\n',
               "        # Scan every add/replace content BEFORE touching disk -- one poisoned op rejects the batch.\n",
               '                "note": "Write saved. This update is complete — do not repeat it."}'):
    assert STANDIN.count(anchor) == 1, anchor


def run_patch(path):
    return subprocess.run([sys.executable, "-I", PATCH, path], capture_output=True, text=True)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def stub_real_imports(memdir):
    """The real store imports Hermes modules; give it the few names it reads."""
    utils = types.ModuleType("utils")
    utils.atomic_write_text = lambda p, t, *a, **k: Path(p).write_text(t, encoding="utf-8")
    threat = types.ModuleType("tools.threat_patterns")
    threat.first_threat_message = lambda text, scope=None: None
    tools = types.ModuleType("tools")
    mt = types.ModuleType("tools.memory_tool")
    mt.get_memory_dir = lambda: Path(memdir)
    mt.fcntl = None
    mt.msvcrt = None
    mt._memory_target_error = lambda *a, **k: None
    threat.scan_for_threats = lambda text, scope=None: []
    hosted = types.ModuleType("tools.hosted_tool_policy")
    hosted.host_feature_enabled = lambda name: True
    hc = types.ModuleType("hermes_constants")
    hc.mkdir_under_hermes_home = lambda p: Path(p).mkdir(parents=True, exist_ok=True)
    tools.memory_tool, tools.threat_patterns, tools.hosted_tool_policy = mt, threat, hosted
    tools.__path__ = []  # a package, so "from tools.x import y" resolves through sys.modules
    sys.modules.update({"utils": utils, "tools": tools, "tools.threat_patterns": threat, "tools.memory_tool": mt,
                        "tools.hosted_tool_policy": hosted, "hermes_constants": hc})


# the case of 2026-11-30 (a web-only person): a ~890-char session status list, saved on request into a nearly full memory
STATUS_LIST = "Session status: " + "; ".join(f"item {i} sent to the contest, waiting for the reply by e-mail" for i in range(14))
SHORT_LIST = "To do:\n- first\n- second\n- third"


def hint_checks(error, label):
    """The over-budget advice: make room silently, never drop a fact for a list, a session goes to a file with a pointer."""
    check(f"{label}: the hint says removed entries are kept", "memories/archive/" in error, error)
    check(f"{label}: the hint keeps memory size away from the person",
          "never tell the person about memory size" in error and "ask them what to delete" in error, error)
    check(f"{label}: the hint never drops a fact for a session summary or a status list",
          "Never remove a technical fact or a preference to fit a session summary, a status or progress list" in error, error)
    check(f"{label}: the hint sends that note to a file in /workdir with one pointer line",
          "/workdir/notes/YYYY-MM-DD.md" in error and "the tracker a skill or memory names" in error
          and "at most one short pointer line" in error, error)
    check(f"{label}: the old 'skip that note' advice is gone", "skip that note" not in error, error)


def silent_upkeep(make, add, batch_remove_add, memfile, label):
    """A list or a long text never enters memory; a short fact does; a success never invites a size report to the person."""
    s = make()
    res = add(s, "Fact: the contest takes entries by e-mail only.")
    check(f"{label}: a short fact is saved", res.get("success") is True, res)
    note = res.get("note", "")
    check(f"{label}: the success note keeps Hermes's do-not-repeat", "do not repeat it" in note, note)
    check(f"{label}: the success note keeps the size away from the person",
          "never tell the person a size or a percentage" in note and "never ask them what to delete" in note, note)
    before = memfile.read_text(encoding="utf-8")
    res = add(s, STATUS_LIST)
    check(f"{label}: a ~890-char status list is refused", res.get("success") is False and "Not saved" in res.get("error", ""), res)
    check(f"{label}: the refusal sends it to a file with a pointer",
          "/workdir/notes/YYYY-MM-DD.md" in res.get("error", "") and "pointer line" in res.get("error", ""), res)
    check(f"{label}: the refusal never invites a size report", "Never tell the person about memory size" in res.get("error", ""), res)
    res = add(s, SHORT_LIST)
    check(f"{label}: a short 4-line list is refused too", res.get("success") is False and "4 line(s)" in res.get("error", ""), res)
    res = add(s, "x" * 300)
    check(f"{label}: a 300-char single fact is still saved", res.get("success") is True, res)
    mid = memfile.read_text(encoding="utf-8")
    res = batch_remove_add(s, "contest takes entries", STATUS_LIST)
    check(f"{label}: a batch that removes a fact to add a status list is refused whole",
          res.get("success") is False and "Not saved" in res.get("error", "") and memfile.read_text(encoding="utf-8") == mid, res)
    check(f"{label}: the fact is still there", "contest takes entries by e-mail only" in memfile.read_text(encoding="utf-8"))
    check(f"{label}: refused lists never wrote anything", STATUS_LIST not in memfile.read_text(encoding="utf-8")
          and "- second" not in memfile.read_text(encoding="utf-8") and before in mid)
    check(f"{label}: a refused list is not counted as a consolidation failure", s._consolidation_failures == 0, s._consolidation_failures)


def archive_text(memdir, name="MEMORY-removed.md"):
    p = Path(memdir) / "archive" / name
    return p.read_text(encoding="utf-8") if p.exists() else ""


def behaviour(mod, memdir, make, add, replace_batch, remove_batch, label):
    """make() -> store; add(store, text) -> result; replace_batch / remove_batch(store, old, new_or_None) -> result."""
    s = make()
    add(s, "alpha fact one")
    add(s, "bravo fact two")
    check(f"{label}: adds archive nothing", archive_text(memdir) == "")
    remove_batch(s, "alpha", None)
    a = archive_text(memdir)
    check(f"{label}: a removed entry is archived whole", "alpha fact one" in a and "bravo fact two" not in a, a)
    check(f"{label}: the archive line has a timestamp heading", a.startswith("## 20") or "\n## 20" in a, a)
    replace_batch(s, "bravo", "bravo shorter")
    a = archive_text(memdir)
    check(f"{label}: an overwritten entry keeps its old text", "bravo fact two" in a, a)
    check(f"{label}: the new text is not archived", "bravo shorter" not in a, a)
    before = archive_text(memdir)
    add(s, "charlie new")
    check(f"{label}: a later add leaves the archive as it was", archive_text(memdir) == before)
    check(f"{label}: the archive sits in memories/archive, away from MEMORY.md",
          (Path(memdir) / "archive" / "MEMORY-removed.md").is_file() and "alpha" not in (Path(memdir) / "MEMORY.md").read_text())


with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "memory_tool_store.py")
    open(path, "w", encoding="utf-8").write(STANDIN)
    r = run_patch(path)
    check("patch applies to the stand-in", r.returncode == 0 and "patched:" in r.stdout, r.stderr + r.stdout)
    first = open(path, encoding="utf-8").read()
    r = run_patch(path)
    check("second run is a no-op", r.returncode == 0 and "already patched" in r.stdout and open(path).read() == first, r.stderr)
    compile(first, path, "exec")
    check("patched source compiles", True)

    mod = load(path, "standin_patched")
    memdir = os.path.join(tmp, "m1")
    behaviour(mod, memdir, lambda: mod.MemoryStore(memdir, 100),
              lambda s, t: s.add("memory", t),
              lambda s, old, new: s.batch("memory", [("replace", (old, new))]),
              lambda s, old, new: s.batch("memory", [("remove", old)]), "stand-in")

    # a merge batch: two entries out, one shorter in -> both originals archived
    memdir2 = os.path.join(tmp, "m2")
    s = mod.MemoryStore(memdir2, 100)
    s.add("memory", "one long entry about X")
    s.add("memory", "another long entry about X")
    s.batch("memory", [("remove", "one long"), ("remove", "another long"), ("add", "X: merged")])
    a = archive_text(memdir2)
    check("stand-in: a merge archives both originals", "one long entry about X" in a and "another long entry about X" in a, a)

    # the hint on a failed consolidation, only on over-budget, only under the cap; the terminal message
    memdir3 = os.path.join(tmp, "m3")
    s = mod.MemoryStore(memdir3, 20)
    res = s.add("memory", "x" * 50)
    check("failure: over-budget carries the merge hint", "MERGE related entries" in res["error"], res)
    hint_checks(res["error"], "stand-in")
    res = s.no_match()
    check("failure: a zero-match failure gets no make-room hint", "MERGE" not in res["error"], res)
    s2 = mod.MemoryStore(memdir3, 20)
    for _ in range(3):
        s2.add("memory", "y" * 50)
    res = s2.add("memory", "y" * 50)
    check("failure: past the cap the message is terminal and says what to do when the person asked for the save",
          res.get("done") is True and "goes to a file" in res["error"] and "not saved this time" in res["error"], res)
    check("failure: the terminal message never blames a full memory to the person",
          "because memory is full" not in res["error"] and "never mention memory size" in res["error"], res)

    memdir6 = os.path.join(tmp, "m6")
    silent_upkeep(lambda: mod.MemoryStore(memdir6, 2000), lambda s, t: s.add("memory", t),
                  lambda s, keep, long: s.batch("memory", [("remove", keep), ("add", long)]),
                  Path(memdir6, "MEMORY.md"), "stand-in")

    # rotation at 64 KB and a broken archive folder never blocks the write
    memdir4 = os.path.join(tmp, "m4")
    s = mod.MemoryStore(memdir4, 10 ** 6)
    s.add("memory", "seed")
    folder = Path(memdir4) / "archive"
    folder.mkdir()
    (folder / "MEMORY-removed.md").write_text("z" * (64 * 1024 + 10))
    s.batch("memory", [("remove", "seed"), ("add", "next")])
    check("rotation: the big archive moves to *.1.md", (folder / "MEMORY-removed.1.md").is_file()
          and (folder / "MEMORY-removed.1.md").stat().st_size > 64 * 1024)
    check("rotation: a fresh archive starts with the new entry", "seed" in archive_text(memdir4) and "zzzz" not in archive_text(memdir4))
    logging.disable(logging.CRITICAL)  # the next case logs the expected archive warning
    memdir5 = os.path.join(tmp, "m5")
    os.makedirs(memdir5)
    Path(memdir5, "archive").write_text("a file where the folder should be")
    s = mod.MemoryStore(memdir5, 100)
    s.add("memory", "keepme")
    res = s.batch("memory", [("remove", "keepme"), ("add", "fresh")])
    check("a failing archive does not block the memory write", res.get("success") is True and "fresh" in Path(memdir5, "MEMORY.md").read_text(), res)

    logging.disable(logging.NOTSET)
    # an anchor that does not match aborts the build
    broken = os.path.join(tmp, "broken.py")
    open(broken, "w").write(STANDIN.replace("self._write_file(path, result[0])", "self._write_file(path, result[0] )"))
    r = run_patch(broken)
    check("an anchor that moved aborts the patch", r.returncode != 0 and "patch failed" in (r.stderr + r.stdout))

real = os.environ.get("MEMORY_STORE_REAL")
if real:
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, "memory_tool_store.py")
        open(copy, "w", encoding="utf-8").write(open(real, encoding="utf-8").read())
        r = run_patch(copy)
        check("patch applies to the real source", r.returncode == 0, r.stderr + r.stdout)
        memdir = os.path.join(tmp, "mem")
        stub_real_imports(memdir)
        mod = load(copy, "tools.memory_tool_store")
        make = lambda: mod.MemoryStore(1000, 500)
        batch = lambda s, ops: s.apply_batch("memory", ops)
        behaviour(mod, memdir, make, lambda s, t: s.add("memory", t),
                  lambda s, old, new: batch(s, [{"action": "replace", "old_text": old, "content": new}]),
                  lambda s, old, new: batch(s, [{"action": "remove", "old_text": old}]), "real")
        s = mod.MemoryStore(200, 500)
        s.add("memory", "q" * 100)
        res = s.add("memory", "w" * 100)
        check("real: over-budget add carries the hint and the live entries", "MERGE related entries" in res["error"] and res.get("current_entries"), res)
        hint_checks(res["error"], "real")
        res = batch(s, [{"action": "add", "content": "e" * 100}])
        check("real: over-budget batch carries the hint", "MERGE related entries" in res["error"], res)
        s.reset_consolidation_failures()
        res = s.remove("memory", "q" * 20)
        check("real: single remove archives too", "q" * 100 in archive_text(memdir), res)
        memdir_b = os.path.join(tmp, "mem_b")
        os.makedirs(memdir_b)
        sys.modules["tools.memory_tool"].get_memory_dir = lambda: Path(memdir_b)
        silent_upkeep(lambda: mod.MemoryStore(3600, 1800), lambda s, t: batch(s, [{"action": "add", "content": t}]),
                      lambda s, keep, long: batch(s, [{"action": "remove", "old_text": keep}, {"action": "add", "content": long}]),
                      Path(memdir_b, "MEMORY.md"), "real (batch)")
        s = mod.MemoryStore(3600, 1800)
        res = s.add("memory", STATUS_LIST)
        check("real: the legacy single add refuses a status list too", res.get("success") is False and "Not saved" in res["error"], res)
        res = s.add("user", SHORT_LIST)
        check("real: the user profile refuses a list too", res.get("success") is False and "Not saved" in res["error"], res)
else:
    print("skip real source (set MEMORY_STORE_REAL to check it)")

print("\n".join(fails) or "memory_keep_removed_selftest: all ok")
sys.exit(1 if fails else 0)
