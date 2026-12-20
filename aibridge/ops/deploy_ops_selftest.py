#!/usr/bin/env python3
"""Offline test of ops/deploy_ops.sh (and of ops/redeploy_router.sh's copy) and the language packs: a throwaway repository, a "VM" that is a scratch HOME behind a fake ssh, a fake
systemctl, and a stub selftest runner. Checks that the packs reach the VM, that a language or a file removed from the repository is removed there
too (kept in the backup first), and that nothing else on the VM is touched. Run: python3 -I ops/deploy_ops_selftest.py"""
import re, atexit, glob, os, shutil, subprocess, sys, tarfile, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
AIB = os.path.dirname(HERE)
TMP = tempfile.mkdtemp(prefix="deploy-ops-")
atexit.register(shutil.rmtree, TMP, True)
REPO, VM, BIN = (os.path.join(TMP, n) for n in ("repo", "vm", "bin"))
SITE = os.path.join(VM, "aibridge")
FAILS = []


def check(name, cond, info=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  [{info}]"))
    if not cond:
        FAILS.append(name)


def write(root, rel, text="x\n", mode=0o644):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, mode)


# the fake "ssh HOST command": the command runs here, with the scratch VM as its HOME
write(BIN, "ssh", f'#!/bin/sh\nshift\ncd "{VM}" && HOME="{VM}" exec bash -c "$1"\n', 0o755)
write(BIN, "systemctl", "#!/bin/sh\nexit 0\n", 0o755)
ENV = {"PATH": BIN + os.pathsep + os.environ["PATH"], "HOME": TMP, "AIBRIDGE_HOST": "fake@vm",
       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}

write(REPO, "ops/run_selftests.sh", "#!/bin/sh\nexit 0\n", 0o755)
shutil.copy(os.path.join(HERE, "deploy_ops.sh"), os.path.join(REPO, "ops", "deploy_ops.sh"))
shutil.copy(os.path.join(AIB, "aibridge_lang.py"), REPO)
shutil.copytree(os.path.join(AIB, "locales"), os.path.join(REPO, "locales"))
write(REPO, "workers/safefs.py", "# module\n")
write(REPO, "workers/worker.py", "# not for the VM\n")
for g in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "tree"]):
    subprocess.run(["git", "-C", REPO, *g], check=True, capture_output=True, env=ENV)

OLD = ("locales/xx/pack.json", "locales/es/zz_old.json")
write(SITE, OLD[0], '{"code": "xx", "name": "Gone", "plural": "one-other"}\n')
write(SITE, OLD[1], '{"notice|ready": "OLD"}\n')
PRIVATE = ("ops/gateways.json", "ops/wake/stacks.json", "stacks/someone/.env", "ops/removed_from_the_repo.py")   # not language files: never removed
for rel in PRIVATE:
    write(SITE, rel)


def deploy(*args, extra=None):
    return subprocess.run(["bash", os.path.join(REPO, "ops", "deploy_ops.sh"), *args], env=dict(ENV, **(extra or {})), capture_output=True, text=True, timeout=120)


def there(rel):
    return os.path.exists(os.path.join(SITE, rel))


r = deploy()
check("the dry run lists the old language files and changes nothing", r.returncode == 0 and all(f"  {p}" in r.stdout for p in OLD)
      and "no longer has: 2" in r.stdout and all(there(p) for p in OLD) and not there("aibridge_lang.py"), (r.stdout[-900:], r.stderr[-400:]))
r = deploy("--apply")
check("--apply copies the module and the packs", r.returncode == 0 and there("aibridge_lang.py") and there("locales/es/pack.json"), (r.stdout[-900:], r.stderr[-600:]))
check("--apply copies the module ops/ reads .env through, and nothing else of workers/", there("workers/safefs.py") and not there("workers/worker.py"), r.stdout[-900:])
check("--apply removes the language and the file the repository no longer has", not any(there(p) for p in OLD) and not there("locales/xx"), [p for p in OLD if there(p)])
check("nothing else on the VM is removed", all(there(p) for p in PRIVATE), [p for p in PRIVATE if not there(p)])
kept = []
for path in glob.glob(os.path.join(VM, "backups", "keep", "*.tar.gz")):
    with tarfile.open(path) as tf:
        kept += tf.getnames()
