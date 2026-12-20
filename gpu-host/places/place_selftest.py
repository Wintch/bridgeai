#!/usr/bin/env python3
"""Offline checks for place.py with a fake docker. Run: python3 -I place_selftest.py"""
import json, os, re, shutil, stat, subprocess, sys, tempfile
import atexit as _a, shutil as _s
tmp = tempfile.mkdtemp(prefix="selftest-"); _a.register(_s.rmtree, tmp, True)
HERE = os.path.dirname(os.path.abspath(__file__))
fake = os.path.join(tmp, "docker"); log = os.path.join(tmp, "calls.txt")
# FAKE_STATEFILE: NAMEdoc's state lives in that file (stop -> exited, start/unpause -> running, a paused one cannot be stopped); otherwise FAKE_RUNNING says running
open(fake, "w").write('#!/bin/sh\necho "$@" >> ' + log + '\n[ "$1" = "info" ] && { echo "$FAKE_RUNTIMES"; exit 0; }\n[ "$1" = "create" ] && [ -n "$FAKE_FAIL" ] && { echo boom >&2; exit 1; }\n[ "$1" = "network" ] && [ "$2" = "inspect" ] && [ -z "$FAKE_NET" ] && exit 1\n'
                      'if [ -n "$FAKE_STATEFILE" ]; then case "$1" in\n'
                      '  stop) [ "$(cat "$FAKE_STATEFILE")" = paused ] && { echo "cannot stop a paused container" >&2; exit 1; }; echo exited > "$FAKE_STATEFILE"; exit 0;;\n'
                      '  start|unpause) echo running > "$FAKE_STATEFILE"; exit 0;;\n'
                      '  inspect) case "$*" in *place-*) echo exited;; *) cat "$FAKE_STATEFILE";; esac; exit 0;;\n'
                      'esac; fi\n'
                      '[ "$1" = "inspect" ] && { [ -n "$FAKE_RUNNING" ] && echo running || echo exited; }\n[ "$1" = "exec" ] && [ "$3" = "pgrep" ] && { [ -n "$FAKE_GAME" ] && { echo "42 S:\\\\game\\\\CoDWaW.exe"; exit 0; } || exit 1; }\n[ "$1" = "exec" ] && { case "$*" in *" -d "*) echo \'{"status":true}\';; *) echo \'{"pairings":[{"address":"10.0.0.5","id":"0123456789abcdef0123456789abcdef","name":"phone"}]}\';; esac; }\nexit 0\n')
os.chmod(fake, 0o755)
root = os.path.join(tmp, "places"); os.makedirs(root)
# a fake btrfs on PATH: a folder with a .fake-subvol file is a subvolume; a snapshot is a copy (read-only ones get .fake-ro); delete removes it
fakebin = os.path.join(tmp, "fakebin"); os.makedirs(fakebin); blog = os.path.join(tmp, "btrfs.txt")
open(os.path.join(fakebin, "btrfs"), "w").write(r'''#!/bin/sh
echo "$@" >> ''' + blog + r'''
[ "$1" = subvolume ] || exit 1
case "$2" in
  show) [ -f "$3/.fake-subvol" ] && { echo "Name: x"; exit 0; }; echo "ERROR: Not a Btrfs subvolume" >&2; exit 1;;
  snapshot) if [ "$3" = -r ]; then s=$4; t=$5; else s=$3; t=$4; [ -n "$FAKE_BTRFS_FAIL_RW" ] && { echo "no space left" >&2; exit 1; }
      [ -n "$FAKE_LOCK" ] && [ -e "$FAKE_LOCK" ] && echo "lock-held" >> ''' + blog + r'''; fi
    [ -f "$s/.fake-subvol" ] || { echo "ERROR: Not a Btrfs subvolume" >&2; exit 1; }
    [ -e "$t" ] && { echo "ERROR: exists" >&2; exit 1; }
    cp -a "$s" "$t" || exit 1; rm -f "$t/.fake-ro"; [ "$3" = -r ] && touch "$t/.fake-ro"
    [ "$3" != -r ] && [ -n "$FAKE_BTRFS_FAIL_RW_LEFT" ] && { echo "I/O error" >&2; exit 1; }
    case "$t" in *-before-restore) [ -n "$FAKE_START_DURING" ] && echo running > "$FAKE_START_DURING";; esac
    exit 0;;
  create) [ -e "$3" ] && { echo "ERROR: exists" >&2; exit 1; }; mkdir "$3" && touch "$3/.fake-subvol"; exit $?;;
  delete) [ -f "$3/.fake-subvol" ] || { echo "ERROR: Not a Btrfs subvolume" >&2; exit 1; }; rm -rf "$3"; exit 0;;
esac
exit 1
''')
os.chmod(os.path.join(fakebin, "btrfs"), 0o755)
env = dict(os.environ, PLACES_ROOT=root, DOCKER=fake, PLACE_BIND="10.0.8.7", TZ="UTC", PATH=fakebin + ":" + os.environ.get("PATH", "/usr/bin:/bin"))
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        fails.append(name)


def run(*args, e=None):
    return subprocess.run([sys.executable, "-I", os.path.join(HERE, "place.py"), *args], capture_output=True, text=True, env=e or env)


r = run("create", "user40")
calls = open(log).read().splitlines()
check("create makes the container and says it is not started", r.returncode == 0 and "created, not started" in r.stdout and calls[1].startswith("network create") or calls[0].startswith("network inspect"), r.stdout + r.stderr)
c = next(l for l in calls if l.startswith("create --name"))
check("ports bound to the one LAN address only, 3010 -> 3000 and 3011 -> 3001", "-p 10.0.8.7:3010:3000" in c and "-p 10.0.8.7:3011:3001" in c and "0.0.0.0" not in c, c)
check("no-new-privileges, 1 GB shm, restart no, English locale, the volumes", all(x in c for x in ("no-new-privileges", "--shm-size 1gb", "--restart no", "LC_ALL=en_US.UTF-8", "LANG=en_US.UTF-8", "/user40/desktop:/config", "/user40/input:/input", "/user40/output:/output")), c)
check("no GPU runtime unless asked", "nvidia" not in c, c)
check("to-resolve and from-resolve are mounted read-only from the host's copy (a fix needs no image rebuild)", f"{HERE}/bin/to-resolve:/usr/local/bin/to-resolve:ro" in c and f"{HERE}/bin/from-resolve:/usr/local/bin/from-resolve:ro" in c, c)
check("the place lives in its own network, created first with its own /24 and no container-to-container traffic", "--network user40doc-net" in c and any(l.startswith("network create") and "--subnet 172.30.1.0/24" in l and "enable_icc=false" in l and l.endswith("user40doc-net") for l in calls), (c, calls[:3]))
check("memory, swap, CPUs and process count are limited", all(x in c for x in ("--memory 9g", "--memory-swap 9g", "--cpus 5", "--pids-limit 4096")), c)
check("no memory dumps: a crash leaves no core file in the home", "--ulimit core=0" in c, c)
envf = os.path.join(root, "user40", ".desktop.env")
body = open(envf).read()
check("credentials file is 0600 and holds a long password", stat.S_IMODE(os.stat(envf).st_mode) == 0o600 and len(body.split("PASSWORD=")[1].strip()) >= 24, body[:30])
pw = body.split("PASSWORD=")[1].strip()
check("the password is never printed, nor passed on the command line", pw not in r.stdout + r.stderr + c, "")
check("the env file is handed to docker by path", f"--env-file {envf}" in c, c)
r = run("create", "user40")
check("creating the same place twice is refused and changes nothing", r.returncode == 3 and "already has a place" in r.stderr, r.stderr)
r = run("create", "herlim", e=dict(env, PLACE_MEM="4g", PLACE_CPUS="2.5"))
check("the limits can be tuned and a bad value is refused", "--memory 4g" in open(log).read().splitlines()[-1] and "--cpus 2.5" in open(log).read().splitlines()[-1] and run("create", "herbad", e=dict(env, PLACE_MEM="lots")).returncode == 2, "")
# per place: "mem"/"swap" in .settings.json win over PLACE_MEM; "steam" reaches the container as PLACE_STEAM (default no)
import json as _json
sp = os.path.join(root, "herlim", ".settings.json")
st = _json.load(open(sp)); st.update(mem="12g", swap="4g", steam="auto"); _json.dump(st, open(sp, "w"))
r = run("recreate", "herlim", e=dict(env, PLACE_MEM="4g"))
last = [l for l in open(log).read().splitlines() if l.startswith("create ")][-1]
check("a place's own mem and swap win over PLACE_MEM (RAM 12g, RAM+swap 16384m) and Steam autostart reaches it",
      r.returncode == 0 and "--memory 12g" in last and "--memory-swap 16384m" in last and "PLACE_STEAM=auto" in last, r.stderr + last)
