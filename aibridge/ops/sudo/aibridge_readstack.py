#!/usr/bin/python3 -I
"""aibridge-readstack: read ONE whitelisted file of a stack, read-only, as root. Replaces `sudo cat|tail|python3 -` on the
root-owned 0600 files that Hermes writes in a stack's folders (state.db, logs, .gateway-log.jsonl, .model-eval.jsonl...).

Installed root-owned at /usr/local/sbin/aibridge-readstack and allowed by ONE sudoers line with no argument pattern
(the arguments are checked here, not in sudoers):

  aibridge-readstack STACK FILE                 the whole file (text files only, at most 8 MiB; secrets masked)
  aibridge-readstack STACK FILE --tail N        the last N lines (N <= 5000)
  aibridge-readstack STACK FILE --head N        the first N lines
  aibridge-readstack STACK FILE --sha256        the file's sha256 (any whitelisted file)
  aibridge-readstack STACK FILE --stat          size, mtime, owner, mode
  aibridge-readstack STACK DB --tables          a database's tables with their row counts (structure only)
  aibridge-readstack STACK DB --sql 'SELECT ..' one read-only statement on a private copy of the database (rows as TSV, at most 10000)
  aibridge-readstack --list                     the stacks and the whitelisted FILE names

STACK is a folder under ~aibridge/aibridge/stacks (a name like `st1` or `guest:demo`), or `main` for the first stack
(hermes-config + user1-workdir). FILE is one of FILES below. Filtering (grep, awk, a time window) is the caller's job, done
on this output with the caller's own rights.

Why a helper and not `cat` in sudoers: a sudoers argument wildcard matches spaces and slashes (`cat /x/*/state.db /etc/shadow`),
and the stack folders belong to the host account, which could swap a file for a symlink to anything. Here every path
component is opened with O_NOFOLLOW from `/`, the file must be a regular file with one link, and a database is copied
from the open descriptor before SQLite sees it. What it can never do: write, follow a link, read outside the whitelist,
print a .env, auth.json or a key.
"""
import hashlib, os, re, shutil, sqlite3, stat, sys, tempfile, time

ROOT_DEFAULT = "/home/aibridge/aibridge"
MAX_BYTES = 8 << 20
MAX_LINES = 5000
MAX_ROWS = 10000
SQL_SECONDS = 30
STACK_OK = re.compile(r"(?:guest:)?[a-z][a-z0-9_-]{1,23}")
SKILL_OK = re.compile(r"persist/skills/(?:[a-z0-9][a-z0-9_.-]{0,63}/){1,4}SKILL\.md")

TEXT = {
    "persist/config.yaml", "persist/.image-skills.json",
    "persist/logs/agent.log", "persist/logs/errors.log", "persist/logs/gateway.log", "persist/logs/mcp-stderr.log",
    "persist/logs/gateway-exit-diag.log", "persist/logs/gateway-shutdown-diag.log", "persist/logs/gateway_faulthandler.log",
    "workdir/.gateway-log.jsonl", "workdir/.model-eval.jsonl", "workdir/.router-limits.json", "workdir/.update-note-state.json",
    "workdir/.early-signals.jsonl", "workdir/.fresh-fp.json", "workdir/.prefs.json",
    "gateways/gateways.json", "gateways/feature-status.json", "gateways/provider-status.json",
}
DBS = {"persist/state.db", "persist/kanban.db"}
# never, whatever the mode: keys and credentials (listed so a typo in TEXT can not open them)
NEVER = re.compile(r"(^|/)(\.env[^/]*|auth\.json|credentials[^/]*|[^/]*\.key|[^/]*\.pem|id_[a-z0-9_]+|\.ssh|\.keys-status\.json)(/|$)")

# masked in every text output: values that look like keys or tokens, and config keys that name a secret
SECRET_VALUE = re.compile(r"(sk-or-v1-|sk-ant-|sk-|nvapi-|hf_|gsk_|AIza|ghp_|glpat-|xox[abp]-)[A-Za-z0-9_\-]{8,}"
                          r"|(?<![0-9])\d{6,12}:[A-Za-z0-9_-]{30,}"            # a Telegram bot token
                          r"|(?i:bearer)\s+[A-Za-z0-9._~+/=-]{12,}")
SECRET_KEY = re.compile(r"^(\s*-?\s*[\"']?[A-Za-z0-9_.-]*(?:api[_-]?key|token|secret|password|passwd|private[_-]?key|authorization)"
                        r"[A-Za-z0-9_.-]*[\"']?\s*[:=]\s*)(\S.*)$", re.I)


class Refused(Exception):
    pass


def root_dir():
    """The repo folder on the host. An override is honoured only when NOT root (the selftest); sudo clears the environment anyway."""
    if os.geteuid() != 0 and os.environ.get("AIBRIDGE_READSTACK_ROOT"):
        return os.environ["AIBRIDGE_READSTACK_ROOT"]
    return ROOT_DEFAULT


