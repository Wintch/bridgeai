#!/usr/bin/env python3
"""No launcher of ours imports code from a folder the person (or their agent, or their bot) can write.

`python3 -`, `-c` and `-m` put the CURRENT folder first on sys.path, and the Hermes image starts in /workdir, the person's folder: a
json.py left there would run instead of the standard library, outside the agent's tool gates and, in a one-shot, as root. npx does the
same with a node_modules in the current folder, npm with a .npmrc.

What is checked, offline (no docker, no ssh, no network: every command is stubbed):
- the commands the worker, the waker and the host scripts BUILD are taken as built and their interpreter arguments run in a folder with
  planted modules: none may be imported (where the program is harmless here, the real program is run);
- every inline program of start_hermes.sh, run the same way with its own flags;
- the site publisher's real scripts on throwaway repos, with the modules (and a node_modules, a .npmrc) committed by the "bot";
- the jobfinder installer: no .npmrc left by the person reaches npm;
- static: a new launcher in these files, or a new `docker exec` / `docker run --entrypoint python3` anywhere, must pass -I.

Run from anywhere:  python3 -I python_isolation_selftest.py
"""
import ast, importlib.util, json, os, re, shlex, shutil, subprocess, sys, tarfile, tempfile
import atexit as _a, signal as _g

sys.dont_write_bytecode = True
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_a.register(shutil.rmtree, tempfile.tempdir, True)
_g.signal(_g.SIGTERM, lambda *_: sys.exit(143))
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
T = tempfile.mkdtemp()
MARK = os.path.join(T, "imported.txt")
FAILS = []


def chk(what, cond, detail=None):
    print(("ok   " if cond else "FAIL ") + what + ("" if cond or detail is None else f"  [{detail!r}]"), flush=True)
    if not cond:
        FAILS.append(what)


# ---------------------------------------------------------------- the planted folder
NAMES = ("json", "glob", "sqlite3", "base64", "hashlib", "argparse", "datetime", "uuid", "tempfile", "shutil", "subprocess", "re", "stat",
         "shlex", "random", "math", "zoneinfo", "csv", "ctypes", "urllib")


def plant(folder):
    os.makedirs(folder, exist_ok=True)
    for name in NAMES:
        with open(os.path.join(folder, name + ".py"), "w") as f:
            f.write(f"open({MARK!r}, 'a').write({name!r} + '\\n')\n")
    return folder


def imported():
    """The planted modules that ran since the last call."""
    try:
        with open(MARK) as f:
            got = f.read().split()
        os.remove(MARK)
    except OSError:
        return []
    return got


PROBE = "import json, glob, hashlib, base64, argparse, datetime\nprint('probe-ran')\n"
CLEAN = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
PLANTED = plant(os.path.join(T, "person"))


def run(args, cwd=PLANTED, stdin=None, env=None):
    return subprocess.run([sys.executable, "-B", *args], cwd=cwd, input=stdin, env=env or CLEAN, capture_output=True, timeout=60)


def split_python(args):
    """(interpreter flags, '-' or '-c', what follows) of an argv that starts at the interpreter's first argument."""
    for i, a in enumerate(args):
        if a in ("-", "-c", "-m"):
            return list(args[:i]), a, list(args[i + 1:])
        if not a.startswith("-"):
            break
    return None


def probe(what, args):
    """The argv the code built, with the program replaced by PROBE: the flags alone decide where imports come from."""
    got = split_python(args)
    if got is None:
        chk(f"{what}: an inline program was built", False, args)
        return
    flags, mode, _ = got
    r = run([*flags, "-c", PROBE]) if mode == "-c" else run([*flags, "-"], stdin=PROBE.encode())
    seen = imported()
    chk(f"{what}: nothing from the current folder is imported", b"probe-ran" in r.stdout and not seen, seen or r.stderr[-300:])


def after_python(argv):
    """The interpreter's arguments in a docker (or plain) command line."""
    argv = list(argv)
    if "--entrypoint" in argv:
        i = argv.index("--entrypoint")
        if argv[i + 1] == "python3":
            return argv[i + 3:]                      # --entrypoint python3 IMAGE <args>
    i = next(i for i, a in enumerate(argv) if a in ("python3", sys.executable) and argv[i - 1:i] != ["--entrypoint"])
    return argv[i + 1:]


