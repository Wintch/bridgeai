#!/usr/bin/env python3
"""subs-fetch: download the subtitles of a whole YouTube channel/playlist, fast, without repeating work.

  subs-fetch <channel-or-playlist-url> <dir> --lang <xx>-orig [--pace fast|normal|slow] [--limit N] [--set-lang]
  subs-fetch --all <parent-dir>          resume EVERY channel run before (the ones listed in <parent-dir>/channels.json)
  subs-fetch --status <parent-dir>       a short summary: the total line, who is running, the incomplete channels with the most missing
  subs-fetch --status <parent-dir> --full  files on disk per channel, language, running or not, speed, what is left and the ETA
  subs-fetch --all <parent-dir> --new    only what appeared lately (newest 40 of each channel): cheap, for a schedule every few hours
  subs-fetch --all <parent-dir> --backlog N   only the INCOMPLETE channels, about N videos in all this run (shared out): the
                                         schedule's way to finish a backlog that a rate limit stopped, slice by slice
  --force                                run `--all` on the stack although /workdir/.worker-jobs gives the round to an always-on worker

When /workdir/.worker-jobs names the subtitle round (`subs-nuevos`), an always-on worker runs it (workers/WORKERS.md): `--all` on the
stack is refused (exit 4) unless --force, since it downloads the same videos twice on the same address's rate limit and dies with the
stack's next sleep or update (a job an agent left in the background there cannot promise a notice). One registered
channel of that folder still runs, with a warning line. `--status` is always allowed: it is the answer to "how is it going".

Complete means checked, never guessed: it is computed from the files and the channel listing, never from the last run's counters
(after a `--new` run or a rate limit those say "done" while a backlog is still waiting). A channel is COMPLETE only when every
video of its listing has a subtitle file, is known to have no captions in the language, or is known to be unavailable (private,
members only, removed: .unavailable.tsv, retried after 14 days like .nocaps.tsv). `--status` and the end of every run say it.
  (--all without --new first brings the newest 30 of EVERY channel, then goes on with the whole backlog)

Why it works this way (measured against running one yt-dlp per video):
  * A video costs only about 0.8 s of CPU. The time went into yt-dlp's `--sleep-requests`, which pauses on EVERY request (3 per
    video with the default client): `normal` cost 6.6 s a video of which almost all was waiting. The `ios` client needs 2 requests
    a video and gave the same files on English, Russian and Spanish channels, so it is the default (SUBS_CLIENT to change it).
  * Videos with no captions in the language (2 of 5 on one channel; shorts, streams, premieres) were asked for again on every
    run, because yt-dlp writes nothing to its archive on `--skip-download`. They are now remembered (.nocaps.tsv, retried after
    14 days) and so are the videos already on disk: the channel is listed ONCE, the ids still missing go to yt-dlp as a list.
  * `--convert-subs srt` started an ffmpeg per file (+0.45 s CPU a video); the VTT to SRT conversion is done here in Python.
  * The speed that is safe is set by the REQUEST rate of the whole address, not by the CPU. The pace profiles and the slot limit
    keep that rate low.

Rules it enforces (see SKILL_downloads.md): one job per channel folder, at most SUBS_SLOTS (2) channels at once, ONE rate limit
pauses every instance for SUBS_COOLDOWN_MIN (120) minutes, a soft block (captions held back, see NocapGuard) for
SUBS_SOFT_COOLDOWN_MIN (240), and either one ends the job with exit 75; a folder remembers its language.
"""
import argparse, fcntl, html, json, os, random, re, shutil, subprocess, sys, tempfile, time

# (--sleep-requests, --sleep-subtitles) in seconds. With `ios`: 2 requests and 1 subtitle download a video, plus ~1.5 s of work.
PACE = {"fast": (0.5, 1.5), "normal": (1, 2.5), "slow": (2, 6), "gentle": (8, 20)}
CLIENT = os.environ.get("SUBS_CLIENT", "ios")
# Channels downloading at once. What limits it is the request rate of the whole address: with more channels (five at `normal`) the
# site started answering without captions (a soft block, see NocapGuard). Raise it only after a long stretch with none.
SLOTS = int(os.environ.get("SUBS_SLOTS", "2"))
# The default pace is the most careful one: keeping the address out of trouble matters more than the hours a faster pace saves.
# With two channels, `gentle` (8 s between requests, 20 s between caption downloads) is roughly 200 videos an hour (~0.1 requests a
# second) and `slow` roughly 600 (~0.3 a second). A rate limit rests for 2 hours. SUBS_PACE and SUBS_COOLDOWN_MIN change them;
# `--pace-report` shows per day what a pace did, to move one step at a time.
DEFAULT_PACE = os.environ.get("SUBS_PACE", "gentle")
COOLDOWN_MIN = float(os.environ.get("SUBS_COOLDOWN_MIN", "120"))
# A soft block (captions silently held back) means the site is throttling this address harder than a single refusal, and an hour's
# rest is too little for it to relax: it gets a longer pause (4 hours) than a rate limit, always longer than COOLDOWN_MIN.
SOFT_COOLDOWN_MIN = float(os.environ.get("SUBS_SOFT_COOLDOWN_MIN", "240"))
# Speed and ETA are measured over RUNNING time: the seconds between two progress writes that are at most this far apart. A machine that was
# suspended, a long rest or a wait for a free slot makes a bigger gap, and wall-clock time over it would make the speed look
# tiny and the ETA huge. Progress is written every few seconds while a channel downloads, so 10 minutes is far above a normal gap.
ACTIVE_GAP_S = float(os.environ.get("SUBS_ACTIVE_GAP_S", "600"))
NOCAPS_RETRY_DAYS = 14
UNAVAILABLE_RETRY_DAYS = 14
BACKLOG_MIN_PER_CHANNEL = 20   # --backlog: no channel gets a slice smaller than this
# When NocapGuard trips, CANARY_N videos of the same channel that already have subtitles are asked again (see canary_check). At most
# CANARY_MAX checks a run; past that a tripped guard is a soft block, as before the check existed.
CANARY_N, CANARY_MAX, CANARY_TIMEOUT_S = 3, 10, 180
# yt-dlp errors that will not change by asking again soon. A transient error (network, 403, throttling) is not here: it is asked
# again next run. "Sign in to confirm you're not a bot" is a rate limit (LIMITED), checked before this.
UNAVAILABLE = re.compile(r"^ERROR: \[youtube\] ([A-Za-z0-9_-]{11}): .*?(private video|members|join this channel|video unavailable|"
                         r"has been removed|account associated with this video has been terminated|confirm your age|age-restricted)", re.I)
