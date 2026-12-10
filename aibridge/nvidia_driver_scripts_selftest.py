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
    if "-s" in a:
        for p in a[a.index("remove") + 1:]:
            print(f"Remv {p} [x]")
        if os.environ.get("FAKE_EXTRA"):
            print("Remv something-else [1]")
    elif a[0] == "download":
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
        back = {os.path.basename(x).split("_")[0] for x in a if x.endswith(".deb")}
        save([[("ii" if p in back else st), p, v] for st, p, v in db()])
    else:
        log()
elif name == "apt-mark":
    if a[0] == "showmanual":
        print("nvidia-driver")
    else:
        log()
elif name == "dkms":
    if a[0] == "status":
        if os.path.exists(F + "/new-installed"):
            print(f"nvidia/580.2.02, {os.uname().release}, x86_64: installed")
        print(f"nvidia-current/550.1.01, {os.uname().release}, x86_64: installed")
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
  --extract-only) mkdir -p "$3/kernel" "$3/kernel-open";;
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
        open(f"{self.root}/etc/modprobe.d/nvidia.conf", "w").write("install nvidia modprobe -i nvidia-current\n")
        stub = os.path.join(self.bin, "stub")
        open(stub, "w").write(STUB)
        os.chmod(stub, 0o755)
        for n in ("dpkg-query", "apt-get", "apt-mark", "dpkg", "dkms", "make", "gcc", "nvidia-smi", "fuser", "chown", "systemctl",
                  "rmmod", "modprobe", "depmod", "update-initramfs", "nvidia-uninstall"):
            os.symlink(stub, os.path.join(self.bin, n))
        # nvidia-driver and a library at the old version, a helper with its own version, and a leftover of a removed package
        self.set_db([("ii", "nvidia-driver", f"{OLD}-2"), ("ii", "libcuda1:amd64", f"{OLD}-2"),
                     ("ii", "nvidia-installer-cleanup", "2024+1"), ("rc", "libnvidia-gone", f"{OLD}-2")])
        open(f"{self.fake}/calls", "w").close()
        self.run_file = os.path.join(self.d, f"NVIDIA-Linux-x86_64-{NEW}.run")
        open(self.run_file, "w").write(RUN_FILE)
        self.bk = f"{self.root}/var/backups/nvidia-driver"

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
check("preflight passes on a good machine", rc == 0 and "PREFLIGHT OK" in out and "2 packages" in out, out)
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

# --- backup ---
rc, out = b.run("10-backup.sh")
listed = open(f"{b.bk}/packages.txt").read() if rc == 0 else ""
check("backup saves the installed packages of the old version only (not a removed one's leftover)",
      rc == 0 and "libcuda1:amd64" in listed and "nvidia-driver" in listed and "gone" not in listed and "cleanup" not in listed, out + listed)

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

# --- verify ---
rc, out = b.run("30-verify.sh")
check("verify passes with the new driver", rc == 0 and "VERIFY OK" in out, out)
rc, out = b.run("30-verify.sh", FAKE_SMI=OLD)
check("verify fails when another driver is loaded", rc != 0 and "VERIFY FAILED" in out, out)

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
check("packages that were not manual are marked automatic again", "apt-mark auto libcuda1:amd64" in calls, calls)
check("the new driver is removed from DKMS", f"dkms remove nvidia/{NEW} --all" in calls, calls)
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
f.close()
b.close()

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
