#!/usr/bin/env python3
"""Web chat 👍/👎 into the same model verdicts as the Telegram reactions.

  python3 ops/web_ratings.py [--stack NAME]      (on the Docker host from ~/aibridge; telemetry.py collect also calls it)

On Telegram a reaction on a bot reply reaches the router through hermes_plugins/aibridge-feedback and becomes one "feedback" line in
the stack's .model-eval.jsonl, for the model that answered. The web chat (Open WebUI) has its own thumbs under each answer: a click
there is a row in Open WebUI's `feedback` table and nothing else, so web-only people's verdicts never reached ops/model_scores.py.
This reads those rows and writes the same counter line per vote, for the model that answered that message:

  1. Open WebUI's database (in the stack's open-webui container with `docker exec` when it runs, else from its persisted copy through a
     throwaway read-only container: the files are root's). The script that runs there (OWUI_SCRIPT) prints, per rating, only numbers
     and hashes: the rating (1, -1), when it was given or last changed, a hash of the feedback and of the message id, the time the rated
     answer started and the time of the next message in that chat (Open WebUI's chat_message table; for an older chat, the same two
     timestamps read inside SQLite from the chat's JSON). The reason, the comment, the snapshot of the chat that Open WebUI keeps with
     each rating and every message text stay inside SQLite: no query selects them.
  2. The stack's /workdir (the same two ways, from the brain container): the router's evaluation log and the person's sharing level.
     A rating counts for the last cloud call that answered between the start of the rated answer and the next message in that chat or
     the rating itself, whichever is first (at most TURN_MAX_S later): the router writes one line per cloud call when it ends, and the last one of a turn is the answer. A turn the home
     model answered has no evaluation line (the router logs cloud calls only), so its rating is left unmatched, as a Telegram reaction
     to a local answer is. Calls are not tied to a chat (the router's conversation hash is of the text), so a call of ANOTHER chat that
     ended inside that window can be taken instead: rare for one person, and the same approximation as the Telegram path.
  3. One line per new or changed vote in ops/web-ratings/<stack>.jsonl, in the router's format ("ts", "model", "mode", "session",
     "feedback": 1|-1|0, "msg": "web:<hash>") plus "src": "web"; a rating that disappeared from Open WebUI is a 0 (taken back), like
     removing a reaction. ops/model_scores.py reads these files next to the evaluation logs; the last vote per message counts.
     An unmatched rating gets a line with "model": null, so it is not looked up again until it changes (model_scores skips it).

A person whose sharing level is "nada" (/feedback data none: not even counts) gets nothing written while it is so (the level is read
at each collection: ratings still in Open WebUI count once the person raises it). No text of any kind is read out of either container, and the files written here hold counts and hashes only.
The output lives under ops/ (not in the stack's workdir): the person's agent cannot write it, and model_scores.py, which runs in a
container with ~/aibridge mounted, reads it there.
"""
import argparse, json, os, re, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.environ.get("WEB_RATINGS_DIR", os.path.join(HERE, "web-ratings"))
STACKS = os.path.join(HERE, "wake", "stacks.json")
OWUI_DB = "/app/backend/data/webui.db"
TURN_MAX_S = 3600        # a rated answer's calls are looked for at most this long after it started
CLOCK_SLACK_S = 5        # the answer's start time comes from the browser's clock; the router's from the host's
NAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

# Runs with the open-webui image's python3 (in the container, or a throwaway one with the data folder read-only): argv[1] = webui.db.
# Prints one JSON line per rating: numbers and hashes only. A database without the tables prints nothing.
OWUI_SCRIPT = r'''
import hashlib, json, re, sqlite3, sys
p = sys.argv[1]
def h(x):
    return hashlib.sha1(str(x).encode()).hexdigest()[:16]
def open_db():
    for q in ("mode=ro", "mode=ro&immutable=1"):      # a read-only mount cannot hold the WAL index: then read the file as it is
        try:
            c = sqlite3.connect("file:%s?%s" % (p, q), uri=True)
            c.execute("select count(*) from sqlite_master").fetchone()
            return c
        except sqlite3.Error:
            pass
    sys.exit("cannot open " + p)
c = open_db()
tabs = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
if "feedback" not in tabs:
    sys.exit(0)
ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
rows = c.execute("select id, json_extract(data, '$.rating'), json_extract(meta, '$.message_id'), json_extract(meta, '$.chat_id'), "
                 "created_at, updated_at from feedback where type = 'rating'").fetchall()
for fid, rating, mid, cid, created, updated in rows:
    t0 = t1 = None
    if isinstance(mid, str) and ID.match(mid) and isinstance(cid, str) and ID.match(cid):
        if "chat_message" in tabs:
            r = c.execute("select created_at from chat_message where id = ? and chat_id = ?", (mid, cid)).fetchone()
            if r and r[0] is not None:
                t0 = r[0]
                t1 = c.execute("select min(created_at) from chat_message where chat_id = ? and created_at > ?", (cid, t0)).fetchone()[0]
        if t0 is None and "chat" in tabs:
            r = c.execute("select json_extract(chat, '$.history.messages.\"' || ? || '\".timestamp') from chat where id = ?", (mid, cid)).fetchone()
            if r and r[0] is not None:
                t0 = r[0]
                t1 = c.execute("select min(json_extract(m.value, '$.timestamp')) from chat, json_each(chat.chat, '$.history.messages') m "
                               "where chat.id = ? and json_extract(m.value, '$.timestamp') > ?", (cid, t0)).fetchone()[0]
    try:
        rating = int(rating)
    except (TypeError, ValueError):
        rating = 0
    print(json.dumps({"id": h(fid), "msg": h(mid), "rating": rating if rating in (1, -1) else 0,
                      "at": updated or created, "t0": t0, "t1": t1}))
'''

