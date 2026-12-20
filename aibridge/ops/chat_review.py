#!/usr/bin/env python3
"""Turn a stretch of a person's Hermes conversations into something a reviewer can read in one sitting.

  ssh <docker-host> 'docker run --rm -i --entrypoint python3 -v ~/aibridge/hermes-config:/p:ro -v ~/aibridge/user1-workdir:/w:ro \
      aibridge-hermes-agent:latest - --own --hours 12 --mode text' < ops/chat_review.py > review.txt; chmod 600 review.txt

What people lived through with the bot is what it gets better from . The first explore night was 1.3 MB of raw state.db rows; read by hand it showed what no
metric did: a live location that interrupted every turn, a model that ranked first on speed and read worst. This is that
reading made repeatable. It opens state.db read-only (immutable) and:
- drops the copies Hermes makes when it compacts a conversation (the same rows again under the new session) and rows
  stored twice at the same instant, but keeps a notice that really happened again ("Your request was not processed"),
- folds runs of location pins into one line ("[17 location pins from 02:36]"),
- shows each tool round as one line (names and counts, how many results look like errors), never the results,
- cuts long messages (compaction summaries, pasted logs) and masks anything shaped like an API key,
- ends with counts: turns cut by a new message, approvals that expired, pins answered with a template, and tool results that
  failed, by cause (a terminal result counts by its exit code; a log that says "0 errors" is not a failure);
- counts promises to write later ("I'll let you know" and each language's own, PROMISES) in the bot's messages, split by whether the
  same turn (person's message to their next one) created something that will really write: `gateway notify` with a kind,
  `gateway agenda add`, `gateway desktop [NAME] open` (it arms its own warnings), a file in /workdir/jobs, a background command with
  notify_on_complete, or delegate_task (BACKING). An
  unbacked promise is one nothing will keep. Counts and the fixed phrase names only, in both modes. An offer is not a promise (the
  words inside a question, after "if you want", or denied: "I will not tell you"). "I'll tell you" and the phrases like it in each
  language count only with a "when" in the same sentence and not when the person is asked to write first ("write to me when you get
  there and I'll tell you"). A promise about something ending, made while a background job of an earlier turn that will notify is
  still running (its start was seen in this stretch), is counted apart, as backed by that job.

--mode text prints what was said: only on the operator's own stack (--own), for a tester from the day they were set up
(--tester-since YYYY-MM-DD, the day they agreed to the testing-stage policy; nothing before that day is read, in either mode), or when the person chose
`/feedback data all`. ops/review_stack.sh picks these flags from the registry (ops/sharing.py), so they are not typed by hand.
--mode structure (the default) prints the counts and the shape of each turn, no text at all: the careful-inspection rule
for everyone else. The person's choice (/feedback data, opinion.py) is read from their /workdir, mounted read-only at /w
(`-v ~/aibridge/stacks/NAME/workdir:/w:ro`; the main stack's is ~/aibridge/user1-workdir); `/feedback data none` refuses even the structure. The output is private either way: keep
it outside the repo, mode 600.

Languages: the phrases counted (promises, what backs one, a template reply) are data of each language pack (ops.chat_review.data.json) and
the labels of a cut turn are translated (locales/README.md). The script is piped into a container, so it uses the aibridge_lang.py and
locales/ installed there (ops/review_stack.sh mounts the Docker host's current ones over them); without them the labels are in English
and the summary says that promises and template replies were not counted.
"""
import argparse, collections, datetime, importlib.util, json, os, re, sqlite3, sys, time


class _English:
    """Stands in for aibridge_lang where it is not installed: labels in English, no phrases of any language."""
    mark = staticmethod(lambda text: text)
    markc = staticmethod(lambda context, text: text)
    trc = staticmethod(lambda context, text, code=None: text)
    choose = staticmethod(lambda *wanted, langs=None: "en")
    available = staticmethod(lambda: {})
    data = staticmethod(lambda area, code: {})


