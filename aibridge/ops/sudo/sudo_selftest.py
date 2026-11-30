#!/usr/bin/env python3
"""Offline checks for the root helpers of the sudo least-privilege setup (ops/sudo/): aibridge-readstack and aibridge-fw-pinhole.
Runs unprivileged on temporary files (the helpers honour their test overrides only when not root). Run: python3 -I ops/sudo/sudo_selftest.py"""
import io, os, sqlite3, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import aibridge_readstack as rs  # noqa: E402
import aibridge_fw_pinhole as fw  # noqa: E402

FAIL = []


def chk(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        FAIL.append(name)


def refused(f, *a):
    try:
        f(*a)
    except (rs.Refused, fw.Refused) as e:
        return str(e)
    return None


if os.geteuid() == 0:
    sys.exit("run the selftest as a normal user: the helpers ignore their test overrides as root")

# ---------------------------------------------------------------- aibridge-readstack: what may be asked
chk("readstack: a whitelisted log is a text file", rs.check_file("persist/logs/agent.log") == ("text", "persist/logs/agent.log"))
chk("readstack: state.db is a database", rs.check_file("persist/state.db")[0] == "db")
chk("readstack: a skill's SKILL.md is allowed", rs.check_file("persist/skills/creative/design-guide/SKILL.md")[0] == "skill")
for bad in (".env", "persist/.env", "persist/auth.json", "credentials.txt", "workdir/.ssh/id_ed25519", "workdir/.keys-status.json"):
    chk(f"readstack: {bad} is never read", "never read" in (refused(rs.check_file, bad) or ""), refused(rs.check_file, bad))
for bad in ("../persist/state.db", "persist/../.env", "/etc/shadow", "persist//state.db", "persist/skills/../../x/SKILL.md",
            "persist/memories/MEMORY.md", "workdir/notas.md", ""):
    chk(f"readstack: {bad!r} refused", refused(rs.check_file, bad) is not None)
chk("readstack: main maps persist to hermes-config", rs.stack_relpath("main", "persist/state.db") == "hermes-config/state.db")
chk("readstack: main maps workdir to user1-workdir", rs.stack_relpath("main", "workdir/.model-eval.jsonl") == "user1-workdir/.model-eval.jsonl")
chk("readstack: a guest stack name", rs.stack_relpath("guest:demo", "persist/state.db") == "stacks/guest:demo/persist/state.db")
for bad in ("../x", "Hereug", "a", "x/y", "st1 ", "guest:../x", "main/../x"):
    chk(f"readstack: stack {bad!r} refused", refused(rs.stack_relpath, bad, "persist/state.db") is not None)
chk("readstack: main has no gateways folder", refused(rs.stack_relpath, "main", "gateways/gateways.json") is not None)
chk("readstack: a database is never printed raw", "database" in (refused(rs.parse, ["x1", "persist/state.db"]) or ""))
chk("readstack: --sql only on a database", refused(rs.parse, ["x1", "persist/logs/agent.log", "--sql", "SELECT 1"]) is not None)
for opts in (["--tail", "0"], ["--tail", "6000"], ["--tail", "-1"], ["--tail"], ["--tail", "5", "--head", "5"], ["--sql"], ["--rm"]):
    chk(f"readstack: options {opts} refused", refused(rs.parse, ["x1", "persist/logs/agent.log"] + opts) is not None)
chk("readstack: --tail 50 parses", rs.parse(["x1", "persist/logs/agent.log", "--tail", "50"])["n"] == 50)

# ---------------------------------------------------------------- masking
chk("mask: a config key that names a secret", rs.mask("  api_key: abcdefghijklmnop\n") == "  api_key: <set>\n", rs.mask("  api_key: abcdefghijklmnop\n"))
chk("mask: an empty secret key stays as it is", rs.mask("api_key: ''\n") == "api_key: ''\n")
chk("mask: a bot token anywhere", "<masked>" in rs.mask("url https://x/bot123456789:AAAbbbCCCdddEEEfffGGGhhhIIIjjjKKK_lm/getMe"))
chk("mask: a provider key anywhere", "abcdefgh12" not in rs.mask("using " + "sk" + "-or-v1-" + "abcdefgh1234567890 now"))
chk("mask: a bearer header", "zzzzzzzzzzzzzzzz" not in rs.mask("Authorization: Bearer zzzzzzzzzzzzzzzz"))
chk("mask: ordinary text untouched", rs.mask("2026-11-29 10:00 model=gemma tokens=1234\n") == "2026-11-29 10:00 model=gemma tokens=1234\n")

# ---------------------------------------------------------------- reading files under a fake repo folder
t = tempfile.mkdtemp()
os.environ["AIBRIDGE_READSTACK_ROOT"] = t
S = os.path.join(t, "stacks", "st1")
os.makedirs(os.path.join(S, "persist", "logs"))
os.makedirs(os.path.join(S, "workdir"))
os.makedirs(os.path.join(t, "outside"))
open(os.path.join(t, "outside", "secret"), "w").write("TOPSECRET\n")
open(os.path.join(S, "persist", "logs", "agent.log"), "w").write("".join(f"line {i}\n" for i in range(100)))
open(os.path.join(S, "persist", "config.yaml"), "w").write("model: gemma\ntelegram_bot_token: 123:abc\n")


def out_of(argv):
    b = io.StringIO()
    rc = rs.run(argv, b)
    return rc, b.getvalue()


rc, o = out_of(["st1", "persist/logs/agent.log", "--tail", "3"])
chk("readstack: --tail 3", o == "line 97\nline 98\nline 99\n", o)
rc, o = out_of(["st1", "persist/logs/agent.log", "--head", "2"])
chk("readstack: --head 2", o == "line 0\nline 1\n", o)
rc, o = out_of(["st1", "persist/config.yaml"])
chk("readstack: config.yaml with the token masked", o == "model: gemma\ntelegram_bot_token: <set>\n", o)
rc, o = out_of(["st1", "persist/logs/agent.log", "--sha256"])
chk("readstack: --sha256", len(o.split()[0]) == 64)
rc, o = out_of(["st1", "persist/logs/agent.log", "--stat"])
chk("readstack: --stat", "size=" in o and "mode=-rw" in o, o)
# a link instead of the file, a link in the middle, a hard link
os.symlink(os.path.join(t, "outside", "secret"), os.path.join(S, "workdir", ".model-eval.jsonl"))
e = refused(rs.run, ["st1", "workdir/.model-eval.jsonl"], io.StringIO())
chk("readstack: a symlinked file is refused", e is not None and "link" in e, e)
os.makedirs(os.path.join(t, "stacks", "st2"))
os.symlink(os.path.join(t, "outside"), os.path.join(t, "stacks", "st2", "persist"))
e = refused(rs.run, ["st2", "persist/config.yaml"], io.StringIO())
chk("readstack: a symlinked folder on the way is refused", e is not None and "link" in e, e)
os.link(os.path.join(t, "outside", "secret"), os.path.join(S, "workdir", ".gateway-log.jsonl"))
e = refused(rs.run, ["st1", "workdir/.gateway-log.jsonl"], io.StringIO())
chk("readstack: a hard-linked file is refused", e is not None and "hard link" in e, e)
e = refused(rs.run, ["st1", "workdir/.router-limits.json"], io.StringIO())
chk("readstack: a missing file says so", e is not None and "does not exist" in e, e)
big = os.path.join(S, "persist", "logs", "gateway.log")
with open(big, "w") as f:
    f.write(("x" * 1000 + "\n") * (rs.MAX_BYTES // 1000 + 10))
    f.write("LAST\n")
e = refused(rs.run, ["st1", "persist/logs/gateway.log"], io.StringIO())
chk("readstack: a big file needs --tail", e is not None and "--tail" in e, e)
rc, o = out_of(["st1", "persist/logs/gateway.log", "--tail", "1"])
chk("readstack: --tail on a big file reads its end", o == "LAST\n", o[-50:])

# ---------------------------------------------------------------- databases: a private copy, reading only
db = os.path.join(S, "persist", "state.db")
con = sqlite3.connect(db)
con.execute("PRAGMA journal_mode=WAL")
con.execute("PRAGMA wal_autocheckpoint=0")
con.execute("CREATE TABLE sessions (id INTEGER, model TEXT)")
con.execute("CREATE TABLE messages (id INTEGER, body TEXT)")
con.executemany("INSERT INTO sessions VALUES (?, ?)", [(1, "a"), (2, "b"), (3, "b")])
con.commit()                                     # the rows live in the -wal only (no checkpoint, the connection stays open)
chk("db: the rows are still in the -wal", os.path.getsize(db + "-wal") > 0)
rc, o = out_of(["st1", "persist/state.db", "--tables"])
chk("db: --tables with row counts, WAL included", o == "table\trows\nmessages\t0\nsessions\t3\n", o)
rc, o = out_of(["st1", "persist/state.db", "--sql", "SELECT model, count(*) FROM sessions GROUP BY model ORDER BY model"])
chk("db: --sql SELECT", o == "model\tcount(*)\na\t1\nb\t2\n", o)
target = os.path.join(t, "outside", "made-by-attach.db")
for name, sql in (("ATTACH", f"ATTACH DATABASE '{target}' AS x"), ("INSERT", "INSERT INTO sessions VALUES (9, 'z')"),
                  ("PRAGMA", "PRAGMA writable_schema = 1"), ("VACUUM INTO", f"VACUUM INTO '{target}'"),
                  ("two statements", "SELECT 1; SELECT 2"), ("DELETE", "DELETE FROM sessions"), ("load_extension", "SELECT load_extension('x')")):
    e = refused(rs.run, ["st1", "persist/state.db", "--sql", sql], io.StringIO())
    chk(f"db: {name} refused", e is not None, e)
chk("db: nothing was created outside", not os.path.exists(target))
chk("db: the original is untouched", con.execute("SELECT count(*) FROM sessions").fetchone()[0] == 3)
con.close()
r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "aibridge_readstack.py"), "st1", "persist/.env"],
                   capture_output=True, text=True, env=dict(os.environ))