IDS_CACHE_HOURS = 6
# A full listing of a big channel is dozens of requests (thousands of videos are well over a hundred pages at the pace's sleep), and several
# channels added the same day would list at once next to the downloads. So: one full listing at a time on the whole address, and LIST_GAP_S of rest after it;
# a channel that already has a (stale) listing does not wait for its turn, it uses the old one and the new videos come through --new.
LIST_GAP_S = float(os.environ.get("SUBS_LIST_GAP_S", "300"))
LIMITED = re.compile(r"HTTP Error 429|Too Many Requests|confirm you.re not a bot|rate-limited", re.I)
ID_IN_NAME = re.compile(r"\[([A-Za-z0-9_-]{11})\][^\[\]]*$")
EXTRACTING = re.compile(r"\[youtube\] Extracting URL: \S*[?&]v=([A-Za-z0-9_-]{11})")
WRITING = re.compile(r"\[info\] Writing video subtitles to: (.+)$")
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
# A channel address comes from channels.json, which the person's agent can write, and it goes on to yt-dlp, which reads any argument that
# starts with "-" as an option (--config-locations with a config that holds --exec runs commands; an always-on worker runs this). So only
# a web address is taken (channel_url), and every yt-dlp and subs-fetch command built here puts it after "--".
WEB_URL = re.compile(r"https?://[^/]", re.I)
BARE_YOUTUBE = re.compile(r"(?://)?(?:(?:www\.|m\.|music\.)?youtube\.com|youtu\.be)/", re.I)
PLAYLIST_ID = re.compile(r"(?:PL|UU|LL|FL|OLAK5uy_)[A-Za-z0-9_-]{10,64}")
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")
HANDLE = re.compile(r"@[^\s/?#:]{1,100}")


# ---------- small pieces that are tested offline ----------
def vtt_to_srt(text):
    """WebVTT to SRT, tags removed. Same content ffmpeg gave, with no process started."""
    def stamp(t):
        parts = t.split(":")
        if len(parts) == 2:
            parts = ["00"] + parts
        h, m, s = parts
        return f"{int(h):02d}:{m}:{s.replace('.', ',')}"
    out, n = [], 0
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        lines = block.split("\n")
        i = next((k for k, l in enumerate(lines) if "-->" in l), None)
        if i is None:
            continue   # the WEBVTT header, NOTE and STYLE blocks
        m = re.match(r"\s*(\S+)\s+-->\s+(\S+)", lines[i])
        body = [html.unescape(re.sub(r"<[^>]+>", "", l)).strip() for l in lines[i + 1:]]
        body = [b for b in body if b]
        if not m or not body:
            continue
        n += 1
        out.append(f"{n}\n{stamp(m.group(1))} --> {stamp(m.group(2))}\n" + "\n".join(body) + "\n")
    return "\n".join(out)


def convert_file(path):
    """Replace <name>.vtt with <name>.srt; on any failure the .vtt is left alone."""
    if not path.endswith(".vtt") or not os.path.exists(path):
        return
    try:
        srt = vtt_to_srt(open(path, encoding="utf-8", errors="replace").read())
        if srt.strip():
            with open(path[:-4] + ".srt", "w", encoding="utf-8") as f:
                f.write(srt)
            os.unlink(path)
    except OSError:
        pass


def have_ids(directory):
    return {m.group(1) for f in os.listdir(directory) if f.endswith((".srt", ".vtt")) for m in [ID_IN_NAME.search(f)] if m}


def load_nocaps(directory, lang, now=None):
    """Ids known to have no captions in this language, seen less than NOCAPS_RETRY_DAYS ago."""
    now = now or time.time()
    out = set()
    try:
        for line in open(os.path.join(directory, ".nocaps.tsv")):
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 3 and parts[2] == lang and VIDEO_ID.match(parts[0]) and now - float(parts[1]) < NOCAPS_RETRY_DAYS * 86400:
                out.add(parts[0])
    except (OSError, ValueError):
        pass
    return out


def add_nocap(directory, vid, lang):
    with open(os.path.join(directory, ".nocaps.tsv"), "a") as f:
        f.write(f"{vid}\t{time.time():.0f}\t{lang}\n")


def load_unavailable(directory, now=None):
    """Ids yt-dlp called permanently unavailable (private, members only, removed), seen less than UNAVAILABLE_RETRY_DAYS ago."""
    now = now or time.time()
    out = set()
    try:
        for line in open(os.path.join(directory, ".unavailable.tsv")):
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 2 and VIDEO_ID.match(parts[0]) and now - float(parts[1]) < UNAVAILABLE_RETRY_DAYS * 86400:
                out.add(parts[0])
    except (OSError, ValueError):
        pass
    return out


def add_unavailable(directory, vid, why):
    with open(os.path.join(directory, ".unavailable.tsv"), "a") as f:
        f.write(f"{vid}\t{time.time():.0f}\t{why.lower()[:40]}\n")


