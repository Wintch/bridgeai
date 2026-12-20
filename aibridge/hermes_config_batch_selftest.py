#!/usr/bin/env python3
"""hermes_config_batch.py + start_hermes.sh's cfg_set/cfg_get: the boot config's `hermes config` calls in one Python process give the
same result as one `hermes` command per call, and every kind of trouble with the helper falls back to those commands.

Part 1 (always, no Hermes needed): the script's own helper functions against a fake `hermes` (a small hermes_cli.main): same values,
same get output in both modes (2>&1 and 2>/dev/null), arguments with spaces, quotes, braces, a leading dash or nothing; one Python for
all calls and the command tree built once; a set that fails is tried once more as a command, then WARNING + SET_FAILED as before; a
helper that does not start, dies, hangs or crashes hands that call and the rest to the command; HERMES_CONFIG_BATCH=off never starts it;
the environment is put back between calls; the stop leaves no process and no temp dir.
Part 2 (when HERMES_SRC points at a Hermes checkout of the pinned commit and HERMES_PYTHON at a Python with its dependencies): the
script's real boot-config block runs twice on copies of a realistic config.yaml, once with one `hermes` command per call
(HERMES_CONFIG_BATCH=off, the old way) and once through the helper started by Hermes's own launcher (`--run-module`), and the two
config.yaml files must be the same bytes; the times of both are printed.
Run from anywhere:  python3 -I hermes_config_batch_selftest.py
                    HERMES_SRC=<hermes checkout> HERMES_PYTHON=<its venv python> python3 -I hermes_config_batch_selftest.py"""
import atexit, os, re, shutil, subprocess, sys, tempfile, textwrap, time

here = os.path.dirname(os.path.abspath(__file__))
SCRIPT = open(os.path.join(here, "start_hermes.sh")).read()
fails = []
scratch = tempfile.mkdtemp(prefix="cfgbatch-selftest-")
atexit.register(shutil.rmtree, scratch, True)


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


def between(text, start, end, include_end=False):
    """The script lines from the first one starting with `start` up to the next one starting with `end`."""
    lines = text.splitlines()
    i = next(n for n, l in enumerate(lines) if l.startswith(start))
    j = next(n for n, l in enumerate(lines) if n > i and l.startswith(end))
    return "\n".join(lines[i:j + 1 if include_end else j]) + "\n"


FUNCS = between(SCRIPT, "SET_FAILED=0", "BOOT_CFG_SKIP=0")
check("the helper functions are defined between SET_FAILED=0 and BOOT_CFG_SKIP=0",
      all(f in FUNCS for f in ("cfg_batch_start()", "cfg_batch_read()", "cfg_batch_stop()", "cfg_call()", "cfg_set()", "cfg_get()")))
check("the block reads config values only through cfg_get (no `hermes config get` command left in it)",
      re.search(r"\$\(hermes config get", between(SCRIPT, "BOOT_CFG_SKIP=0", "cfg_batch_stop")) is None)
check("the helper is stopped right after the last boot-config set", re.search(
      r"drop_pending_on_cold_boot false\nfi\n#[^\n]*\ncfg_batch_stop\n", SCRIPT) is not None)
DOCKERFILE = open(os.path.join(here, "Dockerfile.hermes-agent")).read()
_copy = DOCKERFILE.find("COPY hermes_config_batch.py /root/.hermes/hermes-agent/aibridge_config_batch.py")
check("the Dockerfile puts the helper into Hermes's tree under the name the script runs",
      _copy >= 0 and "hermes --run-module aibridge_config_batch " in FUNCS)
check("the Dockerfile copies it before the tree is compiled and fingerprinted, and that step runs it through the launcher as the agent's uid",
      0 <= _copy < DOCKERFILE.find("_record_bytecode_fingerprint") < DOCKERFILE.find("/root/.local/bin/hermes --run-module aibridge_config_batch 2>&1")
      and '*"usage: hermes --run-module aibridge_config_batch DIR"*) ;;' in DOCKERFILE)

