#!/usr/bin/env python3
"""Offline checks for shader_stats.py: Steam's shader_log/content_log parsed into runs and downloads, the per-host history, the estimates and
the place's status. Synthetic logs with numbers shaped like measured ones (Wolfenstein II, appid 10090, GTA IV). Run: python3 -I shader_stats_selftest.py"""
import calendar, importlib.util, json, os, subprocess, sys, tempfile, time
import atexit as _a, shutil as _s
tmp = tempfile.mkdtemp(prefix="selftest-"); _a.register(_s.rmtree, tmp, True)
HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        fails.append(name)


spec = importlib.util.spec_from_file_location("shader_stats", os.path.join(HERE, "shader_stats.py"))
ss = importlib.util.module_from_spec(spec); sys.modules["shader_stats"] = ss; spec.loader.exec_module(ss)

T0 = calendar.timegm((2026, 11, 30, 5, 0, 0, 0, 0, 0))


def stamp(t):
    return time.strftime("[%Y-%m-%d %H:%M:%S]", time.gmtime(t))


def run_lines(appid, start, dur, segs, end=True, destroyed=True, path_user="someone"):
    """A replay as Steam logs it: start + DB paths, NVIDIA cache noise, two progress lines per DB segment, done, completed, destroyed."""
    out = [f"{stamp(start)} Starting replay of FOZ databases for AppID {appid} with /config/.steam/debian-installation/ubuntu12_64/fossilize_replay in:",
           f"    /home/{path_user}/.steam/steamapps/shadercache/{appid}/fozpipelinesv6/steamapp_pipeline_cache.foz",
           f"{stamp(start)} Processing NVIDIA cache file at /config/.steam/steamapps/shadercache/{appid}/nvidiav1/GLCache/x"]
    total, done = sum(segs), 0
    steps = len(segs) * 2
    i = 0
    for n in segs:
        for x in (n // 3, n - 1):
            i += 1
            t = start + max(0, round(dur * i / (steps + 1)))
            out.append(f"{stamp(t)} Still replaying {appid} ({int(100 * (done + x) / total)}%, {x}/{n}).")
        done += n
    if end:
        out.append(f"{stamp(start + dur)} Done with replay, merging validation whitelist in /config/.steam/x")
        out.append(f"{stamp(start + dur + 1)} [ App ID {appid} ] fossilize_replay completed, remove from build queue.")
    if destroyed:
        out.append(f"{stamp(start + dur + 1)} Destroyed compile job {appid}.")
    return out


# The measured nights: Wolfenstein II cold then warm, 10090 cold, GTA IV four runs (the second one the outlier)
W, C, G = "612880", "10090", "12210"
LOG = []
LOG += run_lines(W, T0, 27, [3000, 811])
LOG += run_lines(W, T0 + 3600, 3, [3000, 811])
LOG += run_lines(W, T0 + 7200, 2, [3000, 811])
LOG += run_lines(W, T0 + 9000, 4, [3000, 811])
LOG += run_lines(C, T0 + 10000, 556, [30000, 24830])
LOG += run_lines(G, T0 + 20000, 323, [150000, 100531, 50000])
LOG += run_lines(G, T0 + 30000, 1044, [160000, 100422, 60000])
LOG += run_lines(G, T0 + 40000, 255, [180000, 120342, 65000])
LOG += run_lines(G, T0 + 50000, 209, [170000, 119847, 60000])

runs = ss.scan_shader(["\n".join(LOG) + "\n"])
nums = [(r["appid"], ss.run_numbers(r)[0], (r["end"] - r["start"]), r["outcome"]) for r in runs]
check("every run is found with its pipelines (sum of the segments' totals), its duration and its end",
      nums, [(W, 3811, 27, "completed"), (W, 3811, 3, "completed"), (W, 3811, 2, "completed"), (W, 3811, 4, "completed"), (C, 54830, 556, "completed"),
             (G, 300531, 323, "completed"), (G, 320422, 1044, "completed"), (G, 365342, 255, "completed"), (G, 349847, 209, "completed")])
check("segments are counted per DB", [ss.run_numbers(r)[2] for r in runs], [2, 2, 2, 2, 2, 3, 3, 3, 3])

# --- garbage, cut lines, bad numbers: the same runs
junk = ["\x00\x01binary\xff", "[2026-13-45 99:99:99] Starting replay of FOZ databases for AppID 999 with x in:", "eplaying 12210 (33%, 10266/10325).",
        f"{stamp(T0 + 25000)} Still replaying {G} (300%, 5/2).", f"{stamp(T0 + 25000)} Still replaying {G} (40%, 9/0).", "[2026-11-30 05:24", "", "]]]"]
mixed = []
for i, l in enumerate(LOG):
    mixed.append(l)
    if i % 7 == 0:
        mixed.append(junk[i % len(junk)])
runs_j = ss.scan_shader(["\n".join(junk[:3]) + "\n" + "\n".join(mixed)])
check("garbage, cut lines and impossible numbers change nothing", [(r["appid"], ss.run_numbers(r)[0], r["end"] - r["start"]) for r in runs_j],
      [(a, p, d) for a, p, d, _ in nums])

# --- rotation: the older file first, a run that spans both
cut = len(LOG) - 4                                          # inside the last GTA run
rot = ss.scan_shader(["\n".join(LOG[:cut]) + "\n", "\n".join(LOG[cut:]) + "\n"])
check("a run cut by the log's rotation is joined across shader_log.previous.txt and shader_log.txt", [(r["appid"], ss.run_numbers(r)[0]) for r in rot][-1], (G, 349847))
part = ss.scan_shader(["\n".join(LOG[cut:]) + "\n"])
check("a run whose start was rotated away is partial (shown, never recorded with a duration)", (part[0]["partial"], part[0]["appid"]), (True, G))

# --- interruptions
intr = ss.scan_shader(["\n".join(run_lines(G, T0, 100, [1000, 2000], end=False, destroyed=False) + run_lines(G, T0 + 500, 50, [1000, 2000])
                                 + run_lines(C, T0 + 1000, 80, [5000], end=False, destroyed=True)) + "\n"])
check("a replay started again before its end was interrupted; a job destroyed before 'done' too", [(r["appid"], r["outcome"]) for r in intr],
      [(G, "interrupted"), (G, "completed"), (C, "interrupted")])
# --- the total revised while one database replays, and passes that follow at once (350,000 pipelines counted as 8 million)
seen = [(10, 1000, 350000), (20, 9000, 308000), (30, 46000, 109000), (40, 55000, 67000), (50, 53000, 54000), (60, 30000, 31900),
        (70, 43000, 43500), (80, 43700, 43770)]
one = [f"{stamp(T0)} Starting replay of FOZ databases for AppID {G} with x in:"]
one += [f"{stamp(T0 + off)} Still replaying {G} (30%, {x}/{n})." for off, x, n in seen]
one += [f"{stamp(T0 + 81)} Starting replay of FOZ databases for AppID {G} with x in:", f"{stamp(T0 + 81)} Still replaying {G} (33%, 0/43265).",
        f"{stamp(T0 + 91)} Starting replay of FOZ databases for AppID {G} with x in:", f"{stamp(T0 + 91)} Still replaying {G} (66%, 0/88).",
        f"{stamp(T0 + 94)} Done with replay, merging x", f"{stamp(T0 + 120)} [ App ID {G} ] fossilize_replay completed, remove from build queue."]
got = ss.scan_shader(["\n".join(one) + "\n"])
check("one compile is one run: the total as Steam first gave it, its whole time, completed",
      [(r["outcome"], ss.run_numbers(r)[0], ss.run_numbers(r)[2], r["end"] - r["start"]) for r in got], [("completed", 350088, 2, 94)])

lone = [f"{stamp(T0)} Starting replay of FOZ databases for AppID {G} with x in:", f"{stamp(T0)} Still replaying {G} (0%, 0/300000).",
        f"{stamp(T0 + 9)} Starting replay of FOZ databases for AppID {G} with x in:", f"{stamp(T0 + 9)} Still replaying {G} (100%, 88/88).",
        f"{stamp(T0 + 12)} Done with replay, merging x", f"{stamp(T0 + 12)} Destroyed compile job {G}."]
got = ss.scan_shader(["\n".join(lone) + "\n"])
check("a database whose only line says 0 done still counts", ss.run_numbers(got[0])[0], 300088)
again = [f"{stamp(T0)} Starting replay of FOZ databases for AppID {G} with x in:", f"{stamp(T0)} Still replaying {G} (0%, 0/300000).",
         f"{stamp(T0 + 9)} Starting replay of FOZ databases for AppID {G} with x in:", f"{stamp(T0 + 9)} Still replaying {G} (0%, 0/300000).",
         f"{stamp(T0 + 12)} Done with replay, merging x", f"{stamp(T0 + 12)} Destroyed compile job {G}."]
got = ss.scan_shader(["\n".join(again) + "\n"])
check("a database started again before it moved is counted once", (ss.run_numbers(got[0])[0], ss.run_numbers(got[0])[2]), (300000, 1))

# "Done with replay" may be followed by another pass of the same run: not recorded until it is clear which
dhome = os.path.join(tmp, "places", "twopass", "desktop")
dlogs = os.path.join(dhome, ".steam", "debian-installation", "logs")
os.makedirs(dlogs)
def dwrite(lines):
    open(os.path.join(dlogs, "shader_log.txt"), "a").write("\n".join(lines) + "\n")
D = ss.Watch(ss.History(os.path.join(tmp, "two", "h.jsonl")))
dwrite([f"{stamp(T0)} Starting replay of FOZ databases for AppID {G} with x in:", f"{stamp(T0 + 100)} Still replaying {G} (99%, 990/1000).",
        f"{stamp(T0 + 101)} Done with replay, merging x"])
D.observe("twopass", dhome, T0 + 105, live=G, ctx={})
check("done but not completed, moments ago: not recorded yet", D.h.runs(G), [])
dwrite([f"{stamp(T0 + 120)} Starting replay of FOZ databases for AppID {G} with x in:", f"{stamp(T0 + 900)} Still replaying {G} (99%, 199999/200000).",
        f"{stamp(T0 + 902)} Done with replay, merging x", f"{stamp(T0 + 903)} [ App ID {G} ] fossilize_replay completed, remove from build queue."])
D.observe("twopass", dhome, T0 + 910, live="", ctx={})
check("... then one run with both passes", [(r["pipelines"], r["dur"]) for r in D.h.runs(G)], [(201000, 902)])

openr = ss.scan_shader(["\n".join(run_lines(G, T0, 100, [1000, 2000], end=False, destroyed=False)) + "\n"])
check("the last run with no end is still open", openr[0]["outcome"], "open")

# --- content_log: a shader download and a game update
CL = [f"{stamp(T0 + 19000)} AppID {G} Shader update changed : Running Update,Downloading,",
      f"{stamp(T0 + 19001)} AppID {G} update started : download 0/734003200, store 0/0, reuse 0/0, delta 0/0, stage 0/734003200",
      f"{stamp(T0 + 19002)} Downloading 412 chunks for depot 12211",
      "garbage line", f"{stamp(T0 + 19050)} AppID {G} Shader update changed : Running Update,Staging,",
      f"{stamp(T0 + 19080)} AppID {G} Shader update changed : None",
      f"{stamp(T0 + 19100)} AppID {W} state changed : Update Required,Update Running,Update Started,",
      f"{stamp(T0 + 19101)} AppID {W} update started : download 100/2000, store 0/0, reuse 5/10, delta 0/0, stage 0/3000",
      f"{stamp(T0 + 19200)} AppID {W} state changed : Fully Installed,"]
dls = ss.scan_content(["\n".join(CL) + "\n"])
check("downloads: the shader one and the game's, with sizes, chunks, length and end",
      [(d["appid"], d["kind"], d["dl_bytes"], d["staged_bytes"], d["chunks"], d["end"] - d["start"], d["outcome"]) for d in dls],
      [(G, "shader", 734003200, 734003200, 412, 80, "completed"), (W, "content", 2000, 3000, 0, 100, "completed")])

# --- a place's home, read by the watcher: records each run once, flags the outlier, cold/warm, context unknown for past runs
home = os.path.join(tmp, "places", "beta", "desktop")
logs = os.path.join(home, ".steam", "debian-installation", "logs")
os.makedirs(logs)
open(os.path.join(logs, "shader_log.previous.txt"), "w").write("\n".join(LOG[:cut]) + "\n")
os.utime(os.path.join(logs, "shader_log.previous.txt"), (T0, T0))
open(os.path.join(logs, "shader_log.txt"), "w").write("\n".join(LOG[cut:]) + "\n")
open(os.path.join(logs, "content_log.txt"), "w").write("\n".join(CL) + "\n")
hist_path = os.path.join(tmp, "st", "places-history.jsonl")
now = [T0 + 60000]
H = ss.History(hist_path, now=lambda: now[0])
Wt = ss.Watch(H)
ev = Wt.observe("beta", home, now[0], live="", ctx={"driver": "595.112.07"})
rr = H.runs(completed=False)
check("all nine runs and both downloads are recorded once", (len(rr), len([r for r in H.rows if r["t"] == "dl"]), len([e for e in ev if e.startswith("shaders")])), (9, 2, 9))
ev2 = Wt.observe("beta", home, now[0] + 60, live="", ctx={})
check("a second look records nothing new", (ev2, len(H.rows)), ([], 11))
check("Wolfenstein II: cold 141/s (3,811 in 27 s), then warm", [(r["cache"], r["rate"]) for r in rr if r["appid"] == W],
      [("cold", 141.1), ("warm", 1270.3), ("warm", 1905.5), ("warm", 952.8)])
check("10090: 54,830 in 556 s, 99/s", [(r["pipelines"], r["dur"], round(r["rate"])) for r in rr if r["appid"] == C], [(54830, 556, 99)])
gta = [r for r in rr if r["appid"] == G]
check("GTA IV: 300,531 / 323 s, 320,422 / 1,044 s, 365,342 / 255 s, 349,847 / 209 s", [(r["pipelines"], r["dur"]) for r in gta],
      [(300531, 323), (320422, 1044), (365342, 255), (349847, 209)])
check("the 1,044 s run is kept but flagged (rate under a third of the game's warm median); the others are not", [H.outlier(r) for r in gta],
      [False, True, False, False])
check("a cold first run is not an outlier against warm ones (Wolfenstein's 27 s)", [H.outlier(r) for r in rr if r["appid"] == W], [False] * 4)
check("the first GTA run came after a shader download", (gta[0]["after_download"], gta[1]["after_download"]), (True, False))
check("context of a run found only afterwards: not observed, game unknown, the driver", {k: gta[0]["ctx"].get(k) for k in ("observed", "game_open", "driver")},
      {"observed": False, "game_open": "unknown", "driver": "595.112.07"})
raw = open(hist_path).read()
check("the history holds no path, no user name and no log line", any(x in raw for x in ("/config", "someone", "foz", "Steam", "steamapps")), False)

# --- a run in progress: ETA from the game's history, then from its own pace past 25 %
live_lines = run_lines(G, now[0] - 60, 0, [], end=False, destroyed=False)[:1] + [f"{stamp(now[0] - 30)} Still replaying {G} (10%, 36000/180000)."]
open(os.path.join(logs, "shader_log.txt"), "a").write("\n".join(live_lines) + "\n")
Wt.observe("beta", home, now[0], live=G, ctx={"cpu_limit": 11.0, "cpu_shares": 4096, "places_running": 2, "gpu_pct": 55, "game_open": False})
st = Wt.status("beta")
check("in progress at 10 %: pipelines left from its percentage, speed from GTA's warm history (median 1,433/s), basis history",
      (st["app"], st["pct"], st["done"], st["pipelines_est"], st["cache"], st["basis"], st["confidence"], st["eta_s"]),
      (G, 10, 36000, 360000, "warm", "history", "high", round(324000 / 1432.7)))
now[0] += 120
open(os.path.join(logs, "shader_log.txt"), "a").write(f"{stamp(now[0])} Still replaying {G} (26%, 80000/180000).\n")
Wt.observe("beta", home, now[0], live=G, ctx={"cpu_limit": 4.0, "cpu_shares": 4096, "places_running": 1, "gpu_pct": 90, "game_open": True})
st = Wt.status("beta")
check("past 25 % its own pace wins (80,000 in 180 s) and a pace under a third of the usual is said", (st["basis"], st["done"], st.get("slow"), st["eta_s"]),
      ("this-run", 80000, True, round((round(80000 * 100 / 26) - 80000) / (80000 / 180))))
now[0] += 60
open(os.path.join(logs, "shader_log.txt"), "a").write(f"{stamp(now[0])} Done with replay, merging x\n{stamp(now[0])} [ App ID {G} ] fossilize_replay completed, remove from build queue.\n")
Wt.observe("beta", home, now[0], live="", ctx={})
last = H.runs(G)[-1]
check("when it ends it is recorded with what was around it: CPU limit range, places, card, a game open", (Wt.status("beta"), last["dur"], last["ctx"]),
      (None, 240, {"samples": 2, "game_open": "yes", "cpu_limit_min": 4.0, "cpu_limit_max": 11.0, "cpu_shares_min": 4096, "cpu_shares_max": 4096,
                   "places_running_max": 2, "gpu_pct_max": 90, "observed": True, "driver": "595.112.07"}))

# --- a run that Steam stopped with no line: recorded as interrupted once Steam replays nothing for 5 minutes
open(os.path.join(logs, "shader_log.txt"), "a").write("\n".join(run_lines(C, now[0] + 10, 50, [54830], end=False, destroyed=False)) + "\n")
Wt.observe("beta", home, now[0] + 100, live=C, ctx={})
check("while Steam still replays it, it stays open", (Wt.status("beta") or {}).get("app"), C)
Wt.observe("beta", home, now[0] + 1000, live="", ctx={})
check("then interrupted, kept without a rate", [(r["outcome"], r["rate"]) for r in H.runs(C, completed=False)][-1], ("interrupted", None))

# --- estimates with less to go on
E = ss.History(os.path.join(tmp, "e", "h.jsonl"))
e0 = E.estimate("777", "beta", 0, None, None)
check("no history at all: no ETA, said so", (e0["eta_s"], e0["basis"], e0["note"]), (None, "none", "no history for this game on this host"))
e1 = E.estimate("777", "beta", 5000, 10, 60)
check("no history, 10 % done in 60 s: this run's own pace, low confidence", (e1["basis"], e1["confidence"], e1["eta_s"]), ("this-run", "low", 540))
e2 = H.estimate("777", "beta", 1000, 1, None)
check("an unknown game on a host with history: the host's median rate, but no ETA without its size", (e2["rate"] is not None, e2["eta_s"], e2["basis"]), (True, None, "none"))
e3 = H.estimate(G, "beta")
check("about to start: the game's median pipelines at its median rate", (e3["basis"], e3["eta_s"] > 100, e3["total"]), ("history", True, 320422))

# --- links and refusals: the host never follows a link in the person's home; the fallback runs inside and is checked
home2 = os.path.join(tmp, "places", "gamma", "desktop"); os.makedirs(os.path.join(home2, ".steam"))
os.symlink(os.path.join(home, ".steam", "debian-installation"), os.path.join(home2, ".steam", "debian-installation"))
os.symlink(os.path.join(home, ".steam", "debian-installation"), os.path.join(home2, ".steam", "steam"))
check("a planted link to another place's Steam is not followed", ss.read_logs_host(home2), (None, None))
lnk = os.path.join(tmp, "places", "delta", "desktop", ".steam", "debian-installation", "logs"); os.makedirs(lnk)
os.symlink(os.path.join(logs, "shader_log.txt"), os.path.join(lnk, "shader_log.txt"))
check("a log file that is a link is not read", ss.read_logs_host(os.path.join(tmp, "places", "delta", "desktop"))[1], {"shader": [], "content": []})
if os.geteuid() != 0:
    home3 = os.path.join(tmp, "places", "eps", "desktop"); os.makedirs(os.path.join(home3, ".steam", "debian-installation", "logs"))
    os.chmod(os.path.join(home3, ".steam", "debian-installation"), 0o000)
    asked = []
    def inside(sig):
        asked.append(sig)
        return {"sig": "s1", "runs": [{"appid": "../etc", "start": 5}, {"appid": G, "start": T0, "last": T0 + 100, "end": T0 + 100, "segs": [[10, 10], ["x", 3]],
                                       "outcome": "completed", "pct": 100}, "nope"], "downloads": [{"appid": G, "start": "now"}]}
    W2 = ss.Watch(ss.History(os.path.join(tmp, "f", "h.jsonl")))
    W2.observe("eps", home3, T0 + 200, live="", ctx={}, inside=inside)
    got = W2.h.runs(completed=False)
    check("a folder the host may not enter: the scan runs inside the place and only clean numbers come back", (asked, [(r["appid"], r["pipelines"]) for r in got], len(W2.h.rows)),
          ([None], [(G, 10)], 1))
    W2.observe("eps", home3, T0 + 260, live="", ctx={}, inside=lambda sig: (asked.append(sig), {"sig": "s1", "same": True})[1])
    check("... and next time it passes its last signature and reuses the parse when nothing changed", (asked[-1], len(W2.h.rows)), ("s1", 1))
    os.chmod(os.path.join(home3, ".steam", "debian-installation"), 0o755)

# --- the in-place mode prints JSON and nothing else (no /config here: no Steam)
src = open(os.path.join(HERE, "shader_stats.py")).read()
out = subprocess.run([sys.executable, "-I", "-c", src, "inside", ""], capture_output=True, text=True, timeout=30).stdout
check("the in-place mode answers JSON with numbers only", json.loads(out).get("sig", "x"), None)

# --- retention: a person's detail for 30 days, then only rates in the profile (no place, no time)
now[0] = T0 + 40 * 86400
n = H.retention(30)
prof = json.load(open(os.path.join(tmp, "st", "shaders-profile.json")))
check("after 30 days the runs leave the history and their rates stay in the profile", (n > 0, len(H.rows), sorted(prof[G]), len(prof[G]["warm"])),
      (True, 0, ["cold", "pipelines", "shader_dl_bytes", "warm"], 4))
check("the profile names no place", "beta" in json.dumps(prof), False)
e4 = H.estimate(G, "beta")
check("estimates still work from the profile alone", (e4["basis"], e4["total"] > 300000), ("history", True))

# --- the table
for i in range(2):
    Wt2 = ss.Watch(ss.History(os.path.join(tmp, "t", "h.jsonl"), now=lambda: T0 + 60000))
    Wt2.observe("beta", home, T0 + 60000, live="", ctx={})
r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "shader_stats.py"), "table", "--runs", "--file", os.path.join(tmp, "t", "h.jsonl")],
                   capture_output=True, text=True, timeout=30)