# The stack's sharing level, then the newest part of the evaluation log (router.py rotates it past 5 MB to .model-eval.1.jsonl).
READ_WORKDIR = ("cat {d}/.compartir.json 2>/dev/null; echo; echo '#EVAL'; "
                "{{ tail -c 2000000 {d}/.model-eval.1.jsonl; tail -c 4000000 {d}/.model-eval.jsonl; }} 2>/dev/null")


def sh(*args, inp=None, timeout=120):
    return subprocess.run(args, input=inp, capture_output=True, text=True, timeout=timeout)


def inspect(name, fmt):
    r = sh("docker", "inspect", "-f", fmt, name)
    return r.stdout.strip() if r.returncode == 0 else ""


def mount_of(container, dest):
    return inspect(container, '{{range .Mounts}}{{if eq .Destination "%s"}}{{.Source}}{{end}}{{end}}' % dest)


# ---- the two readers (docker); the selftest passes fakes
def read_owui(stack):
    """Open WebUI's ratings of this stack as the script's output text, or None when they could not be read."""
    web = (stack.get("web") or [None])[0]
    if not web:
        return None
    if inspect(web, "{{.State.Running}}") == "true":
        r = sh("docker", "exec", "-i", "-w", "/", web, "python3", "-I", "-", OWUI_DB, inp=OWUI_SCRIPT)
    else:
        src, image = mount_of(web, "/app/backend/data"), inspect(web, "{{.Config.Image}}")
        if not (src and image):
            return None
        r = sh("docker", "run", "--rm", "-i", "--network", "none", "-v", f"{src}:/d:ro", "--entrypoint", "python3",
               image, "-I", "-", "/d/webui.db", inp=OWUI_SCRIPT, timeout=180)
    if r.returncode != 0:
        print(f"[{stack.get('name')}] web ratings: Open WebUI not read ({(r.stderr.strip().splitlines() or ['?'])[-1][:120]})")
        return None
    return r.stdout


def read_workdir(stack):
    """The sharing file and the evaluation log's tail as one text, or None."""
    brain = stack.get("brain")
    if brain and inspect(brain, "{{.State.Running}}") == "true":
        r = sh("docker", "exec", brain, "sh", "-c", READ_WORKDIR.format(d="/workdir"))
    else:
        src = (brain and mount_of(brain, "/workdir")) or stack.get("workdir")
        if not src:
            return None
        r = sh("docker", "run", "--rm", "--network", "none", "-v", f"{src}:/w:ro", "busybox:latest", "sh", "-c", READ_WORKDIR.format(d="/w"))
    return r.stdout if r.returncode == 0 else None


# ---- pure parts
def parse_owui(text):
    out = []
    for line in (text or "").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get("msg"), str) and d.get("rating") in (1, -1, 0):
            out.append(d)
    return out


def parse_workdir(text):
    """(level, evaluation lines that are model calls, oldest first). No sharing file = "uso", the default."""
    head, _, body = (text or "").partition("#EVAL")
    level = "uso"
    try:
        v = json.loads(head.strip() or "{}").get("level")
        level = v if v in ("nada", "uso", "todo") else "uso"
    except (ValueError, AttributeError):
        pass
    calls = []
    for line in body.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if (isinstance(e, dict) and isinstance(e.get("ts"), (int, float)) and e.get("model") and "feedback" not in e
                and not e.get("aux") and not e.get("sub") and e.get("mode") != "vision" and e.get("result") == "ok"):
            calls.append(e)
    calls.sort(key=lambda e: e["ts"])
    return level, calls


