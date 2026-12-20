#!/usr/bin/env python3
"""Offline checks for the GPU caches of place.py (hostcache): which paths, links refused, the first move out of the home, a stale copy left by a
restore, a new GPU or driver, the mounts handed to docker, --clear and the daily rotation. Fake docker and nvidia-smi; run as the operator
(not root), so nothing changes owner. Run: python3 -I hostcache_selftest.py"""
import importlib.util, io, json, os, stat, subprocess, sys, tempfile, contextlib, time
import atexit as _a, shutil as _s
tmp = tempfile.mkdtemp(prefix="hostcache-selftest-"); _a.register(_s.rmtree, tmp, True)
HERE = os.path.dirname(os.path.abspath(__file__))
root = os.path.join(tmp, "places"); os.makedirs(root)
fakebin = os.path.join(tmp, "bin"); os.makedirs(fakebin)
log = os.path.join(tmp, "docker.txt")
open(os.path.join(fakebin, "docker"), "w").write('#!/bin/sh\necho "$@" >> ' + log + '\n'
    '[ "$1" = network ] && [ "$2" = inspect ] && exit 0\n'
    '[ "$1" = inspect ] && { [ -n "$FAKE_RUNNING" ] && echo running || echo exited; exit 0; }\n'
    '[ "$1" = ps ] && { [ -n "$FAKE_PS" ] && echo "$FAKE_PS"; exit 0; }\nexit 0\n')
open(os.path.join(fakebin, "nvidia-smi"), "w").write('#!/bin/sh\necho "${FAKE_GPU:-NVIDIA GeForce RTX 3060 Ti, 595.112.07}"\n')
def write_dupe(text):   # every fake duperemove answers --version first (FAKE_DUPE_VER, default the 0.11.2 of Debian 13)
    head, _, rest = text.partition("\n")
    open(os.path.join(fakebin, "duperemove"), "w").write(head + '\n[ "$1" = --version ] && { echo "duperemove v${FAKE_DUPE_VER:-0.11.2}"; exit 0; }\n' + rest)
write_dupe('#!/bin/sh\necho "$@" > ' + os.path.join(tmp, "dupe.args") + '\ncat >> ' + os.path.join(tmp, "dupe.stdin") + '\necho >> ' + os.path.join(tmp, "dupe.stdin") + '\necho "Comparison of extent info shows a net change in shared extents of: 1.0GB"\n')
for f in ("docker", "nvidia-smi", "duperemove"):
    os.chmod(os.path.join(fakebin, f), 0o755)
env = dict(os.environ, PLACES_ROOT=root, DOCKER=os.path.join(fakebin, "docker"), PLACE_BIND="10.0.8.7", TZ="UTC",
           PATH=fakebin + ":" + os.environ.get("PATH", "/usr/bin:/bin"), PLACE_DEDUPE_HASHES=os.path.join(tmp, "dd", "dedupe.hash"), PLACE_DEDUPE_HASH_DIR=os.path.join(tmp, "ddh"), PLACE_LIBRARY_ROOTS=os.path.join(tmp, "libs"), PLACE_LOCK_SETTLE_S="0", PLACE_MAINTENANCE_LOCK=os.path.join(tmp, "maintenance.lock"))
os.environ.update(env)
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        fails.append(name)


def run(*args, e=None):
    return subprocess.run([sys.executable, "-I", os.path.join(HERE, "place.py"), *args], capture_output=True, text=True, env=e or env)


spec = importlib.util.spec_from_file_location("place", os.path.join(HERE, "place.py"))
place = importlib.util.module_from_spec(spec); spec.loader.exec_module(place)


def quiet(fn, *a, **k):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        v = fn(*a, **k)
    return v, out.getvalue()


