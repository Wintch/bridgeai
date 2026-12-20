#!/usr/bin/env python3
"""Offline check of ops/telemetry.py's stage checks (ops/stage_expect.json): the new gw/wakes columns, the recipe of a log line, the
background that takes a sample out, the median and one-sample rules, learned E, and resolve after clean samples in a row.
Run: python3 -I ops/telemetry_stages_selftest.py"""
import importlib.util, os, sqlite3, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("tel", os.path.join(HERE, "telemetry.py"))
tel = importlib.util.module_from_spec(spec); spec.loader.exec_module(tel)
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        fails.append(name)


alerts, resolved = [], []
tel.notify.alert = lambda key, text, quiet=0: (alerts.append((key, text)), True)[1]
tel.notify.resolve = lambda key, text=None: (resolved.append(key), True)[1]

# ---- the stage table parses and every judged row says how
conf = tel.stage_conf()
check("stage_expect.json loads", conf is not None)
for st in conf["stages"]:
    if st.get("check") == "telemetry":
        ok = st.get("source") in ("wakes", "turns", "gw", "router_local") and "k" in st and "min_n" in st
        check(f"stage {st['id']} ({st.get('card') or st.get('where')}): source, k and min_n", ok, st)
    elif st.get("check") == "none":
        check(f"stage {st['id']}: not judged, and says why", bool(st.get("why_not")))
unseen = {st["id"]: sorted(set(st.get("exclude") or []) - set(tel.BG_SEEN)) for st in conf["stages"] if st.get("check") == "telemetry"}
check("every judged stage excludes only codes this db can tell (the rest are in not_seen), else it would never be judged",
      {k: v for k, v in unseen.items() if v} == {}, unseen)
no_idle = sorted({st["gateway"] for st in conf["stages"] if st.get("check") == "telemetry" and st.get("source") == "gw"
                  and "B1" in (st.get("exclude") or [])} - set(conf["warm_within_s"]))
check("every gateway of a stage that excludes cold starts has its idle time (warm_within_s)", no_idle == [], no_idle)
ids = [st.get("id") for st in conf["stages"]]
check("stage ids are unique (they name the alert keys)", len(ids) == len(set(ids)), ids)
check("no LAN address in the stage table", "192.168." not in open(tel.STAGE_EXPECT).read() and "10.0." not in open(tel.STAGE_EXPECT).read())

# ---- migration: an older db gets the new columns, rows kept
tmp = tempfile.mkdtemp()
tel.DB = os.path.join(tmp, "state", "telemetry.db")
os.makedirs(os.path.dirname(tel.DB))
old = sqlite3.connect(tel.DB)
old.executescript("""create table gw(stack, ts real, gateway, host, ok int, fallback int, seconds real, gpu_seconds real, cpu_seconds real,
                     mb_in real, mb_out real, error, down, unique(stack, ts, gateway));
                     create table wakes(stack, ts real, reason, seconds real, outcome, unique(stack, ts, outcome));""")
old.execute("insert into gw values('a', 1, 'image', 'h', 1, 0, 3, 0, 0, 0, 0, '', '')")
old.commit(); old.close()
c = tel.db()
cols = [r[1] for r in c.execute("pragma table_info(gw)")]
check("gw gets recipe, predicted_s, cold, limit_w and the home model timings",
      all(x in cols for x in ("recipe", "predicted_s", "cold", "limit_w", "prompt_n", "pp_tps", "tg_tps", "llm")), cols)
check("wakes gets first_boot", "first_boot" in [r[1] for r in c.execute("pragma table_info(wakes)")])
check("the old row is still there, its new fields NULL", c.execute("select seconds, cold, recipe from gw").fetchall() == [(3.0, None, None)])
c.close()
c = tel.db()   # a second open adds nothing twice
check("migration runs once", [r[1] for r in c.execute("pragma table_info(gw)")].count("cold") == 1)

