#!/usr/bin/env python3
"""The close of a round of work, run by `ops/pipeline.sh deploy` at its end, or by hand:
  python3 ops/closing.py [--deploy-rc N] [--wait-min M] [--no-wait] [--sleep-later]
  python3 ops/closing.py --sleep-watch [--wait-min M]     (started by --sleep-later; not by hand)

One block with what can be checked without a person:
  1. repos: uncommitted files and commits not pushed, for this repo and the others in CLOSE_REPOS; any worktree of this repo whose
     CHANGELOG holds a deploy entry origin/main does not have ("changelog not pushed": the deploy writes it in its own worktree, and
     nothing else would say it was left there); and any gate.py of a test (under /tmp or in a worktree) still running on this machine,
     read from /proc (said, never killed);
  2. the deploy's rc (0 = every stack, 3 = awake stacks left to the waker);
  3. ops/after_batch.py (read-only checks): NEW failures (something to tell people) apart from the known ones;
  4. sleep: waits up to M minutes (default 25) until the machines in CLOSE_MACHINES are asleep, read from the wake service's /estado
     (WAKE_URL), never by ssh into them: a login counts as activity and keeps a host up. With --sleep-later (what ops/pipeline.sh uses)
     the close does not wait, because the machines can take much longer to sleep than the deploy takes: it reports the rest at once and a
     detached watcher (--sleep-watch) waits for the sleep, writes BUILD_DIR/out/sleep-watch.json, shows a desktop notice on the machine
     that ran it (notify-send, when there is a session) and sends one line to CLOSE_NOTIFY_CMD when set. The next close prints that
     result first.
  5. the maintainer's list (optional): item ids that commits since the last close name ("S7: ..." at the start of a subject, or
     "(K4)", "(S2, SEC-POL-14)" in parentheses) but that the pending lists do not mark done. A commit that names an item with nobody
     marking it is easy to miss. The lists are Markdown tables in the git-ignored local-notes/ of the main checkout (found through git
     even from a deploy worktree; CLOSE_NOTES overrides the folder): pending-YYYY-MM-DD.md (the newest) and blockers.md, or their names
     in a language pack (ops.closing.data.json). A row is `| ID | ... |`; it is done when the cell after the id starts with "done" or
     ✅, or the last cell starts with "resolved" or "done" (done only on a branch does not count), in the words of any language pack.
     Without that folder this step only says it did not look.
Ends with "CLOSE OK" or what is pending. With NEW failures, the block also goes to CLOSE_NOTIFY_CMD on stdin (a command that sends it
to the operator's ops bot; nothing is sent when it is unset). Exit 1 only when something NEW failed; a machine still awake after the wait
or an unpushed commit is said, not failed.

Settings: the environment or BUILD_DIR/after_batch.env (KEY=VALUE, read, never run): WAKE_URL (the wake service's …/despertar address;
/estado is next to it), CLOSE_REPOS (other repositories to look at, paths separated by ':'; this repo is always first), CLOSE_MACHINES
(the machines that should sleep, by their names at the wake service, separated by ','; set it to yours. Unset: a built-in pair, and when
the wake service knows neither of them, every machine it lists), CLOSE_NOTIFY_CMD, AIBRIDGE_LANGS (the language of the block, a language
pack's tag such as es; English without it). BUILD_DIR itself comes from the environment (default /var/lib/bridgeai-build, as in the
build scripts).
"""
import argparse
import importlib.util
import shutil
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))