check("the table prints one line per game and the outlier run", (r.returncode, all(a in r.stdout for a in (W, C, G)), r.stdout.count("OUTLIER")), (0, True, 1))
r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "shader_stats.py"), "estimate", "--app", G, "--file", os.path.join(tmp, "t", "h.jsonl")],
                   capture_output=True, text=True, timeout=30)
check("the estimate command answers JSON", json.loads(r.stdout).get("basis"), "history")

# --- why a game recompiled: Steam's own versions next to each run, and the cause when no game update came in between
sd = os.path.join(tmp, "places", "vers", "desktop", ".steam", "debian-installation")
for d in ("package", "ubuntu12_32/steam-runtime", "steamapps/common/SteamLinuxRuntime_sniper", "logs"):
    os.makedirs(os.path.join(sd, d))
open(os.path.join(sd, "package", "steam_client_ubuntu12.manifest"), "w").write('"ubuntu12"\n{\n\t"version"\t\t"1732575012"\n}\n')
open(os.path.join(sd, "ubuntu12_32", "steam-runtime", "version.txt"), "w").write("steam-runtime_0.20231127.68515\n")
open(os.path.join(sd, "steamapps", "common", "SteamLinuxRuntime_sniper", "VERSIONS.txt"), "w").write(
    "#Name\tVersion\tRuntime\tRuntime_Version\tComment\ndepot\t0.20240307.80401\t-\t-\t# Overall version number\n")
