#!/usr/bin/env python3
"""Offline checks for battlenet/ (Battle.net in a games place, BATTLENET.md) and for the launcher choices place-desktop-links reads.

Every script runs with a temporary HOME and a PATH that holds only fake commands and links to a few plain file tools, so nothing can
reach the network, docker, the card or the real desktop. Run: python3 -I battlenet_selftest.py"""
import atexit, hashlib, importlib.machinery, importlib.util, io, os, re, shutil, subprocess, sys, tarfile, tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "battlenet")
T = tempfile.mkdtemp(prefix="bnet-selftest-")
atexit.register(shutil.rmtree, T, True)
LOG = os.path.join(T, "calls.log")
fails = 0
PLAIN = ("awk", "bash", "basename", "cat", "chmod", "cmp", "cp", "cut", "date", "dirname", "find", "grep", "head", "id", "install", "ln",
         "ls", "mkdir", "mktemp", "mv", "readlink", "rm", "sed", "sh", "sha256sum", "tar", "tr", "wc")
TOOLS = {t: shutil.which(t) for t in PLAIN}      # looked up before any test changes PATH


def check(name, ok, detail=""):
    global fails
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    fails += 0 if ok else 1


def write(path, body, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.islink(path):
        os.remove(path)
    with open(path, "w") as fh:
        fh.write(body)
    os.chmod(path, mode)


def read(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def fake(body=""):
    """A fake command: it logs its name and arguments (one call per line, fields separated by |), then runs `body`."""
    return "#!/bin/sh\n{ printf '%s' \"${0##*/}\"; for a in \"$@\"; do printf '|%s' \"$a\"; done; echo; } >> \"$CALLS\"\n" + body + "\n"


def world(name, **fakes):
    """A temporary HOME and a PATH of its own: the plain tools, then the given fakes (a fake may replace a plain tool)."""
    root = os.path.join(T, name)
    home, bin_ = os.path.join(root, "home"), os.path.join(root, "bin")
    os.makedirs(home)
    os.makedirs(bin_)
    for tool in PLAIN:
        os.symlink(TOOLS[tool], os.path.join(bin_, tool))
    for cmd, body in fakes.items():
        write(os.path.join(bin_, cmd.replace("_", "-")), fake(body), 0o755)
    env = {"HOME": home, "PLACE_HOME": home, "PATH": bin_, "CALLS": LOG, "TMPDIR": T}
    write(LOG, "")
    return home, env


def run(script, args, env):
    return subprocess.run([env["PATH"] + "/bash", os.path.join(SRC, script), *args], env=env, capture_output=True, text=True,
                          cwd=env["HOME"], timeout=60)


def calls(cmd=None):
    return [c for c in (line.split("|") for line in read(LOG).splitlines()) if cmd is None or c[0] == cmd]


def tree(top):
    """{path: (kind, mode, content or link target)} of everything under top."""
    out = {}
    for base, dirs, files in os.walk(top):
        for n in dirs + files:
            p = os.path.join(base, n)
            rel = os.path.relpath(p, top)
            if os.path.islink(p):
                out[rel] = ("link", 0, os.readlink(p))
            elif os.path.isdir(p):
                out[rel] = ("dir", os.stat(p).st_mode & 0o777, "")
            else:
                out[rel] = ("file", os.stat(p).st_mode & 0o777, read(p))
    return out


CURL = 'out=; while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done; echo "not the pinned file" > "$out"'
BASE = ".local/share/bridgeai/battlenet"
APP = BASE + "/prefix/drive_c/Program Files (x86)/Battle.net/Battle.net Launcher.exe"

# --- a download that does not match its pin ---
home, env = world("mismatch", curl=CURL, tar="", python3="")
r = run("battlenet", ["setup"], env)
check("checksum mismatch: setup refuses", r.returncode != 0 and "checksum mismatch" in r.stderr, (r.returncode, r.stderr))
check("checksum mismatch: nothing is unpacked or run", not calls("tar") and not calls("python3"), calls())
check("checksum mismatch: the bad download is not kept", os.listdir(os.path.join(home, BASE, "dl")) == [], os.listdir(os.path.join(home, BASE, "dl")))
write(os.path.join(home, BASE, "dl", "ge.tar.gz"), "a bad file from before\n")
write(LOG, "")
r = run("battlenet", ["setup"], env)
check("checksum mismatch: a bad cached file is fetched again and still refused", r.returncode != 0 and calls("curl") and not calls("tar"), calls())

# --- setup when the downloads match (the pins cannot be met by a test file: sha256sum answers yes) ---
TAR = ('dest=; while [ $# -gt 0 ]; do [ "$1" = -C ] && dest=$2; shift; done\n'
       'case $dest in *proton.new) part=proton; mkdir -p "$dest/GE-Proton-test" ;; *) part=umu; mkdir -p "$dest/umu"; echo new > "$dest/umu/umu-run"; chmod 755 "$dest/umu/umu-run" ;; esac\n'
       '[ "${TAR_FAIL:-}" != "$part" ]')     # TAR_FAIL: the unpacking is cut after writing part of it
CURL_OK = ('out=; url=; while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; url=$1; shift; done\n'
           'case $url in *getInstaller*) echo "${INSTALLER:-MZ installer}" > "$out" ;; *) echo tool > "$out" ;; esac')
PINS = dict(re.findall(r'^(GE|UMU)_SHA=(\w+)$', read(os.path.join(SRC, "battlenet")), re.M))


def setup_world(name):
    return world(name, curl=CURL_OK, tar=TAR, python3="", sha256sum="cat >/dev/null")


def has_proton(home, name):
    return os.path.isdir(os.path.join(home, BASE, "proton", name))


home, env = setup_world("setup")
env["BATTLENET_LANG"] = "esES"
installer = os.path.join(home, BASE, "dl", "Battle.net-Setup.exe")
write(installer, "MZ left over\n")
r = run("battlenet", ["setup"], env)
py = calls("python3")
check("setup: the prefix is made, then Blizzard's installer runs in the asked language",
      r.returncode == 0 and len(py) == 2 and py[0][2:] == ["wineboot", "-u"] and py[1][2] == installer and "--lang=esES" in py[1],
      (r.returncode, r.stderr, py))
got = [c for c in calls("curl") if "getInstaller" in c[-1]]
check("setup: the installer is fetched anew, over HTTPS only, redirects too",
      len(got) == 1 and "|--proto|=https|--proto-redir|=https|" in "|".join(got[0]) and read(installer) == "MZ installer\n", (got, read(installer)))
check("setup: GE-Proton and umu are in place only once whole, each marked with its pin",
      has_proton(home, "GE-Proton-test") and not os.path.exists(os.path.join(home, BASE, "proton.new"))
      and not os.path.exists(os.path.join(home, BASE, "umu.new"))
      and read(os.path.join(home, BASE, "proton.sha256")).strip() == PINS["GE"] and read(os.path.join(home, BASE, "umu.sha256")).strip() == PINS["UMU"])

# a second setup on a finished install
write(os.path.join(home, BASE, "prefix", "system.reg"), "")
write(os.path.join(home, APP), "")
config = os.path.join(home, BASE, "prefix", "drive_c", "users", "steamuser", "AppData", "Roaming", "Battle.net", "Battle.net.config")
write(config, "the person's settings\n")
write(LOG, "")
r = run("battlenet", ["setup"], env)
check("setup again: nothing is downloaded, unpacked or run, and the person's settings stay",
      r.returncode == 0 and not calls("curl") and not calls("tar") and not calls("python3") and read(config) == "the person's settings\n",
      (r.returncode, r.stderr, calls()))

# a new pin: what is unpacked is from the old one
write(os.path.join(home, BASE, "umu.sha256"), "old pin\n")
write(os.path.join(home, BASE, "proton.sha256"), "old pin\n")
write(os.path.join(home, BASE, "umu", "umu-run"), "old\n")
os.rename(os.path.join(home, BASE, "proton", "GE-Proton-test"), os.path.join(home, BASE, "proton", "GE-Proton-old"))
write(LOG, "")
r = run("battlenet", ["setup"], env)
check("new pin: both tools are unpacked again and the old GE-Proton is gone",
      r.returncode == 0 and len(calls("tar")) == 2 and read(os.path.join(home, BASE, "umu", "umu-run")) == "new\n"
      and has_proton(home, "GE-Proton-test") and not has_proton(home, "GE-Proton-old")
      and read(os.path.join(home, BASE, "proton.sha256")).strip() == PINS["GE"], (r.returncode, r.stderr, calls("tar")))
env["BATTLENET_LANG"] = "xx; rm"
r = run("battlenet", ["setup"], env)
check("setup: a language that is not a locale code is refused", r.returncode != 0 and "BATTLENET_LANG" in r.stderr, r.stderr)

# a cut unpacking (full disk, killed docker exec) is not taken for an installed tool
for part, done, mark in (("umu", os.path.join("umu", "umu-run"), "umu.sha256"), ("proton", os.path.join("proton", "GE-Proton-test"), "proton.sha256")):
    home, env = setup_world("cut-" + part)
    r = run("battlenet", ["setup"], dict(env, TAR_FAIL=part))
    check(f"cut unpacking of {part}: setup fails and nothing of it is in place",
          r.returncode != 0 and not os.path.exists(os.path.join(home, BASE, done)) and not os.path.exists(os.path.join(home, BASE, mark))
          and not calls("python3"), (r.returncode, r.stderr, calls("python3")))
    r = run("battlenet", ["setup"], env)
    check(f"cut unpacking of {part}: the next setup unpacks it",
          r.returncode == 0 and os.path.exists(os.path.join(home, BASE, done)) and os.path.exists(os.path.join(home, BASE, mark)), r.stderr)

home, env = setup_world("not-exe")
r = run("battlenet", ["setup"], dict(env, INSTALLER="<html>an error page</html>"))
check("setup: a download that is not a Windows program is not run and not kept",
      r.returncode != 0 and "not a Windows program" in r.stderr and len(calls("python3")) == 1     # wineboot only
      and not [f for f in os.listdir(os.path.join(home, BASE, "dl")) if "Setup" in f], (r.returncode, r.stderr, calls("python3")))

# --- run ---
home, env = world("run", python3='echo "WINEPREFIX=$WINEPREFIX PROTONPATH=$PROTONPATH"', curl=CURL)
r = run("battlenet", ["run"], env)
check("run without an install fails with a plain message and starts nothing",
      r.returncode == 1 and "battlenet setup" in r.stderr and "find:" not in r.stderr and not calls(), (r.returncode, r.stderr, calls()))
write(os.path.join(home, APP), "")
r = run("battlenet", ["run"], env)
check("run with the app but without the tools fails with a plain message", r.returncode == 1 and "setup" in r.stderr and not calls(), r.stderr)
write(os.path.join(home, BASE, "umu", "umu-run"), "")
os.makedirs(os.path.join(home, BASE, "proton", "GE-Proton-test"))
r = run("battlenet", ["run"], env)
py = calls("python3")
check("run passes --in-process-gpu to Battle.net Launcher.exe",
      r.returncode == 0 and len(py) == 1 and py[0][1:] == [os.path.join(home, BASE, "umu", "umu-run"), os.path.join(home, APP), "--in-process-gpu"],
      (r.returncode, r.stderr, py))
log = read(os.path.join(home, BASE, "run.log"))
check("run uses the place's own prefix and GE-Proton, and downloads nothing", "GE-Proton-test" in log and "WINEPREFIX=" + home in log and not calls("curl"), log)

# --- the desktop: prepare-desktop ---
FFMPEG = 'for a in "$@"; do last=$a; done; echo PNG > "$last"'
home, env = world("prepare", ffmpeg=FFMPEG, fc_match="echo /nonexistent/font.ttf", gio="", xfconf_query="", xfdesktop="")
desk, apps = os.path.join(home, "Desktop"), os.path.join(T, "prepare", "apps")


def launcher(name, exec_line, extra=""):
    return f"[Desktop Entry]\nType=Application\nName={name}\nName[es]=Otro\nExec={exec_line}\nIcon=old.svg\n{extra}"


SYSTEM = {"steam.desktop": launcher("Install Steam", "/usr/local/bin/steam %U"),
          "heroic.desktop": launcher("Heroic", "/usr/local/bin/heroic %U"),
          "place-apagar.desktop": launcher("Switch off desktop", "/usr/local/bin/place-apagar"),
          "kill-game.desktop": launcher("Force-close game", "/usr/local/bin/kill-game"),
          "quake3-demo.desktop": launcher("Quake III", "/usr/local/bin/quake3-demo", "[Desktop Action w]\nName=Window\n")}
for name, body in SYSTEM.items():
    write(os.path.join(apps, name), body)
    write(os.path.join(desk, "bridgeai-" + name), body, 0o755)
MINE = {os.path.join(desk, "mine.desktop"): launcher("My Steam shortcut", "/usr/local/bin/steam"),
        os.path.join(desk, "notes.txt"): "my notes\n",
        os.path.join(home, "SteamLibraryExtra", "Diablo IV", "game.bin"): "data\n"}
for path, body in MINE.items():
    write(path, body)
os.makedirs(os.path.join(home, BASE, "prefix", "drive_c", "Program Files (x86)"))
write(os.path.join(home, BASE, "battlenet.conf"), "GAME=Diablo IV\nLABEL_OFF=Apagar el escritorio\n")



def trusted(path):
    digest = hashlib.sha256(read(path).encode()).hexdigest()
    return any(c[1:4] == ["set", "-t", "string"] and c[4] == path and c[6] == digest for c in calls("gio"))


r = run("prepare-desktop", [], env)
link = os.path.join(home, BASE, "prefix", "drive_c", "Program Files (x86)", "Diablo IV")
check("prepare: runs", r.returncode == 0, (r.returncode, r.stdout, r.stderr))
check("prepare: the copied game is linked into Battle.net's default folder",
      os.path.islink(link) and os.readlink(link) == os.path.join(home, "SteamLibraryExtra", "Diablo IV"))
check("prepare: the unneeded launchers are moved aside, not deleted",
      not os.path.exists(os.path.join(desk, "bridgeai-steam.desktop")) and read(os.path.join(home, BASE, "hidden-launchers", "bridgeai-steam.desktop")) == SYSTEM["steam.desktop"]
      and os.path.isfile(os.path.join(home, BASE, "hidden-launchers", "bridgeai-heroic.desktop")))
off = read(os.path.join(desk, "bridgeai-place-apagar.desktop"))
check("prepare: a kept launcher gets the chosen name and a PNG icon",
      "Name=Apagar el escritorio\n" in off and "Name[es]" not in off and "icon-OFF.png" in off and "old.svg" not in off, off)
quake = read(os.path.join(desk, "bridgeai-quake3-demo.desktop"))
check("prepare: names of a launcher's other sections stay", "[Desktop Action w]\nName=Window\n" in quake, quake)
game = os.path.join(desk, "battlenet-game.desktop")
check("prepare: the game's icon opens `battlenet run`, executable and marked trusted",
      f"Exec={home}/.local/bin/battlenet run\n" in read(game) and os.access(game, os.X_OK)
      and trusted(game), calls("gio"))
check("prepare: the renamed launchers are marked trusted too",
      all(trusted(os.path.join(desk, f"bridgeai-{n}.desktop")) for n in ("place-apagar", "kill-game", "quake3-demo")), calls("gio"))
check("prepare: the file-system, home, trash and drive icons are turned off",
      all(["xfconf-query", "-c", "xfce4-desktop", "-p", f"/desktop-icons/file-icons/{k}", "-n", "-t", "bool", "-s", "false"] in calls("xfconf-query")
          for k in ("show-filesystem", "show-home", "show-trash", "show-removable")), calls("xfconf-query"))
before = tree(home)
r = run("prepare-desktop", [], env)
check("prepare: a second run changes nothing", r.returncode == 0 and tree(home) == before,
      (r.stderr, sorted(k for k in set(before) | set(tree(home)) if before.get(k) != tree(home).get(k))))
check("prepare: the person's own files are untouched", all(read(p) == b for p, b in MINE.items()))

# the image's icon watcher must keep those choices (it rewrites its own launchers every minute)
os.environ["HOME"], os.environ["PATH"] = home, "/nonexistent"
loader = importlib.machinery.SourceFileLoader("pdl", os.path.join(HERE, "place-desktop-links"))
pdl = importlib.util.module_from_spec(importlib.util.spec_from_loader("pdl", loader))
loader.exec_module(pdl)
pdl.APPS, pdl.SUN_DIR = apps, os.path.join(home, ".config", "sunshine")
pdl.STEAM_ROOTS = [os.path.join(home, ".steam", "debian-installation")]
kept = {f: read(os.path.join(desk, f)) for f in os.listdir(desk)}
n, changed = pdl.sync()
check("place-desktop-links keeps the choices: hidden stays hidden, names stay, the game icon and the person's files stay",
      changed == 0 and {f: read(os.path.join(desk, f)) for f in os.listdir(desk)} == kept, (changed, sorted(os.listdir(desk))))
os.remove(os.path.join(home, ".config", "bridgeai", "desktop-launchers"))
n, changed = pdl.sync()
check("place-desktop-links without the choices file behaves as before",
      read(os.path.join(desk, "bridgeai-steam.desktop")) == SYSTEM["steam.desktop"]
      and read(os.path.join(desk, "bridgeai-place-apagar.desktop")) == SYSTEM["place-apagar.desktop"])

# a game folder already there, a dangling link and a launcher of the game's name that is not ours
os.remove(link)
os.makedirs(link)
write(game, "[Desktop Entry]\nName=mine\n")
r = run("prepare-desktop", [], env)
check("prepare: a real game folder in the prefix and a foreign launcher are left alone",
      r.returncode == 0 and not os.path.islink(link) and read(game) == "[Desktop Entry]\nName=mine\n", r.stderr)
os.rmdir(link)
os.symlink(os.path.join(home, "gone"), link)
r = run("prepare-desktop", [], env)
copied = os.path.join(home, "SteamLibraryExtra", "Diablo IV")
check("prepare: a dangling link does not stop it and is pointed at the copied game", r.returncode == 0 and os.readlink(link) == copied, r.stderr)
other = os.path.join(home, "OtherLibrary", "Diablo IV")
write(os.path.join(other, "game.bin"), "older\n")
os.remove(link)
os.symlink(other, link)
r = run("prepare-desktop", [], env)
check("prepare: a link to an earlier library is repointed, and nothing is written into that folder",
      r.returncode == 0 and os.readlink(link) == copied and os.listdir(other) == ["game.bin"], (r.stderr, os.readlink(link), os.listdir(other)))

# --- in-session ---
home, env = world("session", pgrep="exit 1")
r = run("in-session", ["true"], env)
check("in-session without a desktop session fails with a plain message", r.returncode == 1 and "no XFCE session" in r.stderr, r.stderr)

# --- install.sh: what reaches the place ---
ARCHIVE = os.path.join(T, "sent.tar")
DOCKER = ('case "$1" in\n inspect) echo "${FAKE_RUNNING:-true}" ;;\n'
          ' exec) case " $* " in *" id -u abc"*) echo "${FAKE_UID:-3002}" ;; *" cat "*"/battlenet.conf ") cat "$OLD_CONF" ;;\n'
          '  *) cat > "$ARCHIVE" ;; esac ;;\nesac')
home, env = world("install", docker=DOCKER)
env["ARCHIVE"] = ARCHIVE
env["OLD_CONF"] = os.path.join(home, "no-earlier-install")


def sent():
    """(members, battlenet.conf, the autostart file) of what install.sh sent into the place."""
    with tarfile.open(ARCHIVE) as tf:
        return ({m.name: m for m in tf.getmembers()}, tf.extractfile(BASE + "/battlenet.conf").read().decode(),
                tf.extractfile(".config/autostart/bridgeai-battlenet-prepare.desktop").read().decode())


r = run("install.sh", ["demo", "--game", "Some Game", "--label-off", "Apagar", "--label-kill", "Cerrar", "--label-quake", "Demo"], env)
check("install: runs", r.returncode == 0, (r.returncode, r.stdout, r.stderr))
members, conf, autostart = sent()
check("install: only its own files are sent, no folder entry (the home's mode is never changed)",
      sorted(members) == [".config/autostart/bridgeai-battlenet-prepare.desktop", ".local/bin/battlenet", ".local/bin/bridgeai-battlenet-prepare",
                          ".local/bin/bridgeai-in-session", ".local/share/bridgeai/battlenet/battlenet.conf"]
      and all(m.isfile() for m in members.values()), sorted(members))
first = "GAME=Some Game\nLIBRARY=/config/SteamLibraryExtra\nBATTLENET_LANG=enUS\nLABEL_OFF=Apagar\nLABEL_KILL=Cerrar\nLABEL_QUAKE=Demo\n"
check("install: the parameters are written", conf == first, conf)
check("install: the session start runs the desktop preparation with the place's home",
      'Exec=/bin/sh -c "sleep 8; PLACE_HOME=/config /config/.local/bin/bridgeai-battlenet-prepare > '
      '/config/.local/share/bridgeai/battlenet/prepare.log 2>&1"\n' in autostart, autostart)
unpack = [c for c in calls("docker") if "tar" in c]
check("install: written from inside the named place as its own user",
      len(unpack) == 1 and "demodoc" in unpack[0] and unpack[0][unpack[0].index("-u") + 1] == "3002", unpack)
for what, extra, args in (("a stopped place", {"FAKE_RUNNING": "false"}, ["demo"]), ("a root desktop user", {"FAKE_UID": "0"}, ["demo"]),
                          ("a bad name", {}, ["../x"]), ("a game that is a path", {}, ["demo", "--game", "../x"]),
                          ("a home with odd characters", {}, ["demo", "--home", "/con fig"]),
                          ("a value with a line break", {}, ["demo", "--label-off", "a\nGAME=b"])):
    os.remove(ARCHIVE) if os.path.exists(ARCHIVE) else None
    r = run("install.sh", args, dict(env, **extra))
    check(f"install: {what} is refused and nothing is sent", r.returncode != 0 and not os.path.exists(ARCHIVE), (r.returncode, r.stderr))

r = run("install.sh", ["demo"], env)
check("install: with no option and no earlier install, the defaults are written",
      r.returncode == 0 and sent()[1] == "GAME=Diablo IV\nLIBRARY=/config/SteamLibraryExtra\nBATTLENET_LANG=enUS\n", (r.stderr, sent()[1]))

# an update: what was set before stays unless it is given again (an empty value goes back to the default)
env["OLD_CONF"] = os.path.join(home, "battlenet.conf")
earlier = "GAME=Old Game\nLIBRARY=/mnt/lib\nBATTLENET_LANG=esES\nLABEL_OFF=Apagar\nLABEL_KILL=Cerrar\nLABEL_QUAKE=Demo\n"
write(env["OLD_CONF"], earlier)
r = run("install.sh", ["demo"], env)
check("install again: the values of the earlier install stay", r.returncode == 0 and sent()[1] == earlier, (r.stderr, sent()[1]))
r = run("install.sh", ["demo", "--lang", "frFR", "--label-off", ""], env)
check("install again: a value that is given wins",
      r.returncode == 0 and sent()[1] == earlier.replace("esES", "frFR").replace("LABEL_OFF=Apagar\n", ""), (r.stderr, sent()[1]))

# --- trial-metrics.sh ---
DOCKER = ('case "$1" in\n inspect) echo true ;;\n exec) printf "1\\n2\\n0\\n500\\n900\\n" ;;\n stats) echo "12.5%,1.5GiB / 9GiB" ;;\nesac')
home, env = world("trial", docker=DOCKER, nvidia_smi='echo "10, 2000, 5, 55, 80.0"', sleep="")
env["TRIAL_SAMPLES"] = "1"
out = os.path.join(home, "trial.csv")
r = run("trial-metrics.sh", ["demodoc", out], env)
lines = read(out).splitlines()
check("trial metrics: a header and one line of numbers",
      r.returncode == 0 and len(lines) == 2 and lines[1].split(",")[1:] == ["1", "2", "0", "10", "2000", "5", "55", "80.0", "12.5", "1.5GiB", "500", "900"],
      (r.stderr, lines))
check("trial metrics: only reads (inspect, exec, stats)", {c[1] for c in calls("docker")} == {"inspect", "exec", "stats"}, calls("docker"))

print("battlenet_selftest: " + ("all ok" if not fails else f"{fails} failed"))
sys.exit(1 if fails else 0)