# --- part 1: a fake hermes -------------------------------------------------------------------------------------------------------
FAKE_MAIN = r'''
import json, os, sys, time
def _home(*p): return os.path.join(os.environ["HERMES_HOME"], *p)
def _note(name, line):
    with open(_home(name), "a") as f: f.write(line + "\n")
def _build_cli_parser():
    _note("parsers.log", str(os.getpid()))
    return object()
def _load():
    try: return json.load(open(_home("config.json")))
    except FileNotFoundError: return {}
def main():
    _build_cli_parser()
    a = sys.argv[1:]
    helper = os.environ.get("FAKE_HELPER") == "1"
    if a[:2] == ["config", "set"]:
        a = a[2:]
        force = a[:1] == ["--force"]
        if force: a = a[1:]
        key, value = a
        if key == "boom.fail": print("refused", file=sys.stderr); sys.exit(1)
        if key == "boom.crash" and helper: raise RuntimeError("bug")
        if key == "boom.die" and helper: os._exit(3)
        if key == "boom.hang" and helper: time.sleep(3600)
        if key == "boom.exitmsg": sys.exit("a message")
        d = _load(); d[key] = [value, force]
        tmp = _home("config.json.tmp"); json.dump(d, open(tmp, "w"), sort_keys=True); os.replace(tmp, _home("config.json"))
        os.environ["FAKE_LEAK"] = key
        print("set " + key)
        return None
    if a[:2] == ["config", "get"]:
        key = a[2]
        if key == "env.leak": print(os.environ.get("FAKE_LEAK", "clean")); return None
        d = _load()
        if key not in d: print("Config key not set: " + key, file=sys.stderr); sys.exit(1)
        print(d[key][0], flush=True)
        if key.startswith("noisy"): print("a notice on stderr", file=sys.stderr)
        return None
    print("unknown", file=sys.stderr); sys.exit(2)
'''
fake = os.path.join(scratch, "fake"); os.makedirs(os.path.join(fake, "hermes_cli"))
open(os.path.join(fake, "hermes_cli", "__init__.py"), "w").close()
open(os.path.join(fake, "hermes_cli", "main.py"), "w").write(FAKE_MAIN)
moddir = os.path.join(scratch, "mod"); os.makedirs(moddir)
shutil.copy(os.path.join(here, "hermes_config_batch.py"), os.path.join(moddir, "aibridge_config_batch.py"))
fbin = os.path.join(scratch, "fbin"); os.makedirs(fbin)
open(os.path.join(fbin, "hermes"), "w").write(textwrap.dedent(f'''\
    #!/bin/bash
    echo "$*" >> "$HERMES_HOME/procs.log"
    if [ "$1" = --run-module ]; then
      shift
      FAKE_HELPER=1 exec python3 -I -c 'import runpy, sys
    sys.path[:0] = [sys.argv.pop(1), sys.argv.pop(1)]
    runpy.run_module(sys.argv.pop(1), run_name="__main__", alter_sys=True)' {fake!r} "${{FAKE_MODDIR:-{moddir}}}" "$@"
    fi
    exec python3 -I -c 'import sys
    sys.path.insert(0, sys.argv.pop(1)); sys.argv[0] = "-c"
    from hermes_cli.main import main
    sys.exit(main())' {fake!r} "$@"
    '''))
os.chmod(os.path.join(fbin, "hermes"), 0o755)


def run_fake(body, env=None, name="run"):
    """Runs the script's helper functions then `body` in bash with the fake hermes; returns (stdout, stderr, home, seconds)."""
    home = os.path.join(scratch, name)
    os.makedirs(home)
    e = dict(os.environ, PATH=fbin + ":" + os.environ.get("PATH", "/usr/bin:/bin"), HERMES_HOME=home, TMPDIR=home)
    e.pop("HERMES_CONFIG_BATCH", None)
    e.update(env or {})
    t = time.monotonic()
    p = subprocess.run(["bash", "-c", "set -u\n" + FUNCS + body], capture_output=True, text=True, env=e, timeout=120)
    return p.stdout, p.stderr, home, time.monotonic() - t


