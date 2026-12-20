#!/usr/bin/env python3
"""The NVIDIA driver scripts (skill_scripts/nvidia-driver/) against stand-in commands and a throwaway root: what they refuse,
the order of the dangerous steps, the flags they pass and the way back. Nothing here touches a package or a driver; the real
run in a container is ops/nvidia_container_test.sh (docker, minutes, by hand). Offline: python3 -I nvidia_driver_scripts_selftest.py"""
import os, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "skill_scripts", "nvidia-driver")
KVER = os.uname().release
OLD, NEW = "550.1.01", "580.2.02"
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)
        if detail:
            print("     " + str(detail)[-900:].replace("\n", "\n     "))


# One program stands for every command; its name picks the behaviour. State in $FAKE: db (status name version), calls.
STUB = r'''#!/usr/bin/env python3
import os, sys
name, a = os.path.basename(sys.argv[0]), sys.argv[1:]
F, R = os.environ["FAKE"], os.environ["NVTEST_ROOT"]
def db():
    return [l.split() for l in open(F + "/db").read().splitlines() if l]
def save(rows):
    open(F + "/db", "w").write("".join(" ".join(r) + "\n" for r in rows))
def log(extra=""):
    open(F + "/calls", "a").write(" ".join([name] + a) + extra + "\n")
if name == "dpkg-query":
    want = [x for x in a if not x.startswith("-")]
    for st, p, v in db():
        if not want or p in want:
            print(f"{st} {p} {v}" if any("db:Status" in x for x in a) else f"{p}\t{v}")
elif name == "apt-get":
    if "autoremove" in a:
        if any(st == "rc" and p == "nvidia-driver" for st, p, _ in db()):
            print("Remv nvidia-support [1]")
    elif "-s" in a and "install" in a:
        if os.environ.get("FAKE_UPGRADES_OTHER"):
            print("Inst nvidia-support [1] (2 Debian [amd64])")
        if os.environ.get("FAKE_NEWER") and ("-t" in a or not os.environ.get("FAKE_ONLY_IN_SUITE")):
            print(f"Inst nvidia-driver [550.1.01-2] ({os.environ['FAKE_NEWER']} Debian Backports [amd64])")
        if os.environ.get("FAKE_APT_REMOVES"):
            print("Remv something-else [1]")
        if os.environ.get("FAKE_APT_KERNEL"):
            print("Inst linux-image-9.9 (9.9-1 Debian [amd64])")
    elif a[0] == "install" and "--allow-downgrades" not in a and os.environ.get("FAKE_NEWER"):
        log()
        v = os.environ["FAKE_NEWER"]
        wanted = set(a)
        save([[st, p, v if p in wanted else old] for st, p, old in db()])
        open(F + "/deb-new", "w").close()
    elif "-s" in a:
        if os.environ.get("FAKE_SIM_FAILS"):
            sys.exit(100)
        if os.environ.get("FAKE_INST"):
            print("Inst replacement-driver (2)")
        for p in a[a.index("remove") + 1:]:
            print(f"Remv {p} [x]")
        if os.environ.get("FAKE_EXTRA"):
            print("Remv something-else [1]")
    elif a[0] == "download":
        if os.environ.get("FAKE_DOWNLOAD_FAILS"):
            sys.exit(100)
        p, v = a[1].split("=")
        open(f"{p}_{v}_amd64.deb", "w").write(p)
        log()
    elif a[0] == "remove":
        log(" [nouveau-blacklist]" if os.path.exists(R + "/etc/modprobe.d/nvidia-run-nouveau.conf") else " [no-blacklist]")
        gone = a[2:]
        save([[("rc" if p in gone else st), p, v] for st, p, v in db()])
        if os.path.exists(R + "/etc/modprobe.d/nvidia.conf"):
            pass
    elif "--allow-downgrades" in a:
        log(" [one-kernel]" if os.path.exists(R + "/etc/dkms/framework.conf.d/zz-nvidia-rollback.conf") else " [all-kernels]")
        if os.environ.get("FAKE_APT_FAILS"):
            sys.exit(100)
        back = dict(os.path.basename(x).split("_")[:2] for x in a if x.endswith(".deb"))
        keep = back if not os.environ.get("FAKE_STAYS_NEW") else {}
        save([[("ii" if p in back else st), p, keep.get(p, v)] for st, p, v in db()])
    else:
        log()
elif name == "apt-mark":
    if a[0] == "showmanual":
        print("nvidia-driver\nlibnvidia-ml1")
    else:
        log()
elif name == "dkms":
    if a[0] == "status":
        if os.path.exists(F + "/deb-new") and not os.environ.get("FAKE_NO_NEW_MODULE"):
            print(f"nvidia-current/550.3.03, {os.uname().release}, x86_64: installed")
        if os.path.exists(F + "/new-installed"):
            print(f"nvidia/580.2.02, {os.uname().release}, x86_64: installed")
        if not os.environ.get("FAKE_NO_OLD_MODULE"):
            print(f"nvidia-current/550.1.01, {os.uname().release}, x86_64: installed")
        if os.environ.get("FAKE_LONG_DKMS"):     # a long list after the match: with pipefail, `dkms | grep -q` reads it as a failure
            for i in range(20000):
                print(f"other-module/1.0, 6.0.{i}, x86_64: installed", flush=True)
    else:
        log()
elif name == "dpkg":
    if a == ["--print-architecture"]:
        print("amd64")
    else:
        log()
elif name == "make":
    d = a[a.index("-C") + 1]
    if os.environ.get("FAKE_BUILD_FAILS"):
        sys.exit(2)
    for m in ("nvidia.ko", "nvidia-drm.ko"):
        open(f"{d}/{m}", "w").close()
elif name == "nvidia-smi":
    print(os.environ.get("FAKE_SMI", "580.2.02"))
elif name in ("fuser", "chown"):
    pass
else:
    log()
'''