def cached_listing(directory):
    """(ids, when listed) from .ids.cache, ([], 0) when the channel was never listed."""
    try:
        c = json.load(open(os.path.join(directory, ".ids.cache")))
        ids = [i for i in c.get("ids") or [] if isinstance(i, str) and VIDEO_ID.match(i)]
        return ids, float(c.get("ts") or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return [], 0.0


def channel_report(directory, lang, now=None):
    """How complete a channel is, from its files and its listing (never from the last run's counters).
    missing = listed videos with no subtitle file that are neither known caption-less nor known unavailable."""
    ids, ts = cached_listing(directory)
    listed = set(ids)
    have = have_ids(directory) if os.path.isdir(directory) else set()
    nocaps = load_nocaps(directory, lang, now) if lang else set()
    unav = load_unavailable(directory, now)
    missing = listed - have - nocaps - unav
    return {"listed": len(listed), "listing_ts": ts, "have": len(have & listed), "not_listed": len(have - listed),
            "nocaps": len((nocaps - have) & listed), "unavailable": len((unav - have - nocaps) & listed), "missing": len(missing),
            "complete": bool(listed) and not missing}


def report_line(name, rep, lang):
    state = "COMPLETE" if rep["complete"] else ("NOT LISTED YET" if not rep["listed"] else f"INCOMPLETE, {rep['missing']} missing")
    return (f"{name}: {state} ({rep['have']} of {rep['listed']} videos have {lang or '?'} subtitles, {rep['nocaps']} have none in that "
            f"language, {rep['unavailable']} unavailable)")


class NocapGuard:
    """Holds "no captions" findings back until they are believable.
    Asked too fast, the site may not refuse at all: it answers without captions (a soft block), and the answer looks like a genuine
    "no captions" although the same videos deliver them when asked again later at a calm pace. A real channel has a few caption-less videos (shorts, streams), not half of them,
    so a finding is only written to .nocaps.tsv after WINDOW more videos went by and the share of caption-less ones in the window stayed
    under LIMIT. Above it the job stops and everything pauses like for a rate limit; the held findings are dropped and asked again."""
    WINDOW, MIN, LIMIT = 30, 20, 0.5

    def __init__(self):
        self.n, self.held = 0, []

    def seen(self):
        self.n += 1

    def nocap(self, vid):
        self.held.append((self.n, vid))

    def degraded(self):
        w = min(self.n, self.WINDOW)
        return w >= self.MIN and sum(1 for pos, _ in self.held if pos > self.n - self.WINDOW) / w > self.LIMIT

    def ripe(self):
        """Findings that left the window while it looked healthy: safe to write down."""
        if self.degraded():
            return []
        out = [v for pos, v in self.held if pos <= self.n - self.WINDOW]
        self.held = [(pos, v) for pos, v in self.held if pos > self.n - self.WINDOW]
        return out

    def rest(self):
        """At the end of a run: whatever is still held, unless the window looked degraded."""
        out = [] if self.degraded() else [v for _, v in self.held]
        self.held = []
        return out

    def confirm(self):
        """A canary showed the site still delivers captions: every held finding is genuine. Returns them all; the window starts afresh."""
        out = [v for _, v in self.held]
        self.held = []
        return out


def canary_check(lang, candidates, pace):
    """Called when NocapGuard trips: is it the site, or the videos? Asks CANARY_N videos of the SAME channel that already have
    subtitles on disk. A site holding captions back holds theirs back too, so "captions" (every one delivered) means the caption-less run
    is genuine. This matters at the tail of a backlog, which is exactly the videos that never had captions: without this check the guard
    would call it a soft block, pause everything every round and the backlog would never move.
    Returns "captions", "none" (one or more got nothing: a soft block), "limited" (the site refused) or "unknown" (could not tell)."""
    candidates = sorted(candidates)
    if len(candidates) < CANARY_N:
        return "unknown"
    pick = random.sample(candidates, CANARY_N)
    tmp = tempfile.mkdtemp(prefix="subs-canary-")
    try:
        # --ignore-no-formats-error: with the `ios` client the site can answer with pictures only (SABR), and yt-dlp then ends
        # with "Requested format is not available" BEFORE it writes the captions it found. The canary without this flag got nothing
        # on videos that have captions and calls every tail of a backlog a soft block (build_cmd passes it too).
        cmd = ["yt-dlp", "--skip-download", "--write-subs", "--write-auto-subs", "--sub-langs", lang, "--no-warnings", "--newline",
               "--ignore-no-formats-error", "--sleep-requests", str(PACE[pace][0]), "--extractor-args", f"youtube:player_client={CLIENT}",
               "-o", os.path.join(tmp, "%(id)s.%(ext)s"), "--"] + ["https://www.youtube.com/watch?v=" + v for v in pick]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=CANARY_TIMEOUT_S)
        except (subprocess.TimeoutExpired, OSError):
            return "unknown"
        if LIMITED.search((r.stdout or "") + (r.stderr or "")):
            return "limited"
        got = {v for v in pick for f in os.listdir(tmp) if f.startswith(v + ".")}
        return "captions" if got == set(pick) else "none"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def todo_ids(all_ids, have, nocaps, limit=None):
    seen, out = set(), []
    for i in all_ids:   # newest first, as listed; duplicates (a video in two tabs) once
        if i not in have and i not in nocaps and i not in seen:
            seen.add(i)
            out.append(i)
    return out[:limit] if limit else out


def channel_url(value):
    """The http(s) address of a channel or playlist entry, or None when it is not one. A YouTube address written without the protocol, a
    playlist id, a channel id or an @handle is completed to the full address."""
    if not isinstance(value, str):
        return None
    v = value.strip()
    if not v or any(ord(c) < 32 or ord(c) == 127 for c in v):
        return None
    if WEB_URL.match(v):
        return v
    if BARE_YOUTUBE.match(v):
        return "https://" + v.lstrip("/")
    if PLAYLIST_ID.fullmatch(v):
        return "https://www.youtube.com/playlist?list=" + v
    if CHANNEL_ID.fullmatch(v):
        return "https://www.youtube.com/channel/" + v
    if HANDLE.fullmatch(v):
        return "https://www.youtube.com/" + v
    return None


def listing_url(url):
    if re.search(r"youtube\.com/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)/?$", url):
        return url.rstrip("/") + "/videos"   # a bare channel URL lists its tabs; the videos tab is the uploads
    return url


def build_cmd(todo_file, directory, lang, pace):
    rq, sub = PACE[pace]
    return ["yt-dlp", "--skip-download", "--write-subs", "--write-auto-subs", "--sub-langs", lang, "--no-overwrites",
            "--ignore-no-formats-error", "--sleep-requests", str(rq), "--sleep-subtitles", str(sub), "--no-warnings", "--newline",
            "--extractor-args", f"youtube:player_client={CLIENT}", "-o", os.path.join(directory, "%(title).150B [%(id)s].%(ext)s"),
            "-a", todo_file]


# ---------- shared state on disk: pause, slots, channel lock, registry, progress ----------
def cooldown_file(directory):
    return os.path.join(os.path.dirname(os.path.abspath(directory)), ".subs-cooldown")


def paused_line(left):
    """What a run that starts during a pause says. It is not a failure and made no request, so it avoids the words that Hermes's
    failing-job alarm looks for ("rate limit", 429): a paused run that uses them raises that alarm, and the agent then relaunches it
    and tells the person every request lengthens the block, when none was made."""
    return (f"subs-fetch: resting for {left / 60:.0f} more min (the site asked every instance to wait). Nothing started and no request "
            f"was made, so running it again changes nothing. Not an error: the schedule (subs-nuevos) goes on by itself when the rest ends.")