vhome = os.path.join(tmp, "places", "vers", "desktop")
check("Steam's versions: the client build, the scout runtime and sniper (what Proton games run in)", ss.read_versions_host(vhome),
      {"client": "1732575012", "runtime": "scout=0.20231127.68515;sniper=0.20240307.80401"})
os.makedirs(os.path.join(tmp, "places", "vlink", "desktop", ".steam"))
os.symlink(sd, os.path.join(tmp, "places", "vlink", "desktop", ".steam", "debian-installation"))
check("... never through a planted link", ss.read_versions_host(os.path.join(tmp, "places", "vlink", "desktop")), {})
check("... and what comes back from inside a place is checked again", ss.clean_versions({"client": "1/../x", "runtime": "scout=0.1;sniper=0.2", "x": 1}),
      {"runtime": "scout=0.1;sniper=0.2"})
R = ss.History(os.path.join(tmp, "r", "h.jsonl"))
base = {"t": "run", "place": "vers", "appid": C, "outcome": "completed", "pipelines": 54830, "rate": 99}
E1 = {"driver": "595.112.07", "client": "1732575012", "runtime": "scout=0.1;sniper=0.2"}
R.add(dict(base, start=T0, end=T0 + 556, env=E1))
check("no earlier replay: first", ss.recompile_cause(R, "vers", C, T0 - 10, E1), "first")
check("nothing recorded changed: unknown", ss.recompile_cause(R, "vers", C, T0 + 3600, E1), "unknown")
check("the driver changed: driver", ss.recompile_cause(R, "vers", C, T0 + 3600, dict(E1, driver="600.10")), "driver")
check("the client and the runtime changed: both said", ss.recompile_cause(R, "vers", C, T0 + 3600, dict(E1, client="1740000000", runtime="scout=0.1;sniper=0.3")),
      "steam_client+runtime")