RUN_FILE = r'''#!/bin/sh
case "$1" in
  --extract-only) mkdir -p "$3/kernel" "$3/kernel-open" "$3/supported-gpus"
    cat >"$3/supported-gpus/supported-gpus.json" <<'J'
{"chips":[{"devid":"0x1B82","name":"an older card","features":["hdmi4k"]},
{"devid":"0x1005","name":"a legacy card","legacybranch":"470.xx","features":[]},
{"devid":"0x1E04","name":"either module","features":["kernelopen","gsp_proprietary_supported"]},
{"devid":"0x2B85","name":"open only","features":["kernelopen"]}]}
J
    ;;
  --check) exit 0;;
  *) echo "run $*" >>"$FAKE/calls"; : >"$FAKE/new-installed";;
esac
'''


class Box:
    def __init__(self):
        self.d = tempfile.mkdtemp()
        self.fake, self.root, self.bin = (os.path.join(self.d, x) for x in ("fake", "root", "bin"))
        for p in (self.fake, self.bin, f"{self.root}/etc/modprobe.d", f"{self.root}/proc", f"{self.root}/boot",
                  f"{self.root}/lib/modules/{KVER}/build/include", f"{self.root}/lib/modules/6.0-old/build/include"):
            os.makedirs(p)
        open(f"{self.root}/proc/modules", "w").close()
        os.makedirs(f"{self.root}/usr/lib/x86_64-linux-gnu")
        for lib in ("libGL.so.1", "libEGL.so.1", "libGLX.so.0"):
            open(f"{self.root}/usr/lib/x86_64-linux-gnu/{lib}", "w").close()
        self.set_card("0x1b82")
        open(f"{self.root}/etc/modprobe.d/nvidia.conf", "w").write("install nvidia modprobe -i nvidia-current\n")
        stub = os.path.join(self.bin, "stub")
        open(stub, "w").write(STUB)
        os.chmod(stub, 0o755)
        for n in ("dpkg-query", "apt-get", "apt-mark", "dpkg", "dkms", "make", "gcc", "nvidia-smi", "fuser", "chown", "systemctl",
                  "rmmod", "modprobe", "depmod", "update-initramfs", "nvidia-uninstall"):
            os.symlink(stub, os.path.join(self.bin, n))
        # nvidia-driver and a library at the old version, a helper with its own version, and a leftover of a removed package
        self.set_db([("ii", "nvidia-driver", f"{OLD}-2"), ("ii", "libcuda1:amd64", f"{OLD}-2"),
                     ("ii", "nvidia-installer-cleanup", "2024+1"), ("rc", "libnvidia-gone", f"{OLD}-2"),
                     ("ii", "libnvidia-ml1:amd64", f"{OLD}-2")])
        open(f"{self.fake}/calls", "w").close()
        self.run_file = os.path.join(self.d, f"NVIDIA-Linux-x86_64-{NEW}.run")
        open(self.run_file, "w").write(RUN_FILE)
        self.bk = f"{self.root}/var/backups/nvidia-driver"

    def set_card(self, device):
        d = f"{self.root}/sys/bus/pci/devices/0000:07:00.0"
        os.makedirs(d, exist_ok=True)
        for n, v in (("vendor", "0x10de"), ("class", "0x030000"), ("device", device)):
            open(f"{d}/{n}", "w").write(v + "\n")

    def set_db(self, rows):
        open(f"{self.fake}/db", "w").write("".join(" ".join(r) + "\n" for r in rows))

    def status(self, pkg):
        return next((st for st, p, _ in (l.split() for l in open(f"{self.fake}/db")) if p == pkg), None)

    def calls(self):
        return open(f"{self.fake}/calls").read()

    def run(self, script, *args, **env):
        e = {"PATH": self.bin + ":/usr/bin:/bin", "NVTEST_ROOT": self.root, "FAKE": self.fake, "HOME": self.d,
             "TMPDIR": self.d, "NVIDIA_QUIET_UNITS": "cron.service"}
        e.update(env)
        p = subprocess.run(["bash", os.path.join(SCRIPTS, script), *args], env=e, capture_output=True, text=True, timeout=120)
        return p.returncode, p.stdout + p.stderr

    def close(self):
        shutil.rmtree(self.d, ignore_errors=True)