st.pop("mem"); st.pop("swap"); st.pop("steam"); _json.dump(st, open(sp, "w"))
r = run("recreate", "herlim", e=dict(env, PLACE_MEM="4g"))
last = [l for l in open(log).read().splitlines() if l.startswith("create ")][-1]
check("without them: PLACE_MEM, no swap and Steam off, as before", "--memory 4g --memory-swap 4g" in last and "PLACE_STEAM=no" in last, last)
check("a place without the GPU gets no NVIDIA cache settings", "__GL_SHADER_DISK_CACHE" not in last, last)
r = run("steam", "herlim", "maybe")
check("place.py steam refuses anything but auto|no", r.returncode == 2, r.stderr)
r = run("steam", "herlim", "auto")
check("place.py steam saves the choice", r.returncode == 0 and _json.load(open(sp)).get("steam") == "auto", r.stderr)
r = run("night-prep", "herlim", "on")
check("place.py night-prep refuses a place that is not a games place", (r.returncode, "not a games place" in r.stderr, "night_prep" in _json.load(open(sp))) == (3, True, False), r.stderr)
st = _json.load(open(sp)); st["games"] = True; _json.dump(st, open(sp, "w"))
r = run("night-prep", "herlim", "on")
check("place.py night-prep on saves the opt-in the gate reads", (r.returncode, _json.load(open(sp)).get("night_prep")) == (0, True), r.stderr)
r = run("night-prep", "herlim", "off")
check("... off saves it off; anything else is usage", (r.returncode, _json.load(open(sp)).get("night_prep"), run("night-prep", "herlim", "yes").returncode) == (0, False, 2), r.stderr)
st = _json.load(open(sp)); st.pop("games"); st.pop("night_prep"); _json.dump(st, open(sp, "w"))
# per place: the desktop's language and what it can run without. Nothing set = the arguments of before (English, no switch variables).
def recreated(who="herlim"):
    r = run("recreate", who)
    line = [l for l in open(log).read().splitlines() if l.startswith("create ")][-1]
    return r.returncode, [a for a in re.findall(r"-e (\S+)", line) if a.split("=")[0] in ("LANG", "LANGUAGE", "LC_ALL", "MANGOHUD", "DISABLE_MANGOHUD", "NO_GAMEPAD", "NO_WEBCAM")]


english = ["LANG=en_US.UTF-8", "LANGUAGE=en_US:en", "LC_ALL=en_US.UTF-8"]
plain = _json.load(open(sp))
check("a place with nothing set: English and no switch variables, as before", recreated() == (0, english), recreated())
_json.dump(dict(plain, lang="es"), open(sp, "w"))
check("a place that only has the gate's \"lang\" keeps its English desktop", recreated() == (0, english), recreated())
_json.dump(plain, open(sp, "w"))
r = run("language", "herlim", "es"); st = _json.load(open(sp))
check("place.py language es saves the desktop's and the notices' language", (r.returncode, st.get("desktop_lang"), st.get("lang")) == (0, "es", "es"), r.stderr)
check("... and the recreated container gets the Spanish locale", recreated() == (0, ["LANG=es_ES.UTF-8", "LANGUAGE=es_ES:es", "LC_ALL=es_ES.UTF-8"]), recreated())
r = run("language", "herlim", "xx")
check("... a language it does not know is usage and changes nothing", (r.returncode, _json.load(open(sp)).get("desktop_lang")) == (2, "es"), r.stderr)
run("language", "herlim", "en")
check("... back to en: the same arguments as before", recreated() == (0, english), recreated())
for what, off in (("fps-counter", ["MANGOHUD=0", "DISABLE_MANGOHUD=1"]), ("gamepads", ["NO_GAMEPAD=1"]), ("webcam", ["NO_WEBCAM=1"])):
    r = run(what, "herlim", "off")
    check(f"place.py {what} off reaches the recreated container", r.returncode == 0 and recreated() == (0, english + off), (r.stderr, recreated()))
    r = run(what, "herlim", "on")
    check(f"... {what} on: nothing passed (the image's own behaviour); anything else is usage",
          r.returncode == 0 and recreated() == (0, english) and run(what, "herlim", "yes").returncode == 2, (r.stderr, recreated()))
_json.dump(plain, open(sp, "w"))
for f, keys in (("kill-game.desktop", ("Name", "Comment")), ("place-apagar.desktop", ("Comment",)), ("quake3-demo.desktop", ("Comment",)), ("quake3-demo-window.desktop", ("Name", "Comment"))):
    text = open(os.path.join(HERE, f), encoding="utf-8").read()
    check(f"{f} is in Spanish too ({', '.join(keys)})", all(f"\n{k}[es]=" in text for k in keys), text)
kb = os.path.join(tmp, "killbin"); os.makedirs(kb)
for name, body in (("pgrep", "exit 1"), ("sleep", "exit 0"), ("notify-send", 'echo "$@" > "$HOME/notice"')):
    open(os.path.join(kb, name), "w").write(f"#!/bin/sh\n{body}\n"); os.chmod(os.path.join(kb, name), 0o755)
# kill-game's words come from the language pack (aibridge/locales/<tag>/gpu-host.places.kill-game.txt, "key=value"): the expected Spanish is read from there
LOCALES = os.path.join(HERE, "..", "..", "aibridge", "locales")
def pack_words(tag):
    with open(os.path.join(LOCALES, tag, "gpu-host.places.kill-game.txt"), encoding="utf-8") as fh:
        return dict(l.rstrip("\n").split("=", 1) for l in fh if "=" in l and not l.startswith("#"))
en_w, es_w, ru_w = pack_words("en"), pack_words("es"), pack_words("ru")
check("kill-game's pack: every language has the same keys, and the count is a placeholder",
      sorted(en_w) == sorted(es_w) == sorted(ru_w) == ["closed", "none", "title"] and all("{n}" in w["closed"] for w in (en_w, es_w, ru_w)), (en_w, es_w, ru_w))
for loc, title, said in (("en_US.UTF-8", "Force-close game", "no game was running"), ("es_ES.UTF-8", es_w["title"], es_w["none"]),
                         ("ru_RU.UTF-8", ru_w["title"], ru_w["none"]),
                         ("fr_FR.UTF-8", "Force-close game", "no game was running")):   # a language with no file in the pack: English
    r = subprocess.run(["sh", os.path.join(HERE, "kill-game")], capture_output=True, text=True, env={"PATH": kb + ":/usr/bin:/bin", "HOME": kb, "DISPLAY": ":99", "LC_ALL": loc, "AIBRIDGE_LOCALES_DIR": LOCALES}, encoding="utf-8")
    check(f"kill-game's notice in {loc[:2]}", (r.stdout.strip(), title in open(os.path.join(kb, "notice"), encoding="utf-8").read()) == (said, True), r.stdout + r.stderr)
r = subprocess.run(["sh", os.path.join(HERE, "kill-game")], capture_output=True, text=True, env={"PATH": kb + ":/usr/bin:/bin", "HOME": kb, "DISPLAY": ":99", "LC_ALL": "es_ES.UTF-8", "AIBRIDGE_LOCALES_DIR": "/nonexistent"}, encoding="utf-8")
check("kill-game with no pack in the image: English, whatever the language", r.stdout.strip() == "no game was running", r.stdout + r.stderr)

r = run("mem", "herlim", "12g", "--swap", "4g")
check("place.py mem saves RAM and swap", r.returncode == 0 and _json.load(open(sp)).get("mem") == "12g" and _json.load(open(sp)).get("swap") == "4g", r.stdout + r.stderr)
check("place.py mem refuses a bad size", run("mem", "herlim", "lots").returncode == 2, "")
r = run("create", "user60", "--gpu")
c2 = open(log).read().splitlines()[-1]
check("the next place takes the next pair of ports, and --gpu adds the NVIDIA runtime", "-p 10.0.8.7:3030:3000" in c2 and "--runtime nvidia" in c2, c2)
check("a GPU place keeps a 16 GB NVIDIA shader cache that is never pruned", "__GL_SHADER_DISK_CACHE_SIZE=17179869184" in c2 and "__GL_SHADER_DISK_CACHE_SKIP_CLEANUP=1" in c2, c2)
check("a GPU place streams the web only with NVENC codecs, CBR first (congestion control acts), at 20 Mbit/s",
      "SELKIES_ENCODER=h264enc,h265enc" in c2 and "SELKIES_RATE_CONTROL_MODE=cbr,crf" in c2 and "SELKIES_VIDEO_BITRATE=20000" in c2, c2)
check("a GPU place that is not a games place keeps damage tracking (no every-frame mode)", "SELKIES_VIDEO_STREAMING_MODE" not in c2, c2)
check("a place without the GPU keeps the image's web stream settings", "SELKIES_" not in last, last)
import importlib.util as _ilu                  # by path: the battery runs python3 -I, where the script's folder is not on sys.path
_spec = _ilu.spec_from_file_location("place_mod", os.path.join(HERE, "place.py")); _place = _ilu.module_from_spec(_spec); _spec.loader.exec_module(_place)
check("a games place encodes every frame", ("SELKIES_VIDEO_STREAMING_MODE", "true") in _place.web_stream_env(True), _place.web_stream_env(True))
check("a games place has a fixed 1920x1080 screen (the browser scales it), a plain GPU place follows the window",
      ("SELKIES_MANUAL_WIDTH", "1920") in _place.web_stream_env(True) and ("SELKIES_MANUAL_HEIGHT", "1080") in _place.web_stream_env(True)
      and not any(k.startswith("SELKIES_MANUAL") for k, _ in _place.web_stream_env(False)), _place.web_stream_env(True))
no_rt = dict(env, FAKE_RUNTIMES='{"runc":{}}')
r = run("create", "hernort", "--gpu", e=no_rt)
check("--gpu on a docker without the nvidia runtime is refused with the command to add it, and nothing is written",
      r.returncode == 3 and "nvidia-ctk runtime configure" in r.stderr and not os.path.exists(os.path.join(root, "hernort")), r.stdout + r.stderr)