def cooldown_left(directory):
    """Seconds until the shared pause ends (0 = none). One instance hitting a rate limit pauses all of them: they share the address."""
    try:
        return max(0.0, float(open(cooldown_file(directory)).read().strip()) - time.time())
    except (OSError, ValueError):
        return 0.0


def start_cooldown(directory, minutes=None):
    """Pause every instance. Only ever extends the pause: a later, milder finding must not shorten a soft block's longer one."""
    end = time.time() + (COOLDOWN_MIN if minutes is None else minutes) * 60
    end = max(end, time.time() + cooldown_left(directory))
    with open(cooldown_file(directory), "w") as f:
        f.write(str(end))


HELD = set()   # lock files this process holds: a POSIX lock never refuses its own process, so it is tracked here


class _Held:
    """An open, locked file that forgets itself in HELD when closed (every caller just calls .close())."""
    def __init__(self, f, key):
        self.f, self.key = f, key

    def close(self):
        HELD.discard(self.key)
        self.f.close()


def _take(path):
    """A non-blocking POSIX lock on path, or None when another process holds it or this one already does."""
    key = os.path.abspath(path)
    if key in HELD:
        return None
    f = open(path, "a")
    try:
        fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    HELD.add(key)
    return _Held(f, key)


def try_slot(directory, slots=None):
    """A non-blocking lock on one of N slot files; returns the lock (keep it open while downloading) or None.
    Every lock here is POSIX (lockf), not flock: the always-on worker runs subs on the machine that holds the files while a hand run in
    the stack reaches them over NFS, and only POSIX locks exclude each other across that boundary (workers/WORKERS.md). POSIX locks
    belong to the process and any close of the file drops them, hence HELD and is_running() below."""
    parent = os.path.dirname(os.path.abspath(directory))
    for i in range(slots or SLOTS):
        got = _take(os.path.join(parent, f".subs-slot-{i}"))
        if got:
            return got
    return None


def channel_lock(directory):
    """Exclusive non-blocking lock on the channel folder: a second job on the same channel is refused."""
    return _take(os.path.join(directory, ".subs.lock"))


def is_running(directory):
    if os.path.abspath(os.path.join(directory, ".subs.lock")) in HELD:   # this process downloads it: never open and close the file
        return True
    try:
        f = channel_lock(directory)
    except OSError:   # read-only view (a throwaway container looking at the volume): cannot tell, say idle
        return False
    if f is None:
        return True
    f.close()
    return False


def registered_lang(directory):
    parent, name = os.path.split(os.path.abspath(directory))
    try:
        return json.load(open(os.path.join(parent, "channels.json")))[name]["lang"]
    except (OSError, ValueError, KeyError):
        return None


def remember_channel(directory, url, lang):
    """Record the channel next to its folder, so `--all` can resume it later without anyone naming it again."""
    parent, name = os.path.split(os.path.abspath(directory))
    path = os.path.join(parent, "channels.json")
    try:
        reg = json.load(open(path))
    except (OSError, ValueError):
        reg = {}
    if reg.get(name) != {"url": url, "lang": lang}:
        reg[name] = {"url": url, "lang": lang}
        with open(path, "w") as f:
            json.dump(reg, f, indent=1, sort_keys=True)


def write_progress(directory, prog):
    now, last = time.time(), prog.get("updated")
    if last is not None and 0 <= now - last <= ACTIVE_GAP_S:
        prog["active"] = prog.get("active", 0.0) + (now - last)      # running time: a suspension or a long rest is not counted
    prog["updated"] = now
    tmp = os.path.join(directory, ".subs-progress.json.tmp")
    try:
        with open(tmp, "w") as f:
            json.dump(prog, f)
        os.replace(tmp, os.path.join(directory, ".subs-progress.json"))
    except OSError:
        pass


def read_progress(directory):
    try:
        return json.load(open(os.path.join(directory, ".subs-progress.json")))
    except (OSError, ValueError):
        return None


FIRST_WAVE = 30   # --all without --new: the newest videos of every channel first
RECENT = 40   # --new looks at this many of the newest videos of each channel


class ListingPaused(Exception):
    """A rate limit started elsewhere while this channel waited for its turn to be listed."""


def try_list_turn(directory, now=None):
    """The turn to list a whole channel: one at a time per address, LIST_GAP_S after the last one ended. Returns the open lock or None."""
    parent = os.path.dirname(os.path.abspath(directory))
    f = _take(os.path.join(parent, ".subs-list-lock"))
    if f is None:
        return None
    try:
        last = os.path.getmtime(os.path.join(parent, ".subs-list-last"))
    except OSError:
        last = 0
    if (now or time.time()) - last < LIST_GAP_S:
        f.close()
        return None
    return f


def end_list_turn(directory, lock):
    """The listing is over (done or failed): the rest between listings starts now, and the turn is free."""
    try:
        open(os.path.join(os.path.dirname(os.path.abspath(directory)), ".subs-list-last"), "a").close()
        os.utime(os.path.join(os.path.dirname(os.path.abspath(directory)), ".subs-list-last"))
    except OSError:
        pass
    lock.close()