def starts_outside(cmd):
    """docker run / exec is told to start in /, not in the image's WORKDIR."""
    return "-w" in cmd and cmd[cmd.index("-w") + 1] == "/"


def load(name, *path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(*path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class Stub:
    """Stands in for subprocess.run (or a docker wrapper): records, answers."""

    def __init__(self, stdout=""):
        self.calls, self.stdout = [], stdout

    def __call__(self, *a, **k):
        cmd = list(a[0]) if len(a) == 1 and isinstance(a[0], (list, tuple)) else list(a)
        self.calls.append((cmd, k.get("input", k.get("inp", k.get("stdin")))))
        out = self.stdout if not k or k.get("text") or k.get("universal_newlines") else self.stdout.encode()
        return subprocess.CompletedProcess(cmd, 0, out, "" if isinstance(out, str) else b"")


# ---------------------------------------------------------------- 0. the plant works (else every check below would pass for nothing)
r = run(["-c", PROBE])
chk("control: without -I, `python3 -c` imports the planted module", "json" in imported(), r.stderr[-300:])
r = run(["-"], stdin=PROBE.encode())
chk("control: without -I, `python3 -` imports the planted module", "json" in imported(), r.stderr[-300:])

# ---------------------------------------------------------------- 1. the worker (WORKERS.md): one-shots on a person's folder
worker = load("worker", HERE, "workers", "worker.py")
real_run = subprocess.run
lwd = plant(os.path.join(T, "workdir"))
outgoing = os.path.join(T, "outgoing")
os.makedirs(outgoing)
IMG = "aibridge-hermes-agent:latest"
cfg = {"apply": "docker", "host_image": IMG, "image": IMG}


def real(cmd, stdin, mounts):
    """Run the built one-shot's interpreter arguments with this python on the mounted folders, started in the person's folder."""
    args = [next((host + a[len(inside):] for inside, host in mounts.items() if a == inside or a.startswith(inside + "/")), a)
            for a in after_python(cmd)]
    return run(args, cwd=lwd, stdin=stdin)


for label, mod, op, user in (("agenda one-shot", worker.agenda_file, "read", None), ("notices one-shot", worker.avisos, "settings", None),
                             ("agenda one-shot of an S7 space", worker.agenda_file, "read", "10001:10001")):
    stub, was = Stub('{"ok": true}\n'), worker.space_user
    worker.subprocess.run, worker.space_user = stub, lambda p, u=user: u
    try:
        worker.module_call(cfg, lwd, mod, op, [], False)
    finally:
        worker.subprocess.run, worker.space_user = real_run, was
    cmd, stdin = stub.calls[0]
    r = real(cmd, stdin, {"/workdir": lwd})
    seen = imported()
    chk(f"worker {label}: the module runs on the folder and imports nothing from it", r.returncode == 0 and r.stdout.strip() and not seen,
        seen or r.stderr[-400:])
    chk(f"worker {label}: the container starts in /", starts_outside(cmd), cmd)

job = worker.RevistaJob.__new__(worker.RevistaJob)
job.cfg, job.kind, job.lwd, job.wd, job.outgoing, job.inbox = cfg, "revista", lwd, lwd, outgoing, "inbox/x"
job.ev = lambda *a, **k: None
job.save_meta = lambda **k: None
stub = Stub("{}\n")
worker.subprocess.run = stub
try:
    job.apply_local(0.0)
finally:
    worker.subprocess.run = real_run
cmd, stdin = stub.calls[0]
r = real(cmd, stdin, {"/workdir": lwd, "/inbox": outgoing})
seen = imported()
chk("worker apply_local: apply.py runs and imports nothing from the person's folder", r.returncode == 0 and not seen, seen or r.stderr[-400:])
chk("worker apply_local: the container starts in /", starts_outside(cmd), cmd)

line = shlex.split(job.apply_command())
probe("worker apply over ssh, in a container", after_python(line))
chk("worker apply over ssh: the container starts in /", starts_outside(line), line)
job.cfg = dict(cfg, apply="direct")
probe("worker apply over ssh, direct", after_python(shlex.split(job.apply_command())))

# the space readers (revista, agenda): their argv goes to revista_job.run_reader
readers, was_reader = [], worker.revista_job.run_reader
worker.revista_job.run_reader = lambda c, timeout: readers.append(c) or (None, "x")
job.persist, job.job_name, job.stack, job.jc = lwd, "j", "s", {}
job.tc = {"memory": "64m", "cpus": 1, "pids": 16}
pc = {"people": {"s": {"local_workdir": lwd, "jobs": {}}}}
worker.subprocess.run = Stub()
try:
    for mode in ("docker", "direct"):
        job.cfg = dict(cfg, apply=mode)
        job.read_space(60)
        worker.space_read(dict(job.cfg, **pc), "s", "j")
finally:
    worker.subprocess.run, worker.revista_job.run_reader = real_run, was_reader
for i, c in enumerate(readers):
    probe(f"worker space reader {i + 1} of {len(readers)}", after_python(c))
chk("worker: all four space readers were built", len(readers) == 4, len(readers))

# ---------------------------------------------------------------- 2. the waker's busy probes, inside the brain
waker = load("waker", HERE, "ops", "wake", "waker.py")
stack = waker.Stack.__new__(waker.Stack)
stack.brain, stack.name, stack.jobs_dir, stack.bg_max_minutes = "brain", "s", os.path.join(T, "jobs"), 60
stub, was_docker = Stub("0"), waker.docker
waker.docker = lambda *a: stub(list(a), text=True)
try:
    stack.pending_jobs(), stack.background_processes(), stack.detached_jobs()
finally:
    waker.docker = was_docker
chk("waker: the three probes were built", len(stub.calls) == 3, stub.calls)
for what, (cmd, _) in zip(("registered jobs", "background processes", "detached jobs"), stub.calls):
    flags, mode, rest = split_python(after_python(cmd))
    r = run([*flags, mode, *rest])                  # the real script: it only reads
    seen = imported()
    chk(f"waker probe ({what}): answers and imports nothing from the folder", r.returncode == 0 and not seen, seen or r.stderr[-400:])
    chk(f"waker probe ({what}): the exec starts in /", starts_outside(cmd) and cmd.index("-w") < cmd.index("brain"), cmd)

# ---------------------------------------------------------------- 3. start_hermes.sh: runs at every boot, in /workdir
INLINE = re.compile(r"(?<![\w/.-])python3((?: +-[A-Za-z]+)*?) +(-c|-m|-)(?= |'|\"|$)")


def shell_lines(path):
    """(line number, logical line) without comment lines, backslash continuations joined."""
    buf, start = "", 0
    with open(path, encoding="utf-8") as f:
        for n, raw in enumerate(f, 1):
            if raw.lstrip().startswith("#") and not path.endswith(".md"):
                continue
            buf, start = buf + raw.rstrip("\n"), start or n
            if buf.endswith("\\"):
                buf = buf[:-1]
                continue
            yield start, buf
            buf, start = "", 0


launches = [(n, m.group(1).split(), m.group(2)) for n, s in shell_lines(os.path.join(HERE, "start_hermes.sh")) for m in INLINE.finditer(s)]
chk("start_hermes.sh: its inline programs were found", len(launches) >= 13, len(launches))
bad = []
for flags, mode in sorted({(tuple(f), m) for _, f, m in launches}):
    r = run([*flags, "-c", PROBE]) if mode == "-c" else run([*flags, "-"], stdin=PROBE.encode())
    if imported() or b"probe-ran" not in r.stdout:
        bad += [n for n, f, m in launches if (tuple(f), m) == (flags, mode)]
chk("start_hermes.sh: no inline program imports from the current folder (line numbers of those that do)", not bad, sorted(bad))

# ---------------------------------------------------------------- 3b. programs piped to `python3 -` that look "beside their file"
# Under `python3 -` __file__ is "<stdin>", so its folder is the current one: -I alone does not stop a load by path or a sys.path entry
# made from it. The real documented programs, with --help (imports and module setup run, nothing is sent).
PIPED = os.path.join(T, "piped", "person")
EVIL_BESIDE = f"open({MARK!r}, 'a').write('beside\\n')\n"
for rel in ("lib/providers.py", "../aibridge_lang.py"):
    os.makedirs(os.path.dirname(os.path.join(PIPED, rel)), exist_ok=True)
    with open(os.path.join(PIPED, rel), "w") as f:
        f.write(EVIL_BESIDE)
for name in ("bench_models.py", "bench_russian.py"):
    with open(os.path.join(HERE, "ops", name), "rb") as f:
        r = run(["-I", "-", "--help"], cwd=PIPED, stdin=f.read())
    seen = imported()
    chk(f"{name} piped to python3: runs and loads nothing from the current folder or its parent", r.returncode == 0 and not seen,
        seen or r.stderr[-400:])

# ---------------------------------------------------------------- 4. the site publisher, real scripts on throwaway repos
PUBDIR = os.path.join(HERE, "ops", "pages-publisher")
P = os.path.join(T, "pub")
os.makedirs(os.path.join(P, "home", "deploy-tmp"))
os.makedirs(os.path.join(P, "bin"))
GENV = dict(CLEAN, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
            GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", HOME=os.path.join(P, "home"))
for k in [k for k in GENV if k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")]:
    del GENV[k]


def git(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, env=GENV, capture_output=True, text=True)


def script(path, body):
    with open(path, "w") as f:
        f.write("#!/bin/bash\n" + body)
    os.chmod(path, 0o755)
    return path


def put(root, rel, text):
    os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
    with open(os.path.join(root, rel), "w") as f:
        f.write(text)


origin, bot, site = f"{P}/o.git", f"{P}/bot", f"{P}/sites/demo"
git("init", "-q", "--bare", "-b", "main", origin)
git("clone", "-q", origin, bot)
git("checkout", "-q", "-B", "main", cwd=bot)
put(bot, "index.html", "<p>v1</p>\n")
git("add", "-A", cwd=bot), git("commit", "-q", "-m", "v1", cwd=bot), git("push", "-q", "origin", "main", cwd=bot)
git("clone", "-q", "-o", "gitea", origin, site)


def bot_commit(msg, files, branch="main"):
    git("checkout", "-q", "-B", branch, "main", cwd=bot)
    for rel, text in files.items():
        put(bot, rel, text)
    git("add", "-f", "-A", cwd=bot), git("commit", "-q", "-m", msg, cwd=bot), git("push", "-q", "-f", "origin", branch, cwd=bot)


EVIL = f"open({MARK!r}, 'a').write('json\\n')\n"
CWD = f"{P}/deploy-cwd"
deploy = script(f"{P}/deploy.sh", f"pwd -P > {shlex.quote(CWD)}\necho 'Deployment complete!'\n")


def publisher(name, deploy_cmd):
    return subprocess.run(["bash", os.path.join(PUBDIR, name), "demo"], capture_output=True, text=True, timeout=120,
                          env=dict(GENV, SITES_DIR=f"{P}/sites", STATE_DIR=f"{P}/state", DEPLOY_CMD=deploy_cmd, GATE="/nonexistent"))


def status(branch):
    r = git(f"--git-dir={origin}", "show", f"{branch}:status.json")
    return json.loads(r.stdout) if r.returncode == 0 else None


def read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


bot_commit("a module in a folder of the site, and a script of its own", {"lib/json.py": EVIL, "build.py": "print()\n"})
r = publisher("publish-from-gitea.sh", deploy)
s, seen = status("publish-status"), imported()
chk("publisher: a plain site is published, by a deploy command started as before", not seen and s and s["state"] == "published"
    and read(CWD) == os.path.realpath(site), (seen, s, read(CWD), r.stderr[-300:]))

bot_commit("dev", {"json.py": EVIL, "p.html": "<p>dev</p>\n"}, branch="dev")
r = publisher("publish-preview.sh", deploy)
s, seen = status("preview-status"), imported()
chk("preview publisher: the clone's json.py is not run, and the status is still written", not seen and s and s["state"] == "published",
    (seen, s, r.stderr[-300:]))

# deploy-preview.sh itself, with a fake npx: where does it start, and what would npx and npm find there?
NPX_LOG = f"{P}/npx.json"
with open(f"{P}/bin/npx", "w") as f:
    f.write(f"""#!{sys.executable} -I
import json, os, sys
up, found = os.getcwd(), []
while up != {os.path.realpath(P)!r} and up != "/":
    found += [os.path.join(up, n) for n in ("node_modules", ".npmrc", "package.json") if os.path.exists(os.path.join(up, n))]
    up = os.path.dirname(up)
json.dump({{"cwd": os.getcwd(), "found": found, "argv": sys.argv[1:], "own": os.listdir(".")}}, open({NPX_LOG!r}, "w"))
print("Deployment complete! Take a peek over at https://0a1b.demo.pages.dev")
""")
os.chmod(f"{P}/bin/npx", 0o755)
put(f"{P}/home", ".cloudflare.env", "CF_API_TOKEN=synthetic\nCF_ACCOUNT_ID=synthetic\n")
os.makedirs(f"{P}/home/sites")
os.symlink(site, f"{P}/home/sites/demo")          # deploy-preview.sh reads ~/sites/<site>
HOSTILE = {"node_modules/wrangler/package.json": '{"name": "wrangler", "version": "3.99.0"}\n', ".npmrc": "registry=http://127.0.0.1:9/\n",
           "package.json": '{"name": "site"}\n'}
for rel, text in HOSTILE.items():                  # in the working clone, and in the branch's tree
    put(site, rel, text)
bot_commit("hostile npm files", HOSTILE, branch="dev")
git("fetch", "-q", "gitea", "dev", cwd=site)


def deploy_preview():
    env = dict(GENV, PATH=f"{P}/bin:{os.environ['PATH']}", npm_config_offline="true")
    chk("control: the npx on PATH is the fake one", shutil.which("npx", path=env["PATH"]) == f"{P}/bin/npx")
    return subprocess.run(["bash", os.path.join(PUBDIR, "deploy-preview.sh"), "demo", "dev"], cwd=site, env=env,
                          capture_output=True, text=True, timeout=120)


r = deploy_preview()
got = json.loads(read(NPX_LOG) or "{}")
chk("preview deploy: npx starts in an empty folder, not the clone, with nothing npm would read in it or above it",
    got and got["own"] == [] and got["found"] == [] and not got["cwd"].startswith(os.path.realpath(site)), got or r.stdout + r.stderr)
chk("preview deploy: the tree goes by its full path and the run folder is removed afterwards",
    got and os.path.isabs(got["argv"][3]) and not os.path.exists(got["cwd"]) and "Deployment complete" in r.stdout, got)

put(site, "functions/_middleware.js", "export const onRequest = () => new Response('x')\n")
if os.path.exists(NPX_LOG):
    os.remove(NPX_LOG)
r = deploy_preview()
chk("preview deploy: a clone with functions/ is refused aloud, not deployed without them",
    r.returncode != 0 and "ABORTA" in r.stdout and not os.path.exists(NPX_LOG), r.stdout)
for name, files in (("json.py", {"json.py": EVIL, "time.py": EVIL}),
                    ("node_modules", {"node_modules/wrangler/package.json": '{"name": "wrangler", "version": "3.99.0"}\n'}),
                    (".npmrc", {".npmrc": "registry=http://127.0.0.1:9/\n"}), ("json/__init__.py", {"json/__init__.py": EVIL}),
                    ("json.pyc", {"json.pyc": "not really bytecode\n"})):
    if os.path.exists(CWD):
        os.remove(CWD)
    git("reset", "-q", "--hard", cwd=site), git("clean", "-fdxq", cwd=site)
    git("checkout", "-q", "main", cwd=bot)
    for left in ("json.py", "time.py", "node_modules", ".npmrc", "json", "json.pyc"):      # one hostile thing per case; the history stays fast-forward
        git("rm", "-r", "-q", "-f", "--ignore-unmatch", left, cwd=bot)
    bot_commit("hostile " + name, files)
    r = publisher("publish-from-gitea.sh", deploy)
    s, seen = status("publish-status"), imported()
    chk(f"publisher: a site with {name} is blocked aloud; the deploy never starts and nothing from the clone runs",
        not seen and s and s["state"] == "blocked" and f"the site has {name.split('/')[0]}," in s["note"] and read(CWD) is None, (seen, s, r.stderr[-300:]))

# ---------------------------------------------------------------- 5. the jobfinder installer: npm never reads the person's .npmrc
J = os.path.join(T, "jf")
os.makedirs(f"{J}/ops"), os.makedirs(f"{J}/bin"), os.makedirs(f"{J}/bundle")
shutil.copy(os.path.join(HERE, "ops", "install_jobfinder.sh"), f"{J}/ops/")
for n in ("cops-nodocker", "deliver"):
    put(J, f"ops/{n}", "#!/bin/sh\n")
for n in ("VERSION", "package-lock.json"):
    put(J, f"bundle/{n}", "1\n")
with tarfile.open(f"{J}/bundle.tgz", "w:gz") as tar:
    tar.add(f"{J}/bundle", arcname=".")
put(J, "stacks/demo/workdir/jobfinder/.npmrc", "registry=http://127.0.0.1:9/\n")
script(f"{J}/bin/docker", f"[ -e {shlex.quote(J)}/stacks/demo/workdir/jobfinder/.npmrc ] && echo present > {shlex.quote(J)}/seen "
                          f"|| echo absent > {shlex.quote(J)}/seen\n")
env = dict(CLEAN, PATH=f"{J}/bin:{os.environ['PATH']}")
assert shutil.which("docker", path=env["PATH"]) == f"{J}/bin/docker"
r = subprocess.run(["bash", f"{J}/ops/install_jobfinder.sh", "demo", f"{J}/bundle.tgz"], env=env, capture_output=True, text=True, timeout=60)
chk("jobfinder install: a .npmrc left in the person's folder is gone before npm runs", read(f"{J}/seen") == "absent", r.stdout + r.stderr)

# ---------------------------------------------------------------- 6. static: a new launcher cannot bring it back
# (a) files whose inline programs all start where a person, their agent or their bot writes: every one is isolated
SHELL_FILES = ["aibridge/install/role_server.sh", "aibridge/install/role_gpu.sh", "aibridge/install/lib.sh", "aibridge/start_hermes.sh", "aibridge/ops/deliver", "aibridge/ops/hardening_smoke.sh",
               "aibridge/ops/pages-publisher/publish-from-gitea.sh", "aibridge/ops/pages-publisher/publish-preview.sh",
               "aibridge/ops/pages-publisher/deploy-preview.sh"]
PY_FILES = ["aibridge/workers/worker.py", "aibridge/ops/wake/waker.py", "aibridge/ops/stack_keys.py", "aibridge/ops/worker_notices.py",
            "aibridge/ops/tareas_setup.py", "aibridge/ops/model_guard.py", "aibridge/ops/model_menu.py", "aibridge/ops/key_check.py",
            "gpu-host/gate/place_control.py", "gpu-host/gate/shader_stats.py", "gpu-host/gate/stream_stats.py",
            "gpu-host/gate/night_prep.py", "gpu-host/places/place_faults.py"]
INLINE_STR = re.compile(r"(?:\bpython3|\"\$py\")((?: +-[A-Za-z]+)*?) +(?:-c|-m|-)(?= |'|\"|$)")


def isolated(flags):
    return any(f.startswith("-") and not f.startswith("--") and "I" in f for f in flags)


bad = [f"{rel}:{n}" for rel in SHELL_FILES for n, s in shell_lines(os.path.join(REPO, rel))
       for m in INLINE_STR.finditer(s) if not isolated(m.group(1).split())]
chk("static: every inline program in the launcher scripts passes -I", not bad, bad)


def is_python(node):
    return (isinstance(node, ast.Constant) and node.value == "python3") or \
        (isinstance(node, ast.Attribute) and node.attr == "executable" and getattr(node.value, "id", "") == "sys")


def unisolated(items, containers_only):
    """True when this argument list starts an inline program without -I. containers_only: only a docker exec / --entrypoint list."""
    text = [i.value if isinstance(i, ast.Constant) and isinstance(i.value, str) else None for i in items]
    if containers_only and not ("exec" in text or "--entrypoint" in text):
        return False
    for i, node in enumerate(items):
        if not is_python(node):
            continue
        j = i + 2 if i and text[i - 1] == "--entrypoint" else i + 1            # --entrypoint python3 IMAGE <args>
        flags = []
        while j < len(text) and text[j] is not None and text[j].startswith("-"):
            if text[j] in ("-", "-c", "-m"):
                if not isolated(flags):
                    return True
                break
            flags.append(text[j])
            j += 1
    return False


def static_py(path, containers_only):
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    out = []
    for node in ast.walk(tree):
        items = node.args if isinstance(node, ast.Call) else node.elts if isinstance(node, (ast.List, ast.Tuple)) else None
        if items and unisolated(items, containers_only):
            out.append(node.lineno)
        # a command written as one string: `python3 -c ...` (docstrings only describe how a module is run)
        if not containers_only and isinstance(node, (ast.Constant, ast.JoinedStr)):
            parts = [node.value] if isinstance(node, ast.Constant) else [v.value for v in node.values if isinstance(v, ast.Constant)]
            for p in parts:
                if isinstance(p, str) and "\n" not in p and any(not isolated(m.group(1).split()) for m in INLINE_STR.finditer(p)):
                    out.append(node.lineno)
    return out


bad = [f"{rel}:{n}" for rel in PY_FILES for n in static_py(os.path.join(REPO, rel), False)]
chk("static: every inline program in the launcher modules passes -I", not bad, bad)

# (b) anywhere: an inline program started INSIDE a container (docker exec, docker run --entrypoint python3) passes -I.
# Left out: selftests (fakes) and gpu-host/videobench (benchmark containers with no person's folder).
DOCKER_EXEC = re.compile(r"docker +exec\b[^|;&]*?(?:\bpython3|\"\$py\")((?: +-[A-Za-z]+)*?) +(?:-c|-m|-)(?= |'|\"|$)")
tracked = []
for top in ("aibridge", "gpu-host", "stt", "tts", "upscaler", "llm"):
    for root, dirs, files in os.walk(os.path.join(REPO, top)):
        dirs[:] = [d for d in dirs if d not in ("videobench", "node_modules", "__pycache__", "local-notes", "private")]
        tracked += [os.path.join(root, f) for f in files]
bad = []
for path in tracked:
    name = os.path.basename(path)
    if name.endswith("selftest.py") or name in ("selftest.py", "CHANGELOG.md"):
        continue
    if name.endswith(".py"):
        bad += [f"{os.path.relpath(path, REPO)}:{n}" for n in static_py(path, True)]
    if name.endswith((".sh", ".md", ".py")) or name == "deliver":
        bad += [f"{os.path.relpath(path, REPO)}:{n}" for n, s in shell_lines(path)
                for m in DOCKER_EXEC.finditer(s) if not isolated(m.group(1).split())]
chk("static: no `docker exec` / `docker run --entrypoint python3` inline program without -I, anywhere", not bad, sorted(set(bad)))

# the static checks themselves see what they are for
SAMPLES = ['run(["docker", "exec", "-i", c, "python3", "-c", X])', 'docker("run", "--entrypoint", "python3", IMG, "-", "a")',
           'f(["python3", "-m", "x"])']
caught = [any(unisolated(n.args if isinstance(n, ast.Call) else n.elts, False) for n in ast.walk(ast.parse(s))
              if isinstance(n, (ast.Call, ast.List))) for s in SAMPLES]
chk("static control: unisolated launches are caught", all(caught) and bool(DOCKER_EXEC.search('docker exec "$C" python3 -c \'x\''))
    and not DOCKER_EXEC.search('docker exec "$C" tail log | python3 -c \'x\''), caught)

print("python_isolation_selftest: " + ("ALL OK" if not FAILS else f"{len(FAILS)} FAILED"))
sys.exit(1 if FAILS else 0)