def _lang_module():
    """aibridge_lang.py with locales/: in the repository, else where the image installs it (`python3 -` has no __file__)."""
    places = ["/usr/local/lib/aibridge/aibridge_lang.py"]
    if "__file__" in globals():
        places.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "aibridge_lang.py"))
    for path in places:
        if os.path.isfile(path):
            try:
                spec = importlib.util.spec_from_file_location("aibridge_lang", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module
            except Exception as exc:      # a broken copy must not stop the review
                print(f"chat_review: cannot load {path} ({type(exc).__name__})", file=sys.stderr)
    return _English()


L = _lang_module()


def phrases(key):
    """The entries of `key` in every language pack's data, English's last, without repeats."""
    out = []
    for code in sorted(L.available(), key=lambda c: (c == "en", c)):
        for item in L.data("ops.chat_review", code).get(key) or []:
            if item not in out:
                out.append(item)
    return out


def pattern_of(key):
    """A regex alternation of the patterns `phrases(key)`; one that matches nothing when there are none."""
    return "(?:" + ("|".join(phrases(key)) or "(?!)") + ")"


def any_of(key):
    """A regex alternation of the words `phrases(key)`; one that matches nothing when there are none."""
    return "(?:" + ("|".join(re.escape(w) for w in phrases(key)) or "(?!)") + ")"


KEY = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|nvapi-[A-Za-z0-9_-]{8,}|gsk_[A-Za-z0-9]{8,}|AIza[0-9A-Za-z_-]{20,}|thk_[A-Za-z0-9_-]{16,}"
                 r"|[A-Za-z0-9_-]{40,})")
PIN = "[The user shared a location pin.]"
SEEN_PREFIX = re.compile(r"^\[\w{3} \d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d\d(?::?\d\d)?\] (?:\[reply in \w+\] )?")
# The notices Hermes writes for a cut turn, and the label counted for each.
CUT = {"Your request was not processed": L.markc("cut turn", "not processed"),
       "This turn did not complete": L.markc("cut turn", "not completed"),
       "Operation interrupted": L.markc("cut turn", "interrupted")}
ERRISH = re.compile(r"error|failed|timed? ?out|denied|not found|Traceback|BLOCKED", re.I)
# A log line that says there were no errors ("0 errors", "errors: 0") is not an error: subs-fetch prints one at the end of every
# healthy run, and the plain word match counted each as a failure (40-70 % "errors" on every stack).
ZERO_ERRORS = re.compile(r"\b(?:0|no|zero)\s+(?:errors?|failed|failures?)\b|\berrors?:\s*0\b|\bwithout errors?\b", re.I)
# The cause, by words only: the review never shows the text, but "denied" against "timed out" tells what to fix.
CAUSES = (("timeout", re.compile(r"timed? ?out", re.I)),
          ("rate limit", re.compile(r"rate[- ]?limit|\b429\b|too many requests", re.I)),
          ("denied", re.compile(r"denied|BLOCKED|not permitted|forbidden|refused", re.I)),
          ("not found", re.compile(r"not found|no such file|does not exist", re.I)),
          ("traceback", re.compile(r"Traceback")))


def cause_of(text):
    return next((name for name, rx in CAUSES if rx.search(text)), "other")


def error_kind(content):
    """None for a tool result that looks fine, else a short cause. A terminal result is JSON with an exit code and that decides:
    0 or none (a job started in the background) is fine whatever the output says. Anything else falls back to the words."""
    try:
        d = json.loads(content)
    except ValueError:
        d = None
    if isinstance(d, dict) and ("exit_code" in d or "error" in d):
        code, err = d.get("exit_code"), d.get("error")
        if not err and (code is None or code == 0):
            return None
        return cause_of(f"{err or ''} {d.get('output') or ''}"[:600]) if (err or code) else None
    head = ZERO_ERRORS.sub("", content[:600])
    return cause_of(head) if ERRISH.search(head) else None