def lines(home, name):
    try:
        return open(os.path.join(home, name)).read().splitlines()
    except FileNotFoundError:
        return []


def config(home):
    try:
        return open(os.path.join(home, "config.json")).read()
    except FileNotFoundError:
        return ""


SETS = textwrap.dedent('''\
    cfg_set approvals.mode manual
    cfg_set --force quick_commands.voz.command "gateway pref voice"
    cfg_set tools.tool_search.defer '["computer_use","image_generate"]'
    cfg_set approvals.deny '["*hermes config*approvals*", "it'"'"'s quoted"]'
    cfg_set stt.language ""
    cfg_set web.offset -5
    cfg_set display.text "ünïcode, spaces  and	tab"
    cfg_set noisy.key shown
    ''')
GETS = textwrap.dedent('''\
    for k in approvals.mode quick_commands.voz.command approvals.deny stt.language web.offset display.text missing.key noisy.key env.leak; do
      cfg_get all "$k"; printf 'all %s=<%s>\\n' "$k" "$_cfg_out"
      cfg_get out "$k"; printf 'out %s=<%s>\\n' "$k" "$_cfg_out"
    done
    echo "SET_FAILED=$SET_FAILED"
    ''')
on_out, on_err, on_home, on_s = run_fake(SETS + GETS + "cfg_batch_stop\n", name="on")
off_out, off_err, off_home, off_s = run_fake(SETS + GETS, env={"HERMES_CONFIG_BATCH": "off"}, name="off")
check("same config values through the helper as with one command per call", config(on_home) == config(off_home) and config(on_home) != "",
      f"{config(on_home)} vs {config(off_home)}")
check("same get output, both modes, every key (missing key, stderr notice, empty value)", on_out == off_out, f"{on_out!r} vs {off_out!r}")
check("2>&1 mode shows the missing-key message and the stderr notice; 2>/dev/null mode does not",
      "all missing.key=<Config key not set: missing.key>" in on_out and "out missing.key=<>" in on_out
      and "all noisy.key=<shown\na notice on stderr>" in on_out and "out noisy.key=<shown>" in on_out, on_out)
check("the environment is put back between calls (a value one call left is not seen by the next)", "all env.leak=<clean>" in on_out, on_out)
check("no WARNING and SET_FAILED stays 0 when all goes well", "WARNING" not in on_err and "SET_FAILED=0" in on_out, on_err)
procs = lines(on_home, "procs.log")
check("one Python for every call through the helper (no hermes command run)",
      len(procs) == 1 and procs[0].startswith("--run-module aibridge_config_batch "), procs)
check("the command tree is built once in the helper, once per call without it",
      len(lines(on_home, "parsers.log")) == 1 and len(lines(off_home, "parsers.log")) == len(lines(off_home, "procs.log")) > 20)
check("HERMES_CONFIG_BATCH=off never starts the helper", not any(l.startswith("--run-module") for l in lines(off_home, "procs.log")))
check("the stop leaves no temp dir behind", sorted(os.listdir(on_home)) == ["config.json", "parsers.log", "procs.log"], os.listdir(on_home))
print(f"     (fake hermes: {on_s:.2f} s through the helper, {off_s:.2f} s with one command per call)")

# a failed set: tried once more as a command, then WARNING + SET_FAILED as before, and the helper keeps serving
out, err, home, _ = run_fake("cfg_set a.b 1\ncfg_set boom.fail x\ncfg_set c.d 2\necho SET_FAILED=$SET_FAILED\ncfg_batch_stop\n", name="fail")
procs = lines(home, "procs.log")
check("a set that fails in the helper is tried once more as a command, then WARNING + SET_FAILED=1",
      "WARNING: hermes config set boom.fail failed" in err and "SET_FAILED=1" in out and procs[1:] == ["config set boom.fail x"], f"{err} {procs}")
check("the helper keeps serving after a set that failed", '"c.d"' in config(home) and len(procs) == 2, procs)
out, err, home, _ = run_fake("cfg_set boom.exitmsg x\necho SET_FAILED=$SET_FAILED\ncfg_batch_stop\n", name="exitmsg")
check("sys.exit('text') counts as a failed set, as in a hermes process", "SET_FAILED=1" in out and "WARNING: hermes config set boom.exitmsg failed" in err, err)