# ---- recipe of a log line
R = tel.gw_recipe
check("recipe from the line itself", R({"gateway": "image", "recipe": "image q=photo", "quality": "fast"}) == "image q=photo")
check("image without recipe: rebuilt from quality", R({"gateway": "image", "ok": True, "quality": "fast"}) == "image q=fast")
check("image --ref without recipe", R({"gateway": "image", "ok": True, "ref": True}) == "image q=better ref")
check("a chained video's part is never a whole job", R({"gateway": "makevideo", "part": 1, "of": 3}) == "makevideo part")
check("whole video without recipe: from secs", R({"gateway": "makevideo", "secs": 5}) == "makevideo s=5")
check("router line: no recipe", R({"gateway": "router", "route": "local"}) is None)
check("a GPU wake this job started, and one it found already going", (R({"gateway": "gpu_wake", "ok": True}),
      R({"gateway": "gpu_wake", "ok": True, "shared": True})) == ("gpu_wake", "gpu_wake shared"))

# ---- ingest through collect_stack: the new fields land in their columns
now = time.time()
lines = [{"ts": now - 50, "gateway": "image", "host": "gpu-x", "ok": True, "seconds": 2.4, "quality": "fast", "cold": 0, "limit_w": 130},
         {"ts": now - 40, "gateway": "makevideo", "host": "gpu-x", "ok": True, "seconds": 99.0, "recipe": "makevideo s=2", "predicted_s": 97,
          "cold": 1},
         {"ts": now - 30, "gateway": "router", "host": "local", "ok": True, "llm": "pc", "prompt_n": 3000, "pp_tps": 480.5, "tg_tps": 36.0,
          "cold": True}]
tel.stack_read = lambda s, since, last_id=-1: {"turns": [], "delegs": [], "running": 0}
tel.store_delegations = lambda *a: None
tel.store_diag = lambda *a: None
tel.stack_errors = lambda s: []
tel.stack_run_log = lambda s: None
tel.stack_gateway_log = lambda s, since: [tel.gw_normalize(tel.gw_clean(d)) for d in lines]
tel.collect_stack(c, {"name": "st", "brain": "b"}, now, now - 300, True, [])
got = {r[0]: r[1:] for r in c.execute("select gateway, recipe, predicted_s, cold, limit_w, prompt_n, pp_tps, tg_tps, llm from gw where stack='st'")}
check("image row: recipe rebuilt, cold 0, limit 130", got["image"][:4] == ("image q=fast", None, 0, 130.0), got["image"])
check("video row: recipe and predicted_s kept, cold 1", got["makevideo"][:3] == ("makevideo s=2", 97.0, 1), got["makevideo"])
check("router local row: the home model's timings and host", got["router"][4:] == (3000, 480.5, 36.0, "pc"), got["router"])

# ---- wake journal lines: first boot flag
W = tel.wake_row
r1 = W("2026-12-01 10:00:00 [demo-a] ready after 21.5s (telegram)")
r2 = W("2026-12-01 10:00:00 [demo-a] ready after 140.2s (telegram) first on this image")
check("a usual wake: first_boot 0", r1 and r1[3:] == (21.5, "ok", 0), r1)
check("the first wake on a new image: first_boot 1", r2 and r2[3:] == (140.2, "ok", 1), r2)
check("a timeout: first_boot unknown", W("2026-12-01 10:00:00 [demo-a] boot did not finish")[4:] == ("timeout", None))
check("another line: none", W("2026-12-01 10:00:00 [demo-a] waking (telegram)") is None)

# ---- a malformed number in a container's log never stops the ingest
check("a finite number only (Infinity, 1e400 and NaN are not)", (tel._num(float("inf")), tel._num(float("nan")), tel._num(2.5)) == (None, None, 2.5))
check("a count is a whole number in range", (tel._count(1e400), tel._count(-1), tel._count(1e12), tel._count(4096.0)) == (None, None, None, 4096))
bad = [{"ts": now - 20, "gateway": "router", "host": "local", "ok": True, "llm": "pc", "prompt_n": float("inf"), "pp_tps": float("inf"),
        "predicted_s": float("inf"), "limit_w": float("-inf")}]