chk("readstack CLI: a refusal exits 2 with the reason on stderr", r.returncode == 2 and "never read" in r.stderr, r.stderr)
r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "aibridge_readstack.py"), "--list"], capture_output=True, text=True, env=dict(os.environ))
chk("readstack CLI: --list names the stacks", r.returncode == 0 and "st1" in r.stdout and "persist/state.db" in r.stdout, r.stdout + r.stderr)

# ---------------------------------------------------------------- aibridge-fw-pinhole: validation
chk("fw: a stack /24 is a source", fw.subnet("172.28.9.0/24") == "172.28.9.0/24")
for bad in ("172.29.0.0/24", "172.28.0.0/16", "172.28.9.1/24", "0.0.0.0/0", "10.0.0.0/24", "x"):
    chk(f"fw: source {bad} refused", refused(fw.subnet, bad) is not None)
chk("fw: a private LAN host is a destination", fw.dest_ip("192.168.0.20") == "192.168.0.20")
for bad in ("8.8.8.8", "127.0.0.1", "169.254.1.1", "172.28.3.4", "224.0.0.1", "192.168.0.0/24", "192.168.0.20 ; id"):
    chk(f"fw: destination {bad} refused", refused(fw.dest_ip, bad) is not None)
for bad in ("0", "65536", "22a", "", "-1"):
    chk(f"fw: port {bad!r} refused", refused(fw.port, bad) is not None)