# trouble with the helper: that call and the rest go to the command, with the same result
for kind, env in (("crash", {}), ("die", {}), ("hang", {"CFG_BATCH_WAIT": "2"})):
    out, err, home, secs = run_fake(f"cfg_set a.b 1\ncfg_set boom.{kind} x\ncfg_set c.d 2\ncfg_get all c.d\necho \"got=$_cfg_out\"\n"
                                    "echo SET_FAILED=$SET_FAILED\necho \"pid=$_cfg_pid dir=$_cfg_dir batch=$CFG_BATCH\"\ncfg_batch_stop\n",
                                    env=env, name=kind)
    procs = lines(home, "procs.log")
    check(f"helper {kind}: the call and the rest run as hermes commands, values right, no SET_FAILED",
          procs[1:] == [f"config set boom.{kind} x", "config set c.d 2", "config get c.d"] and "got=2" in out and "SET_FAILED=0" in out
          and f'"boom.{kind}"' in config(home) and "pid= dir= batch=off" in out, f"{procs} {out} {err}")
    check(f"helper {kind}: one WARNING says so", err.count("WARNING: the config helper") == 1, err)
    if kind == "hang":
        check("a helper that hangs is given up after CFG_BATCH_WAIT s, not the 300 s default", secs < 15, f"{secs:.1f} s")
    check(f"helper {kind}: no helper process and no temp dir left", all(not n.startswith("tmp") for n in os.listdir(home)) and
          subprocess.run(["pgrep", "-f", "aibridge_config_batch " + home], capture_output=True).returncode == 1, os.listdir(home))

# a helper that does not start (no module): every call runs as a command, same result
out, err, home, _ = run_fake(SETS + GETS + "cfg_batch_stop\n", env={"FAKE_MODDIR": os.path.join(scratch, "nowhere")}, name="nostart")
check("a helper that does not start: WARNING once, every call as a command, same values and output",
      err.count("WARNING: the config helper did not start") == 1 and config(home) == config(off_home) and out == off_out, err)

# a helper that answers something else than "rc N": that call and the rest run as commands, with one WARNING
odd = os.path.join(scratch, "oddmod"); os.makedirs(odd)
open(os.path.join(odd, "aibridge_config_batch.py"), "w").write(textwrap.dedent('''\
    import os, sys
    d = sys.argv[1]
    req, resp = os.open(os.path.join(d, "req"), os.O_RDONLY), os.open(os.path.join(d, "resp"), os.O_WRONLY)
    os.write(resp, b"ready\\n")
    while os.read(req, 65536):
        os.write(resp, b"what\\n")
    '''))
out, err, home, _ = run_fake("cfg_set a.b 1\ncfg_set c.d 2\ncfg_batch_stop\necho SET_FAILED=$SET_FAILED\n", env={"FAKE_MODDIR": odd}, name="odd")
check("a helper that answers something unexpected: WARNING once, every call as a command, values right",
      err.count("WARNING: the config helper gave an answer it should not") == 1 and lines(home, "procs.log")[1:] == ["config set a.b 1", "config set c.d 2"]
      and '"c.d"' in config(home) and "SET_FAILED=0" in out, f"{err} {lines(home, 'procs.log')}")

# the usage line the image build checks for (Dockerfile, as the agent's uid) is the one the helper prints without its folder
p = subprocess.run(["hermes", "--run-module", "aibridge_config_batch"], capture_output=True, text=True,
                   env=dict(os.environ, PATH=fbin + ":" + os.environ.get("PATH", "/usr/bin:/bin"), HERMES_HOME=scratch))
check("without its folder the helper prints the usage line the image build looks for, and fails",
      p.returncode == 1 and "usage: hermes --run-module aibridge_config_batch DIR" in p.stderr, p.stderr)