def list_ids(url, directory, recent=None, sleep=0.3):
    """All video ids of the channel, newest first. Cached for IDS_CACHE_HOURS so a /parar and /retomar does not list it again.
    recent=N lists only the N newest (one request) and puts the ones the cache did not know in front of it: what --new needs."""
    cache = os.path.join(directory, ".ids.cache")
    try:
        c = json.load(open(cache))
    except (OSError, ValueError):
        c = {}
    if not isinstance(c, dict):
        c = {}
    if c.get("ids"):   # the agent can write this file too: only video ids leave it (they become the lines of yt-dlp's batch list)
        c["ids"] = [i for i in c["ids"] if isinstance(i, str) and VIDEO_ID.fullmatch(i)] if isinstance(c["ids"], list) else []
    fresh = c.get("url") == url and time.time() - c.get("ts", 0) < IDS_CACHE_HOURS * 3600 and c.get("ids")
    if fresh and not recent:
        return c["ids"], False
    turn = None
    if not recent:   # a whole-channel listing waits for its turn; the newest-N one is a single request and goes straight out
        stale = c.get("url") == url and c.get("ids")
        waited = False
        while turn is None:
            turn = try_list_turn(directory)
            if turn:
                break
            if stale:   # an old listing is good enough today: the new videos arrive through --new, and the full one is redone on a later run
                print("subs-fetch: another channel is being listed (or just was); using this channel's older listing for now", flush=True)
                return c["ids"], False
            if not waited:
                print("subs-fetch: this channel was never listed; waiting for its turn (one listing at a time, with a rest between them)", flush=True)
                waited = True
            time.sleep(5)
            if cooldown_left(directory):
                raise ListingPaused()
    args = ["yt-dlp", "--flat-playlist", "--print", "%(id)s", "--no-warnings", "--sleep-requests", str(sleep)]   # the listing follows the pace too: a big channel is dozens of requests, not a burst
    if recent:
        args += ["--playlist-end", str(recent)]
    try:
        p = subprocess.run(args + ["--", url], capture_output=True, text=True, timeout=3600)
    finally:
        if turn:
            end_list_turn(directory, turn)
    limited = bool(LIMITED.search(p.stdout + p.stderr))
    ids = [l.strip() for l in p.stdout.splitlines() if VIDEO_ID.match(l.strip())]
    if ids and not limited:
        if recent and c.get("url") == url and c.get("ids"):
            merged = ids + [i for i in c["ids"] if i not in set(ids)]   # new ones first; the old full list behind them
            with open(cache, "w") as f:
                json.dump({"url": url, "ts": c.get("ts", 0), "ids": merged}, f)   # ts untouched: a full listing is still due
        elif not recent:
            with open(cache, "w") as f:
                json.dump({"url": url, "ts": time.time(), "ids": ids}, f)
    return ids, limited