# --- refusals and the checks ---
b = Box()
rc, out = b.run("20-install.sh", b.run_file, "--yes")
check("install refuses without a backup", rc != 0 and "no backup" in out, out)
rc, out = b.run("00-preflight.sh", b.run_file)
check("preflight passes on a good machine", rc == 0 and "PREFLIGHT OK" in out and "3 packages" in out, out)
check("preflight changes nothing", "apt-get remove" not in b.calls() and "run " not in b.calls(), b.calls())
rc, out = b.run("00-preflight.sh", b.run_file, FAKE_EXTRA="1")
check("preflight fails when the removal would drag in another package", rc != 0 and "something-else" in out, out)
rc, out = b.run("00-preflight.sh", b.run_file, FAKE_BUILD_FAILS="1")
check("preflight fails when the module does not build", rc != 0 and "build failed" in out, out)
rc, out = b.run("00-preflight.sh", "/nonexistent/driver.run")
check("a missing installer is refused", rc != 0 and "installer" in out, out)
bad = os.path.join(b.d, "setup.run")
open(bad, "w").write(RUN_FILE)
rc, out = b.run("00-preflight.sh", bad)
check("a file that is not named like NVIDIA's installer is refused", rc != 0 and "not an NVIDIA installer name" in out, out)

rc, out = b.run("00-preflight.sh", b.run_file, FAKE_SIM_FAILS="1")
check("preflight fails when apt cannot simulate the removal", rc != 0 and "could not simulate" in out, out)
rc, out = b.run("00-preflight.sh", b.run_file, FAKE_INST="1")
check("preflight fails when apt would install a replacement", rc != 0 and "replacement-driver" in out, out)
rc, out = b.run("00-preflight.sh", b.run_file, NVIDIA_MODULE="opne")
check("a mistyped module type is refused", rc != 0 and "proprietary or open" in out, out)
rc, out = b.run("00-preflight.sh", b.run_file, NVIDIA_MODULE="open")
check("the open module is refused for a card that has none", rc != 0 and "no open module" in out, out)
b.set_card("0x1005")
rc, out = b.run("00-preflight.sh", b.run_file)
check("a card the installer does not support is refused", rc != 0 and "does not support" in out, out)
b.set_card("0x2b85")
rc, out = b.run("00-preflight.sh", b.run_file)
check("a card that needs the open module is not given the proprietary one", rc != 0 and "only with the open module" in out, out)
rc, out = b.run("00-preflight.sh", b.run_file, NVIDIA_MODULE="open")
check("and passes with the open module", rc == 0, out)
b.set_card("0x1b82")
open(f"{b.root}/boot/vmlinuz-99.0", "w").close()
rc, out = b.run("00-preflight.sh", b.run_file)
check("a newer kernel waiting for a restart fails preflight", rc != 0 and "restart first" in out, out)
os.remove(f"{b.root}/boot/vmlinuz-99.0")