def check_file(name):
    """FILE -> (kind, relpath) with kind 'text', 'db' or 'skill'; Refused otherwise. Pure."""
    if not isinstance(name, str) or not name or name.startswith("/") or "\x00" in name:
        raise Refused("FILE must be one of the names in --list")
    if NEVER.search(name):
        raise Refused(f"{name}: keys and credentials are never read by this helper")
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise Refused(f"{name}: no empty, . or .. parts")
    if name in TEXT:
        return "text", name
    if name in DBS:
        return "db", name
    if SKILL_OK.fullmatch(name):
        return "skill", name
    raise Refused(f"{name}: not in the whitelist (see --list)")


def stack_relpath(stack, rel):
    """STACK + FILE -> the path relative to the repo folder. Pure."""
    if not isinstance(stack, str) or not STACK_OK.fullmatch(stack):
        raise Refused("STACK must look like st1, guest:demo or main")
    if stack == "main":                                   # the first stack keeps the old layout
        top, _, rest = rel.partition("/")
        base = {"persist": "hermes-config", "workdir": "user1-workdir"}.get(top)
        if base is None:
            raise Refused(f"main has no {top}/ folder")
        return f"{base}/{rest}"
    return f"stacks/{stack}/{rel}"


def open_nofollow(root, rel):
    """Open root/rel for reading, every component without following a link. Returns (fd, stat). Refused on a link, a
    non-regular file, a hard-linked file or a missing one."""
    parts = [p for p in root.split("/") if p] + rel.split("/")
    flags_dir = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open("/", flags_dir)
    try:
        for i, p in enumerate(parts):
            last = i == len(parts) - 1
            try:
                nfd = os.open(p, (os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK) if last else flags_dir, dir_fd=fd)
            except OSError as e:
                where = "/" + "/".join(parts[:i + 1])
                if e.errno == 40 or e.errno == 20:          # ELOOP (a symlink) / ENOTDIR (a symlink to a file in the middle)
                    raise Refused(f"{where}: a link or not a folder; links are never followed")
                if e.errno == 2:
                    raise Refused(f"{where}: does not exist")
                if e.errno == 13:
                    raise Refused(f"{where}: permission denied even for root (an NFS export with root_squash?): read it inside "
                                  "the stack's container instead (docker exec)")
                raise Refused(f"{where}: {e.strerror}")
            os.close(fd)
            fd = nfd
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Refused(f"{rel}: not a regular file")
        if st.st_nlink != 1:
            raise Refused(f"{rel}: has {st.st_nlink} hard links; refused (a link could point at a file outside the stack)")
        return fd, st
    except BaseException:
        os.close(fd)
        raise


def mask(line):
    """Mask secret-looking values in one line of text. Pure."""
    m = SECRET_KEY.match(line)
    if m and m.group(2).strip() not in ("", "null", "~", "''", '""', "[]", "{}"):
        line = m.group(1) + "<set>" + ("\n" if line.endswith("\n") else "")
    return SECRET_VALUE.sub(lambda mm: mm.group(0)[:4] + "<masked>", line)


def read_text(fd, size, head=None, tail=None):
    """The text lines of an open file (head/tail or all, capped), masked."""
    if head is None and tail is None and size > MAX_BYTES:
        raise Refused(f"{size} bytes is over {MAX_BYTES}: use --tail N or --head N")
    out = []
    with os.fdopen(os.dup(fd), "r", encoding="utf-8", errors="replace", newline="") as f:
        if tail is not None:
            if size > MAX_BYTES:                          # read only the end of a big log
                f.seek(size - MAX_BYTES)
                f.readline()
            lines = f.readlines()[-tail:] if tail else []
        else:
            lines = []
            for line in f:
                if head is not None and len(lines) >= head:
                    break
                lines.append(line)
        out = [mask(l) for l in lines]
    return out


def sha256_of(fd):
    h = hashlib.sha256()
    with os.fdopen(os.dup(fd), "rb") as f:
        f.seek(0)
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


ALLOWED_SQL = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
if hasattr(sqlite3, "SQLITE_RECURSIVE"):
    ALLOWED_SQL.add(sqlite3.SQLITE_RECURSIVE)


def authorizer(action, *_):
    """Only reading: no ATTACH (it would create files as root), no PRAGMA, no write, no VACUUM INTO."""
    return sqlite3.SQLITE_OK if action in ALLOWED_SQL else sqlite3.SQLITE_DENY


def copy_db(wal_fd, fd, tmp):
    """Copy the open database (and its -wal, opened the same careful way, closed here) into the private temp folder."""
    dst = os.path.join(tmp, "db")
    with os.fdopen(os.dup(fd), "rb") as src, open(dst, "wb") as out:
        src.seek(0)
        shutil.copyfileobj(src, out)
    if wal_fd is not None:
        with os.fdopen(wal_fd, "rb") as src, open(dst + "-wal", "wb") as out:
            shutil.copyfileobj(src, out)
    return dst