check("the removed files are in the backup taken before", all(p in kept for p in OLD), kept[:10])
p = subprocess.run([sys.executable, "-I", "-B", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import aibridge_lang as L; "
                    "print(L.root() == sys.argv[1] + '/locales', 'xx' in L.available(), L.catalog('es').get('notice|ready') != 'OLD')", SITE],
                   capture_output=True, text=True, env={"PATH": os.environ["PATH"]})
check("on the VM the language set is the repository's, and no old words are left", p.stdout.split() == ["True", "False", "True"], (p.stdout, p.stderr[-300:]))
r = deploy("--apply")
check("a second run has nothing to remove", r.returncode == 0 and "no longer has" not in r.stdout, r.stdout[-500:])
# The operator's shell is usually not in the C locale. The two lists are sorted in C order, and `comm` must read them in the same order:
# in en_US (where "ZZ_OLD.md" sorts after the lowercase folders, not before them) one extra file on the VM made it report files that are in
# the checkout as old, and --apply removed them.
if re.search(r"(?im)^en_US\.utf-?8$", subprocess.run(["locale", "-a"], capture_output=True, text=True).stdout):
    write(SITE, "locales/ZZ_OLD.md", "old\n")
    r = deploy(extra={"LC_ALL": "en_US.UTF-8"})
    check("in a non-C locale only the file the repository no longer has is listed", r.returncode == 0 and "no longer has: 1\n" in r.stdout
          and "  locales/ZZ_OLD.md\n" in r.stdout, r.stdout[-900:])
    os.remove(os.path.join(SITE, "locales", "ZZ_OLD.md"))
else:
    print("note: no en_US.UTF-8 locale on this machine: the sort order check is skipped")
# a language folder of the operator's own, in the checkout but not committed: still in the repository's folder, so not removed on the VM
for root in (REPO, SITE):
    write(root, "locales/zz/pack.json", '{"code": "zz", "name": "Own", "plural": "one-other"}\n')
r = deploy("--apply")
check("a pack that is in the checkout but not committed is not removed", r.returncode == 0 and there("locales/zz/pack.json"), r.stdout[-500:])
shutil.rmtree(os.path.join(REPO, "locales", "zz"))

# ---- ops/redeploy_router.sh, up to the copy of the files: a copy that fails leaves the packs on the Docker host, a good one drops the old ones
shutil.copy(os.path.join(HERE, "redeploy_router.sh"), os.path.join(REPO, "ops", "redeploy_router.sh"))
write(REPO, "ops/lib/pipeline_env.sh", "pipeline_env() { :; }\n")
write(REPO, "Dockerfile.hermes-agent", "COPY aibridge_lang.py /x/aibridge_lang.py\nCOPY locales/ /x/locales/\n")
# the fake "scp [-r] SOURCE... HOST:DIR": a copy into the scratch VM; with SCP_FAILS set it fails before writing (a full disk, a lost link)
write(BIN, "scp", f'''#!/bin/bash
[ -z "${{SCP_FAILS:-}}" ] || {{ echo "scp: no space left on device" >&2; exit 1; }}
[ "$1" = -r ] && shift
dest="{VM}/${{!##*:}}"
for s in "${{@:1:$#-1}}"; do [ -e "$s" ] && cp -R "${{s%/}}" "$dest" 2>/dev/null; done
exit 0
''', 0o755)
write(BIN, "docker", "#!/bin/sh\nexit 1\n", 0o755)   # the script stops at the first docker step, after the copies


def redeploy(**extra):
    return subprocess.run(["bash", os.path.join(REPO, "ops", "redeploy_router.sh"), "demo"], env=dict(ENV, BUILD_DIR=TMP, **extra),
                          capture_output=True, text=True, timeout=120)


write(SITE, OLD[0], '{"code": "xx", "name": "Gone", "plural": "one-other"}\n')
r = redeploy(SCP_FAILS="1")
check("redeploy_router.sh: a failed copy leaves the packs that were on the Docker host",
      r.returncode != 0 and there("locales/es/pack.json") and there("locales/en/pack.json") and there(OLD[0]), (r.returncode, (r.stdout + r.stderr)[-600:]))
r = redeploy()
check("redeploy_router.sh: after a good copy the language the repository no longer has is gone, the others stay",
      not there(OLD[0]) and not there("locales/xx") and there("locales/es/pack.json") and there("locales/en/pack.json"), (r.returncode, (r.stdout + r.stderr)[-600:]))

print("deploy_ops_selftest: " + ("all ok" if not FAILS else "FAILED: " + ", ".join(FAILS)))
sys.exit(1 if FAILS else 0)