# the stop: no process left, FIFOs closed, the next call runs as a command
out, err, home, _ = run_fake("cfg_set a.b 1\np=$_cfg_pid\ncfg_batch_stop\nkill -0 $p 2>/dev/null && echo alive || echo gone\n"
                             "cfg_set c.d 2\necho \"batch=$CFG_BATCH req=$CFG_REQ\"\n", name="stop")
check("after the stop the helper is gone and a later set runs as a command",
      "gone" in out and "batch=off req=" in out and lines(home, "procs.log")[1:] == ["config set c.d 2"], f"{out} {lines(home, 'procs.log')}")

# --- part 2: the real Hermes ------------------------------------------------------------------------------------------------------
REAL_CONFIG = textwrap.dedent('''\
    # Hermes config for this stack (a test copy: no real data)
    model:
      default: local-first
      provider: custom
      base_url: http://127.0.0.1:8650/v1
    custom_providers:
    - name: router
      base_url: http://127.0.0.1:8650/v1
    approvals:
      mode: smart
      unattended_mode: approve   # the old way
      deny: ['*hermes config*approvals*']
    display:
      busy_input_mode: interrupt
      # a choice of the person
      skin: default
    memory:
      memory_char_limit: 2200
      user_char_limit: 1375
    web:
      backend: keenable
      extract_char_limit: 8000
    stt:
      provider: local
      language: ''
    tts:
      provider: edge
    auxiliary:
      approval:
        provider: nvidia
        model: nvidia/nemotron-3-super-120b-a12b
      vision:
        provider: nvidia
        model: meta/llama-3.2-11b-vision-instruct
    quick_commands:
      voz:
        type: exec
        command: gateway pref voice
    platforms:
      telegram:
        extra:
          drop_pending_on_cold_boot: true
    mcp_servers:
      resolve:
        command: ssh
        args: [resolve-host-mcp]
        enabled: true
    plugins:
      enabled:
      - aibridge-feedback
      disabled: []
    context_file_max_chars: 20000
    ''')
SCENARIOS = {
    "local-first stack, Telegram local Bot API, nothing optional": (REAL_CONFIG, {"TELEGRAM_API_ID": "1"}, "_interim=false; _zbx=; _mq=; _lg=; _tg_have=on"),
    "cloud model, retention, approval timeout, memory limits, monitoring, machines and places": (
        REAL_CONFIG.replace("default: local-first", "default: nvidia/some-model").replace("  provider: local\n", "  provider: openai\n")
        .replace("tts:\n  provider: edge\n", "").replace("context_file_max_chars: 20000\n", ""),
        {"HERMES_SESSION_RETENTION_DAYS": "30", "HERMES_APPROVAL_TIMEOUT": "1800", "HERMES_MEMORY_CHAR_LIMIT": "5000",
         "HERMES_USER_CHAR_LIMIT": "900", "HERMES_TZ": "UTC"}, "_interim=true; _zbx=on; _mq=on; _lg=on; _tg_have="),
}
src, py = os.environ.get("HERMES_SRC"), os.environ.get("HERMES_PYTHON")
if not (src and py and os.path.isfile(os.path.join(src, "hermes_cli", "_launchers.py")) and os.access(py, os.X_OK)):
    print("skip HERMES_SRC/HERMES_PYTHON not set: the real Hermes is not run (the image build and the boot run the real one)")