def answer_of(calls, t0, t1, at=None):
    """The cloud call that gave the rated answer: the last one between its start and the earliest of the next message in that chat
    and the rating itself (an answer is rated after it ended), at most TURN_MAX_S; None when there is none."""
    try:
        t0 = float(t0)
    except (TypeError, ValueError):
        return None
    end = t0 + TURN_MAX_S
    for t in (t1, at):
        try:
            end = min(end, float(t))
        except (TypeError, ValueError):
            pass
    hit = [e for e in calls if t0 - CLOCK_SLACK_S <= e["ts"] <= end + CLOCK_SLACK_S]
    return hit[-1] if hit else None


def last_votes(path):
    """{msg: last line written for it} from this stack's output file."""
    last = {}
    try:
        for line in open(path, encoding="utf-8"):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and isinstance(e.get("msg"), str):
                last[e["msg"]] = e
    except OSError:
        pass
    return last


def plan(ratings, prior, calls_of, now=None):
    """The lines to append. `ratings` = parsed Open WebUI rows, `prior` = last_votes(), `calls_of()` = the evaluation calls, read only
    when a vote needs a model (it is a docker call). A vote already written is not written again; a changed one keeps the model it
    was matched to; a rating gone from Open WebUI is a 0 for a vote that was not 0."""
    now = round(now if now is not None else time.time(), 1)
    lines, calls, seen = [], None, set()
    for r in ratings:
        key = "web:" + r["msg"]
        seen.add(key)
        old = prior.get(key)
        if old and old.get("feedback") == r["rating"]:
            continue
        ts = r.get("at") if isinstance(r.get("at"), (int, float)) else now
        if old and old.get("model"):
            lines.append({"ts": ts, "model": old["model"], "mode": old.get("mode"), "session": old.get("session", ""),
                          "feedback": r["rating"], "msg": key, "src": "web"})
            continue
        if calls is None:
            calls = calls_of()
        hit = answer_of(calls, r.get("t0"), r.get("t1"), r.get("at"))
        lines.append({"ts": ts, "model": hit["model"] if hit else None, "mode": hit.get("mode") if hit else None,
                      "session": (hit.get("session") or "")[:8] if hit else "", "feedback": r["rating"], "msg": key, "src": "web"})
    for key, old in prior.items():
        if key not in seen and old.get("model") and old.get("feedback") not in (0, None):
            lines.append({"ts": now, "model": old["model"], "mode": old.get("mode"), "session": old.get("session", ""),
                          "feedback": 0, "msg": key, "src": "web"})
    return lines


def collect_stack(stack, out_dir=None, owui=read_owui, workdir=read_workdir, now=None):
    """Append this stack's new votes; returns a one-line summary, or None when there was nothing to do."""
    name = stack.get("name") or ""
    if not NAME.match(name):
        return None
    text = owui(stack)
    if text is None:
        return None                                   # unreadable: never turn a read failure into "taken back"
    ratings = parse_owui(text)
    path = os.path.join(out_dir or OUT_DIR, f"{name}.jsonl")
    prior = last_votes(path)
    if not ratings and not prior:
        return None
    state = {}

    def calls_of():
        if "calls" not in state:
            state["level"], state["calls"] = parse_workdir(workdir(stack) or "")
        return state["calls"]

    lines = plan(ratings, prior, calls_of, now)
    if not lines:
        return None
    if "level" not in state:
        state["level"], state["calls"] = parse_workdir(workdir(stack) or "")
    if state["level"] == "nada":
        return f"[{name}] web ratings: sharing level none, {len(lines)} vote(s) not collected"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for ln in lines:
            f.write(json.dumps(ln, ensure_ascii=False) + "\n")
    matched = sum(1 for ln in lines if ln["model"])
    return f"[{name}] web ratings: {len(lines)} new vote line(s), {matched} matched to a model, {len(lines) - matched} unmatched"


def collect_all(stacks, out_dir=None, **readers):
    out = []
    for s in stacks:
        try:
            msg = collect_stack(s, out_dir, **readers)
        except Exception as e:                       # one stack must not stop the others
            msg = f"[{s.get('name')}] web ratings failed ({type(e).__name__}: {str(e)[:120]})"
        if msg:
            out.append(msg)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stack", help="only this stack (its name in ops/wake/stacks.json)")
    a = ap.parse_args()
    stacks = json.load(open(STACKS))["stacks"]
    if a.stack:
        stacks = [s for s in stacks if s.get("name") == a.stack]
    for line in collect_all(stacks) or ["web ratings: nothing new"]:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
