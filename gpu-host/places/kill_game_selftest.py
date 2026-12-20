#!/usr/bin/env python3
"""Offline check of the force-close of a hung game: the image's `kill-game` and place.py's KILL_GAME_SH.

The scripts kill by pattern, so here `pgrep` and `ps` are wrappers that run the real tools and report only the dummy processes this test
started: nothing else on the machine can be matched, and the test stops if the wrappers are not the ones found. Run: python3 -I kill_game_selftest.py"""
import atexit, os, platform, re, shutil, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
SYS_EXIT = {"x86_64": 60, "aarch64": 93}.get(platform.machine())
if SYS_EXIT is None or not os.path.isdir("/proc/self/task"):
    print(f"WARN kill_game_selftest skipped: needs Linux on x86_64 or aarch64, not {platform.machine()}")
    sys.exit(0)
T = tempfile.mkdtemp(prefix="killgame-selftest-")
atexit.register(shutil.rmtree, T, True)
BIN, ALLOW = os.path.join(T, "bin"), os.path.join(T, "mine")
os.mkdir(BIN)
REAL = {t: shutil.which(t) for t in ("sh", "bash", "id", "tr", "grep", "awk", "sleep", "pgrep", "ps")}
fails = 0


def check(name, ok, detail=""):
    global fails
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    fails += 0 if ok else 1


def write(path, body, mode=0o755):
    with open(path, "w") as fh:
        fh.write(body)
    os.chmod(path, mode)


for tool in ("id", "tr", "grep", "awk", "sleep"):
    os.symlink(REAL[tool], os.path.join(BIN, tool))
write(os.path.join(BIN, "pgrep"), f'#!{REAL["sh"]}\n{REAL["pgrep"]} "$@" | {REAL["grep"]} -Fxf {ALLOW}\n')
write(os.path.join(BIN, "ps"), f'#!{REAL["sh"]}\n{REAL["ps"]} "$@" | {REAL["awk"]} \'FNR==NR {{a[$1]=1; next}} $1 in a\' {ALLOW} -\n')
ENV = {"PATH": BIN, "HOME": T}
# a program whose main thread ends while another goes on: what a half-dead Wine game looks like
write(os.path.join(T, "half.py"), f"""import ctypes, sys, threading, time
open("/proc/self/comm", "w").write(sys.argv[1])
threading.Thread(target=time.sleep, args=(120,)).start()
time.sleep(0.2)
ctypes.CDLL(None).syscall({SYS_EXIT}, 0)
""")


def state(pid):
    with open(f"/proc/{pid}/stat") as fh:
        return fh.read().rsplit(")", 1)[1].split()[0]


def half(comm, *args):
    p = subprocess.Popen([sys.executable, "-I", os.path.join(T, "half.py"), comm, *args])
    for _ in range(200):
        if state(p.pid) == "Z":
            return p
        time.sleep(0.05)
    raise SystemExit("the dummy process did not lose its main thread")


def named(argv0):
    return subprocess.Popen([REAL["bash"], "-c", 'exec -a "$1" "$2" 60', "x", argv0, REAL["sleep"]])


def dummies():
    d = {"a Windows game": named("C:\\zz\\Game.exe"),
         "a half-dead game": half("zzHung.exe", "C:\\zz\\Hung.exe"),
         "a half-dead helper whose thread name is not a program name": half("CrRendererMain", "C:\\zz\\Helper.exe", "--type=renderer"),
         "a half-dead program that is no game": half("worker", "--serve"),
         "Steam": named("/opt/steam/steam")}
    time.sleep(0.3)
    return d


PLACE = open(os.path.join(HERE, "place.py")).read()
SCRIPTS = {"kill-game": open(os.path.join(HERE, "kill-game")).read(),
           "place.py KILL_GAME_SH": re.search(r'KILL_GAME_SH = r"""(.*?)"""', PLACE, re.S).group(1)}
funcs = [re.search(r"^matching\(\) \{.*?^\}", s, re.M | re.S) for s in SCRIPTS.values()]
check("both copies look for games the same way", all(funcs) and funcs[0].group(0) == funcs[1].group(0))
# the dummies are gone after the first pass, so the final kill -9 pass is checked by reading it
for label, script in SCRIPTS.items():
    check(f"{label}: both kill passes look for games that way", script.count("$(matching ") == 2)

for label, script in SCRIPTS.items():
    open(ALLOW, "w").close()
    found = subprocess.run([REAL["sh"], "-c", "command -v pgrep; command -v ps"], env=ENV, capture_output=True, text=True).stdout.split()
    if found != [os.path.join(BIN, "pgrep"), os.path.join(BIN, "ps")]:
        raise SystemExit(f"the wrappers are not the ones found ({found}): not running a script that kills by pattern")
    d = dummies()
    try:
        write(ALLOW, "".join(f"{p.pid}\n" for p in d.values()), 0o600)
        r = subprocess.run([REAL["sh"], "-c", script], env=ENV, capture_output=True, text=True, timeout=60)
        time.sleep(0.5)
        for name in ("a Windows game", "a half-dead game", "a half-dead helper whose thread name is not a program name"):
            check(f"{label}: closes {name}", d[name].poll() is not None)
        for name in ("a half-dead program that is no game", "Steam"):
            check(f"{label}: leaves {name} alone", d[name].poll() is None)
        check(f"{label}: says how many it closed", r.stdout.strip().splitlines()[-1:] in (["3 game process(es) closed"], ["3"]), r.stdout + r.stderr)
        check(f"{label}: no error output", not r.stderr.strip(), r.stderr)
    finally:
        for p in d.values():
            if p.poll() is None:
                p.kill()
            p.wait()

print("kill_game_selftest: " + ("ok" if not fails else f"{fails} FAILED"))
sys.exit(1 if fails else 0)