else:
    BLOCK = (between(SCRIPT, "SET_FAILED=0", "# Operator rules for every Hermes")
             + between(SCRIPT, 'if [ "$BOOT_CFG_SKIP" = 0 ] && [ -n "${TELEGRAM_API_ID:-}" ]; then', "cfg_batch_stop", include_end=True))
    rbin = os.path.join(scratch, "rbin"); os.makedirs(rbin)
    gen = subprocess.run([py, "-I", "-c", textwrap.dedent('''\
        import sys
        from pathlib import Path
        sys.path.insert(0, sys.argv[1])
        from hermes_cli._launchers import _launcher_script
        print(_launcher_script("hermes", Path(sys.argv[1]), None), end="")
        '''), src], capture_output=True, text=True)
    code = gen.stdout
    root_line = f"sys.path.insert(0, {os.path.realpath(src)!r})\n"
    check("Hermes's own launcher is built from HERMES_SRC and still has --run-module", gen.returncode == 0 and root_line in code
          and "if sys.argv[1:2] == ['--run-module']:" in code, gen.stderr[-500:])
    # the one difference from the real launcher: the helper's folder on sys.path (in the image it sits in Hermes's tree)
    code = code.replace(root_line, root_line + f"sys.path.append({moddir!r})\n", 1)
    open(os.path.join(rbin, "hermes-real"), "w").write("#!/bin/sh\nexec %s -I -c %s \"$@\"\n" % (py, "'" + code.replace("'", "'\"'\"'") + "'"))
    # `hermes plugins enable` needs the plugin manager's admission (network): made to fail, so the script's own fallback writes them
    open(os.path.join(rbin, "hermes"), "w").write(textwrap.dedent('''\
        #!/bin/sh
        echo "$*" >> "$HOME/procs.log"
        [ "$1" = plugins ] && exit 1
        exec "$(dirname "$0")/hermes-real" "$@"
        '''))
    for f in ("hermes", "hermes-real"):
        os.chmod(os.path.join(rbin, f), 0o755)
    for title, (cfg, env, shell_vars) in SCENARIOS.items():
        res = {}
        for way in ("off", "on"):
            home = os.path.join(scratch, f"real-{way}-{len(res)}-{abs(hash(title))}")
            os.makedirs(os.path.join(home, ".hermes"))
            open(os.path.join(home, ".hermes", "config.yaml"), "w").write(cfg)
            e = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_", "TELEGRAM_"))}
            e.update(env, HOME=home, HERMES_HOME=os.path.join(home, ".hermes"), PATH=rbin + ":" + e.get("PATH", "/usr/bin:/bin"),
                     HERMES_CONFIG_BATCH=way, TMPDIR=home)
            body = f"set -u\nFIRST_BOOT=1; BOOT_CFG_STAMP=/nonexistent; {shell_vars}\n" + BLOCK + 'echo "SET_FAILED=$SET_FAILED"\n'
            t = time.monotonic()
            p = subprocess.run(["bash", "-c", body], capture_output=True, text=True, env=e, timeout=900)
            secs = time.monotonic() - t
            res[way] = (open(os.path.join(home, ".hermes", "config.yaml"), "rb").read(), p.stdout, p.stderr, secs, lines(home, "procs.log"),
                        os.path.exists(os.path.join(home, ".hermes", ".env")) and open(os.path.join(home, ".hermes", ".env"), "rb").read())
        (y_off, o_off, e_off, s_off, p_off, env_off), (y_on, o_on, e_on, s_on, p_on, env_on) = res["off"], res["on"]
        n_cfg = sum(1 for l in p_off if l.startswith("config "))
        check(f"{title}: config.yaml is the same bytes both ways", y_off == y_on and y_off != cfg.encode(),
              "\n".join(l for l in __import__("difflib").unified_diff(y_off.decode().splitlines(), y_on.decode().splitlines(), lineterm="")))
        check(f"{title}: .env the same both ways", env_off == env_on)
        check(f"{title}: no set failed either way", "SET_FAILED=0" in o_off and "SET_FAILED=0" in o_on, e_off[-800:] + e_on[-800:])
        check(f"{title}: the same WARNING lines both ways (the plugin fallback only)",
              [l for l in e_off.splitlines() if "WARNING" in l] == [l for l in e_on.splitlines() if "WARNING" in l], e_on[-800:])
        check(f"{title}: through the helper, no hermes config command ran ({n_cfg} the old way)",
              n_cfg > 30 and not any(l.startswith("config ") for l in p_on) and sum(l.startswith("--run-module") for l in p_on) == 1, p_on)
        print(f"     {title}: {n_cfg} hermes config commands {s_off:.1f} s, through the helper {s_on:.1f} s (both incl. 4 plugin fallbacks)")

print("\n".join(fails) or "hermes_config_batch_selftest: all ok")
sys.exit(1 if fails else 0)