n = len(open(log).read().splitlines())
r = run("recreate", "user60", e=no_rt)
check("... a recreate of a GPU place is refused too, before the old container is removed",
      r.returncode == 3 and not any(l.startswith("rm ") for l in open(log).read().splitlines()[n:]), r.stdout + r.stderr)
r = run("create", "hernort", "--gpu", e=dict(env, FAKE_RUNTIMES='{"nvidia":{},"runc":{}}', FAKE_FAIL="1"))
check("a create that docker refuses leaves no credentials or ports behind", r.returncode == 1
      and not os.path.exists(os.path.join(root, "hernort", ".desktop.env")) and not os.path.exists(os.path.join(root, "hernort", ".ports")), r.stdout + r.stderr)
r = run("create", "hernort", "--gpu", e=dict(env, FAKE_RUNTIMES='{"nvidia":{},"runc":{}}'))
check("... so the same create can be run again", r.returncode == 0, r.stdout + r.stderr)
run("rm", "hernort")
for bad in ("Bad", "a", "x" * 25, "../x", "1abc", "a b"):
    check(f"a name like {bad!r} is refused", run("create", bad).returncode == 2)
r = run("create", "other", e=dict(env, PLACE_BIND="8.8.8.8"))
check("a public address is refused for the ports", r.returncode == 2 and "private LAN address" in r.stderr, r.stderr)
r = run("create", "other", e=dict(env, PLACE_BIND="0.0.0.0"))
check("0.0.0.0 is refused too", r.returncode == 2, r.stderr)
r = run("create", "other", e=dict(env, FAKE_FAIL="1"))
check("a docker failure is reported and nothing is called a success", r.returncode == 1 and "could not create" in r.stderr and "created" not in r.stdout, r.stdout + r.stderr)
r = run("creds", "user40")
check("creds prints the path, not the password", r.stdout.strip() == envf and pw not in r.stdout, r.stdout)
check("start and stop call docker on that container only", run("start", "user40").returncode == 0 and run("stop", "user40").returncode == 0 and "start user40doc" in open(log).read() and "stop -t 30 user40doc" in open(log).read())
check("status prints docker's state", run("status", "user40").stdout.strip() == "exited")
# --- a Moonlight stream (Sunshine inside the place, its own ports, never /dev/uinput)
r = run("create", "hersun", "--sunshine", "49989")
c3 = open(log).read().splitlines()[-1] if r.returncode == 0 else ""
check("--sunshine publishes the stream ports on the place's own address, TCP and UDP, at the offsets of the base", r.returncode == 0 and all(f"-p 10.0.8.7:{p}:{p}/tcp" in c3 for p in (49984, 49989, 50010)) and all(f"-p 10.0.8.7:{p}:{p}/udp" in c3 for p in (49998, 49999, 50000, 50002)), r.stderr + c3)
check("the admin page's port (base+1) is never published", ":49990" not in c3, c3)
check("the container gets its Sunshine port and name, and no /dev/uinput or other device, no --privileged", "SUNSHINE_PORT=49989" in c3 and "SUNSHINE_NAME=hersun" in c3 and "uinput" not in c3 and "--device" not in c3 and "--privileged" not in c3 and "--cap-add" not in c3, c3)
senv = os.path.join(root, "hersun", ".sunshine.env"); sb = open(senv).read()
check("the admin password is a 0600 file handed over by path, never on the command line or in the output", stat.S_IMODE(os.stat(senv).st_mode) == 0o600 and len(sb.split("=")[1].strip()) >= 24 and f"--env-file {senv}" in c3 and sb.split("=")[1].strip() not in c3 + r.stdout + r.stderr, sb[:25])
check("the base is saved for recreate", json.load(open(os.path.join(root, "hersun", ".settings.json")))["sunshine"] == 49989, "")
r = run("create", "hersun2", "--sunshine", "49990")
check("a base whose ports overlap another place's (the admin page included) is refused", r.returncode == 2 and "overlap" in r.stderr and not os.path.exists(os.path.join(root, "hersun2")), r.stderr)
check("a base out of range is refused", run("create", "hersun3", "--sunshine", "80").returncode == 2, "")
r = run("create", "hernosun")
check("a place without --sunshine publishes none of it", "SUNSHINE" not in open(log).read().splitlines()[-1] and ":49989" not in open(log).read().splitlines()[-1], "")
r = run("recreate", "hersun")
check("recreate keeps the Moonlight settings", r.returncode == 0 and "SUNSHINE_PORT=49989" in open(log).read().splitlines()[-1], r.stderr + r.stdout)
r = run("recreate", "hersun", "--no-sunshine")
check("--no-sunshine takes it off", r.returncode == 0 and "SUNSHINE" not in open(log).read().splitlines()[-1] and json.load(open(os.path.join(root, "hersun", ".settings.json")))["sunshine"] is None, r.stderr)
run("recreate", "hersun", "--sunshine", "49989")
r = run("pair", "hersun", "1234")
pcs = [l for l in open(log).read().splitlines() if l.startswith("exec")][-2:]; pc = " | ".join(pcs)
check("pair asks Sunshine inside the container, from localhost on base+1, as the person's uid, with the PIN as an argument and the password only from the container's env", r.returncode == 0 and re.search(r"-u 30\d\d:30\d\d hersundoc", pc) and "https://127.0.0.1:49990/api/pin" in pc and "$SUNSHINE_ADMIN_PASS" in pc and "sh 1234 hersun 0123456789abcdef0123456789abcdef" in pc and "PIN accepted for phone from 10.0.0.5" in r.stdout and sb.split("=")[1].strip() not in pc + r.stdout, pc)
check("pair refuses a PIN that is not 4 digits and a place with no stream", run("pair", "hersun", "12ab").returncode == 2 and run("pair", "hernosun", "1234").returncode == 3, "")
r = run("rm", "user40")
check("rm removes the container and leaves the person's folder", "left" in r.stdout and os.path.isdir(os.path.join(root, "user40", "desktop")), r.stdout)
r = run("create", "hermine", "--ports", "3100", "3101")
check("create --ports takes the two ports it is told (a place that already ran on them)", r.returncode == 0 and "-p 10.0.8.7:3100:3000" in open(log).read().splitlines()[-1] and open(os.path.join(root, "hermine", ".ports")).read().split() == ["3100", "3101"], r.stderr)
r = run("create", "heruno", "--udp", "27960")
cu = open(log).read().splitlines()[-2] if open(log).read().splitlines()[-1].startswith("--") else next(l for l in reversed(open(log).read().splitlines()) if l.startswith("create --name herunodoc"))
check("--udp publishes that UDP port on the place's own LAN address only", "-p 10.0.8.7:27960:27960/udp" in cu and "0.0.0.0" not in cu, cu)
check("the UDP port is saved for recreate", '"udp": [27960]' in open(os.path.join(root, "heruno", ".settings.json")).read(), "")
run("recreate", "heruno")
check("recreate keeps the saved UDP ports", "-p 10.0.8.7:27960:27960/udp" in next(l for l in reversed(open(log).read().splitlines()) if l.startswith("create --name herunodoc")), "")
run("recreate", "heruno", "--no-udp")
check("--no-udp clears them", "/udp" not in next(l for l in reversed(open(log).read().splitlines()) if l.startswith("create --name herunodoc")), "")
for bad in ("80", "70000", "1023"):
    check(f"UDP port {bad} is refused", run("create", "herbadu", "--udp", bad).returncode == 2)
check("more than four UDP ports are refused", run("create", "herfive", *sum([["--udp", str(27000 + i)] for i in range(5)], [])).returncode == 2)
# --- a games place: Steam's runtime and Proton need user namespaces, so it gets its own narrow profiles (never capabilities or --privileged)
r = run("create", "hergame", "--gpu", "--games", e=dict(env, PLACE_GAMES_SECCOMP=os.path.join(tmp, "missing.json")))
check("--games on a host without the profiles is refused before anything is written", r.returncode == 3 and "install-games-profile.sh" in r.stderr and not os.path.exists(os.path.join(root, "hergame", ".desktop.env")), r.stderr)
sec = os.path.join(tmp, "seccomp-games.json"); open(sec, "w").write("{}"); cdi = os.path.join(tmp, "bridgeai-games.json"); open(cdi, "w").write("{}")
genv = dict(env, PLACE_GAMES_SECCOMP=sec, PLACE_GAMES_CDI=cdi)
r = run("create", "hergame", "--gpu", "--games", e=genv)
cg = next(l for l in reversed(open(log).read().splitlines()) if l.startswith("create --name hergamedoc"))
check("--games adds the seccomp and AppArmor profiles and an unmasked /proc, and keeps no-new-privileges", r.returncode == 0 and all(x in cg for x in (f"seccomp={sec}", "apparmor=bridgeai-place-games", "systempaths=unconfined", "no-new-privileges")), r.stderr + cg)
check("a games place never gets capabilities, --privileged or /dev/uinput", not any(x in cg for x in ("--cap-add", "--privileged", "uinput")), cg)
check("its GPU is the games CDI device (32-bit libraries, no /proc override), not the NVIDIA runtime", "--device bridgeai.local/games=all" in cg and "--runtime nvidia" not in cg, cg)
check("--games defaults to the Steam image and is saved for recreate", cg.endswith("bridgeai-place-steam:latest") and json.load(open(os.path.join(root, "hergame", ".settings.json")))["games"] is True, cg)
run("recreate", "hergame", e=genv)
cg = next(l for l in reversed(open(log).read().splitlines()) if l.startswith("create --name hergamedoc"))
check("recreate keeps the games profile", "apparmor=bridgeai-place-games" in cg and "--device bridgeai.local/games=all" in cg, cg)
_aa = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "apparmor-place-games")).read()
check("the games profile lets the runtime signal the place, so docker stop reaches it (without this it is killed from outside)",
      all(f"\n  signal (receive) peer={p}," in _aa for p in ("unconfined", "runc", "crun", "bridgeai-place-games")))