def _lang_module():
    """aibridge_lang.py with locales/ beside it: this program runs from the repository."""
    spec = importlib.util.spec_from_file_location("aibridge_lang", os.path.join(HERE, "..", "aibridge_lang.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


L = _lang_module()
# What the block says (the operator reads it), by a name the code uses; English here, the other languages in the packs.
TEXT = {
    "not_pushed": L.mark("{n} not pushed"),
    "no_remote": L.mark("no remote branch"),
    "clean": L.mark("everything committed and pushed"),
    "dirty": L.mark("{n} uncommitted file(s), {push}"),
    "untracked": L.mark("{n} new untracked file(s)"),
    "ab_timeout": L.mark("after_batch did not finish in 15 min"),
    "ab_nosummary": L.mark("after_batch: no summary"),
    "list_none": L.mark("5. List: local-notes (pending/blockers) not found: not looked at"),
    "list_fail": L.mark("5. List: could not look ({error})"),
    "list_unknown": L.mark(" · named and in no list: {ids}"),
    "list_lag": L.mark("5. List: {n} item(s) with commits since the last close and not marked done (check: finished or in progress): {items}"),
    "list_ok": L.mark("5. List: up to date with the commits since the last close"),
    "m_awake": L.markc("machine", "awake"),
    "m_asleep": L.markc("machine", "asleep"),
    "m_nodata": L.markc("machine", "no data"),
    "waited": L.mark(" (waited {min} min)"),
    "still_awake": L.mark("⚠️ close: {machines} still awake after {min} min"),
    "asleep_notice": L.mark("💤 close: {line}"),
    "head": L.mark("== CLOSE =="),
    "previous": L.mark("0. Sleep after the previous close ({when}): {line}"),
    "repos": L.mark("1. Repos:"),
    "p_repos": L.mark("repos with uncommitted or unpushed work"),
    "changelog": L.mark("   changelog not pushed: {worktree} has the entry for {shas} and main does not: commit and push it before deleting that worktree"),
    "p_changelog": L.mark("a deploy's changelog not pushed"),
    "gate": L.mark("   test gate.py running: pid {pid} ({script}{age}); if its test has ended it is an orphan with the system PATH: kill it by hand (this kills nothing)"),
    "gate_age": L.mark(", {min} min ago"),
    "p_gate": L.mark("test gate.py running"),
    "deploy": L.mark("2. Deploy: {result}"),
    "deploy_all": L.mark("every stack on the new image"),
    "deploy_some": L.mark("some stacks awake: the waker updates them when they go quiet"),
    "deploy_rc": L.mark("ended with rc {rc}"),
    "p_deploy": L.mark("the deploy failed"),
    "p_after_batch": L.mark("after_batch incomplete (a machine went to sleep or stopped answering; the baseline was neither compared nor saved)"),
    "new": L.mark("   NEW (people must be told): {names}"),
    "known": L.mark("   known: {names}"),
    "watched": L.mark("4. Sleep: a separate process watches it for up to {min} min (a notice on the desktop and in the next close)"),
    "waiting": L.mark("(waiting up to {min} min for {machines} to sleep, watching the wake service; Ctrl-C stops only the wait)"),
    "sleep": L.mark("4. Sleep: {line}"),
    "p_awake": L.mark("machines awake"),
    "no_wake": L.mark("4. Sleep: no WAKE_URL, not looked at"),
    "p_list": L.mark("list to review"),
    "ok": L.mark("CLOSE OK"),
    "pending": L.mark("CLOSE with pending items: {items}"),
    "p_new": L.mark("NEW failures"),
    "bot_fail": L.mark("(could not tell the ops bot: {error})"),
}


def language(conf):
    """The language of the block: the first of AIBRIDGE_LANGS (environment, else after_batch.env), else English."""
    return L.choose(langs=conf.get("AIBRIDGE_LANGS"))


def load_conf(build_dir=None):
    conf = {}
    path = os.path.join(build_dir or os.environ.get("BUILD_DIR", "/var/lib/bridgeai-build"), "after_batch.env")
    try:
        for line in open(path):
            m = re.match(r"\s*([A-Z_][A-Z0-9_]*)=(.*)$", line)
            if m:
                conf[m.group(1)] = m.group(2).strip().strip("'\"")
    except OSError:
        pass
    for k in ("WAKE_URL", "CLOSE_REPOS", "CLOSE_MACHINES", "CLOSE_NOTIFY_CMD", "AIBRIDGE_LANGS"):
        if os.environ.get(k):
            conf[k] = os.environ[k]
    return conf


def git(repo, *args):
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout


def repo_line(repo, lang=None):
    """One line: the repo's name, files not committed (tracked / new) and commits not pushed. None when it is not a repo here."""
    rc, top = git(repo, "rev-parse", "--show-toplevel")
    if rc != 0:
        return None
    _, st = git(repo, "status", "--porcelain")
    mod = sum(1 for l in st.splitlines() if l and not l.startswith("??"))
    new = sum(1 for l in st.splitlines() if l.startswith("??"))
    rc, ahead = git(repo, "rev-list", "--count", "@{u}..HEAD")
    _, branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    push = L.tr(TEXT["not_pushed"], lang, n=ahead.strip()) if rc == 0 else L.tr(TEXT["no_remote"], lang)
    clean = mod == 0 and rc == 0 and ahead.strip() == "0"
    text = f"{os.path.basename(top.strip())} ({branch.strip()}): " + (L.tr(TEXT["clean"], lang) if clean else L.tr(TEXT["dirty"], lang, n=mod, push=push)) \
        + ("; " + L.tr(TEXT["untracked"], lang, n=new) if new else "")
    return text, clean


def unshipped_changelogs(repo, path="aibridge/CHANGELOG.md"):
    """[(worktree, [deploy sha, ...])]: worktrees of REPO whose CHANGELOG has an entry ("## <sha> — date", written by ops/pipeline.sh
    deploy in its own worktree) that origin/main does not have: an entry never committed there is otherwise lost without a word.
    Never raises; a git failure gives [] (the close says nothing it cannot see)."""
    import re
    try:
        rc, main_txt = git(repo, "show", f"origin/main:{path}")
        rc2, wts = git(repo, "worktree", "list", "--porcelain")
        if rc != 0 or rc2 != 0:
            return []
        shipped = set(re.findall(r"^## (\w+) ", main_txt, re.M))
        out = []
        for line in wts.splitlines():
            if not line.startswith("worktree "):
                continue
            wt = line[len("worktree "):]
            rc3, diff = git(wt, "diff", "--", path)
            if rc3 != 0 or not diff:
                continue
            new = [h for h in re.findall(r"^\+## (\w+) ", diff, re.M) if h not in shipped]
            if new:
                out.append((wt, new))
        return out
    except (OSError, subprocess.SubprocessError):
        return []


def stray_gates(proc="/proc", uptime_s=None):
    """[(pid, script, cwd, age_s or None)]: gate.py processes of a test left running on THIS machine. A gate.py a test started can
    outlive it; once the temp folder with its docker/sudo stubs is gone it falls through to the real docker and sudo, and can stop real
    containers or change the card's power limit. A process counts when its script or its working folder is
    under /tmp or /var/tmp, or in a worktree (a folder named bridgeai-wt-*), or its environment carries GATE_TEST_PARENT or
    GATE_TEST_SENTINEL. Read from `proc` (a root folder, so the test can use a fake tree): never pgrep, never ssh, and nothing is killed.
    A battery that is running right now shows up too: look at its age. Never raises."""
    out = []
    try:
        names = os.listdir(proc)
    except OSError:
        return out
    try:
        up = uptime_s if uptime_s is not None else float(open(os.path.join(proc, "uptime")).read().split()[0])
    except (OSError, ValueError, IndexError):
        up = None
    for n in sorted((x for x in names if x.isdigit()), key=int):
        d = os.path.join(proc, n)
        try:
            argv = [x for x in open(os.path.join(d, "cmdline"), "rb").read().decode("utf-8", "replace").split("\0") if x]
        except OSError:
            continue
        script = next((x for x in argv[:4] if os.path.basename(x) == "gate.py"), None)   # python [-I] .../gate.py: not an editor or grep on it
        if not script:
            continue
        try:
            cwd = os.readlink(os.path.join(d, "cwd"))
        except OSError:
            cwd = ""
        if not os.path.isabs(script) and cwd:
            script = os.path.normpath(os.path.join(cwd, script))
        try:
            env = open(os.path.join(d, "environ"), "rb").read()
        except OSError:
            env = b""
        in_test = lambda path: path.startswith(("/tmp/", "/var/tmp/")) or "/bridgeai-wt-" in path   # noqa: E731
        if not (in_test(script) or in_test(cwd + "/") or b"GATE_TEST_PARENT=" in env or b"GATE_TEST_SENTINEL=" in env):
            continue
        age = None
        try:
            start = int(open(os.path.join(d, "stat")).read().rsplit(")", 1)[1].split()[19])
            if up is not None:
                age = max(0, int(up - start / os.sysconf("SC_CLK_TCK")))
        except (OSError, ValueError, IndexError):
            pass
        out.append((int(n), script, cwd, age))
    return out


def run_after_batch(lang=None):
    """(rc, NEW names, STILL names, its summary line) of ops/after_batch.py."""
    try:
        r = subprocess.run([sys.executable, os.path.join(HERE, "after_batch.py")], capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        return 2, [], [], L.tr(TEXT["ab_timeout"], lang)
    out = r.stdout + r.stderr
    new = re.search(r"NEW \(probably this batch\): (.*)", out)
    still = re.search(r"STILL failing: (.*)", out)
    summary = next((l.strip() for l in out.splitlines() if re.search(r"\d+ checks in|^INCOMPLETE:", l.strip())), L.tr(TEXT["ab_nosummary"], lang))
    names = lambda m: [x.strip() for x in m.group(1).split(",") if x.strip()] if m else []
    return r.returncode, names(new), names(still), summary


def wake_state(wake_url, fetch=None):
    """The wake service's /estado as a dict, or None when it did not answer or answered something else."""
    base = re.sub(r"/despertar.*$", "", wake_url.rstrip("/"))
    try:
        if fetch:
            data = fetch(base + "/estado")
        else:
            with urllib.request.urlopen(base + "/estado", timeout=10) as r:
                data = json.load(r)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def machines_awake(wake_url, machines, fetch=None):
    """{machine: True/False/None} from the wake service's /estado (None: not listed, or the service did not answer)."""
    data = wake_state(wake_url, fetch) or {}
    return {m: (data.get(m) or {}).get("despierta") if isinstance(data.get(m), dict) else None for m in machines}


DEFAULT_MACHINES = ("hv4", "accel1")    # without CLOSE_MACHINES


def watched_machines(conf, fetch=None):
    """The machines whose sleep the close reports: CLOSE_MACHINES, else DEFAULT_MACHINES; when the wake service answers and knows none of
    those (another installation), every machine it lists."""
    named = [m.strip() for m in conf.get("CLOSE_MACHINES", "").split(",") if m.strip()]
    if named:
        return named
    data = wake_state(conf["WAKE_URL"], fetch) or {}
    listed = sorted(m for m, v in data.items() if isinstance(v, dict) and "despierta" in v)
    if listed and not any(m in data for m in DEFAULT_MACHINES):
        return listed
    return list(DEFAULT_MACHINES)


def wait_asleep(wake_url, machines, minutes, every=30, fetch=None, sleep=time.sleep, now=time.monotonic):
    t0 = now()
    state = machines_awake(wake_url, machines, fetch)
    while minutes > 0 and any(v for v in state.values()) and now() - t0 < minutes * 60:
        sleep(every)
        state = machines_awake(wake_url, machines, fetch)
    return state, round((now() - t0) / 60, 1)


ID_IN_PARENS = re.compile(r"\(([^()]{1,200})\)")
ITEM_ID = re.compile(r"^[A-Z]{1,2}[0-9]{1,3}[a-z]?$")
SEC_ID = re.compile(r"^SEC-[A-Z]+-[0-9]+$")
LEAD_ID = re.compile(r"^([A-Z]{1,2}[0-9]{1,3}[a-z]?):\s")          # "S7: ..." at the start of a subject
ROW_ID = re.compile(r"^\|\s*([A-Z]{1,2}[0-9]{1,3}[a-z]?)\s*\|")
# Done is read from the status, never from free text: the cell right after the id starts with "**done" / "✅" (not "done on a branch",
# not "Step 1 done", not "(3) done": partial), or the row's last cell (the blockers' status) starts with "resolved" / "done". The words
# are the ones of every language pack (ops.closing.data.json).
def _any(key):
    """A regex alternation of those words; one that matches nothing when there are none."""
    return "(?:" + ("|".join(re.escape(w) for w in L.words("ops.closing", key)) or "(?!)") + ")"


DONE_FIRST = re.compile(r"^\**\s*(" + _any("done") + "(?! " + _any("on_branch") + r")|✅)", re.I)
DONE_LAST = re.compile(r"^\**\s*(" + _any("resolved") + "|" + _any("done") + r")(?!.*\b" + _any("on_branch") + r"\b)(?!.*\(" + _any("branch") + r"\b)",
                       re.I)   # done on a branch only is not done, in either column


def notes_dir(repo=None):
    """CLOSE_NOTES, else <main checkout>/local-notes (a linked worktree's common git dir is the main checkout's .git)."""
    if os.environ.get("CLOSE_NOTES"):
        return os.environ["CLOSE_NOTES"]
    try:
        common = subprocess.run(["git", "-C", repo or REPO, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return os.path.join(os.path.dirname(common), "local-notes") if common else None


def row_done(line):
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    return len(cells) > 1 and (bool(DONE_FIRST.match(cells[1])) or (len(cells) > 2 and bool(DONE_LAST.match(cells[-1]))))


def list_status(folder):
    """{id: done?} from the newest pending-*.md and blockers.md (or their names in another language); an id is done when ANY of its rows
    says so in its status."""
    if not folder or not os.path.isdir(folder):
        return None
    dated = re.compile("^" + _any("pending_notes") + r"-(\d{4}-\d{2}-\d{2})\.md$")
    newest = sorted((m.group(1), f) for f in os.listdir(folder) for m in [dated.match(f)] if m)[-1:]
    files = [f for _, f in newest] + [w + ".md" for w in L.words("ops.closing", "blocked_notes")]
    status = {}
    for f in files:
        try:
            lines = open(os.path.join(folder, f), encoding="utf-8", errors="replace").read().splitlines()
        except OSError:
            continue
        for line in lines:
            m = ROW_ID.match(line)
            if m:
                status[m.group(1)] = status.get(m.group(1), False) or row_done(line)
    return status


def ids_in_subject(subject):
    """Item ids a subject names: "S7: ..." at its start, and in each parenthesized group, per segment (split on , and ;), the id that opens
    the segment ("(S10 step 1)" -> S10; "(MiniMax H3, ...)" -> nothing), or every token when the segment is only ids ("P14/P15", "T4+T5",
    "K4-K6", "SEC-POL-14" skipped). Known limit: a segment opened by a name shaped like an id ("(T4 GPU)", "(A100, T4)") cannot be told from
    "(S10 step 1)"; an id no list knows only goes to the "named and in no list" line, a list id would show as to review."""
    out = []
    m = LEAD_ID.match(subject)
    if m:
        out.append(m.group(1))
    for group in ID_IN_PARENS.findall(subject):
        for seg in re.split(r"\s*[,;]\s*", group.strip()):
            words = seg.split()
            if not words:
                continue
            parts = [w.strip(".:") for w in re.split(r"[/+\-–]", words[0]) if w.strip(".:")] if not SEC_ID.match(words[0]) else []
            parts = [x for x in parts if not SEC_ID.match(x) and x not in ("SEC", "POL") and not x.isdigit()]   # "S5/SEC-POL-13" -> S5
            if parts and all(ITEM_ID.match(x) for x in parts):
                out += parts
    return out


def head_of(repo):
    for ref in ("origin/main", "HEAD"):
        r = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "-q", ref], capture_output=True, text=True, timeout=10)
        if r.returncode == 0 and r.stdout.strip():
            return ref, r.stdout.strip()
    return None, None


def commit_ids(repo, since_sha=None, since_time=None):
    """[(id, short hash)] named by the commits that reached main since the last close: `since_sha..origin/main` (a branch merged later is
    still seen, whatever its commit date), else commits after since_time. Raises RuntimeError when git cannot answer."""
    ref, _ = head_of(repo)
    if not ref:
        raise RuntimeError("no origin/main or HEAD")
    args = [f"{since_sha}..{ref}"] if since_sha else [ref, "--since=" + time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(since_time or 0))]
    r = subprocess.run(["git", "-C", repo, "log", *args, "--format=%h%x09%s"], capture_output=True, text=True, timeout=30)
    if r.returncode != 0 and since_sha:   # the recorded commit is gone (history rewritten): fall back to the date
        return commit_ids(repo, None, since_time)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "git log failed").strip()[:120])
    out = []
    for line in r.stdout.splitlines():
        h, _, subject = line.partition("\t")
        out += [(i, h) for i in ids_in_subject(subject)]
    return out