def sh(code, **env):
    e = {"PATH": "/usr/bin:/bin", **env}
    return subprocess.run(["bash", "-c", f". {SCRIPTS}/common.sh; {code}"], env=e, capture_output=True, text=True).returncode

check("a terminal window of a desktop session is recognised", sh("in_desktop_terminal", DISPLAY=":9") == 0)
check("a root shell without /usr/sbin still finds its tools", sh('[[ :$PATH: == *:/usr/sbin:* ]]') == 0)
for s in ("20-install.sh", "90-rollback.sh"):
    check(f"{s} asks for a console", "\nneed_console\n" in open(os.path.join(SCRIPTS, s)).read())

# --- backup ---
rc, out = b.run("10-backup.sh")
listed = open(f"{b.bk}/packages.txt").read() if rc == 0 else ""
check("backup saves the installed packages of the old version only (not a removed one's leftover)",
      rc == 0 and "libcuda1:amd64" in listed and "nvidia-driver" in listed and "gone" not in listed and "cleanup" not in listed, out + listed)

rc, out = b.run("10-backup.sh", FAKE_DOWNLOAD_FAILS="1")
check("a second backup that fails leaves the first one whole",
      rc != 0 and open(f"{b.bk}/packages.txt").read() == listed
      and subprocess.run("sha256sum -c --quiet debs.sha256", shell=True, cwd=b.bk).returncode == 0, out)
deb = os.path.join(b.bk, "debs", sorted(os.listdir(f"{b.bk}/debs"))[0])
good = open(deb).read()
open(deb, "w").write("damaged")
rc, out = b.run("20-install.sh", b.run_file, "--yes")
check("a damaged backup stops the install", rc != 0 and "damaged" in out and "apt-get remove" not in b.calls(), out)
open(deb, "w").write(good)
b.set_card("0x1005")
rc, out = b.run("20-install.sh", b.run_file, "--yes")
check("an unsupported card stops the install before anything is removed",
      rc != 0 and "does not support" in out and "apt-get remove" not in b.calls(), out)
b.set_card("0x1b82")

# --- install: nothing removed until it can work ---
rc, out = b.run("20-install.sh", b.run_file)
check("install refuses without --yes", rc != 0 and "--yes" in out and "apt-get remove" not in b.calls(), out)
rc, out = b.run("20-install.sh", b.run_file, "--yes", FAKE_BUILD_FAILS="1")
check("a module that does not build stops the install before anything is removed",
      rc != 0 and "apt-get remove" not in b.calls() and b.status("nvidia-driver") == "ii" and "before removing" in out, out)
rc, out = b.run("20-install.sh", b.run_file, "--yes", FAKE_EXTRA="1")
check("a removal that drags in another package stops the install", rc != 0 and "apt-get remove" not in b.calls(), out)

rc, out = b.run("20-install.sh", b.run_file, "--yes")
calls = b.calls()
installer = next((l for l in calls.splitlines() if l.startswith("run ")), "")
check("a good install finishes", rc == 0 and "INSTALL DONE" in out, out)
check("the installer gets both flags that Debian's cleanup package needs",
      "--no-check-for-alternate-installs" in installer and "--no-distro-scripts" in installer, installer)
check("the installer is silent, registered in DKMS, proprietary by default",
      all(x in installer for x in ("--silent", "--dkms", "--kernel-module-type=proprietary")), installer)
check("the nouveau blacklist is written before the packages are removed", "[nouveau-blacklist]" in calls, calls)
check("the old redirect rules are moved aside and kept", not os.path.exists(f"{b.root}/etc/modprobe.d/nvidia.conf")
      and os.path.exists(f"{b.bk}/moved/nvidia.conf"))

check("the dependencies that stay are kept from an autoremove", "apt-mark manual nvidia-support" in b.calls(), b.calls())