def query(dbfile, sql=None, tables=False):
    """Rows of one read-only statement (or the table list) on a database file that is our own private copy."""
    con = sqlite3.connect(dbfile)
    try:
        con.execute("PRAGMA query_only = 1")
        names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        con.set_authorizer(authorizer)
        t_end = time.monotonic() + SQL_SECONDS
        con.set_progress_handler(lambda: 1 if time.monotonic() > t_end else 0, 10000)   # a runaway query is cut
        if tables:
            rows = []
            for n in names:
                q = '"' + n.replace('"', '""') + '"'
                rows.append((n, con.execute(f"SELECT count(*) FROM {q}").fetchone()[0]))
            return ["table", "rows"], rows
        if not isinstance(sql, str) or not sql.strip():
            raise Refused("--sql needs one SELECT statement")
        try:
            cur = con.execute(sql)
        except sqlite3.DatabaseError as e:
            raise Refused(f"sql refused or invalid: {e}")
        cols = [d[0] for d in (cur.description or [])]
        rows = cur.fetchmany(MAX_ROWS + 1)
        return cols, rows
    finally:
        con.close()


def tsv(v):
    if v is None:
        return "NULL"
    if isinstance(v, bytes):
        return f"<{len(v)} bytes>"
    return mask(str(v)).replace("\t", " ").replace("\n", "\\n")


def parse(argv):
    """argv -> dict. Pure (Refused on a bad call)."""
    if argv == ["--list"]:
        return {"mode": "list"}
    if len(argv) < 2:
        raise Refused("usage: aibridge-readstack STACK FILE [--tail N|--head N|--sha256|--stat|--tables|--sql QUERY] | --list")
    stack, name, rest = argv[0], argv[1], argv[2:]
    kind, rel = check_file(name)
    a = {"stack": stack, "rel": stack_relpath(stack, rel), "kind": kind, "mode": "cat", "n": None, "sql": None}
    if rest:
        opt = rest[0]
        if opt in ("--tail", "--head") and len(rest) == 2 and rest[1].isdigit() and 0 < int(rest[1]) <= MAX_LINES:
            a["mode"], a["n"] = opt[2:], int(rest[1])
        elif opt in ("--sha256", "--stat", "--tables") and len(rest) == 1:
            a["mode"] = opt[2:]
        elif opt == "--sql" and len(rest) == 2:
            a["mode"], a["sql"] = "sql", rest[1]
        else:
            raise Refused(f"bad options {' '.join(rest)!r} (N is 1-{MAX_LINES}; --sql takes one quoted statement)")
    if kind == "db" and a["mode"] in ("cat", "tail", "head"):
        raise Refused(f"{name} is a database: use --tables, --sql, --sha256 or --stat")
    if kind != "db" and a["mode"] in ("tables", "sql"):
        raise Refused(f"{name} is not a database")
    return a


def run(argv, out=sys.stdout):
    a = parse(argv)
    if a["mode"] == "list":
        root = root_dir()
        try:
            stacks = sorted(d for d in os.listdir(os.path.join(root, "stacks"))
                            if STACK_OK.fullmatch(d) and os.path.isdir(os.path.join(root, "stacks", d)))
        except OSError:
            stacks = []
        out.write("stacks: main " + " ".join(stacks) + "\n")
        out.write("files: " + " ".join(sorted(TEXT | DBS)) + " persist/skills/<path>/SKILL.md\n")
        return 0
    root = root_dir()
    fd, st = open_nofollow(root, a["rel"])
    try:
        if a["mode"] == "stat":
            out.write(f"{a['rel']} size={st.st_size} mtime={time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime))} "
                      f"uid={st.st_uid} gid={st.st_gid} mode={stat.filemode(st.st_mode)}\n")
        elif a["mode"] == "sha256":
            out.write(f"{sha256_of(fd)}  {a['rel']}\n")
        elif a["kind"] == "db":
            try:
                wal = open_nofollow(root, a["rel"] + "-wal")[0]
            except Refused:
                wal = None                                     # no -wal (or an odd one): the main file alone
            tmp = tempfile.mkdtemp(prefix="readstack-")       # 0700, root's
            try:
                dbf = copy_db(wal, fd, tmp)
                cols, rows = query(dbf, a["sql"], a["mode"] == "tables")
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
            out.write("\t".join(cols) + "\n")
            for r in rows[:MAX_ROWS]:
                out.write("\t".join(tsv(v) for v in r) + "\n")
            if len(rows) > MAX_ROWS:
                out.write(f"... more than {MAX_ROWS} rows: narrow the query\n")
        else:
            n = a["n"]
            for line in read_text(fd, st.st_size, head=n if a["mode"] == "head" else None, tail=n if a["mode"] == "tail" else None):
                out.write(line)
    finally:
        os.close(fd)
    return 0


def main(argv):
    try:
        return run(argv)
    except Refused as e:
        sys.stderr.write(f"aibridge-readstack: {e}\n")
        return 2
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