def list_lag(repo, folder, since_time=None, since_sha=None):
    """(lag, unknown): ids the commits name that the lists know but do not mark done [(id, [hashes])], and ids no list knows; None when
    there are no lists."""
    status = list_status(folder)
    if status is None:
        return None
    lag, unknown = {}, {}
    for i, h in commit_ids(repo, since_sha, since_time):
        if i not in status:
            unknown.setdefault(i, []).append(h)
        elif not status[i]:
            lag.setdefault(i, []).append(h)
    return sorted(lag.items()), sorted(unknown)


def last_close_path(conf):
    return os.path.join(conf.get("BUILD_DIR") or os.environ.get("BUILD_DIR", "/var/lib/bridgeai-build"), "out", "closing-last.json")


def list_step(conf):
    """The close's step 5 line and whether it is something pending. Never raises: a failure is said, and the window does not move."""
    try:
        rec = json.load(open(last_close_path(conf)))
    except (OSError, ValueError):
        rec = {}
    if not isinstance(rec, dict) or not isinstance(rec.get("at"), (int, float)) or rec["at"] < 1_000_000_000:
        rec = {}   # a corrupt or foreign record: start again from the last three days (it is rewritten after this look)
    if not isinstance(rec.get("sha"), str) or not re.fullmatch(r"[0-9a-f]{7,40}", rec.get("sha") or ""):
        rec.pop("sha", None)
    lang = language(conf)
    try:
        got = list_lag(REPO, notes_dir(), rec.get("at") or time.time() - 3 * 86400, rec.get("sha"))
        if got is None:
            return L.tr(TEXT["list_none"], lang), False
        lag, unknown = got
        _, sha = head_of(REPO)
    except Exception as e:   # noqa: BLE001 (the close must still print and alert; this step is informative)
        return L.tr(TEXT["list_fail"], lang, error=f"{type(e).__name__}: {str(e)[:80]}"), False
    try:
        os.makedirs(os.path.dirname(last_close_path(conf)), exist_ok=True)
        with open(last_close_path(conf) + ".tmp", "w") as f:
            json.dump({"at": int(time.time()), "sha": sha}, f)
        os.replace(last_close_path(conf) + ".tmp", last_close_path(conf))
    except OSError:
        pass
    extra = L.tr(TEXT["list_unknown"], lang, ids=", ".join(unknown[:8])) if unknown else ""
    if lag:
        # a commit that names an item is progress, not proof it is finished: these are to look at, mark done or note the progress
        items = ", ".join(f"{i} ({' '.join(hs[:3])})" for i, hs in lag)
        return L.tr(TEXT["list_lag"], lang, n=len(lag), items=items) + extra, True
    return L.tr(TEXT["list_ok"], lang) + extra, False