chk("fw: port 08600 written as 8600", fw.port("08600") == "8600")
for bad in (['x"; touch /tmp/p; "'], ["$(id)"], ["`id`"], ["a\nb"], ["back\\slash"], ["hash # inside"], []):
    chk(f"fw: comment {bad!r} refused", refused(fw.comment, bad) is not None)
chk("fw: an ordinary comment", fw.comment(["st9", "->", "gpu", "host:8620", "(stt)"]) == "st9 -> gpu host:8620 (stt)")

# ---------------------------------------------------------------- editing a fake /etc/default/aibridge-fw
d = tempfile.mkdtemp()
conf = os.path.join(d, "aibridge-fw")
open(conf, "w").write(
    "LAN_CIDR=192.168.0.0/24\nEDGE_IP=192.168.0.5\nGUEST_PINHOLES=(\n"
    '  "172.28.1.0/24 192.168.0.20 8620"   # st1 -> stt\n'
    '  "172.28.2.0/24 192.168.0.20 8640 # st2 -> tts, comment inside the quotes"\n'
    ")\nHOST_IP=192.168.0.10\nHOST_PINHOLES=()\n")
os.chmod(conf, 0o600)
os.environ.update(AIBRIDGE_FW_CONF=conf, AIBRIDGE_FW_APPLY="/bin/true", AIBRIDGE_FW_LOCK=os.path.join(d, "lock"))


def fw_run(*argv):
    b = io.StringIO()
    try:
        rc = fw.run(list(argv), b)
    except fw.Refused as e:
        return 2, str(e)
    return rc, b.getvalue()


def bash_array(name):
    r = subprocess.run(["/bin/bash", "-c", f'. "$1"; for e in "${{{name}[@]}}"; do echo "$e"; done', "x", conf], capture_output=True, text=True)
    return r.stdout.splitlines()


rc, o = fw_run("list")
chk("fw list: both guest entries, the comment inside the quotes too", o == "guest\t172.28.1.0/24 192.168.0.20 8620\tst1 -> stt\n"
    "guest\t172.28.2.0/24 192.168.0.20 8640\tst2 -> tts, comment inside the quotes\n", o)