run("recreate", "hergame", "--no-games", e=genv)
cg = next(l for l in reversed(open(log).read().splitlines()) if l.startswith("create --name hergamedoc"))
check("--no-games takes the profiles off and goes back to the NVIDIA runtime", "seccomp=" not in cg and "systempaths" not in cg and "--runtime nvidia" in cg, cg)
check("a place without --games has none of it", "seccomp=" not in c and "systempaths" not in c and "apparmor=" not in c, c)
import importlib.util
spec = importlib.util.spec_from_file_location("msu", os.path.join(HERE, "make-seccomp-userns.py")); msu = importlib.util.module_from_spec(spec); spec.loader.exec_module(msu)
dflt = {"defaultAction": "SCMP_ACT_ERRNO", "syscalls": [{"names": ["read", "write"], "action": "SCMP_ACT_ALLOW"},
        {"names": ["bpf", "mount", "unshare", "setns", "perf_event_open"], "action": "SCMP_ACT_ALLOW", "includes": {"caps": ["CAP_SYS_ADMIN"]}},
        {"names": ["clone"], "action": "SCMP_ACT_ALLOW", "args": [{"index": 0, "value": 2114060288, "op": "SCMP_CMP_MASKED_EQ"}]},
        {"names": ["kexec_load"], "action": "SCMP_ACT_ALLOW", "includes": {"caps": ["CAP_SYS_BOOT"]}}]}
out = msu.build(dflt)
allowed = {n for r in out["syscalls"] if r["action"] == "SCMP_ACT_ALLOW" and not r.get("includes") and not r.get("args") for n in r["names"]}
check("the games seccomp profile opens only the user-namespace calls; bpf, perf_event_open and kexec stay behind their capabilities", {"mount", "unshare", "setns", "clone", "pivot_root"} <= allowed and not {"bpf", "perf_event_open", "kexec_load"} & allowed and out["defaultAction"] == "SCMP_ACT_ERRNO", sorted(allowed))
check("the source profile is not changed", dflt["syscalls"][1]["names"] == ["bpf", "mount", "unshare", "setns", "perf_event_open"], "")
# --- a desktop notification in a running place
log_before = open(log).read()
r = run("notify", "user40", "Reinicio en 5 minutos", "Guardá tu trabajo; $(touch /tmp/pwned) `id`")
nl = open(log).read()[len(log_before):].splitlines()
ex = next((l for l in nl if l.startswith("exec ")), "")
check("notify refuses a place that is not running (nobody would see it)", r.returncode == 3 and "not running" in r.stderr, r.stdout + r.stderr)
log_before = open(log).read()
r = run("notify", "user40", "Reinicio en 5 minutos", "Guardá tu trabajo; $(touch /tmp/pwned) `id`", "--seconds", "30", e=dict(env, FAKE_RUNNING="1"))
ex = open(log).read()[len(log_before):]
ex = ex[ex.index("exec "):] if "exec " in ex else ""
check("notify runs notify-send inside the place as the person's uid, the text only as arguments after the script", r.returncode == 0 and re.match(r"exec -u 30\d\d:30\d\d user40doc sh -c ", ex) and ex.rstrip().endswith(" sh Reinicio en 5 minutos Guardá tu trabajo; $(touch /tmp/pwned) `id` critical 30000") and "notify-send" in ex, ex)
check("notify refuses an empty title, an overlong body or a silly duration", run("notify", "user40", "", "x", e=dict(env, FAKE_RUNNING="1")).returncode == 2 and run("notify", "user40", "t", "x" * 1001, e=dict(env, FAKE_RUNNING="1")).returncode == 2 and run("notify", "user40", "t", "x", "--seconds", "99999", e=dict(env, FAKE_RUNNING="1")).returncode == 2)
# --- an extra game library on another disk: one real folder under PLACE_LIBRARY_ROOTS, never a whole disk or a link
libroot = os.path.join(tmp, "nvme", "places"); os.makedirs(os.path.join(libroot, "herlib"))
lib = os.path.join(libroot, "herlib"); lenv = dict(env, PLACE_LIBRARY_ROOTS=libroot)
os.symlink(lib, os.path.join(libroot, "link"))
r = run("create", "herlibp", "--library", lib, e=lenv)
cl = next(l for l in reversed(open(log).read().splitlines()) if l.startswith("create --name herlibpdoc"))
check("--library mounts exactly that folder at /config/SteamLibraryExtra and saves it", r.returncode == 0 and f"-v {lib}:/config/SteamLibraryExtra" in cl and json.load(open(os.path.join(root, "herlibp", ".settings.json")))["library"] == lib, r.stderr + cl)
run("recreate", "herlibp", e=lenv)
check("recreate keeps the library", f"-v {lib}:/config/SteamLibraryExtra" in next(l for l in reversed(open(log).read().splitlines()) if l.startswith("create --name herlibpdoc")))
run("recreate", "herlibp", "--no-library", e=lenv)
check("--no-library takes it off", "SteamLibraryExtra" not in next(l for l in reversed(open(log).read().splitlines()) if l.startswith("create --name herlibpdoc")))
for bad, why in ((libroot, "the root itself"), (os.path.join(tmp, "nvme"), "above the root"), ("/", "a whole disk"), (os.path.join(libroot, "link"), "a link"), (os.path.join(libroot, "nope"), "missing"), ("relative/dir", "relative"), (lib + "/../herlib", "dot-dot")):
    check(f"--library refuses {why}", run("create", "herlibq", "--library", bad, e=lenv).returncode == 2 and not os.path.exists(os.path.join(root, "herlibq", ".desktop.env")))