def sleep_line(state, took, lang=None):
    word = {True: "m_awake", False: "m_asleep", None: "m_nodata"}
    return ", ".join(f"{m} " + L.trc("machine", TEXT[word[v]], lang) for m, v in state.items()) \
        + (L.tr(TEXT["waited"], lang, min=f"{took:g}") if took else "")


def watch_path(conf):
    return os.path.join(conf.get("BUILD_DIR") or os.environ.get("BUILD_DIR", "/var/lib/bridgeai-build"), "out", "sleep-watch.json")


def sleep_watch(conf, machines, minutes, wait=None, notify=None, clock=time.time):
    """The detached half of --sleep-later: wait, record, tell. Returns the record."""
    wait = wait or (lambda: wait_asleep(conf["WAKE_URL"], machines, minutes))
    start = clock()
    state, took = wait()
    lang = language(conf)
    rec = {"started": int(start), "ended": int(clock()), "minutes": took, "state": state, "line": sleep_line(state, took, lang)}
    path = watch_path(conf)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w") as f:
            json.dump(rec, f)
        os.replace(path + ".tmp", path)
    except OSError:
        pass
    awake = [m for m, v in state.items() if v]
    text = (L.tr(TEXT["still_awake"], lang, machines=", ".join(awake), min=f"{took:g}") if awake else L.tr(TEXT["asleep_notice"], lang, line=rec["line"]))
    (notify or default_notify)(conf, text)
    return rec