def write(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(text)


# ---- a games place with a Steam main library, a library in the home, one on the extra disk, a Heroic prefix and some traps
r = run("create", "hernew", "--gpu")
nh = os.path.join(root, "hernew", "desktop")
check("a new --gpu place starts with the cache links in its home, owned like the rest",
      r.returncode == 0 and os.readlink(os.path.join(nh, ".cache")).startswith("/hostcache/") and os.path.isdir(os.path.join(root, "hostcache", "hernew")), r.stdout + r.stderr)
r = run("create", "hergam", "--gpu", e=dict(env, PLACE_HOSTCACHE="0"))     # a place made before the caches moved out
check("a --gpu place is created", r.returncode == 0, r.stdout + r.stderr)
home = os.path.join(root, "hergam", "desktop")
lib = os.path.join(tmp, "libs", "hergam"); os.makedirs(lib)
outside = os.path.join(tmp, "outside"); os.makedirs(os.path.join(outside, "steamapps", "shadercache"))
write(os.path.join(outside, "secret"), "do not touch")
vdf = '"libraryfolders"\n{\n "0" { "path" "/config/.steam/debian-installation" }\n "1" { "path" "/config/SteamLibrary" }\n' \
      ' "2" { "path" "/config/SteamLibraryExtra/SteamLibrary" }\n "3" { "path" "/etc" }\n "4" { "path" "/config/../../etc" }\n "5" { "path" "/config/Linked" }\n}\n'
write(os.path.join(home, ".steam/debian-installation/steamapps/libraryfolders.vdf"), vdf)
os.symlink(outside, os.path.join(home, "Linked"))
write(os.path.join(home, ".cache/nvidia/GLCache/a.bin"), "nv")
write(os.path.join(home, ".cache/BraveSoftware/Cache/data_1"), "browser")
os.symlink("/hostcache/cache_nvidia-0ld1ayout", os.path.join(home, ".cache/mesa_shader_cache"))   # a link an older layout left inside
write(os.path.join(home, "SteamLibrary/steamapps/shadercache/12210/fozpipelinesv6/p.foz"), "foz")
write(os.path.join(home, ".steam/debian-installation/steamapps/shadercache/10090/x.foz"), "foz2")
os.makedirs(os.path.join(lib, "SteamLibrary/steamapps/common"))
os.makedirs(os.path.join(home, "Games/Heroic/Prefixes/Control/shadercache"))
write(os.path.join(home, "Games/Heroic/Prefixes/Control/shadercache/c.dxvk-cache"), "dx")

paths = place.cache_paths("hergam", lib)
want = {"/config/.cache", "/config/.steam/debian-installation/steamapps/shadercache",
        "/config/SteamLibrary/steamapps/shadercache", "/config/SteamLibraryExtra/SteamLibrary/steamapps/shadercache",
        "/config/Games/Heroic/Prefixes/Control/shadercache"}
check("the cache paths: NVIDIA, Mesa, every Steam library's shadercache (home and extra disk) and the Heroic prefix", set(paths) == want, sorted(set(paths) ^ want))
check("a library path outside /config, with .., or through a link is never a cache path", not any(p.startswith("/etc") or "Linked" in p or ".." in p for p in paths), paths)
check("without the extra library its paths are left out", "/config/SteamLibraryExtra/SteamLibrary/steamapps/shadercache" not in place.cache_paths("hergam", None), "")

# a libraryfolders.vdf that is a link is not read
vdf_path = os.path.join(home, ".steam/debian-installation/steamapps/libraryfolders.vdf")
os.rename(vdf_path, vdf_path + ".real"); os.symlink(vdf_path + ".real", vdf_path)
check("a libraryfolders.vdf that is a link is not read", "/config/SteamLibrary/steamapps/shadercache" not in place.cache_paths("hergam", lib), "")
os.unlink(vdf_path); os.rename(vdf_path + ".real", vdf_path)

# ---- the first recreate moves the caches out of the home and leaves links at the same paths
r = run("recreate", "hergam", "--library", lib)
check("recreate of a --gpu place works and says the caches are on this host", r.returncode == 0 and "GPU shader caches on this host" in r.stdout, r.stdout + r.stderr)
check("it says caches were moved and links made", "moved out of the home" in r.stdout and "link(s) made" in r.stdout, r.stdout)
hc = os.path.join(root, "hostcache", "hergam")
c = [l for l in open(log).read().splitlines() if l.startswith("create --name hergamdoc")][-1]
binds = [x for x in c.split() if x.startswith("type=bind,")]
check("one mount only: hostcache/NAME at /hostcache, outside /config (the person cannot redirect it)",
      binds == [f"type=bind,source={hc},target=/hostcache"], binds)
slot = lambda p: os.path.join(hc, place.slot_name(p))
hp = lambda p: os.path.join(lib, p[len("/config/SteamLibraryExtra/"):]) if p.startswith("/config/SteamLibraryExtra/") else os.path.join(home, p[len("/config/"):])
check("every cache path in the home is now a link to /hostcache/<its folder>",
      all(os.path.islink(hp(p)) and os.readlink(hp(p)) == "/hostcache/" + place.slot_name(p) for p in want), [(p, os.path.islink(hp(p))) for p in want])
check("every link has its folder in hostcache/NAME", all(os.path.isdir(slot(p)) for p in want), os.listdir(hc))
check("all of ~/.cache moved to its host folder (NVIDIA's and the browsers' caches)", open(os.path.join(slot("/config/.cache"), "nvidia/GLCache/a.bin")).read() == "nv"
      and open(os.path.join(slot("/config/.cache"), "BraveSoftware/Cache/data_1")).read() == "browser", "")
check("a link an older layout left inside ~/.cache is dropped (it would point at a removed folder)", not os.path.lexists(os.path.join(slot("/config/.cache"), "mesa_shader_cache")), "")
check("Steam's shader pre-caching of a home library moved too",
      open(os.path.join(slot("/config/SteamLibrary/steamapps/shadercache"), "12210/fozpipelinesv6/p.foz")).read() == "foz", "")
check("the Heroic prefix's DXVK cache moved too", os.path.isfile(os.path.join(slot("/config/Games/Heroic/Prefixes/Control/shadercache"), "c.dxvk-cache")), "")
check("a missing cache path on the extra disk gets its parents and its link", os.path.islink(os.path.join(lib, "SteamLibrary/steamapps/shadercache")), "")
check("nothing outside the place was touched through the link", open(os.path.join(outside, "secret")).read() == "do not touch" and not os.listdir(os.path.join(outside, "steamapps", "shadercache")), "")
kf = os.path.join(root, "hostcache", "hergam.gpu-key")
check("the GPU key is recorded beside the person's folder, not inside it", open(kf).read().strip() == "NVIDIA-GeForce-RTX-3060-Ti-595.112.07" and not os.path.exists(os.path.join(hc, ".gpu-key")), "")
check("hostcache/NAME is 0700 (the person's caches, nobody else's)", oct(os.stat(hc).st_mode & 0o777) == "0o700", oct(os.stat(hc).st_mode))

# ---- a second recreate changes nothing
before = sorted(os.listdir(hc))
r = run("recreate", "hergam")
check("a second recreate keeps the links and folders as they are", r.returncode == 0 and sorted(os.listdir(hc)) == before and "moved" not in r.stdout, r.stdout + r.stderr)

# ---- the person's own changes: a real folder again (an old snapshot restored), a link elsewhere, a link planted in their cache folder
HER = "/config/Games/Heroic/Prefixes/Control/shadercache"
os.unlink(hp("/config/.cache")); write(os.path.join(home, ".cache/nvidia/GLCache/old.bin"), "stale")
os.unlink(hp(HER)); os.symlink(outside, hp(HER))
os.symlink(outside, os.path.join(hc, "planted"))
r = run("recreate", "hergam", "--library", lib)
check("a real folder back in the home: dropped (the host copy wins), the link put back",
      r.returncode == 0 and os.path.islink(hp("/config/.cache")) and os.path.isfile(os.path.join(slot("/config/.cache"), "nvidia/GLCache/a.bin"))
      and not os.path.exists(os.path.join(slot("/config/.cache"), "nvidia/GLCache/old.bin")), r.stdout + r.stderr)
check("a link to elsewhere is replaced by ours, never followed", os.readlink(hp(HER)).startswith("/hostcache/")
      and open(os.path.join(outside, "secret")).read() == "do not touch", "")
check("a link the person planted in their cache folder is removed, not followed", not os.path.lexists(os.path.join(hc, "planted")) and os.path.isdir(outside), "")

# ---- nvidia-smi failing never empties anything
write(os.path.join(slot("/config/.cache"), "n.bin"), "n")
r = run("recreate", "hergam", "--library", lib, e=dict(env, FAKE_GPU="NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver"))
check("nvidia-smi not answering: caches kept, key kept, a warning", r.returncode == 0 and os.path.isfile(os.path.join(slot("/config/.cache"), "n.bin"))
      and open(kf).read().strip().endswith("595.112.07") and "did not answer" in r.stderr, r.stdout + r.stderr)
r = run("prune", e=dict(env, FAKE_GPU=""))
check("prune with nvidia-smi silent empties nothing", os.path.isfile(os.path.join(slot("/config/.cache"), "n.bin")), r.stdout + r.stderr)

# ---- a new driver empties the caches
r = run("recreate", "hergam", "--library", lib, e=dict(env, FAKE_GPU="NVIDIA GeForce RTX 3060 Ti, 600.1"))
check("a new driver: the caches start empty", r.returncode == 0 and "GPU or driver changed" in r.stdout and not os.listdir(slot("/config/.cache")), r.stdout + r.stderr)
check("the new key is recorded", open(kf).read().strip().endswith("600.1"), "")

# ---- hostcache command
write(os.path.join(slot("/config/.cache"), "n.bin"), "n")
r = run("hostcache", "hergam")
check("hostcache NAME shows the size and the key", r.returncode == 0 and "GPU caches" in r.stdout and "600.1" in r.stdout, r.stdout + r.stderr)
r = run("hostcache", "hergam", "--clear", e=dict(env, FAKE_RUNNING="1"))
check("--clear is refused while the place runs", r.returncode == 3 and os.path.isfile(os.path.join(slot("/config/.cache"), "n.bin")), r.stdout + r.stderr)
r = run("hostcache", "hergam", "--clear")
check("--clear empties them when stopped, the folders stay", r.returncode == 0 and os.path.isdir(slot("/config/.cache")) and not os.listdir(slot("/config/.cache")), r.stdout + r.stderr)
check("hostcache is a reserved name, never a place", run("create", "hostcache").returncode == 2, "")
r = run("recreate", "hergam", e=dict(env, FAKE_RUNNING="1"))
check("recreate is refused while the place runs (nothing moved or emptied)", r.returncode == 3, r.stdout + r.stderr)

# ---- the daily prune rotates a stopped place's caches after a driver change; a running one waits
write(os.path.join(slot("/config/.cache"), "n.bin"), "n")
r = run("prune", e=dict(env, FAKE_GPU="NVIDIA GeForce RTX 3090, 610.0", FAKE_RUNNING="1"))
check("prune leaves the caches of a running place alone", os.path.isfile(os.path.join(slot("/config/.cache"), "n.bin")), r.stdout + r.stderr)
r = run("prune", e=dict(env, FAKE_GPU="NVIDIA GeForce RTX 3090, 610.0"))
check("prune empties a stopped place's caches built for another GPU", "GPU caches emptied" in r.stdout and not os.listdir(slot("/config/.cache"))
      and open(kf).read().strip() == "NVIDIA-GeForce-RTX-3090-610.0", r.stdout + r.stderr)

# ---- a library path inside another cache path is dropped (no nested caches)
s = open(vdf_path).read().replace('"5" { "path" "/config/Linked" }', '"5" { "path" "/config/.cache/nvidia" }'); open(vdf_path, "w").write(s)
check("a library path inside a cache path is never a cache path", not any(p.startswith("/config/.cache/nvidia/") for p in place.cache_paths("hergam", lib)), place.cache_paths("hergam", lib))

# ---- a name that would add options to docker's --mount is never a cache path
os.makedirs(os.path.join(home, "Games/Heroic/Prefixes/x,source=_etc/shadercache"), exist_ok=True)
os.makedirs(os.path.join(home, "Games/Heroic/Prefixes/a:b/shadercache"), exist_ok=True)
check("a prefix name with a comma or a colon is never a cache path", not any("," in p or ":" in p for p in place.cache_paths("hergam", lib)), place.cache_paths("hergam", lib))

# ---- a folder for a path that is gone is emptied and removed at the next recreate
_s.rmtree(os.path.join(home, "Games/Heroic/Prefixes"))
gone = slot("/config/Games/Heroic/Prefixes/Control/shadercache")
r = run("recreate", "hergam", "--library", lib)
check("the folder of a cache path that no longer exists is removed", r.returncode == 0 and not os.path.exists(gone), r.stdout + r.stderr)

# ---- recreate holds the lock the gate honours, and refuses one left behind
lockf = os.path.join(root, ".hergam.restore-lock")
open(lockf, "w").close()
r = run("recreate", "hergam", "--library", lib)
check("recreate is refused while a restore (or another recreate) holds the place's lock", r.returncode == 3 and "is there" in r.stderr, r.stdout + r.stderr)
os.remove(lockf)
r = run("recreate", "hergam", "--library", lib)
check("a recreate leaves no lock behind", r.returncode == 0 and not os.path.exists(lockf), r.stdout + r.stderr)

# ---- the library's mount point in the home must be a real folder
sle = os.path.join(home, "SteamLibraryExtra")
_s.rmtree(sle, ignore_errors=True); os.symlink(outside, sle)
r = run("recreate", "hergam", "--library", lib)
check("recreate with a library is refused when SteamLibraryExtra in the home is a link", r.returncode == 3 and "link or a file" in r.stderr, r.stdout + r.stderr)
os.unlink(sle)

# ---- a library shared with another place: its cache paths are left alone
run("create", "herdos", "--gpu", "--library", lib)
before = os.readlink(os.path.join(lib, "SteamLibrary/steamapps/shadercache"))
os.unlink(os.path.join(lib, "SteamLibrary/steamapps/shadercache")); os.makedirs(os.path.join(lib, "SteamLibrary/steamapps/shadercache/9"))
r = run("recreate", "hergam", "--library", lib)
check("with a shared library, its shader cache is not moved or linked (the other place may be running)", r.returncode == 0 and "shared with herdos" in r.stdout
      and os.path.isdir(os.path.join(lib, "SteamLibrary/steamapps/shadercache/9")) and not os.path.islink(os.path.join(lib, "SteamLibrary/steamapps/shadercache")), r.stdout + r.stderr)
check("the home's own caches still are", os.path.islink(hp("/config/.cache")), "")

# ---- off switch, places without a GPU, a removed place
r = run("recreate", "hergam", e=dict(env, PLACE_HOSTCACHE="0"))
c = open(log).read().splitlines()[-1]
check("PLACE_HOSTCACHE=0: no cache mount", r.returncode == 0 and "--mount" not in c, c)
run("create", "herweb")
r = run("recreate", "herweb")
c = open(log).read().splitlines()[-1]
check("a place without --gpu gets no cache mount and no hostcache folder", "--mount" not in c and not os.path.exists(os.path.join(root, "hostcache", "herweb")), c)
os.makedirs(os.path.join(root, "hostcache", "hergone", "x")); open(os.path.join(root, "hostcache", "hergone.gpu-key"), "w").write("k\n")
r = run("prune")
check("prune removes the caches of a place whose folder is gone", not os.path.exists(os.path.join(root, "hostcache", "hergone"))
      and not os.path.exists(os.path.join(root, "hostcache", "hergone.gpu-key")) and os.path.isdir(hc), r.stdout + r.stderr)

# ---- set-uid: a place made with the older shared uid (no uid in its settings: it runs as 1000) gets its own
import json as _j
sp = os.path.join(root, "hernew", ".settings.json")
v = _j.load(open(sp)); want_uid = v.pop("uid"); _j.dump(v, open(sp, "w"))
r = run("recreate", "hernew")
c = open(log).read().splitlines()[-1]
check("a place without a uid in its settings still runs as 1000 (made before the change)", r.returncode == 0 and "PUID=1000" in c, c)
r = run("set-uid", "hernew")
c = [l for l in open(log).read().splitlines() if l.startswith("create --name hernewdoc")][-1]
check("set-uid gives it its own uid (from its port slot) and recreates it", r.returncode == 0 and _j.load(open(sp)).get("uid") == want_uid
      and f"PUID={want_uid}" in c and "no longer to 1000" in r.stdout, r.stdout + r.stderr)
r = run("set-uid", "hernew")
check("set-uid again: nothing to move; the container is recreated only when its PUID is not the place's uid (the fake docker shows no env)",
      r.returncode == 0 and "no longer to" not in r.stdout and ("already runs as its own uid" in r.stdout or "recreating it" in r.stdout), r.stdout + r.stderr)
r = run("set-uid", "hernew", e=dict(env, FAKE_RUNNING="1"))
check("set-uid on a running place is refused (or is a no-op when done)", r.returncode in (0, 3), r.stdout + r.stderr)

# ---- dedupe: only game installs of 1 MB and up, read-only, never saves, prefixes or caches, never through a link
big = b"g" * (1 << 20)
for rel in ("SteamLibrary/steamapps/common/GameA/data.pak", ".steam/debian-installation/steamapps/common/GameB/data.pak"):
    os.makedirs(os.path.dirname(os.path.join(home, rel)), exist_ok=True); open(os.path.join(home, rel), "wb").write(big)
open(os.path.join(home, "SteamLibrary/steamapps/common/GameA/small.ini"), "w").write("x")
open(os.path.join(home, "SteamLibrary/steamapps/common/GameA/data2.pak"), "wb").write(big * 2)     # GameA is the bigger game: its part goes first
open(os.path.join(home, ".steam/debian-installation/steamapps/common/GameB/data2.pak"), "wb").write(big)
os.makedirs(os.path.join(lib, "SteamLibrary/steamapps/common/GameC"), exist_ok=True); open(os.path.join(lib, "SteamLibrary/steamapps/common/GameC/c.pak"), "wb").write(big)
os.makedirs(os.path.join(lib, "Epic/Control"), exist_ok=True); open(os.path.join(lib, "Epic/Control/rmdx.pak"), "wb").write(big)
write(os.path.join(home, ".config/heroic/legendaryConfig/legendary/installed.json"), '{"Ctl": {"install_path": "/config/SteamLibraryExtra/Epic/Control"}, "Bad": {"install_path": "/etc"}}')
os.makedirs(os.path.join(home, ".steam/debian-installation/steamapps/compatdata/1/pfx"), exist_ok=True)
open(os.path.join(home, ".steam/debian-installation/steamapps/compatdata/1/pfx/save.dat"), "wb").write(big)
os.makedirs(os.path.join(home, "SteamLibrary/steamapps/common/GameA/linkdir"), exist_ok=True)
os.symlink(os.path.join(outside, "secret"), os.path.join(home, "SteamLibrary/steamapps/common/GameA/evil.pak"))
s2 = open(vdf_path).read().replace('"5" { "path" "/config/.cache/nvidia" }', '"5" { "path" "/config/Linked" }'); open(vdf_path, "w").write(s2)
dstdin = os.path.join(tmp, "dupe.stdin")
r = run("dedupe", e=dict(env, FAKE_PS="stack-stt"))
check("dedupe: any other container (a GPU service) -> not now, nothing read", ("not now" in r.stdout, os.path.exists(os.path.join(tmp, "dupe.stdin"))) == (True, False), r.stdout[-200:])
import fcntl as _fc
_ml = open(os.path.join(tmp, "maintenance.lock"), "a"); _fc.flock(_ml, _fc.LOCK_EX)
r = run("dedupe")
check("dedupe: another maintenance task holds the lock (the daily snapshot) -> not now", ("another maintenance task" in r.stdout, os.path.exists(os.path.join(tmp, "dupe.stdin"))) == (True, False), r.stdout[-200:])
_fc.flock(_ml, _fc.LOCK_UN); _ml.close()
r = run("dedupe", "--dry-run")
fl = open(os.path.join(tmp, "dupe.stdin")).read().split("\n"); args = open(os.path.join(tmp, "dupe.args")).read().split()
check("dedupe --dry-run reads the game files and shares nothing (no -d), read-only (-A), with the hash file", r.returncode == 0 and "-d" not in args and "-A" in args
      and any(a.startswith("--hashfile=") for a in args), (r.stdout + r.stderr, args))
check("it lists the games of every library in the home", all(any(f.endswith(x) for f in fl) for x in ("GameA/data.pak", "GameB/data.pak")), fl)
check("an extra library outside the places disk is left out and counted (blocks are only shared on one filesystem)",
      not any(f.endswith(("GameC/c.pak", "Control/rmdx.pak")) for f in fl) and "on another disk left out" in r.stdout, (fl, r.stdout))
check("duperemove 0.11 (Debian 13): partial matching with fiemap, read-only opens (-A), never nofiemap (the kernel refused its ranges), and the hash file is fresh and deleted after the run",
      "--dedupe-options=partial" in args and "-A" in args and not any("nofiemap" in a for a in args) and not [f for f in os.listdir(os.path.dirname(env["PLACE_DEDUPE_HASHES"])) if f.startswith("dedupe-")], (args, os.listdir(os.path.dirname(env["PLACE_DEDUPE_HASHES"]))))
check("never small files, saves or prefixes, links, or a path outside the place", not any(f.endswith(("small.ini", "save.dat", "evil.pak")) or "outside" in f or f.startswith("/etc") for f in fl), fl)
check("the summary is printed, never a file name", "net change" in r.stdout and "data.pak" not in r.stdout, r.stdout)
hdir, sdir = env["PLACE_DEDUPE_HASH_DIR"], os.path.dirname(env["PLACE_DEDUPE_HASHES"])
hf = [a for a in args if a.startswith("--hashfile=")][0][len("--hashfile="):]
check("each part's hash file is in the memory folder (PLACE_DEDUPE_HASH_DIR, /run), root's only (0700), and gone after the run",
      os.path.dirname(hf) == hdir and stat.S_IMODE(os.stat(hdir).st_mode) == 0o700 and not os.listdir(hdir), (hf, os.listdir(hdir)))
for d, f in ((hdir, "dedupe-424242.hash"), (hdir, "dedupe-424242.hash-wal"), (sdir, "dedupe-424243.hash"), (sdir, "dedupe-424243.hash-shm")):
    open(os.path.join(d, f), "w").write("stale")
open(os.path.join(hdir, "dedupe-notes.txt"), "w").write("keep")
r = run("dedupe", "--dry-run")
check("hash files left by a killed run (power cut, kill -9) are removed by the next run, in both folders; nothing else",
      r.returncode == 0 and sorted(os.listdir(hdir)) == ["dedupe-notes.txt"] and not [f for f in os.listdir(sdir) if f.startswith("dedupe-4242")], (os.listdir(hdir), os.listdir(sdir)))
os.remove(os.path.join(hdir, "dedupe-notes.txt"))
notdir = os.path.join(tmp, "ddh-file"); open(notdir, "w").write("")
r = run("dedupe", "--dry-run", e=dict(env, PLACE_DEDUPE_HASH_DIR=notdir)); args = open(os.path.join(tmp, "dupe.args")).read().split()
check("a memory folder that cannot be used (a file there) -> the hash file goes to the state folder, the run goes on",
      r.returncode == 0 and any(a == "--hashfile=" + os.path.join(sdir, a.rsplit("/", 1)[-1]) for a in args if a.startswith("--hashfile=")), (r.stdout + r.stderr, args))
opendir = os.path.join(tmp, "ddh-open"); os.makedirs(opendir); os.chmod(opendir, 0o755)
r = run("dedupe", "--dry-run", e=dict(env, PLACE_DEDUPE_HASH_DIR=opendir)); args = open(os.path.join(tmp, "dupe.args")).read().split()
check("... and one others can read (0755, made by someone else) is never used", r.returncode == 0 and not any(opendir in a for a in args), args)
linkdir = os.path.join(tmp, "ddh-link"); os.symlink(hdir, linkdir)
r = run("dedupe", "--dry-run", e=dict(env, PLACE_DEDUPE_HASH_DIR=linkdir)); args = open(os.path.join(tmp, "dupe.args")).read().split()
check("... nor a link to a folder", r.returncode == 0 and not any(linkdir in a or hdir in a for a in args), args)
r = run("dedupe")
args = open(os.path.join(tmp, "dupe.args")).read().split()
check("dedupe shares the blocks (-d)", r.returncode == 0 and "-d" in args, (r.stdout + r.stderr, args))
check("the work goes in parts: one per game here, both done and written down (a hash per part, never a game or file name)",
      "2 of 2 part(s) to do" in r.stdout and "2 part(s) done" in r.stdout and "Game" not in open(env["PLACE_DEDUPE_HASHES"] + ".progress").read(), r.stdout)
check("the progress file is root's only (0600)", stat.S_IMODE(os.stat(env["PLACE_DEDUPE_HASHES"] + ".progress").st_mode) == 0o600, "")
os.remove(dstdin); r = run("dedupe")
check("a manual run after that: every part already done, duperemove not called", "0 of 2 part(s) to do" in r.stdout and not os.path.exists(dstdin), r.stdout)
check("dedupe takes no place name", run("dedupe", "hergam").returncode == 2, "")
os.utime(os.path.join(home, "SteamLibrary/steamapps/common/GameA/data2.pak"), (time.time() + 3, time.time() + 3))   # a part to redo
r = run("dedupe", e=dict(env, FAKE_DUPE_VER="0.15.2")); args = open(os.path.join(tmp, "dupe.args")).read().split()
check("duperemove 0.13 and later: whole-file and extent matching, no partial (memory), no -A (it opens read-only itself), no nofiemap",
      r.returncode == 0 and "-d" in args and "-A" not in args and not any(a.startswith("--dedupe-options") for a in args), (r.stdout + r.stderr, args))
os.utime(os.path.join(home, "SteamLibrary/steamapps/common/GameA/data2.pak"), (time.time() + 4, time.time() + 4))
r = run("dedupe", e=dict(env, FAKE_DUPE_VER="0.15.2", PLACE_DEDUPE_PARTIAL="1")); args = open(os.path.join(tmp, "dupe.args")).read().split()
check("... PLACE_DEDUPE_PARTIAL=1 turns block-level matching on there", "--dedupe-options=partial" in args, (r.stdout, args))
fake_ok = open(os.path.join(fakebin, "duperemove")).read()
write_dupe("#!/bin/sh\ncat > /dev/null\necho 'FAILURE: Dedupe ioctl returns 22: Invalid argument'\n")
os.utime(os.path.join(home, "SteamLibrary/steamapps/common/GameA/data2.pak"), (time.time() + 1000, time.time() + 1000))   # never the same second as a later touch
outs = [run("dedupe").stdout for _ in range(4)]
check("a part whose shares the kernel refused is not written down as done: tried again, 3 times at most, then left",
      ["1 of 2" in o for o in outs] == [True, True, True, False] and "error line(s)" in outs[0], outs)
open(os.path.join(fakebin, "duperemove"), "w").write(fake_ok)
r = run("dedupe", "--if-needed")
check("--if-needed after a complete run and no game change: nothing to do, duperemove not called", r.returncode == 0 and "nothing new" in r.stdout, r.stdout + r.stderr)
os.remove(os.path.join(tmp, "dupe.args"))
mf = os.path.join(home, "SteamLibrary/steamapps/appmanifest_1.acf"); open(mf, "w").write('"AppState" {}')
_done = float(open(env["PLACE_DEDUPE_HASHES"] + ".done").read()); os.utime(mf, (_done + 0.01, _done + 0.01))   # installed after the last complete run
r = run("dedupe", "--if-needed", e=dict(env, FAKE_RUNNING="1"))
check("--if-needed while a place runs: not now (a person may be playing), duperemove not called", r.returncode == 0 and "running" in r.stdout and not os.path.exists(os.path.join(tmp, "dupe.args")), r.stdout + r.stderr)
r = run("dedupe", e=dict(env, FAKE_RUNNING="1"))
check("a manual run too: never with a place running", r.returncode == 0 and "running" in r.stdout and not os.path.exists(os.path.join(tmp, "dupe.args")), r.stdout + r.stderr)
r = run("dedupe", "--if-needed")
check("--if-needed after a game was installed or updated (a newer app manifest): it runs (the parts' files did not change: nothing redone)", r.returncode == 0 and "0 of 2 part(s) to do" in r.stdout, r.stdout + r.stderr)
r = run("dedupe", "--if-needed")
check("... and the next window has nothing new again", "nothing new" in r.stdout, r.stdout)
fake_dupe = open(os.path.join(fakebin, "duperemove")).read()
write_dupe("#!/bin/sh\nif cat | grep -q GameB; then sleep 5; fi\n")   # GameB's part is slow
for g in ("SteamLibrary/steamapps/common/GameA/data2.pak", ".steam/debian-installation/steamapps/common/GameB/data2.pak"):
    os.utime(os.path.join(home, g), (time.time() + 5, time.time() + 5))                    # both games updated: both parts to redo
_done = float(open(env["PLACE_DEDUPE_HASHES"] + ".done").read()); os.utime(mf, (_done + 0.01, _done + 0.01))
r = run("dedupe", "--if-needed", "--max-seconds", "1")
r2 = run("dedupe", "--if-needed", "--max-seconds", "1")
check("an updated game's part is redone; --max-seconds cuts the run, and the next try waits (a host must not stay up for it window after window)",
      r.returncode == 0 and "2 of 2 part(s) to do" in r.stdout and "1 part(s) done" in r.stdout and "its time is up" in r.stdout and "cut by its time" in r2.stdout,
      (r.stdout + r.stderr, r2.stdout))
os.remove(env["PLACE_DEDUPE_HASHES"] + ".cut")
write_dupe(fake_dupe)
os.path.exists(dstdin) and os.remove(dstdin); r = run("dedupe", "--if-needed")
check("... the next window goes on where it stopped: only the cut part (GameB), then the run is complete",
      "1 of 2 part(s) to do" in r.stdout and "GameB/data.pak" in open(dstdin).read() and "GameA" not in open(dstdin).read() and "1 part(s) done" in r.stdout, r.stdout)
r = run("dedupe", "--if-needed")
check("... and after it nothing new", "nothing new" in r.stdout, r.stdout)
write_dupe("#!/bin/sh\ncat > /dev/null; sleep 5\n")
flag = os.path.join(tmp, "start-flag")
open(os.path.join(fakebin, "docker"), "a").write("")
fake_d = open(os.path.join(fakebin, "docker")).read()
open(os.path.join(fakebin, "docker"), "w").write(fake_d.replace('[ "$1" = inspect ] && { [ -n "$FAKE_RUNNING" ]', f'[ "$1" = inspect ] && {{ [ -n "$FAKE_RUNNING" ] || [ -f {flag} ]'))
write_dupe(f"#!/bin/sh\ncat > /dev/null; sleep 1; touch {flag}; exec sleep 30\n")
os.utime(os.path.join(home, "SteamLibrary/steamapps/common/GameA/data2.pak"), (time.time() + 9, time.time() + 9))   # a part to redo
t0 = time.time(); r = run("dedupe")
check("a place that starts during the run stops it within seconds", "a place started" in r.stdout and time.time() - t0 < 15, (r.stdout + r.stderr, time.time() - t0))
os.remove(flag)
write_dupe("#!/bin/sh\ncat > /dev/null; exec sleep 30\n")
os.utime(os.path.join(home, "SteamLibrary/steamapps/common/GameA/data2.pak"), (time.time() + 19, time.time() + 19))
t0 = time.time(); r = run("dedupe", e=dict(env, PLACE_DEDUPE_MIN_AVAIL_MB="999999999"))
check("short of memory: the part in progress is stopped (a whole run once took ~47 GB on a 32 GB host), not written down",
      "memory is short" in r.stdout and time.time() - t0 < 15 and "0 part(s) done" in r.stdout, (r.stdout + r.stderr, time.time() - t0))

# ---- inventory: the games installed in every place, for the gate (names and sizes only)
open(os.path.join(home, "SteamLibrary/steamapps/appmanifest_10090.acf"), "w").write('"AppState"\n{\n\t"appid"\t\t"10090"\n\t"name"\t\t"Call of Duty: World at War"\n\t"SizeOnDisk"\t\t"8324000000"\n}\n')
open(os.path.join(home, "SteamLibrary/steamapps/appmanifest_1493710.acf"), "w").write('"AppState" { "appid" "1493710" "name" "Proton Experimental" }')
write(os.path.join(home, ".config/heroic/legendaryConfig/legendary/installed.json"), '{"Calluna": {"title": "Control", "install_path": "/config/SteamLibraryExtra/Epic/Control", "install_size": 42000000000}}')
r = run("inventory")
inv = json.load(open(os.path.join(root, ".inventory.json")))
g = {x["name"]: x for x in inv["places"]["hergam"]}
check("inventory: Steam games with their size and Heroic's, tools such as Proton left out", r.returncode == 0 and g.get("Call of Duty: World at War", {}).get("gb") == 8.3
      and g.get("Control", {}).get("store") == "epic" and "Proton Experimental" not in g, (r.stdout + r.stderr, inv))
check("the inventory never carries a path", "/config" not in json.dumps(inv) and tmp not in json.dumps(inv), "")
open(os.path.join(home, "SteamLibrary/steamapps/appmanifest_2.acf"), "w").write('"AppState" { "appid" "2" "name" "Odd" "SizeOnDisk" "²" }')
write(os.path.join(home, ".config/heroic/legendaryConfig/legendary/installed.json"), '{"a": {"title": "Huge", "install_size": ' + "9" * 400 + '}}')
r = run("inventory")
inv = json.load(open(os.path.join(root, ".inventory.json")))
g = {x["name"]: x for x in inv["places"]["hergam"]}
check("odd sizes from a person's files (unicode digits, a 400-digit number) are no size, never a crash", r.returncode == 0 and g["Odd"]["gb"] is None and g["Huge"]["gb"] is None, (r.stdout + r.stderr, g))
write(os.path.join(home, ".config/heroic/legendaryConfig/legendary/installed.json"), "[" * 200000)
r = run("inventory")
check("a deeply nested installed.json costs that place its Heroic games only, the inventory is still written", r.returncode == 0 and "hergam" in json.load(open(os.path.join(root, ".inventory.json")))["places"], r.stdout + r.stderr)
write(os.path.join(home, ".config/heroic/legendaryConfig/legendary/installed.json"), json.dumps({f"k{i}": {} for i in range(3000)}))
run("inventory")
check("at most 500 games per place", len(json.load(open(os.path.join(root, ".inventory.json")))["places"]["hergam"]) <= 500, "")
check("no temporary inventory file is left behind", not [f for f in os.listdir(root) if f.startswith(".inventory.") and f.endswith(".tmp")], os.listdir(root))

print("hostcache_selftest: " + ("all ok" if not fails else f"{len(fails)} FAILED"))
sys.exit(1 if fails else 0)