tel.stack_gateway_log = lambda s, since: [tel.gw_normalize(tel.gw_clean(d)) for d in bad]
try:
    tel.collect_stack(c, {"name": "st2", "brain": "b"}, now, now - 300, True, [])
    row = c.execute("select prompt_n, pp_tps, predicted_s, limit_w from gw where stack='st2'").fetchall()
    check("a line with prompt_n 1e400 is stored with those fields empty, and the ingest goes on", row == [(None, None, None, None)], row)
except Exception as e:   # noqa: BLE001
    check("a line with prompt_n 1e400 is stored with those fields empty, and the ingest goes on", False, repr(e))
n_ok = tel.gw_normalize({"ts": now, "gateway": "router", "route": "home", "host": "pc", "ok": True, "seconds": 3.0, "llm": "pc", "pp_tps": 400.0})
n_bad = tel.gw_normalize({"ts": now, "gateway": "router", "route": "home", "host": "pc", "ok": False, "error": "gate", "seconds": 0.4})
got = ((n_ok["host"], n_ok["ok"], n_ok["error"], n_ok["llm"], n_ok["pp_tps"]), (n_bad["host"], n_bad["ok"], n_bad["error"]))
check("a home call by name: its own ok and timings kept; a failed one stays a failure with host and reason",
      got == (("home", True, None, "pc", 400.0), ("home", False, "pc: gate")), got)
check("the report knows the home route", "home" in tel.ROUTER_ROUTES)
idx = {r[1] for r in c.execute("select * from sqlite_master where type='index'")}
check("the host table and gw have their time indexes (the B8 and B1/B4 lookups)", {"host_ts", "gw_host_ts"} <= idx, idx)

# ---- slow_stages on a fresh db
tel.DB = os.path.join(tmp, "s2", "telemetry.db")
c = tel.db()
hosts = {"gpu-x": {"gpu": "RTX 3060 Ti 8 GB: image, video"}, "pc": {"card": "GTX 1070 Ti"}, "other": {"gpu": "a 6 GB card"}}
T = [now - 12000]


def gw(host, secs, recipe="image q=fast", gateway="image", cold=None, limit=None, ok=1, gap=10, stack="st", **kw):
    """One job line `gap` seconds after the previous one ended (a gap under the service's idle time keeps it warm)."""
    T[0] += gap + (secs or 0)
    c.execute("insert into gw(stack, ts, gateway, host, ok, fallback, seconds, recipe, cold, limit_w, prompt_n, pp_tps, llm) "
              "values(?,?,?,?,?,0,?,?,?,?,?,?,?)",
              (stack, T[0], gateway, host, ok, secs, recipe, cold, limit, kw.get("prompt_n"), kw.get("pp_tps"), kw.get("llm")))
    return T[0]


def run():
    del alerts[:], resolved[:]
    tel.slow_stages(c, conf, hosts, now)
    return [k for k, _ in alerts]


def excl(stage, ts):
    r = c.execute("select excluded from stage_samples where stage=? and ts=?", (stage, ts)).fetchone()
    return r[0] if r else None


first = gw("gpu-x", 2.5, gap=500)
for _ in range(5):
    gw("gpu-x", 2.5)
check("five warm images at 2.5 s: nothing", run() == [])
check("the first image after a long pause is a cold start (its worker had exited), even with no cold flag", excl("image_fast", first) == "B1",
      excl("image_fast", first))
t1 = gw("gpu-x", 40.0, cold=1)
t2 = gw("gpu-x", 40.0, gap=100)
t3 = gw("gpu-x", 40.0, limit=100)
check("a cold start, a job after the idle time and a run at another power limit: taken out, no alert", run() == [], alerts)
check("each excluded sample keeps why (B1 from the gateway, B1 from the pause, B3)", [excl("image_fast", t) for t in (t1, t2, t3)] == ["B1", "B1", "B3"],
      [excl("image_fast", t) for t in (t1, t2, t3)])
gw("gpu-x", 9.0)
keys = run()
check("one clean run over 3x E alerts at once, on its own key", keys == ["slow1:image_fast:gpu-x"] and "far over" in alerts[0][1], alerts)
gw("gpu-x", 9.0)
gw("gpu-x", 9.0)
keys = run()
med = [t for k, t in alerts if "median" in t]
check("then the median of the last 5 (9 s) over max(1.5 E, E + a) on the stage key: not swallowed by the one-run alert's quiet time",
      keys == ["slow:image_fast:gpu-x"] and med and "median 9.0 s (n=5)" in med[0] and "2.7 s expected" in med[0], alerts)