# --- verify ---
rc, out = b.run("30-verify.sh")
check("verify passes with the new driver", rc == 0 and "VERIFY OK" in out, out)
rc, out = b.run("30-verify.sh", FAKE_SMI=f"{NEW}\n{NEW}")
check("verify passes with two cards on the same driver", rc == 0, out)
rc, out = b.run("30-verify.sh", FAKE_SMI=OLD)
check("verify fails when another driver is loaded", rc != 0 and "VERIFY FAILED" in out, out)
egl = f"{b.root}/usr/lib/x86_64-linux-gnu/libEGL.so.1"
os.remove(egl)
rc, out = b.run("30-verify.sh")
check("verify fails when a GL or EGL library is gone", rc != 0 and "missing libEGL.so.1" in out, out)
open(egl, "w").close()

# --- the way back ---
shutil.copytree(b.d, b.d + "-failing", symlinks=True)
os.remove(f"{b.fake}/new-installed")
open(f"{b.fake}/calls", "w").close()
rc, out = b.run("90-rollback.sh")
calls = b.calls()
apt = next((l for l in calls.splitlines() if "--allow-downgrades" in l), "")
check("rollback finishes", rc == 0 and "ROLLBACK DONE" in out, out)
check("the packages are reinstalled with no package source (offline)",
      "Dir::Etc::sourcelist=/dev/null" in apt and "Dir::Etc::sourceparts=/dev/null" in apt, apt)
check("DKMS is limited to one kernel while reinstalling, and the limit is removed after",
      "[one-kernel]" in apt and not os.path.exists(f"{b.root}/etc/dkms/framework.conf.d/zz-nvidia-rollback.conf"), apt)
check("every initramfs is rebuilt after an install that rebuilt every one", "update-initramfs -u -k all" in calls, calls)
check("the moved configuration is back and ours is gone", os.path.exists(f"{b.root}/etc/modprobe.d/nvidia.conf")
      and not os.path.exists(f"{b.root}/etc/modprobe.d/nvidia-run-nouveau.conf"))
check("packages that were not manual are marked automatic again", "apt-mark auto libcuda1" in calls, calls)
check("a package that was manual stays manual (dpkg says name:amd64, apt-mark says name)", "libnvidia-ml1" not in
      "".join(l for l in calls.splitlines() if l.startswith("apt-mark auto")), calls)
check("and the kept dependencies go back to automatic", "apt-mark auto nvidia-support" in calls, calls)
check("the new driver is removed from DKMS", f"dkms remove nvidia/{NEW} --all" in calls, calls)
open(f"{b.fake}/calls", "w").close()
rc, out = b.run("90-rollback.sh")
rc, out = b.run("90-rollback.sh", FAKE_LONG_DKMS="1")
check("a long DKMS list does not make a good rollback look failed", rc == 0 and "ROLLBACK DONE" in out, out[-600:])
open(f"{b.fake}/new-installed", "w").close()
rc, out = b.run("30-verify.sh", NEW, FAKE_LONG_DKMS="1")
check("nor a good install look failed", rc == 0 and "VERIFY OK" in out, out[-600:])
os.remove(f"{b.fake}/new-installed")
open(f"{b.fake}/calls", "w").close()
rc, out = b.run("90-rollback.sh")
check("a second rollback is harmless and rebuilds only this kernel's initramfs",
      rc == 0 and "update-initramfs -u -k all" not in b.calls(), out + b.calls())
rc, out = b.run("90-rollback.sh", "--other-kernels")
check("--other-kernels builds for every kernel with headers",
      rc == 0 and "dkms autoinstall -k 6.0-old" in b.calls() and f"dkms autoinstall -k {KVER}" in b.calls(), out + b.calls())

# a rollback whose reinstall fails must say so, not claim the old driver is back
f = Box.__new__(Box)
f.d = b.d + "-failing"
f.fake, f.root, f.bin = (os.path.join(f.d, x) for x in ("fake", "root", "bin"))
f.run_file, f.bk = b.run_file, f"{f.root}/var/backups/nvidia-driver"
for n in os.listdir(f.bin):
    if n != "stub":
        os.remove(os.path.join(f.bin, n))
        os.symlink(os.path.join(f.bin, "stub"), os.path.join(f.bin, n))
rc, out = f.run("90-rollback.sh", FAKE_APT_FAILS="1")
check("a failed reinstall ends in an error, not in ROLLBACK DONE", rc != 0 and "ROLLBACK DONE" not in out and "NOT back" in out, out)
check("and still removes the DKMS limit", not os.path.exists(f"{f.root}/etc/dkms/framework.conf.d/zz-nvidia-rollback.conf"))
rc, out = f.run("90-rollback.sh", FAKE_NO_OLD_MODULE="1")
check("packages back but no module built ends in an error too", rc != 0 and "ROLLBACK DONE" not in out and "DKMS has no" in out, out)
f.close()
b.close()