# A promise to write to the person later, by phrase: (name counted, pattern) of each language's data. A phrase that can also mean "I am
# writing it now" carries a word of later in its pattern.
PROMISES = tuple((name, re.compile(pattern, re.I)) for name, pattern in phrases("promises"))
# Phrases that are also plain talk: a promise only with a WHEN in the same sentence, and not as the answer to "write to me then".
WHEN_PROMISES = tuple((name, re.compile(pattern, re.I)) for name, pattern in phrases("when_promises"))
WHEN = re.compile(pattern_of("when"), re.I)
PERSON_FIRST = re.compile(pattern_of("person_first"), re.I)
SENTENCE_END = re.compile(r"\n|[.!](?=\s|$)|\?(?!\w)")
IF_WANTED = pattern_of("if_wanted")
DENIED = re.compile(r"(?<!\w)" + any_of("denied") + " $", re.I)
ENDING = re.compile(pattern_of("ending"), re.I)
JOB_MAX_S = 6 * 3600          # a background job not heard of for this long no longer backs anything
JOB_DONE = re.compile(r"Background process (proc_\w+) (?!matched)[^\n]*\(exit code")
# What backs one, in a tool call of the same turn (the call's name and arguments as stored).
# Opening a desktop place gets its own warnings ("closes soon", "closed"): the gate sends them to the person's bot through the wake service
# (PLACE_NOTIFY_URL). That backs a "I will warn you before it closes" even though no notice command was run in the turn.
# `gateway desktop [NAME] open`, any language's words.
BACKING = re.compile(r"gateway\s+" + any_of("backing_verbs") + r"\s+" + any_of("backing_kinds") + r"\b"
                     r"|gateway\s+agenda\s+" + any_of("agenda_add") + r"\b|/workdir/jobs/|notify_on_complete\W{0,6}true|\bdelegate_task\b"
                     r"|gateway\s+" + any_of("backing_desktop_nouns") + r"(?:\s+[\w.-]+)?\s+" + any_of("backing_desktop_verbs") + r"\b", re.I)


def is_offer(head, tail, mark):
    """Whether a match is not a promise: HEAD and TAIL are its sentence before and after it, MARK the sentence's end."""
    if DENIED.search(head) or re.search(IF_WANTED, head, re.I) or re.search(IF_WANTED + r"\s*$", tail, re.I):
        return True
    if mark != "?" or "\u00bf" in tail:     # "I'll tell you when it ends, <inverted question mark>ok?": the question is apart from the promise
        return False
    rest, comma, tag = tail.rpartition(",")
    return not (comma and len(tag.split()) <= 2)      # "..., ok?" is a tag on a promise; any other question is an offer


def promise_list(text):
    """[(phrase name, the sentence is about something ending)] for the promises in one message."""
    text, found = text or "", []
    for name, rx in PROMISES + WHEN_PROMISES:
        for m in rx.finditer(text):
            start = max([0] + [e.end() for e in SENTENCE_END.finditer(text, 0, m.start())])
            stop = SENTENCE_END.search(text, m.end())
            head, tail = text[start:m.start()], text[m.end():stop.start() if stop else len(text)]
            sentence = head + m.group() + tail
            if is_offer(head, tail, stop.group() if stop else ""):
                continue
            if (name, rx) in WHEN_PROMISES and (not WHEN.search(sentence) or PERSON_FIRST.search(sentence)):
                continue
            found.append((name, bool(ENDING.search(sentence))))
            break                                     # one per phrase and message
    return found


def promises_in(text):
    """The fixed names of the promise phrases in one message (empty when none)."""
    return [name for name, _ in promise_list(text)]


def follow_jobs(pending, content, ts):
    """Keep PENDING {process id: start time} of the background jobs that will tell when they end, from a tool result or a message."""
    try:
        d = json.loads(content)
    except ValueError:
        d = None
    if isinstance(d, dict) and str(d.get("session_id", "")).startswith("proc_"):
        if d.get("notify_on_complete") is True and d.get("status") is None:
            pending[d["session_id"]] = ts
        elif d.get("status") in ("exited", "killed", "not_found"):
            pending.pop(d["session_id"], None)
    for m in JOB_DONE.finditer(content):
        pending.pop(m.group(1), None)
    for k in [k for k, t in pending.items() if ts - t > JOB_MAX_S]:
        del pending[k]