check("the alert names the card and the host", med and "RTX 3060 Ti (gpu-x)" in med[0], med)
check("the median alert says what was excluded in its span and why",
      med and "excluded: 2 cold start, 1 power limit not the profile's" in med[0], med)
check("nothing raised again without new samples", run() == [])
gw("gpu-x", 2.5); gw("gpu-x", 2.5)
run()
check("two clean runs: not resolved yet", resolved == [], resolved)
gw("gpu-x", 2.5)
run()
check("three clean runs in a row: both keys resolved", resolved == ["slow:image_fast:gpu-x", "slow1:image_fast:gpu-x"], resolved)

# what else ran on the host: a swap in between makes the next job cold, a job beside it is B4 (any stack)
v = gw("gpu-x", 100.0, recipe="makevideo s=2", gateway="makevideo")
after_video = gw("gpu-x", 2.5, gap=5)
run()
check("an image right after a video on the same host: cold (the gate may have swapped the services)", excl("image_fast", after_video) == "B1",
      excl("image_fast", after_video))
gw("gpu-x", 2.5)
beside = gw("gpu-x", 9.0)
c.execute("insert into gw(stack, ts, gateway, host, ok, fallback, seconds, recipe) values('other-stack', ?, 'makevideo', 'gpu-x', 1, 0, 100, "
          "'makevideo s=2')", (beside - 6 + 100,))   # began 3 s into the image
run()
check("an image while another stack's video ran on the same GPU: B4", excl("image_fast", beside) == "B4", excl("image_fast", beside))
T[0] += 200

# a row already judged is never looked at again; a row from the last minutes waits for its neighbours
calls = []
_bg = tel.background
tel.background = lambda *a: (calls.append(a[2]), _bg(*a))[1]
run()
check("rows judged on an earlier look: their background is not read again", calls == [], len(calls))
recent = now - 60
c.execute("insert into gw(stack, ts, gateway, host, ok, fallback, seconds, recipe) values('st', ?, 'image', 'gpu-x', 1, 0, 2.5, 'image q=fast')",
          (recent,))
run()
check("a job from the last 15 minutes is not judged yet (a job beside it may not have written its line)", excl("image_fast", recent) is None)
tel.background = _bg

# a code this db cannot see makes the sample unknown, never clean
st_x = {"id": "x", "exclude": ["B2"], "check": "telemetry"}
check("a stage that excludes B2 (not seen here): every sample is '?'", tel.background(st_x, {}, now, c, conf) == "?")

# a run older than hard_max_age_s raises no one-run alert
old_t = now - 2 * 86400
for i, secs in enumerate((2.5, 30.0)):
    c.execute("insert into gw(stack, ts, gateway, host, ok, fallback, seconds, recipe) values('st', ?, 'image', 'gpu-x', 1, 0, ?, 'image q=fast')",
              (old_t + 40 * i, secs))
run()
check("a run older than hard_max_age_s: no one-sample alert", not [t for _, t in alerts if "one run" in t] and excl("image_fast", old_t + 40) == "",
      (alerts, excl("image_fast", old_t + 40)))

# a card with no documented E learns first (8d), and a host whose card is unknown is never judged
gw("pc", 30.0, gap=500)
for _ in range(4):
    gw("pc", 30.0)
check("1070 Ti image fast: still learning after 4 clean samples, no alert", run() == [] and tel.meta_get(c, "stage_e:image_fast_1070:pc") is None)
gw("pc", 12.0)
run()
check("after min_n samples the learned E is frozen (median 30 s)", float(tel.meta_get(c, "stage_e:image_fast_1070:pc") or 0) == 30.0)
for _ in range(5):
    gw("other", 60.0)
check("a host whose card matches no stage row: no sample", run() == [] and
      c.execute("select count(*) from stage_samples where grp='other'").fetchone()[0] == 0)