# --- stop waits for an open game unless --force
r = run("stop", "user40", e=dict(env, FAKE_RUNNING="1", FAKE_GAME="1"))
check("stop refuses while a game is open in the place, and names it", r.returncode == 3 and "game open" in r.stderr and "CoDWaW.exe" in r.stderr and "stop user40doc" not in open(log).read().splitlines()[-1], r.stderr)
r = run("stop", "user40", "--force", e=dict(env, FAKE_RUNNING="1", FAKE_GAME="1"))
check("stop --force stops it anyway", r.returncode == 0 and open(log).read().splitlines()[-1].startswith("stop -t 30 user40doc"), r.stdout + r.stderr)
r = run("stop", "user40", e=dict(env, FAKE_RUNNING="1"))
check("stop with no game open stops at once", r.returncode == 0 and open(log).read().splitlines()[-1].startswith("stop -t 30 user40doc"), r.stdout + r.stderr)
# --- hold: the idle clock never closes a held place
r = run("hold", "user40", "on")
check("hold on writes the place's .hold file", r.returncode == 0 and os.path.isfile(os.path.join(root, "user40", ".hold")), r.stderr)
r = run("hold", "user40", "off")
check("hold off removes it", r.returncode == 0 and not os.path.exists(os.path.join(root, "user40", ".hold")), r.stderr)
check("hold of a place that does not exist, or a bad word, is refused", run("hold", "nobody", "on").returncode == 3 and run("hold", "user40", "maybe").returncode == 2)
# --- the gate token and recreate
import hashlib
gt = os.path.join(root, "user60", ".gate.token"); gh = os.path.join(root, "user60", ".gate.hash")
tok = open(gt).read().strip()
check("create also makes the place's gate token (0600) and only its hash is readable by the gate (0644)", stat.S_IMODE(os.stat(gt).st_mode) == 0o600 and stat.S_IMODE(os.stat(gh).st_mode) == 0o644 and open(gh).read().strip() == hashlib.sha256(tok.encode()).hexdigest() and len(tok) >= 40, "")
check("the gate token is never printed by create", tok not in subprocess.run([sys.executable, "-I", os.path.join(HERE, "place.py"), "create", "herone"], capture_output=True, text=True, env=env).stdout, "")
r = run("gate-token", "user60")
check("a second gate-token is refused (it would cut the stack off) unless --rotate", r.returncode == 3 and "--rotate" in r.stderr and open(gt).read().strip() == tok, r.stderr)
r = run("gate-token", "user60", "--rotate")
tok2 = open(gt).read().strip()
check("--rotate replaces both files, the old token stops matching, nothing printed", r.returncode == 0 and tok2 != tok and open(gh).read().strip() == hashlib.sha256(tok2.encode()).hexdigest() and tok2 not in r.stdout + r.stderr, r.stdout)
check("settings are saved for recreate, with the place's own uid (3001 + its port slot)", json.loads(open(os.path.join(root, "user60", ".settings.json")).read()) == {"image": "bridgeai-place:latest", "bind": "10.0.8.7", "gpu": True, "udp": [], "sunshine": None, "games": False, "library": None, "uid": 3004}, open(os.path.join(root, "user60", ".settings.json")).read())
_c = [l for l in open(log).read().splitlines() if l.startswith("create --name user60doc")][-1]
check("the container runs the person as that uid (PUID/PGID), never as 1000", "PUID=3004" in _c and "PGID=3004" in _c and "PUID=1000" not in _c, _c)
sf = os.path.join(root, "user60", ".settings.json"); d0 = json.load(open(sf)); d0["lang"] = "ru"; json.dump(d0, open(sf, "w"))
run("recreate", "user60")
check("recreate keeps settings keys it does not manage (the person's language)", json.load(open(sf)).get("lang") == "ru", open(sf).read())
envf2 = os.path.join(root, "user60", ".desktop.env"); before = open(envf2).read()
open(log, "w").close()
r = run("recreate", "user60", "--image", "bridgeai-place-resolve:latest")
c3 = open(log).read().splitlines()
check("recreate removes the container and makes it again with the new image, same ports and the GPU kept", r.returncode == 0 and any(l.startswith("rm user60doc") for l in c3) and any("-p 10.0.8.7:3030:3000" in l and "--runtime nvidia" in l and l.endswith("bridgeai-place-resolve:latest") for l in c3), (r.stdout, r.stderr, c3))
check("the container is NAMEdoc with the same hostname, and its network interface on the host is named NAMEdoc too", any(l.startswith("create --name user60doc --hostname user60doc") for l in c3) and any(l.startswith("network create") and "com.docker.network.bridge.name=user60doc" in l and l.endswith("user60doc-net") for l in c3), c3)
check("recreate also removes the container and network of the old naming (place-NAME-desktop, place-NAME-net), before the new network takes its /24", any(l == "rm place-user60-desktop" for l in c3) and c3.index("network rm place-user60-net") < next(i for i, l in enumerate(c3) if l.startswith("network create")), c3)
check("a name longer than 12 characters is refused (NAMEdoc must fit a 15-character interface name)", run("create", "abcdefghijklm").returncode == 2 and run("create", "abcdefghijkl", e=dict(env, FAKE_FAIL="1")).returncode == 1)
check("recreate keeps the login and the folders (nothing regenerated)", open(envf2).read() == before and os.path.isdir(os.path.join(root, "user60", "desktop")), "")
r = run("recreate", "user60", "--no-gpu")
check("--no-gpu drops the NVIDIA runtime", r.returncode == 0 and "--runtime" not in open(log).read().splitlines()[-1], open(log).read().splitlines()[-1])
r = run("recreate", "user60", "--bind", "10.0.8.8")
check("recreate --bind moves the place to another LAN address and remembers it", "-p 10.0.8.8:3030:3000" in open(log).read().splitlines()[-1] and '"bind": "10.0.8.8"' in open(os.path.join(root, "user60", ".settings.json")).read(), "")
r = run("recreate", "user60", "--bind", "8.8.8.8")
check("recreate --bind with a public address is refused", r.returncode == 2, r.stderr)
r = run("recreate", "nobody")
check("recreate of a place that was never created is refused", r.returncode == 3, r.stderr)
# --- btrfs snapshots of a place (fake btrfs on PATH)
import re, time
from datetime import datetime, timedelta, timezone
env.pop("PLACE_SNAPSHOT_DAYS", None)
sroot = os.path.join(root, ".snapshots")
pm = os.path.join(root, "user40")
lockf = os.path.join(root, ".user40.restore-lock")
SNAP_RE = re.compile(r"\d{8}T\d{6}Z-[a-z0-9-]+")
snapnames = lambda place: sorted(n for n in os.listdir(os.path.join(sroot, place)) if SNAP_RE.fullmatch(n)) if os.path.isdir(os.path.join(sroot, place)) else []
r = run("snapshot", "user40")
check("snapshot refuses a place that is not a btrfs subvolume (the old layout) and takes nothing", r.returncode == 3 and "not a btrfs subvolume" in r.stderr and not os.path.exists(os.path.join(sroot, "user40")), r.stdout + r.stderr)
open(os.path.join(pm, ".fake-subvol"), "w").close()
open(os.path.join(pm, "desktop", "notes.txt"), "w").write("v1")
open(blog, "w").close()
r = run("snapshot", "user40")
snaps = snapnames("user40")
check("snapshot takes a read-only btrfs snapshot named <UTC time>-manual under .snapshots/NAME", r.returncode == 0 and len(snaps) == 1 and re.fullmatch(r"\d{8}T\d{6}Z-manual", snaps[0]) and open(blog).read().strip() == f"subvolume show {pm}\nsubvolume snapshot -r {pm} {os.path.join(sroot, 'user40', snaps[0])}".strip(), (r.stdout, r.stderr, snaps, open(blog).read()))
kf = os.path.join(sroot, "user40", (snaps or ["x"])[0] + ".state")
check("whether the place ran is recorded beside the snapshot (0600): a stopped place gives a clean one, and it says so", os.path.isfile(kf) and open(kf).read().strip() == "stopped" and stat.S_IMODE(os.stat(kf).st_mode) == 0o600 and "clean" in r.stdout, (r.stdout, os.listdir(os.path.join(sroot, "user40"))))
check("the snapshot folders are 0700 (a snapshot holds the place's secrets)", stat.S_IMODE(os.stat(sroot).st_mode) == 0o700 and stat.S_IMODE(os.stat(os.path.join(sroot, "user40")).st_mode) == 0o700, "")
first = snaps[0] if snaps else ""
time.sleep(1.1)                                   # names carry the second: keep the order of these two certain
r = run("snapshot", "user40", "--reason", "daily")
check("--reason goes into the name", r.returncode == 0 and any(n.endswith("-daily") for n in os.listdir(os.path.join(sroot, "user40"))), r.stderr)
for bad in ("Bad", "a/b", "../x", "x" * 25, "", "a b", "a.b"):
    check(f"a reason like {bad!r} is refused", run("snapshot", "user40", "--reason", bad).returncode == 2)
for bad in ("../user40", "User40", ".snapshots", "a/b"):
    check(f"snapshot of a place name like {bad!r} is refused", run("snapshot", bad).returncode == 2)
check("snapshot of a place that does not exist is refused", run("snapshot", "nobody").returncode == 3)
check("\"library\" is never a place: snapshot, restore and create refuse the name", run("snapshot", "library").returncode == 2 and run("restore", "library", "20200101T000000Z-manual").returncode == 2 and run("create", "library").returncode == 2 and not os.path.exists(os.path.join(root, "library")))
pe = os.path.join(root, "herempty"); os.makedirs(pe); open(os.path.join(pe, ".fake-subvol"), "w").close()
open(blog, "w").close()
r = run("snapshot", "herempty")
check("a subvolume without .desktop.env is not a place: no snapshot", r.returncode == 3 and ".desktop.env" in r.stderr and not os.path.exists(os.path.join(sroot, "herempty")) and "subvolume snapshot" not in open(blog).read(), r.stderr)
r = run("snapshots", "user40")
lines = r.stdout.splitlines()
check("snapshots lists them newest first, with the reason, whether the place ran, and the age", r.returncode == 0 and len(lines) == 2 and "-daily" in lines[0] and lines[1].startswith(first) and " manual " in lines[1] and " stopped " in lines[1] and lines[0].rstrip().endswith("ago"), r.stdout)
check("snapshots of a place with none says so", "no snapshots" in run("snapshots", "user60").stdout)
time.sleep(1.1)
r = run("snapshot", "user40", "--reason", "live", e=dict(env, FAKE_RUNNING="1"))
live = next((n for n in snapnames("user40") if n.endswith("-live")), "")
check("a snapshot of a running place is recorded as running and called crash-consistent, like a power cut", r.returncode == 0 and live and open(os.path.join(sroot, "user40", live + ".state")).read().strip() == "running" and "power cut" in r.stdout, r.stdout + r.stderr)
# restore
open(os.path.join(pm, "desktop", "notes.txt"), "w").write("v2")
hash_before = open(os.path.join(pm, ".gate.hash")).read()
run("gate-token", "user40", "--rotate")
hash_now = open(os.path.join(pm, ".gate.hash")).read()
for bad in ("../user60", "..", f"{first}/..", "a/b", f"../user40/{first}", "20261126T000000Z-Bad", "latest"):
    check(f"restore refuses a snapshot name like {bad!r}", run("restore", "user40", bad).returncode == 2)