# --- the distribution-package way ---
NEWER = "550.3.03-1~bpo13+1"   # same branch
NEXT = "560.3.03-1~bpo13+1"
g = Box()
rc, out = g.run("20-apt-update.sh", "trixie-backports", FAKE_NEWER=NEWER)
check("apt update: without --yes it shows the change and installs nothing",
      rc == 0 and f"550.1.01-2 -> {NEWER}" in out and "apt-get install -y" not in g.calls(), out)
rc, out = g.run("20-apt-update.sh", "--yes", FAKE_NEWER=NEWER)
check("apt update: refused without a backup", rc != 0 and "10-backup.sh first" in out and "apt-get install -y" not in g.calls(), out)
rc, out = g.run("20-apt-update.sh", "--yes")
check("apt update: nothing newer is said, not an error", rc == 0 and "Nothing newer" in out, out)
rc, out = g.run("20-apt-update.sh", "trixie-backports", FAKE_NEWER=NEWER, FAKE_ONLY_IN_SUITE="1")
check("apt update: the preview asks the named suite", rc == 0 and f"-> {NEWER}" in out, out)
g.run("10-backup.sh")
rc, out = g.run("20-apt-update.sh", "--yes", FAKE_NEWER=NEXT)
check("apt update: another driver branch is not taken unasked", rc != 0 and "another driver branch" in out and "apt-get install -y" not in g.calls(), out)
rc, out = g.run("20-apt-update.sh", "--yes", FAKE_NEWER=NEWER, FAKE_UPGRADES_OTHER="1")
check("apt update: refused when apt would upgrade a package that is not saved",
      rc != 0 and "does not save: nvidia-support" in out and "apt-get install -y" not in g.calls(), out)
kept = open(f"{g.fake}/db").read()
open(f"{g.fake}/db", "w").write(kept.replace("ii libnvidia-ml1:amd64 550.1.01-2", "ii libnvidia-ml1:amd64 550.1.01-3"))
rc, out = g.run("20-apt-update.sh", "--yes", FAKE_NEWER=NEWER)
check("apt update: a backup of other versions is not enough", rc != 0 and "10-backup.sh first" in out and "apt-get install -y" not in g.calls(), out)
open(f"{g.fake}/db", "w").write(kept)
deb = os.path.join(g.bk, "debs", sorted(os.listdir(f"{g.bk}/debs"))[0])
good = open(deb).read()
os.remove(deb)
rc, out = g.run("20-apt-update.sh", "--yes", FAKE_NEWER=NEWER)
check("apt update: a missing saved package stops it", rc != 0 and "missing or damaged" in out and "apt-get install -y" not in g.calls(), out)
open(deb, "w").write(good)
headers = f"{g.root}/lib/modules/{KVER}/build/include"
os.rmdir(headers)
rc, out = g.run("20-apt-update.sh", "--yes", FAKE_NEWER=NEWER)
check("apt update: refused without headers for this kernel", rc != 0 and "no headers" in out and "apt-get install -y" not in g.calls(), out)
os.mkdir(headers)
for var, said in (("FAKE_APT_REMOVES", "also remove: something-else"), ("FAKE_APT_KERNEL", "another kernel")):
    rc, out = g.run("20-apt-update.sh", "--yes", FAKE_NEWER=NEWER, **{var: "1"})
    check(f"apt update: refused when apt would {said}", rc != 0 and said in out and "apt-get install -y" not in g.calls(), out)
open(f"{g.root}/boot/vmlinuz-99.0", "w").close()
rc, out = g.run("20-apt-update.sh", "--yes", FAKE_NEWER=NEWER)
check("apt update: refused with a newer kernel waiting", rc != 0 and "restart first" in out and "apt-get install -y" not in g.calls(), out)
os.remove(f"{g.root}/boot/vmlinuz-99.0")
shutil.copytree(g.d, g.d + "-nomodule", symlinks=True)
open(f"{g.fake}/calls", "w").close()
rc, out = g.run("20-apt-update.sh", "trixie-backports", "--yes", FAKE_NEWER=NEWER)
calls = g.calls()
check("apt update: installs the whole stack from the suite",
      rc == 0 and "UPDATE DONE" in out and "apt-get install -y -t trixie-backports" in calls and "libcuda1:amd64" in calls, out + calls)