# a failed job or a CPU fallback is never a timing sample
gw("gpu-x", 99.0, ok=0)
check("a failed job is not a sample", run() == [] and c.execute("select count(*) from stage_samples where value=99").fetchone()[0] == 0)

# video: the 2 s row (documented E) and the other lengths learned per recipe
gw("gpu-x", 100.0, recipe="makevideo s=2", gateway="makevideo", gap=500)
for _ in range(3):
    gw("gpu-x", 100.0, recipe="makevideo s=2", gateway="makevideo")
gw("gpu-x", 400.0, recipe="makevideo s=5", gateway="makevideo")
for _ in range(3):
    gw("gpu-x", 400.0, recipe="makevideo s=5", gateway="makevideo")
check("video 2 s at 100 s and 5 s at 400 s: nothing", run() == [], alerts)
check("5 s learned on its own group", float(tel.meta_get(c, "stage_e:video_len:gpu-x makevideo s=5") or 0) == 400.0)
for _ in range(3):
    gw("gpu-x", 560.0, recipe="makevideo s=5", gateway="makevideo")
keys = run()
check("5 s at 560 s three times (over 1.3 x 400): the learned row alerts", "slow:video_len:gpu-x makevideo s=5" in keys, alerts)
gw("gpu-x", 0, recipe="makevideo part", gateway="makevideo")
check("a part line is never a video sample", c.execute("select count(*) from stage_samples where grp like '%part%'").fetchone()[0] == 0)

# GPU host wakes: learned over learn_days (the gateway times them to the gate answering), a shared wake is not a sample
for v in (20.0, 22.0, 21.0, 20.0, 22.0):
    gw("gpu-x", v, recipe="gpu_wake", gateway="gpu_wake")
gw("gpu-x", 3.0, recipe="gpu_wake shared", gateway="gpu_wake")
check("GPU wakes: five samples inside the first learn_days are not frozen yet, the shared one left out",
      (run(), tel.meta_get(c, "stage_e:gpu_wake:gpu-x"),
       c.execute("select count(*) from stage_samples where stage='gpu_wake' and value=3").fetchone()[0]) == ([], None, 0), alerts)

# the home model's prefill: a rate, low is slow, learned first; short prompts are not measured; a busy other slot is B7
for _ in range(5):
    gw("local", None, recipe=None, gateway="router", llm="pc", prompt_n=1000, pp_tps=50.0)
check("short prompts (under min_prompt_n): not samples", run() == [] and
      c.execute("select count(*) from stage_samples where stage='prefill_1070'").fetchone()[0] == 0)
for i in range(10):
    c.execute("insert into stage_samples values('prefill_1070', 'pc', ?, 500, '')", (now - 9 * 86400 + i,))
p1 = gw("local", 20.0, recipe=None, gateway="router", llm="pc", prompt_n=8000, pp_tps=150.0)
T[0] -= 25
p2 = gw("local", 20.0, recipe=None, gateway="router", llm="pc", prompt_n=8000, pp_tps=140.0, stack="st3")
run()
check("two long home-model calls at the same time: both B7 (the other slot was busy)", (excl("prefill_1070", p1), excl("prefill_1070", p2)) == ("B7", "B7"),
      (excl("prefill_1070", p1), excl("prefill_1070", p2)))
for _ in range(5):
    gw("local", 20.0, recipe=None, gateway="router", llm="pc", prompt_n=8000, pp_tps=300.0, gap=30)
keys = run()
check("1070 Ti prefill at 300 tok/s (under 0.67 x the learned 500): alert", "slow:prefill_1070:pc" in keys and
      float(tel.meta_get(c, "stage_e:prefill_1070:pc") or 0) == 500.0, alerts)

# wakes: the first boot on a new image and a stacks host short of memory are taken out
for i in range(5):
    c.execute("insert into wakes(stack, ts, reason, seconds, outcome, first_boot) values('demo-a', ?, 'telegram', 150, 'ok', 1)", (now - 3000 + i,))