check("restore of a snapshot that is not there is refused", run("restore", "user40", "20200101T000000Z-manual").returncode == 3)
check("restore without a snapshot name is refused", run("restore", "user40").returncode == 2)
n_before = len(os.listdir(os.path.join(sroot, "user40")))
open(blog, "w").close()
r = run("restore", "user40", first, e=dict(env, FAKE_RUNNING="1"))
check("restore refuses while the place runs, and changes nothing (no snapshot, no stop, no delete, no lock left)", r.returncode == 3 and "is running" in r.stderr and len(os.listdir(os.path.join(sroot, "user40"))) == n_before and "subvolume snapshot" not in open(blog).read() and "subvolume delete" not in open(blog).read() and open(os.path.join(pm, "desktop", "notes.txt")).read() == "v2" and not open(log).read().splitlines()[-1].startswith("stop") and not os.path.exists(lockf), r.stdout + r.stderr)
sfile = os.path.join(tmp, "state.txt"); open(sfile, "w").write("paused\n")
open(blog, "w").close(); log_before = open(log).read()
r = run("restore", "user40", first, e=dict(env, FAKE_STATEFILE=sfile))
newcalls = open(log).read()[len(log_before):]
check("restore refuses a paused (frozen) place the same way: nothing unpaused, stopped, snapshotted or deleted", r.returncode == 3 and "is paused" in r.stderr and "unpause" not in newcalls and "stop " not in newcalls and "subvolume snapshot" not in open(blog).read() and "subvolume delete" not in open(blog).read() and len(os.listdir(os.path.join(sroot, "user40"))) == n_before and not os.path.exists(lockf), r.stdout + r.stderr)
open(sfile, "w").write("exited\n")
open(blog, "w").close()
r = run("restore", "user40", first, e=dict(env, FAKE_STATEFILE=sfile, FAKE_START_DURING=sfile))
check("a container that starts during the restore (after the before-restore snapshot): refused, nothing swapped or deleted, lock gone", r.returncode == 3 and "started during the restore" in r.stderr and f"subvolume snapshot {os.path.join(sroot, 'user40', first)} {pm}" not in open(blog).read() and "subvolume delete" not in open(blog).read() and open(os.path.join(pm, "desktop", "notes.txt")).read() == "v2" and not os.path.exists(os.path.join(root, ".user40.restoring")) and not os.path.exists(lockf), (r.stdout, r.stderr, open(blog).read()))
time.sleep(1.1)
open(blog, "w").close()
r = run("restore", "user40", first, e=dict(env, FAKE_LOCK=lockf))
bl = open(blog).read().splitlines()
pre = sorted(n for n in os.listdir(os.path.join(sroot, "user40")) if n.endswith("-before-restore"))
iro = next((i for i, l in enumerate(bl) if l.startswith("subvolume snapshot -r ") and l.endswith("-before-restore")), None)
irw = next((i for i, l in enumerate(bl) if l.startswith(f"subvolume snapshot {os.path.join(sroot, 'user40', first)} {pm}")), None)
check("restore takes a before-restore snapshot first, then a writable snapshot of the chosen one, and deletes the old state last", r.returncode == 0 and iro is not None and irw is not None and iro < irw and bl[-1] == f"subvolume delete {os.path.join(root, '.user40.restoring')}", (r.stdout, r.stderr, bl))
check("the person's files are back as they were in the snapshot, and the before-restore snapshot holds the state just replaced", open(os.path.join(pm, "desktop", "notes.txt")).read() == "v1" and pre and open(os.path.join(sroot, "user40", pre[-1], "desktop", "notes.txt")).read() == "v2", pre)
check("the restored place is writable (not a read-only snapshot) and nothing is left aside", not os.path.exists(os.path.join(pm, ".fake-ro")) and not os.path.exists(os.path.join(root, ".user40.restoring")), os.listdir(root))
check("the restore lock is held while the folder is swapped, and gone after a restore that worked", "lock-held" in bl and bl.index("lock-held") < len(bl) - 1 and bl[-1].startswith("subvolume delete") and not os.path.exists(lockf), bl)
check("restore says which kind of snapshot it put back (a manual one of a stopped place: clean)", "clean state" in r.stdout and "power cut" not in r.stdout, r.stdout)
check("the place's own settings, login and gate token stay as they are now (the token rotated after the snapshot still works)", hash_now != hash_before and open(os.path.join(pm, ".gate.hash")).read() == hash_now and stat.S_IMODE(os.stat(os.path.join(pm, ".gate.token")).st_mode) == 0o600 and stat.S_IMODE(os.stat(os.path.join(pm, ".desktop.env")).st_mode) == 0o600, "")
open(os.path.join(pm, "desktop", "notes.txt"), "w").write("v3")
r = run("restore", "user40", first, e=dict(env, FAKE_BTRFS_FAIL_RW="1"))
check("a restore btrfs refuses puts the place back and says nothing changed (no delete, lock gone)", r.returncode == 1 and "Nothing changed" in r.stderr and open(os.path.join(pm, "desktop", "notes.txt")).read() == "v3" and not os.path.exists(os.path.join(root, ".user40.restoring")) and not os.path.exists(lockf), r.stderr)
time.sleep(1.1)
open(blog, "w").close()
r = run("restore", "user40", first, e=dict(env, FAKE_BTRFS_FAIL_RW_LEFT="1"))
aside = os.path.join(root, ".user40.restoring")
check("btrfs failing after it made the new folder: exit 1, the old state kept aside, nothing deleted, the lock left and said so", r.returncode == 1 and "left" in r.stderr and os.path.isdir(aside) and open(os.path.join(aside, "desktop", "notes.txt")).read() == "v3" and "subvolume delete" not in open(blog).read() and os.path.exists(lockf) and "left on purpose" in r.stderr, (r.stdout, r.stderr, open(blog).read()))
shutil.rmtree(pm); os.rename(aside, pm)                 # the operator puts the place back by hand; the lock stays for now
open(blog, "w").close()
r = run("restore", "user40", first)
check("a restore while the lock is there is refused at once: nothing stopped, snapshotted or deleted, the lock kept", r.returncode == 3 and "restore-lock" in r.stderr and "subvolume snapshot" not in open(blog).read() and "subvolume delete" not in open(blog).read() and os.path.exists(lockf), r.stderr)
r = run("prune", "--days", "1")
check("prune leaves a place alone while its restore lock is there", r.returncode == 0 and first in os.listdir(os.path.join(sroot, "user40")) and "restore is running" in r.stderr, r.stdout + r.stderr)
os.remove(lockf)
time.sleep(1.1)
open(sfile, "w").write("running\n")
r = run("restore", "user40", first, "--force", e=dict(env, FAKE_STATEFILE=sfile, FAKE_GAME="1"))
check("restore --force stops the place the way stop --force does, then restores", r.returncode == 0 and any(l.startswith("stop -t 30 user40doc") for l in open(log).read().splitlines()[-12:]) and open(os.path.join(pm, "desktop", "notes.txt")).read() == "v1" and open(sfile).read().strip() == "exited", r.stdout + r.stderr)
check("restore checks again that the place is still stopped before deleting the old state (it would hold writes made during the swap)",
      "busy = running_containers(name)" in open(os.path.join(HERE, "place.py")).read())