def default_notify(conf, text):
    if shutil.which("notify-send") and (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        subprocess.run(["notify-send", "bridgeai", text], timeout=10, check=False)
    if conf.get("CLOSE_NOTIFY_CMD"):
        try:
            subprocess.run(shlex.split(conf["CLOSE_NOTIFY_CMD"]), input=text, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass


def spawn_watcher(minutes):
    """Start --sleep-watch detached: its own session, no inherited descriptors (the pipeline's lane lock stays the pipeline's)."""
    log = os.path.join(os.environ.get("BUILD_DIR", "/var/lib/bridgeai-build"), "logs", "sleep-watch.log")
    try:
        os.makedirs(os.path.dirname(log), exist_ok=True)
        out = open(log, "a")
    except OSError:
        out = subprocess.DEVNULL
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "--sleep-watch", "--wait-min", f"{minutes:g}"], stdin=subprocess.DEVNULL,
                     stdout=out, stderr=out, start_new_session=True, close_fds=True)


def main(argv=None, spawn=None):
    ap = argparse.ArgumentParser(description="the close of a round of work")
    ap.add_argument("--deploy-rc", type=int)
    ap.add_argument("--wait-min", type=float, default=25)
    ap.add_argument("--no-wait", action="store_true")
    ap.add_argument("--sleep-later", action="store_true")
    ap.add_argument("--sleep-watch", action="store_true")
    a = ap.parse_args(argv)
    conf = load_conf()
    if a.sleep_watch:
        if conf.get("WAKE_URL"):
            sleep_watch(conf, watched_machines(conf), a.wait_min)
        return 0
    lang = language(conf)
    lines, pending = [L.tr(TEXT["head"], lang)], []          # pending holds names of TEXT, translated at the end
    try:
        prev = json.load(open(watch_path(conf)))
        lines.append(L.tr(TEXT["previous"], lang, when=time.strftime('%d/%m %H:%M', time.localtime(prev['ended'])), line=prev['line']))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    repos = [REPO] + [os.path.expanduser(p) for p in conf.get("CLOSE_REPOS", "").split(":") if p.strip()]
    lines.append(L.tr(TEXT["repos"], lang))
    for r in repos:
        got = repo_line(r, lang)
        if got:
            lines.append("   " + got[0])
            if not got[1]:
                pending.append("p_repos")
    for wt, shas in unshipped_changelogs(REPO):
        lines.append(L.tr(TEXT["changelog"], lang, worktree=os.path.basename(wt), shas=", ".join(shas)))
        if "p_changelog" not in pending:
            pending.append("p_changelog")
    for pid, script, cwd, age in stray_gates(os.environ.get("CLOSE_PROC_DIR", "/proc")):
        lines.append(L.tr(TEXT["gate"], lang, pid=pid, script=script, age=L.tr(TEXT["gate_age"], lang, min=age // 60) if age is not None else ""))
        if "p_gate" not in pending:
            pending.append("p_gate")
    if a.deploy_rc is not None:
        if a.deploy_rc == 0:
            result = L.tr(TEXT["deploy_all"], lang)
        elif a.deploy_rc == 3:
            result = L.tr(TEXT["deploy_some"], lang)
        else:
            result = L.tr(TEXT["deploy_rc"], lang, rc=a.deploy_rc)
            pending.append("p_deploy")
        lines.append(L.tr(TEXT["deploy"], lang, result=result))
    rc, new, still, summary = run_after_batch(lang)
    lines.append(f"3. after_batch: {summary}")
    if rc == 3:      # a pass that lost a host (asleep or gone partway) checked nothing it could count: not a clean close
        pending.append("p_after_batch")
    if new:
        lines.append(L.tr(TEXT["new"], lang, names=", ".join(new)))
    if still:
        lines.append(L.tr(TEXT["known"], lang, names=", ".join(still)))
    if conf.get("WAKE_URL") and a.sleep_later and not a.no_wait:
        (spawn or spawn_watcher)(a.wait_min)
        lines.append(L.tr(TEXT["watched"], lang, min=f"{a.wait_min:g}"))
    elif conf.get("WAKE_URL"):
        minutes = 0 if a.no_wait else a.wait_min
        machines = watched_machines(conf)
        if minutes:
            print(L.tr(TEXT["waiting"], lang, min=f"{minutes:g}", machines=", ".join(machines)), flush=True)
        try:
            state, took = wait_asleep(conf["WAKE_URL"], machines, minutes)
        except KeyboardInterrupt:
            state, took = machines_awake(conf["WAKE_URL"], machines), None
        awake = [m for m, v in state.items() if v]
        unknown = [m for m, v in state.items() if v is None]
        lines.append(L.tr(TEXT["sleep"], lang, line=sleep_line(state, took, lang)))
        if awake:
            pending.append("p_awake")
    else:
        lines.append(L.tr(TEXT["no_wake"], lang))
    line5, behind = list_step(conf)
    lines.append(line5)
    if behind:
        pending.append("p_list")
    items = "; ".join(L.tr(TEXT[k], lang) for k in dict.fromkeys((["p_new"] if new else []) + pending))
    lines.append(L.tr(TEXT["ok"], lang) if not new and not pending else L.tr(TEXT["pending"], lang, items=items))
    block = "\n".join(lines)
    print(block)
    if new and conf.get("CLOSE_NOTIFY_CMD"):
        try:
            subprocess.run(shlex.split(conf["CLOSE_NOTIFY_CMD"]), input=block, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            print(L.tr(TEXT["bot_fail"], lang, error=type(e).__name__))
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