# ---------- the work ----------
def run_channel(url, directory, lang, pace, limit, set_lang=False, new=False):
    os.makedirs(directory, exist_ok=True)
    known_lang = registered_lang(directory)
    lang = lang or known_lang
    if not lang:
        print("subs-fetch: say the language of the channel's own captions: --lang en-orig, ru-orig, es-orig, ... (no default: a wrong one "
              "downloads almost nothing, and a new folder has none registered yet)", flush=True)
        return 2
    if known_lang and known_lang != lang and not set_lang:
        print(f"subs-fetch: this folder is registered as {known_lang} and you asked for {lang}. A wrong language downloads almost nothing. "
              f"Use --lang {known_lang}, or --set-lang to change the registry on purpose.", flush=True)
        return 2
    lock = channel_lock(directory)
    if lock is None:
        print(f"subs-fetch: another job is already downloading into {directory}. Not starting a second one on the same channel.", flush=True)
        return 3
    left = cooldown_left(directory)
    if left:
        lock.close()
        print(paused_line(left), flush=True)
        return 75
    address = channel_url(url)
    if address is None:
        lock.close()
        print(f"subs-fetch: {os.path.basename(os.path.normpath(directory))}: {str(url)[:80]!r} is not a channel or playlist address "
              f"(https://www.youtube.com/@Name or https://www.youtube.com/playlist?list=...). Nothing done.", flush=True)
        return 2
    url = address
    slot, waited = try_slot(directory), False
    while slot is None:   # more channels than slots: wait for one, never hit the site with all of them at once
        if not waited:
            print(f"subs-fetch: {SLOTS} channels already downloading from this address; waiting for a free slot", flush=True)
            waited = True
        time.sleep(5)
        if cooldown_left(directory):
            lock.close()
            return 75
        slot = try_slot(directory)
    remember_channel(directory, url, lang)
    srt_before = sum(1 for f in os.listdir(directory) if f.endswith(".srt"))
    prog = {"pid": os.getpid(), "started": time.time(), "lang": lang, "pace": pace, "client": CLIENT, "all": 0, "todo": 0,
            "processed": 0, "written": 0, "nocaps": 0, "errors": 0, "finished": False}
    write_progress(directory, prog)
    try:
        ids, limited = list_ids(listing_url(url), directory, RECENT if new else None, PACE[pace][0])
    except ListingPaused:
        slot.close(); lock.close()
        print(paused_line(cooldown_left(directory)), flush=True)
        return 75
    if not ids:
        slot.close(); lock.close()
        print("subs-fetch: could not list the channel" + (" (RATE LIMITED)" if limited else "") + ". Nothing done.", flush=True)
        if limited:
            start_cooldown(directory)
            return 75
        return 1
    have = have_ids(directory)
    nocaps = load_nocaps(directory, lang)
    todo = todo_ids(ids, have, nocaps, limit)
    prog.update(all=len(ids), todo=len(todo), have=len(have & set(ids)), known_nocaps=len(nocaps & set(ids)))
    write_progress(directory, prog)
    print(f"subs-fetch: {len(ids)} videos in the channel, {len(have & set(ids))} already on disk, {len(nocaps & set(ids))} known to have no "
          f"{lang} captions, {len(todo)} to do; pace {pace}, client {CLIENT}", flush=True)
    code, no_caps_now, soft_blocked, canary, checks = 0, 0, False, None, 0
    unavailable = []   # (id, why) from yt-dlp's errors, written down at the end of a healthy run
    guard = NocapGuard()
    if todo:
        todo_file = os.path.join(directory, ".todo.txt")
        with open(todo_file, "w") as f:
            f.write("\n".join("https://www.youtube.com/watch?v=" + i for i in todo) + "\n")
        proc = subprocess.Popen(build_cmd(todo_file, directory, lang, pace), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        current, pending, last_check, last_write = None, None, time.time(), 0.0
        for line in proc.stdout:
            line = line.rstrip("\n")
            if LIMITED.search(line):
                limited = True
                start_cooldown(directory)
                proc.terminate()
                break
            m = EXTRACTING.search(line)
            if m:
                if pending:
                    convert_file(pending); pending = None
                current = m.group(1)
                prog["processed"] += 1
                guard.seen()
            elif WRITING.search(line):
                pending = WRITING.search(line).group(1).strip()
                prog["written"] += 1
            elif "There are no subtitles for the requested languages" in line and current:
                guard.nocap(current)
                prog["nocaps"] += 1
                no_caps_now += 1
            elif line.startswith("ERROR"):
                prog["errors"] += 1
                um = UNAVAILABLE.search(line)
                if um:
                    unavailable.append((um.group(1), um.group(2)))
                if prog["errors"] <= 5:
                    print(line[:160], flush=True)
            for vid in guard.ripe():
                add_nocap(directory, vid, lang)
            if guard.degraded():   # many "no captions": the site holding them back, or videos that never had any? Ask a canary.
                canary = canary_check(lang, have & set(ids), pace) if checks < CANARY_MAX else "unknown"
                checks += 1
                if canary == "captions":
                    found = guard.confirm()
                    for vid in found:
                        add_nocap(directory, vid, lang)
                    print(f"subs-fetch: {len(found)} recent videos had no {lang} captions, but {CANARY_N} videos of this channel that have "
                          f"subtitles still got them: the site is not holding captions back, these videos have none. Written down; going on.",
                          flush=True)
                elif canary == "limited":
                    limited = True
                    start_cooldown(directory)
                    proc.terminate()
                    break
                else:   # the canary got nothing too (or could not tell): a soft block, not a channel without captions
                    soft_blocked = True
                    start_cooldown(directory, SOFT_COOLDOWN_MIN)
                    proc.terminate()
                    break
            now = time.time()
            if now - last_write > 5:
                last_write = now
                write_progress(directory, prog)
            if now - last_check > 5:   # another instance may have hit the limit: stop too, same address
                last_check = now
                if cooldown_left(directory):
                    limited = True
                    proc.terminate()
                    break
        proc.wait()
        if pending:
            convert_file(pending)
        code = proc.returncode
    for f in os.listdir(directory):   # anything left from an interrupted run
        if f.endswith(".vtt"):
            convert_file(os.path.join(directory, f))
    if not limited and not soft_blocked:
        for vid in guard.rest():
            add_nocap(directory, vid, lang)
        # A real channel has a few private or members-only videos; most of a run "unavailable" is the site, not the videos.
        if len(unavailable) <= max(5, prog["processed"] // 2):
            for vid, why in unavailable:
                add_unavailable(directory, vid, why)
        else:
            print(f"subs-fetch: {len(unavailable)} of {prog['processed']} videos answered 'unavailable': not written down, asked again next run.", flush=True)
    prog["finished"] = not (limited or soft_blocked)
    write_progress(directory, prog)
    slot.close()
    lock.close()
    after = sum(1 for f in os.listdir(directory) if f.endswith(".srt"))
    record_metrics(directory, pace, prog, after - srt_before, "limited" if limited else "soft" if soft_blocked else "ok")
    print(f"subs-fetch: {after - srt_before} new subtitles, {after} in total in {directory}; {prog['processed']} videos looked at, "
          f"{no_caps_now} with no {lang} captions (remembered, not asked again for {NOCAPS_RETRY_DAYS} days), {prog['errors']} errors", flush=True)
    print("subs-fetch: " + report_line(os.path.basename(os.path.normpath(directory)), channel_report(directory, lang), lang), flush=True)
    if prog["errors"] and prog["errors"] * 5 > max(prog["processed"], 1):
        print("subs-fetch: MANY errors (more than 1 in 5): do not keep going blindly, look at the first lines above.", flush=True)
    if soft_blocked:
        why = {"none": f"and videos of this channel that HAVE subtitles got none either", "unknown": "and no canary could tell otherwise"}.get(canary, "")
        print(f"subs-fetch: SOFT BLOCK: more than {int(NocapGuard.LIMIT * 100)} % of the last {NocapGuard.WINDOW} videos answered with no captions, {why}. "
              f"That is the site holding captions back, not a channel without them. Nothing of the last {NocapGuard.WINDOW} was written down; "
              f"everything pauses {SOFT_COOLDOWN_MIN:.0f} minutes. Rerun later, with 2 channels at once and --pace gentle (both the defaults).", flush=True)
        return 75
    if limited:
        print("subs-fetch: RATE LIMITED by the site. Stopped, nothing retried. Tell the person; rerun the same command later "
              "(what is on disk is skipped). Waiting is usually right: each extra request can lengthen the block.", flush=True)
        return 75
    return 0 if code in (0, 101) else code


def record_metrics(directory, pace, prog, new_files, outcome):
    """One line per finished channel run in PARENT/.subs-metrics.jsonl: numbers only (no channel name), what pace_report reads."""
    try:
        parent = os.path.dirname(os.path.abspath(directory))
        row = {"ts": int(time.time()), "pace": pace, "slots": SLOTS, "secs": int(max(0.0, prog.get("active", time.time() - prog["started"]))), "videos": prog["processed"],
               "new": new_files, "errors": prog["errors"], "outcome": outcome}
        with open(os.path.join(parent, ".subs-metrics.jsonl"), "a") as f:
            f.write(json.dumps(row) + "\n")
    except (OSError, KeyError, TypeError):
        pass


def pace_report(parent, now=None):
    """Per day (UTC): runs, videos looked at, the speed while running (videos an hour, summed over the channels that ran), and the
    rate limits and soft blocks. A day with no event at a pace is a day that pace was safe; the next step up is tried only after one."""
    try:
        rows = [json.loads(l) for l in open(os.path.join(parent, ".subs-metrics.jsonl")) if l.strip()]
    except (OSError, ValueError):
        print("subs-fetch: no run recorded yet (PARENT/.subs-metrics.jsonl)")
        return 0
    days = {}
    for r in rows:
        d = time.strftime("%Y-%m-%d", time.gmtime(r["ts"]))
        x = days.setdefault(d, {"runs": 0, "videos": 0, "secs": 0, "limited": 0, "soft": 0, "paces": set(), "slots": set()})
        x["runs"] += 1; x["videos"] += r["videos"]; x["secs"] += r["secs"]
        x["limited"] += r["outcome"] == "limited"; x["soft"] += r["outcome"] == "soft"
        x["paces"].add(r["pace"]); x["slots"].add(r["slots"])
    for d in sorted(days):
        x = days[d]
        rate = x["videos"] / max(1.0, x["secs"]) * 3600
        clean = "CLEAN" if not (x["limited"] or x["soft"]) else f"{x['limited']} rate limit(s), {x['soft']} soft block(s)"
        print(f"{d}  pace {'/'.join(sorted(x['paces']))}  slots {'/'.join(str(n) for n in sorted(x['slots']))}  {x['runs']} runs  "
              f"{x['videos']} videos  ~{rate:.0f} an hour per channel running  {clean}")
    return 0


BRIEF_CHANNELS = 6   # the brief status names this many incomplete channels, the ones with the most videos missing


def status(parent, full=True):
    """full: one line per registered channel (how complete it is from the files and the channel listing, running or idle, speed, ETA).
    Not full (what `--status` prints by default): the total line, who is running, and the incomplete channels with the most videos missing, so
    the agent has a short thing to report instead of 16 lines to summarise (and repeat). The words COMPLETE, INCOMPLETE, RUNNING and PAUSED
    mean the same in both; the total line is identical (subs_new.py and /jobs read it)."""
    if not os.path.isdir(parent):
        print(f"subs-fetch: {parent} is not a folder")
        return 2
    try:
        reg = json.load(open(os.path.join(parent, "channels.json")))
    except (OSError, ValueError):
        reg = {}
    names = sorted(set(reg) | {d for d in os.listdir(parent) if d.endswith("_subs") and os.path.isdir(os.path.join(parent, d))})
    now = time.time()
    per_hour, left_total, complete, missing_total, incomplete = 0, 0, 0, 0, 0
    todo, going = [], []   # (missing, text) of the incomplete channels; names of the running ones
    for name in names:
        d = os.path.join(parent, name)
        lang = reg.get(name, {}).get("lang") or (registered_lang(d) if os.path.isdir(d) else None)
        rep = channel_report(d, lang, now)
        srt = [os.path.join(d, f) for f in os.listdir(d) if f.endswith(".srt")] if os.path.isdir(d) else []
        r10 = sum(1 for f in srt if now - os.path.getmtime(f) < 600)
        running = os.path.isdir(d) and is_running(d)
        prog = read_progress(d) if os.path.isdir(d) else None
        if rep["complete"]:
            state = "COMPLETE"
            complete += 1
        elif not rep["listed"]:
            state = "NOT LISTED YET (total unknown)"
            incomplete += 1
        else:
            state = f"INCOMPLETE: {rep['missing']} missing"
            missing_total += rep["missing"]
            incomplete += 1
        extra = ""
        if running and prog:
            remaining = max(0, prog.get("todo", 0) - prog.get("processed", 0))
            left_total += remaining
            extra = f"  RUNNING, this run: left {remaining} of {prog['todo']}"
            if prog.get("processed", 0) >= 5:
                rate = prog["processed"] / max(60.0, prog.get("active", prog["updated"] - prog["started"])) * 3600   # videos looked at an hour of running time
                extra += f", ~{remaining / rate:.1f} h running" if rate else ""
            per_hour += r10 * 6
        elif running:
            extra = "  RUNNING"
        age = f"listed {int((now - rep['listing_ts']) // 86400)} d ago" if rep["listing_ts"] else "never listed"
        if full:
            print(f"{name:28} {lang or '?':8} {rep['have']:5} of {rep['listed']:5} subtitled, {rep['nocaps']} no captions, "
                  f"{rep['unavailable']} unavailable  {state}{extra}  ({len(srt)} files, {age})")
        if running:
            going.append(name)
        if not rep["complete"]:
            todo.append((rep["missing"] if rep["listed"] else -1, name))
    left = cooldown_left(os.path.join(parent, "x"))
    summary = (f"total: {complete} of {len(names)} channels COMPLETE" + (f", {incomplete} not complete with {missing_total} videos missing" if incomplete else "")
          + (f"; about {per_hour} an hour now" if per_hour else "") + (f"; {left_total} left in the running jobs" if left_total else "") + "; "
          + (f"PAUSED by a rate limit for {left / 60:.0f} more min" if left else "no rate-limit pause"))
    if not full and names:
        print(summary)
        if going:
            print("RUNNING now: " + ", ".join(going))
        if todo:
            todo.sort(key=lambda x: (-x[0], x[1]))
            shown = [f"{n} ({'not listed yet' if m < 0 else str(m) + ' missing'})" for m, n in todo[:BRIEF_CHANNELS]]
            more = len(todo) - len(shown)
            print("Not complete, most missing first: " + ", ".join(shown) + (f", and {more} more" if more > 0 else "") + f". Every channel: `subs-fetch --status {parent} --full`.")
    else:
        print(summary)
    if incomplete:
        print(f"Not complete: say so with the numbers above. `subs-fetch --all {parent}` (or the schedule's --backlog) brings the rest.")
    return 0


def spawn_channel(url, directory, lang, pace, limit, new=False):
    # url, folder and language come from channels.json: the first two after "--", the language glued to its option
    cmd = [sys.executable, os.path.abspath(__file__), "--pace", pace] + ([f"--lang={lang}"] if lang else []) \
          + (["--limit", str(limit)] if limit else []) + (["--new"] if new else []) + ["--", str(url), directory]
    return subprocess.Popen(cmd)


DEFAULT_PARENT = os.environ.get("SUBS_PARENT", "/workdir/descargas")
WORKER_JOBS = os.environ.get("WORKER_JOBS_FILE", "/workdir/.worker-jobs")   # the same file gateway.py and start_hermes.sh read
SUBS_JOB_NAMES = ("subs-nuevos", "subs")
WORKER_OWNED_RC = 4


def worker_owned(parent, jobs_file=None):
    """True when PARENT is the person's subtitles folder (DEFAULT_PARENT) and /workdir/.worker-jobs gives its round to an always-on worker.
    The worker's own runs are pointed elsewhere (WORKER_JOBS_FILE) or mount only the subtitles folder, so they are never refused."""
    try:
        with open(jobs_file or WORKER_JOBS, encoding="utf-8", errors="replace") as f:
            names = set(f.read(4096).split())
    except OSError:
        return False
    return bool(names.intersection(SUBS_JOB_NAMES)) and os.path.realpath(parent) == os.path.realpath(DEFAULT_PARENT)


WORKER_OWNED_TEXT = ("subs-fetch: the subtitle round of this folder runs on an always-on machine ({jobs} names it): not started here, "
                     "it would fetch the same videos twice on one rate limit and stop with this stack's next sleep. New subtitles appear "
                     "by themselves every 3 hours; answer with `subs-fetch --status {parent}`. `--force` runs it here anyway.")
USAGE = ("subs-fetch (URL FOLDER | FOLDER | --all [PARENT] | --status [PARENT] | --pace-report [PARENT]) "
         "[--lang L] [--pace P] [--limit N] [--new] [--backlog N]")
EXAMPLES = (f"  new channel:     subs-fetch https://www.youtube.com/@Name {DEFAULT_PARENT}/name_subs --lang en-orig\n"
            f"  resume one:      subs-fetch {DEFAULT_PARENT}/name_subs\n"
            f"  resume all:      subs-fetch --all {DEFAULT_PARENT}      (options go after it: --all {DEFAULT_PARENT} --pace slow)\n"
            f"  how far:         subs-fetch --status {DEFAULT_PARENT}")


def known_channel(folder):
    """(url, lang) of a channel folder already registered in PARENT/channels.json, or None."""
    folder = os.path.abspath(folder)
    try:
        cfg = json.load(open(os.path.join(os.path.dirname(folder), "channels.json"))).get(os.path.basename(folder))
    except (OSError, ValueError, AttributeError):
        return None
    return (cfg["url"], cfg.get("lang")) if isinstance(cfg, dict) and cfg.get("url") else None


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("url", nargs="?"); ap.add_argument("directory", nargs="?")
    ap.add_argument("--all", metavar="PARENT", nargs="?", const=DEFAULT_PARENT,
                    help="resume every channel listed in PARENT/channels.json (default PARENT: %s)" % DEFAULT_PARENT)
    ap.add_argument("--status", metavar="PARENT", nargs="?", const=DEFAULT_PARENT,
                    help="print what is on disk per channel and what runs now (default PARENT: %s)" % DEFAULT_PARENT)
    ap.add_argument("--full", action="store_true", help="with --status: one line per channel (the default is a short summary)")
    ap.add_argument("--pace-report", metavar="PARENT", nargs="?", const=DEFAULT_PARENT,
                    help="per day: videos an hour, rate limits and soft blocks (numbers only), to pick the pace")
    ap.add_argument("--lang", default=None); ap.add_argument("--pace", choices=PACE, default=DEFAULT_PACE if DEFAULT_PACE in PACE else "gentle")
    ap.add_argument("--limit", type=int, help="at most N new videos per channel in this run")
    ap.add_argument("--set-lang", action="store_true", help="change the language registered for this folder")
    ap.add_argument("--new", action="store_true", help="only the newest %d videos of each channel (cheap; for a schedule)" % RECENT)
    ap.add_argument("--backlog", type=int, metavar="N", help="with --all: only the incomplete channels, about N videos in all this run")
    ap.add_argument("--force", action="store_true", help="run --all here although an always-on worker owns the round (/workdir/.worker-jobs)")
    ap.usage = USAGE
    a = ap.parse_args(argv)
    # The folder after an option that takes an optional one (`--all --pace slow /workdir/descargas`) lands in `url`: it is the parent.
    if a.url and not a.directory and os.path.isdir(a.url):
        for opt in ("all", "status", "pace_report"):
            if getattr(a, opt) == DEFAULT_PARENT:
                setattr(a, opt, a.url)
                a.url = None
                break
    if a.url and not a.directory and not (a.all or a.status or a.pace_report):
        known = known_channel(a.url)   # a registered channel folder alone: resume it (the url and language are remembered)
        if known:
            a.url, a.directory, a.lang = known[0], os.path.abspath(a.url), a.lang or known[1]
    if a.backlog is not None and (not a.all or a.new or a.limit or a.backlog < 1):
        ap.error("--backlog N goes with --all only (not with --new or --limit), N >= 1")
    if a.status:
        return status(a.status, full=a.full)
    if a.pace_report:
        return pace_report(a.pace_report)
    if a.all and not a.force and worker_owned(a.all):
        print(WORKER_OWNED_TEXT.format(jobs=WORKER_JOBS, parent=a.all), flush=True)
        return WORKER_OWNED_RC
    if a.url and a.directory and not a.force and worker_owned(os.path.dirname(os.path.abspath(a.directory))):
        print("subs-fetch: note: an always-on machine also fetches this folder every 3 hours; this one channel runs here as asked.", flush=True)
    if a.all:
        try:
            reg = json.load(open(os.path.join(a.all, "channels.json")))
        except (OSError, ValueError):
            print(f"subs-fetch: no {a.all}/channels.json yet: run it once per channel with a URL and a folder", flush=True)
            return 2
        left = cooldown_left(os.path.join(a.all, "_"))
        if left:
            print(paused_line(left), flush=True)
            return 75
        # One process per channel, all started at once: the slots (SUBS_SLOTS) decide how many download, the rest wait. Running them
        # one after the other would use a single slot.
        def wave(limit, names=None):
            procs = [spawn_channel(cfg["url"], os.path.join(a.all, name), cfg.get("lang") or a.lang, a.pace, limit, a.new)
                     for name, cfg in sorted(reg.items()) if names is None or name in names]
            return [p.wait() for p in procs]
        if a.backlog:
            reps = {name: channel_report(os.path.join(a.all, name), cfg.get("lang") or a.lang) for name, cfg in reg.items()}
            todo = sorted(n for n, r in reps.items() if not r["complete"])
            if not todo:
                print(f"subs-fetch: backlog: all {len(reg)} channels COMPLETE", flush=True)
                return 0
            per = max(BACKLOG_MIN_PER_CHANNEL, a.backlog // len(todo))
            print(f"subs-fetch: backlog: {len(todo)} channels not complete ({sum(reps[n]['missing'] for n in todo)} videos missing); "
                  f"up to {per} each this run", flush=True)
            codes = wave(per, set(todo))
            if 75 in codes:
                return 75
            return next((c for c in codes if c not in (0, 3)), 0)
        # Without --new or --limit: first the newest FIRST_WAVE videos of every channel (so a late-starting channel is not left behind a
        # channel with thousands of videos for hours), then the whole backlog.
        codes = wave(a.limit or (FIRST_WAVE if not a.new else None))
        if 75 not in codes and not a.new and not a.limit:
            codes += wave(None)
        if 75 in codes:
            return 75   # one rate limit stops the whole round: the other channels share the same address
        return next((c for c in codes if c not in (0, 3)), 0)   # 3 = that channel already runs elsewhere: fine
    if not (a.url and a.directory):
        ap.error("a channel needs a URL and a folder, or just its registered folder.\n" + EXAMPLES)
    return run_channel(a.url, a.directory, a.lang, a.pace, a.limit, a.set_lang, a.new)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