R.add({"t": "dl", "place": "vers", "appid": C, "kind": "content", "start": T0 + 1000, "end": T0 + 1100, "dl_bytes": 5, "outcome": "completed"})
check("a game download in between wins over a driver change: game_update", ss.recompile_cause(R, "vers", C, T0 + 3600, dict(E1, driver="600.10")), "game_update")
check("... but not for a replay before that download", ss.recompile_cause(R, "vers", C, T0 + 900, dict(E1, driver="600.10")), "driver")
# the watcher: 10090 recompiles with no game update after a driver change (tonight's case), live status and record
vlogs = os.path.join(sd, "logs")
open(os.path.join(vlogs, "shader_log.txt"), "w").write("\n".join(run_lines(C, T0, 556, [30000, 24830])) + "\n")
VW = ss.Watch(ss.History(os.path.join(tmp, "v", "h.jsonl")))
VW.observe("vers", vhome, T0 + 600, live="", ctx={"driver": "580.95"})
first = VW.h.runs(C)[0]
check("each run carries the driver, the client and the runtimes, and its cause", (first["env"], first["cause"]),
      ({"client": "1732575012", "runtime": "scout=0.20231127.68515;sniper=0.20240307.80401", "driver": "580.95"}, "first"))
open(os.path.join(vlogs, "shader_log.txt"), "a").write("\n".join(run_lines(C, T0 + 86400, 0, [], end=False, destroyed=False)[:1]
                                                                  + [f"{stamp(T0 + 86400 + 60)} Still replaying {C} (20%, 11000/54830)."]) + "\n")