def backs(tool_calls_json):
    """True when one of these tool calls creates something that will write to the person later."""
    return bool(BACKING.search(tool_calls_json or ""))


# The bot's canned "shall I find a restaurant nearby?" answer to a location pin.
TEMPLATE = re.compile(any_of("find_words") + ".{0,60}" + any_of("restaurant_words"), re.I)
SHOWN = {"nada": "none", "uso": "usage", "todo": "all"}   # the stored sharing level as the word to print


def sharing(workdir):
    """What the person lets the administrator look at (/feedback data, opinion.py), as stored: "nada", "uso" (the default) or "todo"."""
    try:
        v = json.load(open(f"{workdir}/.compartir.json")).get("level")
    except (OSError, ValueError, AttributeError):
        return "uso"
    return v if v in ("nada", "uso", "todo") else "uso"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--db", default="/p/state.db")
    ap.add_argument("--mode", choices=("structure", "text"), default="structure")
    ap.add_argument("--cut", type=int, default=1500, help="longest message shown in text mode")
    ap.add_argument("--tz", type=float, default=-3, help="hours from UTC for the times shown")
    ap.add_argument("--workdir", default="/w", help="the person's /workdir, mounted read-only: where their sharing choice lives")
    ap.add_argument("--own", action="store_true", help="the operator's own stack: text mode without the person's consent file")
    ap.add_argument("--tester-since", metavar="YYYY-MM-DD", help="a tester (ops/testers.json): text mode, and nothing before that day")
    a = ap.parse_args()
    level = sharing(a.workdir)
    if level == "nada":
        print("The person chose /feedback data none: their use is not reviewed (neither structure nor text).")
        return 0
    if a.mode == "text" and level != "todo" and not a.own and not a.tester_since:
        print(f"The person shares «{SHOWN[level]}»: structure only. To read the text they must choose /feedback data all (or --own on your own stack).")
        return 0
    tz = datetime.timezone(datetime.timedelta(hours=a.tz))
    hm = lambda t: datetime.datetime.fromtimestamp(t, tz).strftime("%H:%M:%S")
    db = sqlite3.connect(f"file:{a.db}?immutable=1", uri=True)
    since = time.time() - a.hours * 3600
    if a.tester_since:
        try:
            start = datetime.datetime.strptime(a.tester_since, "%Y-%m-%d").replace(tzinfo=tz).timestamp()
        except ValueError:
            print(f"--tester-since {a.tester_since!r} is not a date (YYYY-MM-DD): nothing reviewed.")
            return 2
        since = max(since, start)
    rows = db.execute("select session_id, role, content, tool_calls, timestamp from messages where timestamp > ? "
                      "order by timestamp, id", (since,)).fetchall()
    seen, out, stats = {}, [], collections.Counter()
    causes = collections.Counter()
    tools, errs, pins, pin_t, sess = collections.Counter(), 0, 0, None, None
    first_user = {}
    lang = L.choose()
    turn = {"promises": [], "backed": False}         # the promises of the current turn, and whether something there backs them
    unbacked = collections.Counter()
    pending = {}                                     # background jobs still running that will tell when they end

    def close_turn():
        for names, job_runs in turn["promises"]:
            if turn["backed"]:
                stats["promises to write later: backed"] += 1
            elif job_runs:
                stats["promises to write later: backed by an earlier turn's job"] += 1
            else:
                stats["promises to write later: NOT backed"] += 1
                unbacked.update(names)
        turn["promises"], turn["backed"] = [], False

    def flush_tools():
        nonlocal tools, errs
        if tools:
            out.append("   [tools: " + ", ".join(f"{k}×{v}" for k, v in tools.most_common())
                       + (f"; {errs} results that look like errors" if errs else "") + "]")
        tools, errs = collections.Counter(), 0

    def flush_pins():
        nonlocal pins, pin_t
        if pins:
            out.append(f"[{pins} location pins since {pin_t}]")
        pins, pin_t = 0, None

    burst = {t for t, n in collections.Counter(int(r[4]) for r in rows).items() if n >= 3}   # same second; floats differ
    for sid, role, content, tc, ts in rows:
        content = content or ""
        # each compaction stores the conversation's tail again under the same message time, as the model saw it: with
        # the "[Sun 2026-01-01 19:28:22 -03] [reply in Russian] " prefix the original row lacks (the "every message
        # stored twice" seen; three compactions made four copies)
        sig = (role, SEEN_PREFIX.sub("", content, count=1), tc)
        if sig in seen and (int(seen[sig]) == int(ts) or int(ts) in burst):
            continue                                   # a duplicated row, or a compaction copy: the old rows come back in
        if role in ("tool", "user"):
            follow_jobs(pending, content, ts)
        seen[sig] = ts                                 # one burst with one timestamp (in a new session, or since
                                                       # in the same one); a notice that really happened again
                                                       # has its own time
        if role == "tool":
            stats["tool results"] += 1
            kind = error_kind(content)
            if kind:
                errs += 1
                stats["tool results that look like errors"] += 1
                causes[kind] += 1
            if "timed out without user response" in content:
                stats["expired approvals"] += 1
            continue
        if role == "system" or role == "session_meta":
            continue
        if role == "user" and content.startswith(PIN) and len(content) < 400:
            flush_tools()
            pins += 1
            pin_t = pin_t or hm(ts)
            stats["pins"] += 1
            continue
        flush_pins()
        if sid != sess or role == "user":
            close_turn()
        if sid != sess:
            flush_tools()
            out.append(f"\n######## session …{sid[-8:]}")
            sess = sid
        if role == "assistant" and tc:
            if backs(tc):
                turn["backed"] = True
            for x in json.loads(tc):
                tools[(x.get("function") or x).get("name") or "?"] += 1
            if not content.strip():
                continue
        flush_tools()
        if role == "user":
            stats["messages from the person"] += 1
            first_user.setdefault(sid, ts)
        cut = next((v for k, v in CUT.items() if role == "assistant" and content.startswith(k)), None)
        if cut:
            cut = L.trc("cut turn", cut, lang)
            stats[f"cut turns: {cut}"] += 1
        if role == "assistant" and not cut:
            found = promise_list(content)
            if found:
                turn["promises"].append(([n for n, _ in found], bool(pending) and all(end for _, end in found)))
        if role == "assistant" and TEMPLATE.search(content[:300]) and len(content) < 400:
            stats["template replies to a pin"] += 1
        if a.mode == "structure":
            kind = "compaction" if "[CONTEXT COMPACTION" in content else cut or ("attachment" if content.startswith("[The user sent") else "")
            out.append(f"{hm(ts)} {role:9s} {len(content):6d} chars {kind}")
        else:
            text = KEY.sub("[hidden]", content)
            if len(text) > a.cut:
                text = text[:a.cut] + f" [...+{len(text) - a.cut}]"
            out.append(f"==== {hm(ts)} {role}\n{text}")
    flush_tools()
    flush_pins()
    close_turn()
    print("\n".join(out))
    print("\n== summary", f"(last {a.hours:g} h, {len(first_user)} sessions with messages)")
    for k, v in sorted(stats.items()):
        print(f"  {k}: {v}")
    if not PROMISES:
        print("  no language data here: promises to write later and template replies were not counted")
    if unbacked:
        print("  promises NOT backed, by phrase: " + ", ".join(f"{k} {v}" for k, v in unbacked.most_common()))
    if causes:
        print("  tool errors by cause: " + ", ".join(f"{k} {v}" for k, v in causes.most_common()))


if __name__ == "__main__":
    sys.exit(main())