open(os.path.join(pm, "desktop", "notes.txt"), "w").write("v4")
open(sfile, "w").write("paused\n")
time.sleep(1.1)
log_before = open(log).read()
r = run("restore", "user40", live, "--force", e=dict(env, FAKE_STATEFILE=sfile))
nc = open(log).read()[len(log_before):].splitlines()
iu = next((i for i, l in enumerate(nc) if l == "unpause user40doc"), None); ist = next((i for i, l in enumerate(nc) if l.startswith("stop -t 30 user40doc")), None)
check("restore --force of a paused place unpauses it first, then stops it, then restores", r.returncode == 0 and iu is not None and ist is not None and iu < ist and open(os.path.join(pm, "desktop", "notes.txt")).read() == "v1", (r.stdout, r.stderr, nc))
check("restore of a snapshot of a running place says it is like a power cut", "power cut" in r.stdout, r.stdout)
r = run("restore", "user60", first)
check("restore of a place that is not a subvolume is refused", r.returncode == 3, r.stderr)
# prune: older than N days goes, the newest of each place always stays
def plant(place, days_ago, reason="daily"):
    n = (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y%m%dT%H%M%SZ") + "-" + reason
    p = os.path.join(sroot, place, n); os.makedirs(p); open(os.path.join(p, ".fake-subvol"), "w").close()
    return n
old_m = plant("user40", 10); old_m2 = plant("user40", 8, "manual"); mid_m = plant("user40", 3)
open(os.path.join(sroot, "user40", old_m + ".state"), "w").write("running\n")
os.makedirs(os.path.join(sroot, "hergone"), mode=0o700)
g_old = [plant("hergone", d) for d in (20, 9)]; g_new = plant("hergone", 2)
os.makedirs(os.path.join(sroot, "library"), mode=0o700); l_old = plant("library", 30)
os.makedirs(os.path.join(sroot, "user60"), mode=0o700)
s_old = [plant("user60", d) for d in (20, 15, 9)]
os.makedirs(os.path.join(sroot, "user40", "not-a-snapshot"))
check("prune refuses a bad number of days or a NAME", run("prune", "--days", "0").returncode == 2 and run("prune", "--days", "x").returncode == 2 and run("prune", "user40").returncode == 2 and run("prune", e=dict(env, PLACE_SNAPSHOT_DAYS="-1")).returncode == 2)
r = run("prune", e=dict(env, PLACE_SNAPSHOT_DAYS="30"))
check("PLACE_SNAPSHOT_DAYS sets the days (30: nothing is that old)", r.returncode == 0 and all(os.path.isdir(os.path.join(sroot, "user60", n)) for n in s_old) and os.path.isdir(os.path.join(sroot, "user40", old_m)), r.stdout + r.stderr)
r = run("prune")
left_m = set(os.listdir(os.path.join(sroot, "user40"))); left_s = os.listdir(os.path.join(sroot, "user60"))
check("prune (7 days by default) deletes what is older, keeps the recent ones and anything not named like a snapshot", r.returncode == 0 and old_m not in left_m and old_m2 not in left_m and mid_m in left_m and "not-a-snapshot" in left_m and first in left_m and "6 snapshot(s)" in r.stdout, (r.stdout, sorted(left_m)))
check("prune deletes the record of whether the place ran with the snapshot", old_m + ".state" not in left_m, sorted(left_m))
check("a place whose folder is gone keeps no newest snapshot: everything older than the days goes, the recent one stays", sorted(os.listdir(os.path.join(sroot, "hergone"))) == [g_new], os.listdir(os.path.join(sroot, "hergone")))
check("prune never touches .snapshots/library (not a place)", os.listdir(os.path.join(sroot, "library")) == [l_old], os.listdir(os.path.join(sroot, "library")))
check("prune never deletes the newest snapshot of a place, however old", left_s == [s_old[2]], left_s)
r = run("prune", "--days", "1")
check("--days overrides it", r.returncode == 0 and mid_m not in os.listdir(os.path.join(sroot, "user40")) and os.listdir(os.path.join(sroot, "user60")) == [s_old[2]], r.stdout)
# the daily unit: a snapshot of every place that is a subvolume, then prune
unit = open(os.path.join(HERE, "bridgeai-places-snapshot.service")).read(); timer = open(os.path.join(HERE, "bridgeai-places-snapshot.timer")).read()
check("the timer is daily with a random delay, and persistent", "OnCalendar=*-*-* " in timer and "RandomizedDelaySec=" in timer and "Persistent=true" in timer and "WantedBy=timers.target" in timer, timer)
ex = next(l for l in unit.replace("\\\n", " ").splitlines() if l.startswith("ExecStart="))[len("ExecStart="):]
check("the unit runs snapshot --reason daily for each place, then prune, with no network", "snapshot \"$$n\" --reason daily" in ex and "\"$$py\" prune" in ex and "PrivateNetwork=yes" in unit and "Type=oneshot" in unit, ex)
# the command may run under the maintenance lock (flock ... /bin/bash -c '...': the snapshots never overlap the dedupe); the script is the same
check("the unit takes the maintenance lock, waiting for a dedupe or another maintenance to end", ex.strip().startswith("/usr/bin/flock -w ") and "/run/bridgeai-maintenance.lock" in ex, ex[:120])
argv = re.fullmatch(r"(?:/usr/bin/flock -w \d+ \S+ )?(/bin/bash) -c '(.*)'", ex.strip(), re.S)
wrap = os.path.join(tmp, "place-wrap"); open(wrap, "w").write(f'#!/bin/sh\nexec {sys.executable} -I {os.path.join(HERE, "place.py")} "$@"\n'); os.chmod(wrap, 0o755)
before_s = set(snapnames("user40"))
lb = os.path.join(root, "library"); os.makedirs(lb); open(os.path.join(lb, ".fake-subvol"), "w").close(); open(os.path.join(lb, ".desktop.env"), "w").close()
os.symlink(pm, os.path.join(root, "herlink"))
open(blog, "w").close()
r = subprocess.run(["bash", "-c", argv.group(2).replace("$$", "$")], capture_output=True, text=True,
                   env=dict(env, PLACES_CONF=os.path.join(tmp, "no-conf"), PLACE_PY=wrap)) if argv else None
new_s = set(snapnames("user40")) - before_s
check("the unit's command snapshots the places that are subvolumes (daily), skips the others, then prunes", r is not None and r.returncode == 0 and len(new_s) == 1 and next(iter(new_s)).endswith("-daily") and "user60: snapshot" not in r.stdout and "prune:" in r.stdout and not os.path.exists(os.path.join(sroot, ".snapshots")), (r and (r.stdout, r.stderr), new_s))
check("the unit says which places are not subvolumes instead of skipping them silently", r is not None and "user60: not a btrfs subvolume" in r.stdout, r and r.stdout)
check("the unit skips the library subvolume, a link and a subvolume without .desktop.env, without a word", r is not None and not any(os.path.exists(os.path.join(sroot, n)) for n in ("herempty", "herlink")) and os.listdir(os.path.join(sroot, "library")) == [l_old]
      and "library" not in r.stdout + r.stderr and "herempty" not in r.stdout + r.stderr and "herlink" not in r.stdout + r.stderr and "subvolume show " + lb not in open(blog).read(), (r and (r.stdout, r.stderr), open(blog).read()))
os.remove(os.path.join(root, "herlink")); shutil.rmtree(lb)
# create on the btrfs disk: the place's folder is a subvolume of its own (so it can be snapshotted alone)
root2 = os.path.join(tmp, "places2"); os.makedirs(root2); open(os.path.join(root2, ".fake-subvol"), "w").close()
env2 = dict(env, PLACES_ROOT=root2)
open(blog, "w").close()
r = run("create", "hernew", e=env2)
check("create on a btrfs PLACES_ROOT makes the place a subvolume, and a snapshot of it works", r.returncode == 0 and f"subvolume create {os.path.join(root2, 'hernew')}" in open(blog).read() and os.path.isfile(os.path.join(root2, "hernew", ".fake-subvol")) and os.path.isfile(os.path.join(root2, "hernew", ".desktop.env")) and run("snapshot", "hernew", e=env2).returncode == 0, (r.stdout, r.stderr, open(blog).read()))
os.makedirs(os.path.join(root2, "herplain"))
r = run("create", "herplain", e=env2)
check("create over a plain folder already there on the btrfs disk keeps it and warns it gets no snapshots", r.returncode == 0 and "no snapshots" in r.stderr and not os.path.exists(os.path.join(root2, "herplain", ".fake-subvol")), r.stderr)
open(blog, "w").close()
run("create", "herflat")
check("create on a PLACES_ROOT that is not btrfs makes a plain folder (no btrfs subvolume create)", "subvolume create" not in open(blog).read() and os.path.isdir(os.path.join(root, "herflat", "desktop")), open(blog).read())
bd = os.path.join(tmp, "rb"); os.makedirs(bd)
rr = lambda d: subprocess.run(["bash", os.path.join(HERE, "build-resolve.sh"), d], capture_output=True, text=True)
check("build-resolve.sh without a folder: usage, rc 2", rr(os.path.join(tmp, "nope")).returncode == 2)
check("build-resolve.sh with an empty folder: asks for the zip, rc 2", (lambda r: r.returncode == 2 and "no DaVinci_Resolve" in r.stderr)(rr(bd)))
open(os.path.join(bd, "DaVinci_Resolve_Studio_21.2_Linux.zip"), "w").write("x")
r = rr(bd)
check("build-resolve.sh refuses a Studio file: its licence is a USB key tied to one host, rc 3", r.returncode == 3 and "Studio" in r.stderr, r.stderr)
os.remove(os.path.join(bd, "DaVinci_Resolve_Studio_21.2_Linux.zip")); open(os.path.join(bd, "DaVinci_Resolve_21.2_Linux.zip"), "w").write("x")
r = rr(bd)
check("build-resolve.sh with the free zip but no makeresolvedeb: asks for it, rc 2", r.returncode == 2 and "makeresolvedeb" in r.stderr, r.stderr)
import shutil as _sh
if _sh.which("ffmpeg") and _sh.which("ffprobe"):
    w = os.path.join(tmp, "media"); os.makedirs(w)
    src = os.path.join(w, "game.mp4")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=3", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", src], check=True)
    probe = lambda f: subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", f], capture_output=True, text=True).stdout.split()
    sh = lambda *a: subprocess.run(["sh", *a], capture_output=True, text=True)
    TR = os.path.join(HERE, "bin", "to-resolve")
    tr = lambda *args, e=None: subprocess.run([sys.executable, "-I", TR, "--gpu-decode", "off", *args], capture_output=True, text=True, env=e or os.environ)
    fprobe = lambda f, entries: subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=" + entries, "-of", "csv=p=0", f], capture_output=True, text=True).stdout.strip()
    r = tr(src, os.path.join(w, "full.mov"))
    check("to-resolve (default, free edition): H.264 + AAC becomes DNxHR + PCM, and says why", r.returncode == 0 and probe(os.path.join(w, "full.mov")) == ["dnxhd", "pcm_s24le"] and "h264 video" in r.stderr and "AAC" in r.stderr, (r.stderr[-300:], probe(os.path.join(w, "full.mov"))))
    r = tr("--audio", src, os.path.join(w, "aud.mov"))
    check("--audio (the old name) on an H.264 source still re-encodes the video: no silent copy", r.returncode == 0 and probe(os.path.join(w, "aud.mov")) == ["dnxhd", "pcm_s24le"], (r.stderr[-200:], probe(os.path.join(w, "aud.mov"))))
    r = tr(os.path.join(w, "full.mov"), os.path.join(w, "again.mov"))
    check("a constant-rate progressive DNxHR + PCM source is copied untouched (and it says so)", r.returncode == 0 and probe(os.path.join(w, "again.mov")) == ["dnxhd", "pcm_s24le"] and "copied untouched" in r.stderr, r.stderr[-300:])
    r = tr("--full", os.path.join(w, "full.mov"), os.path.join(w, "forced.mov"))
    check("--full re-encodes even a readable source", r.returncode == 0 and "--full asked" in r.stderr and "copied untouched" not in r.stderr, r.stderr[-200:])
    r = tr("--edition", "studio", src, os.path.join(w, "studio.mov"))
    check("--edition studio leaves H.264 alone (copied) and still turns AAC into PCM", r.returncode == 0 and probe(os.path.join(w, "studio.mov")) == ["h264", "pcm_s24le"], (r.stderr[-200:], probe(os.path.join(w, "studio.mov"))))
    tiers = {}
    for q in ("lb", "hq"):
        tr("--quality", q, src, os.path.join(w, f"q{q}.mov")); tiers[q] = os.path.getsize(os.path.join(w, f"q{q}.mov"))
    check("--quality lb is smaller than hq (the DNxHR tier is honoured)", tiers["lb"] < tiers["hq"], tiers)
    tr("--quality", "hqx", src, os.path.join(w, "qhqx.mov"))
    check("--quality hqx is 10-bit", fprobe(os.path.join(w, "qhqx.mov"), "pix_fmt") == "yuv422p10le", fprobe(os.path.join(w, "qhqx.mov"), "pix_fmt"))
    vfr = os.path.join(w, "vfr.mp4")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=60:duration=4", "-vf", "select='lt(mod(n,3),2)',setpts=N/(40*TB)", "-fps_mode", "vfr",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", vfr], check=True)
    r = tr(vfr, os.path.join(w, "vfr.mov"))
    rates = fprobe(os.path.join(w, "vfr.mov"), "r_frame_rate,avg_frame_rate").split(",")
    check("a variable-rate source comes out at one constant standard rate", r.returncode == 0 and "variable frame rate" in r.stderr and len(set(rates)) == 1, (r.stderr[-300:], rates))
    r = tr("--framerate", "25", vfr, os.path.join(w, "vfr25.mov"))
    check("--framerate forces the rate on a variable-rate file", fprobe(os.path.join(w, "vfr25.mov"), "r_frame_rate") == "25/1", fprobe(os.path.join(w, "vfr25.mov"), "r_frame_rate"))
    ilace = os.path.join(w, "ilace.mp4")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=50:duration=2", "-vf", "interlace", "-c:v", "libx264", "-flags", "+ilme+ildct", "-pix_fmt", "yuv420p", ilace], check=True)
    fo = fprobe(ilace, "field_order")
    r = tr(ilace, os.path.join(w, "ilace.mov"))
    check("an interlaced source is deinterlaced", fo in ("tt", "bb", "tb", "bt") and r.returncode == 0 and "interlaced" in r.stderr and fprobe(os.path.join(w, "ilace.mov"), "field_order") in ("progressive", "unknown", ""), (fo, r.stderr[-200:]))
    r = tr("--no-deinterlace", ilace, os.path.join(w, "ilace2.mov"))
    check("--no-deinterlace leaves the fields alone", "interlaced" not in r.stderr, r.stderr[-200:])
    two = os.path.join(w, "two.mkv")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25:duration=2", "-f", "lavfi", "-i", "sine=frequency=300:duration=2", "-f", "lavfi", "-i", "sine=frequency=600:duration=2",
                    "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", two], check=True)
    r = tr(two, os.path.join(w, "two.mov"))
    check("every audio track is kept, all PCM", subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_name", "-of", "csv=p=0", os.path.join(w, "two.mov")], capture_output=True, text=True).stdout.split() == ["pcm_s24le", "pcm_s24le"], r.stderr[-200:])
    silent = os.path.join(w, "silent.mp4")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", silent], check=True)
    r = tr(silent, os.path.join(w, "silent.mov"))
    check("a video with no sound works", r.returncode == 0 and probe(os.path.join(w, "silent.mov")) == ["dnxhd"], r.stderr[-200:])
    r = tr("--dry-run", src, os.path.join(w, "dry.mov"))
    check("--dry-run says what it would do and writes nothing", r.returncode == 0 and "dry-run" in r.stderr and not os.path.exists(os.path.join(w, "dry.mov")), r.stderr[-200:])
    # a folder: mirrors the tree, ignores what is not video, resumes, never walks into its own output
    fol = os.path.join(w, "lib"); os.makedirs(os.path.join(fol, "trip", "day1")); os.makedirs(os.path.join(fol, "trip", "day2"))
    for dest in (os.path.join(fol, "a.mp4"), os.path.join(fol, "trip", "day1", "b.mp4"), os.path.join(fol, "trip", "day2", "c.mkv")):
        shutil.copy(src if dest.endswith(".mp4") else two, dest)
    open(os.path.join(fol, "notes.txt"), "w").write("not video")
    r = tr(fol)
    outd = fol + "-resolve"
    check("a folder is converted with its tree mirrored and the non-video file ignored", r.returncode == 0 and sorted(os.path.relpath(os.path.join(dp, f), outd) for dp, _, fs in os.walk(outd) for f in fs) == ["a.mov", "trip/day1/b.mov", "trip/day2/c.mov"], (r.stderr[-400:], os.listdir(outd) if os.path.isdir(outd) else None))
    check("the folder run reports a count", "done 3" in r.stderr, r.stderr[-200:])
    check("it says where the converted files are (full path) and that Resolve imports from there, and each line has its output and size", f"full path {outd}" in r.stderr and "Media Storage" in r.stderr and " MB)" in r.stderr and "b.mov" in r.stderr, r.stderr[-700:])
    r = tr(fol)
    check("running it again skips what is already there (resume)", r.returncode == 0 and "skipped 3" in r.stderr and "done" not in r.stderr.split("to-resolve: skipped")[-1], r.stderr[-300:])
    r = tr(fol, os.path.join(fol, "out-inside"))
    check("an output folder inside the source is never walked back into", r.returncode == 0 and not any("out-inside" in x for x in r.stderr.splitlines() if "[" in x and "skipped" not in x and "done" not in x), r.stderr[-300:])
    r = tr(os.path.join(w, "nope.mp4"))
    check("a path that is not there is usage, rc 2", r.returncode == 2, r.stderr)
    r = tr(src, src)
    check("OUT equal to FILE is refused", r.returncode == 2 and "differ" in r.stderr, r.stderr)
    wrap = os.path.join(w, "ffmpeg-nogpu"); open(wrap, "w").write('#!/bin/sh\nfor a in "$@"; do [ "$a" = "-hwaccel" ] && { echo "no cuda here" >&2; exit 1; }; done\nexec ffmpeg "$@"\n'); os.chmod(wrap, 0o755)
    e = dict(os.environ, TO_RESOLVE_FFMPEG=wrap)
    r = subprocess.run([sys.executable, "-I", TR, "--gpu-decode", "on", src, os.path.join(w, "hwfail.mov")], capture_output=True, text=True, env=e)
    check("a file the GPU decode cannot take is retried on the CPU and still comes out", r.returncode == 0 and probe(os.path.join(w, "hwfail.mov")) == ["dnxhd", "pcm_s24le"] and "decoded on the GPU" not in r.stderr, r.stderr[-300:])
    open(os.path.join(w, "broken.mp4"), "w").write("not a video at all")
    r = tr(os.path.join(w, "broken.mp4"))
    check("a broken file is skipped with a reason, not a crash", r.returncode == 0 and "no video stream" in r.stderr, (r.returncode, r.stderr[-200:]))
    r = sh(os.path.join(HERE, "bin", "from-resolve"), os.path.join(w, "full.mov"), os.path.join(w, "back.mp4"))
    check("from-resolve: H.264 + AAC mp4 back from the intermediate", r.returncode == 0 and probe(os.path.join(w, "back.mp4")) == ["h264", "aac"], (r.stderr[-200:], probe(os.path.join(w, "back.mp4"))))
    r = sh(os.path.join(HERE, "bin", "from-resolve"), "--max-mb", "1", os.path.join(w, "full.mov"), os.path.join(w, "small.mp4"))
    check("from-resolve --max-mb: the result fits the size asked", r.returncode == 0 and os.path.getsize(os.path.join(w, "small.mp4")) < 1_048_576, os.path.getsize(os.path.join(w, "small.mp4")) if os.path.exists(os.path.join(w, "small.mp4")) else r.stderr)
    r = sh(os.path.join(HERE, "bin", "from-resolve"), "--max-mb", "0", os.path.join(w, "full.mov"))
    check("from-resolve: a size that cannot hold a watchable video is refused, rc 3 (or a bad number rc 2)", r.returncode in (2, 3), r.returncode)
    r = sh(os.path.join(HERE, "bin", "from-resolve"), "--max-mb", "abc", os.path.join(w, "full.mov"))
    check("from-resolve: a non-numeric size is rc 2", r.returncode == 2, r.returncode)
else:
    print("skip to-resolve / from-resolve tests: no ffmpeg here")
# the host's defaults file: read for unset variables only (a hand-run sudo sees what the services see)
_conf = tempfile.mktemp(); open(_conf, "w").write('# comment\nPLACE_LIBRARY_ROOTS="/srv/x/library"\nPLACE_GAME_UDP=27960\nbad key=1\n')
_r = subprocess.run([sys.executable, "-c", "import importlib.util, os, sys; s = importlib.util.spec_from_file_location('p', sys.argv[1]); m = importlib.util.module_from_spec(s); s.loader.exec_module(m); print(os.environ.get('PLACE_LIBRARY_ROOTS'), os.environ.get('PLACE_GAME_UDP'))", os.path.join(os.path.dirname(os.path.abspath(__file__)), "place.py")],
                    capture_output=True, text=True, env=dict(os.environ, PLACES_CONF=_conf, PLACE_GAME_UDP="1234"))
check("the defaults file fills unset variables (quotes stripped) and never overrides one already set", _r.stdout.strip() == "/srv/x/library 1234", _r.stdout + _r.stderr)
os.remove(_conf)
# Papirus icons are SVG: an image that installs the theme without gdk-pixbuf's SVG loader shows launchers with no icon (2026-12-16)
for _d in ("Dockerfile.steam", "Dockerfile.quake"):
    _text = open(os.path.join(HERE, _d), encoding="utf-8").read()
    check(f"{_d}: the SVG icon theme comes with its loader, checked in the build",
          "papirus-icon-theme" not in _text or ("librsvg2-common" in _text and "libpixbufloader*svg*" in _text))

print("place_selftest: " + ("FAILED: " + ", ".join(fails) if fails else "all ok"))
sys.exit(1 if fails else 0)