check("five first boots at 150 s: taken out, no alert", run() == [])
c.execute("insert into host values(?, 200, 3000, 50)", (now - 2000,))
for i in range(5):
    c.execute("insert into wakes(stack, ts, reason, seconds, outcome, first_boot) values('demo-a', ?, 'telegram', 70, 'ok', 0)", (now - 2000 + i,))
check("five slow wakes while the host was short of memory: taken out", run() == [])
c.execute("insert into wakes(stack, ts, reason, seconds, outcome, first_boot) values('demo-a', ?, 'telegram', 70, 'ok', 0)", (now - 200,))
check("one slow wake (over 3x E, maybe a boot that ran the config sets): no one-run alert for wakes", run() == [], alerts)
for i in range(4):
    c.execute("insert into wakes(stack, ts, reason, seconds, outcome, first_boot) values('demo-a', ?, 'telegram', 70, 'ok', 0)", (now - 100 + i,))
keys = run()
check("five slow wakes in normal conditions: alert per stack", keys == ["slow:wake:demo-a"] and "median 70 s (n=5)" in alerts[0][1], alerts)

# plain replies learn for learn_days before any alert
for i in range(12):
    c.execute("insert into turns(stack, ts, session, source, model, seconds, tools, tool_errors, failed, empty, kind) "
              "values('demo-a', ?, ?, 'telegram', 'm', 90, 0, 0, 0, 0, 'person')", (now - 3000 + i, f"s{i}"))
check("plain replies inside the first learn_days: learning, no alert", run() == [] and tel.meta_get(c, "stage_e:plain_reply:demo-a") is None)
for i in range(10):   # 8 days later: learned (90 s), then one reply at 400 s: no one-run alert (hard_x null), the median is fine
    c.execute("insert into stage_samples values('plain_reply', 'demo-a', ?, 90, '')", (now - 9 * 86400 + i,))
c.execute("insert into turns(stack, ts, session, source, model, seconds, tools, tool_errors, failed, empty, kind) "
          "values('demo-a', ?, 'sx', 'telegram', 'm', 400, 0, 0, 0, 0, 'person')", (now - 60,))
check("plain replies: learned after learn_days, and a single slow reply raises nothing (the 60 s cap covers it)",
      (run(), float(tel.meta_get(c, "stage_e:plain_reply:demo-a") or 0)) == ([], 90.0), alerts)

# the weekly table
hosts["gpu-y"] = {"gpu": "8 GB card: image"}
c.execute("insert into gw(stack, ts, gateway, host, ok, fallback, seconds, recipe) values('st', ?, 'image', 'gpu-y', 1, 0, 3, 'image q=fast')",
          (now - 5000,))
rep = tel.stage_report(c, now - 7 * 86400, conf, hosts)
check("weekly report: a learned-vs-documented line per stage and group",
      rep and any("image_fast gpu-x" in l and "documented E 2.7 s" in l for l in rep)
      and any("image_fast_1070 pc" in l and "learned E 30 s" in l for l in rep), rep)
check("weekly report: a learned group says its E", any("plain_reply demo-a" in l and "learned E 90 s" in l for l in rep), rep)
check("weekly report: a host whose card is not known is named (its jobs are never judged)",
      any("card unknown" in l and "gpu-y" in l and "other" in l and "gpu-x" not in l for l in rep), rep)
c.execute("insert into stage_samples values('image_fast_1070', 'pc2', ?, 11, '')", (now - 10,))
check("weekly report: a group still learning says so", any("image_fast_1070 pc2" in l and "still learning" in l
                                                         for l in tel.stage_report(c, now - 7 * 86400, conf, hosts)))
check("weekly report: a documented stage shows its E", any("video gpu-x:" in l and "documented E 97 s" in l for l in rep), rep)

# a missing or broken table: nothing, no crash
tel.STAGE_EXPECT = os.path.join(tmp, "missing.json")
check("missing stage_expect.json: slow_stages does nothing", tel.slow_stages(c, None, hosts, now) == [] and tel.stage_report(c, 0) == [])

print("\ntelemetry_stages_selftest: " + ("all ok" if not fails else f"{len(fails)} FAILED"))
sys.exit(1 if fails else 0)