VW.versions.clear()
VW.observe("vers", vhome, T0 + 86400 + 61, live=C, ctx={"driver": "595.112.07"}, game="Call of Duty: World at War")
check("live: the status says why (the driver changed) for the door and the bot", ((VW.status("vers") or {}).get("why"), (VW.status("vers") or {}).get("game")),
      ("driver", "Call of Duty: World at War"))
open(os.path.join(vlogs, "shader_log.txt"), "a").write(f"{stamp(T0 + 86400 + 500)} Done with replay, merging x\n{stamp(T0 + 86400 + 500)} [ App ID {C} ] fossilize_replay completed, remove from build queue.\n")
VW.observe("vers", vhome, T0 + 86400 + 560, live="", ctx={"driver": "595.112.07"})
second = VW.h.runs(C)[-1]
check("recorded: a recompile with no game update, cause driver, with the versions seen when it started", (second["cause"], second["env"]["driver"], "env" in second["ctx"]),
      ("driver", "595.112.07", False))
r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "shader_stats.py"), "table", "--runs", "--file", os.path.join(tmp, "v", "h.jsonl")],
                   capture_output=True, text=True, timeout=30)
check("the table shows the last cause per game and each run's cause and versions",
      (r.returncode, r.stdout.splitlines()[1].rstrip().endswith("driver"), "cause=driver" in r.stdout, "driver=595.112.07" in r.stdout, "client=1732575012" in r.stdout),
      (0, True, True, True, True))
# app states: what Steam still has to download, for the night prep
stx = ss.app_states([f"{stamp(T0)} AppID {G} state changed : Update Required,Update Queued,\n{stamp(T0 + 1)} AppID {W} state changed : Fully Installed,\n"
                     f"{stamp(T0 + 2)} AppID {C} state changed : Update Required,Update Paused,\n{stamp(T0 + 3)} AppID {G} Shader update changed : None\n"])
check("app states: queued is pending, installed and paused are not, shader lines do not count", {a: v["pending"] for a, v in stx.items()}, {G: True, W: False, C: False})

print("\n%s" % ("all passed" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