rc, o = fw_run("check")
chk("fw check: a good file", rc == 0 and o.startswith("ok"), o)
rc, o = fw_run("add-guest", "172.28.3.0/24", "192.168.0.21", "8700", "st3", "->", "gate")
chk("fw add-guest: added and applied", rc == 0 and "added" in o and "reloaded" in o, o)
chk("fw add-guest: bash sees three entries", bash_array("GUEST_PINHOLES")[-1] == "172.28.3.0/24 192.168.0.21 8700", bash_array("GUEST_PINHOLES"))
chk("fw add-guest: mode kept at 0600", oct(os.stat(conf).st_mode & 0o777) == "0o600")
chk("fw add-guest: the previous file kept as .prev", "172.28.3.0" not in open(conf + ".prev").read())
rc, o = fw_run("add-guest", "172.28.3.0/24", "192.168.0.21", "8700", "again")
chk("fw add-guest: the same entry twice changes nothing", rc == 0 and "already there" in o, o)
rc, o = fw_run("add-host", "172.28.6.0/24", "8630", "st6", "->", "local", "llm")
chk("fw add-host: a one-line HOST_PINHOLES=() is expanded", rc == 0 and bash_array("HOST_PINHOLES") == ["172.28.6.0/24 8630"], o + str(bash_array("HOST_PINHOLES")))
rc, o = fw_run("rm-guest", "172.28.1.0/24", "192.168.0.20", "8620")
chk("fw rm-guest: removed", rc == 0 and "removed" in o and len(bash_array("GUEST_PINHOLES")) == 2, o)
rc, o = fw_run("rm-guest", "172.28.1.0/24", "192.168.0.20", "8620")
chk("fw rm-guest: a missing entry changes nothing", rc == 0 and "not there" in o, o)
rc, o = fw_run("add-guest", "172.28.4.0/24", "192.168.0.22", "22", "$(touch /tmp/pwned)")
chk("fw add-guest: a shell comment is refused", rc == 2 and "COMMENT" in o, o)
rc, o = fw_run("add-guest", "172.28.4.0/24", "192.168.0.22", "22")
chk("fw add-guest: a comment is required", rc == 2, o)
before = open(conf).read()
os.environ["AIBRIDGE_FW_APPLY"] = "/bin/false"
rc, o = fw_run("add-guest", "172.28.5.0/24", "192.168.0.23", "8000", "st5")
chk("fw add-guest: the firewall refuses -> the previous file is back", rc == 1 and "putting the previous one back" in o and open(conf).read() == before, o)
os.environ["AIBRIDGE_FW_APPLY"] = "/bin/true"
rc, o = fw_run("add-guest", "172.28.5.0/24", "192.168.0.23", "8000", "st5", "--no-apply")
chk("fw add-guest --no-apply: edited, not applied", rc == 0 and "not applied" in o, o)
open(conf, "a").write('GUEST_PINHOLES+=("172.28.9.0/24 8.8.8.8 53")\n')
rc, o = fw_run("check")
chk("fw check: bash -n passes but the array outside the block is not seen (documented: one block per array)", rc == 0, o)
open(conf, "w").write('LAN_CIDR=x\nGUEST_PINHOLES=(\n  "172.28.1.0/24 8.8.8.8 53"   # public\n  "172.28.1.0/24 192.168.0.2"\n)\n')
rc, o = fw_run("check")
chk("fw check: a public destination and a short entry are reported", rc == 1 and o.count("FAIL") == 2, o)
open(conf, "w").write('GUEST_PINHOLES=(\n  "172.28.1.0/24 192.168.0.2 80"\n')
rc, o = fw_run("add-guest", "172.28.2.0/24", "192.168.0.2", "80", "x")
chk("fw add-guest: an unclosed array is refused, the file untouched", rc == 2 and "closing" in o, o)
open(conf, "w").write("LAN_CIDR=x\n")
rc, o = fw_run("add-guest", "172.28.2.0/24", "192.168.0.2", "80", "first", "one")
chk("fw add-guest: the array is created when missing", rc == 0 and bash_array("GUEST_PINHOLES") == ["172.28.2.0/24 192.168.0.2 80"], o)
rc, o = fw_run("list", "extra")
chk("fw list: takes no arguments", rc == 2, o)
rc, o = fw_run("flush")
chk("fw: an unknown command is refused", rc == 2, o)

print(f"\n{len(FAIL)} failed" if FAIL else "\nall ok")
sys.exit(1 if FAIL else 0)