check("apt update: packages that were not manual stay automatic",
      "apt-mark auto libcuda1" in calls and "libnvidia-ml1" not in "".join(l for l in calls.splitlines() if l.startswith("apt-mark auto")), calls)
rc, out = g.run("30-verify.sh", FAKE_SMI="550.3.03")
check("verify finds a Debian module (DKMS calls it nvidia-current)", rc == 0 and "VERIFY OK" in out, out)
rc, out = g.run("90-rollback.sh", FAKE_STAYS_NEW="1")
check("rollback that leaves a package at the new version says so", rc != 0 and "not installed at 550.1.01-2" in out, out)
open(f"{g.fake}/calls", "w").close()
rc, out = g.run("90-rollback.sh")
check("rollback after an apt update reinstalls the saved packages", rc == 0 and "ROLLBACK DONE" in out and "--allow-downgrades" in g.calls(), out)
h = Box.__new__(Box)
h.d = g.d + "-nomodule"
h.fake, h.root, h.bin = (os.path.join(h.d, x) for x in ("fake", "root", "bin"))
h.bk = f"{h.root}/var/backups/nvidia-driver"
for n in os.listdir(h.bin):
    if n != "stub":
        os.remove(os.path.join(h.bin, n))
        os.symlink(os.path.join(h.bin, "stub"), os.path.join(h.bin, n))
rc, out = h.run("20-apt-update.sh", "--yes", FAKE_NEWER=NEWER, FAKE_NO_NEW_MODULE="1")
check("apt update: no module built says not to restart", rc != 0 and "do not restart" in out and "UPDATE DONE" not in out, out)
# the same broken state, run again: it must say so, and a new backup must not replace the good one
open(f"{h.fake}/db", "a").write(f"ii nvidia-kernel-dkms {NEWER}\n")
rc, out = h.run("20-apt-update.sh", FAKE_NO_NEW_MODULE="1")
check("apt update: run again after that, it does not call it nothing newer", rc != 0 and "do not restart" in out, out)
listed = open(f"{h.bk}/packages.txt").read()
rc, out = h.run("10-backup.sh", FAKE_NO_NEW_MODULE="1")
check("a backup does not replace the way back while the module is not built",
      rc != 0 and "that backup is the way back" in out and open(f"{h.bk}/packages.txt").read() == listed, out)
check("the refusal names the ways on, so it is not a circle",
      "linux-headers-" in out and "NVIDIA_REPLACE_BACKUP=1" in out, out)
rc, out = h.run("10-backup.sh", FAKE_NO_NEW_MODULE="1", NVIDIA_REPLACE_BACKUP="0")
check("only NVIDIA_REPLACE_BACKUP=1 replaces it", rc != 0 and open(f"{h.bk}/packages.txt").read() == listed, out)
rc, out = h.run("10-backup.sh", FAKE_NO_NEW_MODULE="1", NVIDIA_REPLACE_BACKUP="1")
check("replacing the backup on purpose works", rc == 0 and "BACKUP OK" in out and open(f"{h.bk}/packages.txt").read() != listed, out)
check("the replaced backup is kept aside with its packages",
      open(f"{h.bk}/previous/packages.txt").read() == listed and os.listdir(f"{h.bk}/previous/debs"), out)
h.close()
g.close()

# --- the skill points at what exists ---
skill = open(os.path.join(HERE, "SKILL_nvidia_driver.md"), encoding="utf-8").read()
docker = open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read()
for s in sorted(os.listdir(SCRIPTS)):
    if s != "common.sh":
        check(f"the skill names {s} and it is executable", s in skill and os.access(os.path.join(SCRIPTS, s), os.X_OK))
check("the image copies the skill and its scripts",
      "COPY SKILL_nvidia_driver.md /root/.hermes/skills/devops/nvidia-driver/SKILL.md" in docker
      and "COPY skill_scripts/nvidia-driver/ /root/.hermes/skills/devops/nvidia-driver/scripts/" in docker)
print(f"nvidia_driver_scripts_selftest: {len(fails)} failed" if fails else "nvidia_driver_scripts_selftest: all ok")
sys.exit(1 if fails else 0)
