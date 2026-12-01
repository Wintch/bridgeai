#!/usr/bin/env python3
"""Offline test of the agenda runner's send-only route (WORKERS.md section 12): the Bot API method allowlist, the per-stack bot token
file (workers.json people.<stack>.bot_token_file, worker.py read_bot_file) and the operator's tool that makes it
(workers/bot_token_file.py).

No container, no network: a fake `docker` first in PATH that only logs (a send through the file must start none) and a fake Bot API
on 127.0.0.1 that logs every path it gets.
Covers: a method outside getMe/sendMessage is refused before anything is sent, and the workers build a Bot API URL in one place only;
getMe ok / 401 (bad_token, no_bot at once) / 500 and a closed port (down); the file is used only when it is this user's regular file,
mode 600, in a folder nobody else can write, small, with a token's shape and a numeric allowed user (a link, 640, a group-writable
folder, a FIFO, a bad token, no users, too big are each refused with their reason); the config refuses a file inside a workdir, a
persist or the repo, a relative path, '..', a file without bot_api or local_workdir, one file for two stacks; a reminder goes out
with the file's token to the file's users with no container and no persist read; `worker.py check` names the file's state and never
the token; bot_token_file.py create/check/remove: 600, only the two variables copied, the read-back hash, refusals (a linked .env, a
web-only .env, a folder others can write), and no token or chat id in its output.
Run: python3 -I worker_botfile_selftest.py
"""
import contextlib
import hashlib
import http.server
import io
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "workers"))
import revista_job  # noqa: E402
import worker  # noqa: E402

FAILS = []
TOOL = os.path.join(HERE, "workers", "bot_token_file.py")
FILE_TOKEN = "123456:file-token-AAAAAAAAAAAAAAAAAAAAAAAAAAAA"
PERSIST_TOKEN = "654321:persist-token-BBBBBBBBBBBBBBBBBBBBBBBBB"
BAD_TOKEN = "999999:revoked-token-CCCCCCCCCCCCCCCCCCCCCCCCC"
FILE_USERS = ("5550001", "5550002")


def ok(cond, what, detail=""):
    print(("ok   " if cond else "FAIL ") + what + ("" if cond else f"  {detail}"))
    if not cond:
        FAILS.append(what)


class Fake(http.server.BaseHTTPRequestHandler):
    seen = []
    status = 200

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        Fake.seen.append({"path": self.path, "body": body})
        code = 401 if BAD_TOKEN in self.path else Fake.status
        data = json.dumps({"ok": code == 200, "result": {}}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE_CTL/docker.log"
exit 125
"""


def write(path, text, mode=0o600):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, mode)


def tool(*args):
    r = subprocess.run([sys.executable, "-I", TOOL, *args], capture_output=True, text=True, timeout=30)
    return r.returncode, r.stdout + r.stderr


def no_secret(text):
    return FILE_TOKEN not in text and PERSIST_TOKEN not in text and not any(u in text for u in FILE_USERS)


def test_allowlist(base):
    Fake.seen.clear()
    refused = []
    for m in ("logOut", "close", "setWebhook", "deleteWebhook", "getUpdates", "sendDocument", "getChat", "", "getMe/../logOut",
              "sendMessage?x=1", "GETME"):
        try:
            revista_job.bot_call(base, FILE_TOKEN, m, {})
        except revista_job.BotMethodRefused as e:
            refused.append(m)
            if FILE_TOKEN in str(e):
                refused.append("LEAK")
    ok(len(refused) == 11 and not Fake.seen, "allowlist: every method outside getMe/sendMessage is refused before a request is made",
       (refused, Fake.seen))
    ok(revista_job.BOT_METHODS == frozenset(("getMe", "sendMessage")), "allowlist: exactly getMe and sendMessage")
    tricks = [revista_job.bot_call(base, t, "sendMessage", {}) for t in
              ("1:x/logOut?", "1:x/logOut#", "1:x%2FlogOut", "1:x/../../bot2:y/close", "1:x\nHost: y", "", None)]
    ok(all(r == (False, -1) for r in tricks) and not Fake.seen and worker.bot_answers(base, "1:x/close?") == "bad_token",
       "allowlist: a token with '/', '?', '#', '%' or a newline is never put in a path (the method cannot be changed through it)",
       (tricks, Fake.seen))
    saved = {k: os.environ.get(k) for k in ("http_proxy", "HTTP_PROXY", "no_proxy", "NO_PROXY")}
    os.environ.update(http_proxy="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9", no_proxy="", NO_PROXY="")
    try:
        via_env = revista_job.bot_call(base, FILE_TOKEN, "getMe", {})
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    ok(via_env == (True, 200), "allowlist: a proxy in the environment is not used (the URL carries the token)", via_env)
    Fake.seen.clear()
    good, code = revista_job.bot_call(base, FILE_TOKEN, "getMe", {})
    sent = revista_job.send_telegram(base, FILE_TOKEN, ["5550001"], "hola")
    ok(good and code == 200 and sent == (1, 0, 1) and [x["path"].rsplit("/", 1)[1] for x in Fake.seen] == ["getMe", "sendMessage"],
       "allowlist: getMe and sendMessage go through", Fake.seen)
    # one place builds a Bot API URL: any other '/bot{...}' in the workers' code would bypass the list
    hits = []
    for name in sorted(os.listdir(os.path.join(HERE, "workers"))):
        if name.endswith(".py"):
            src = open(os.path.join(HERE, "workers", name)).read()
            hits += [(name, m.start()) for m in re.finditer(r"/bot\{|/bot%s|/bot\" *\+|api\.telegram\.org", src)]
    ok(len(hits) == 1 and hits[0][0] == "revista_job.py", "allowlist: the workers build a Bot API URL only in revista_job.bot_call", hits)
    ok(re.search(r"BOT_METHODS\s*=", open(os.path.join(HERE, "workers", "worker.py")).read()) is None,
       "allowlist: worker.py does not define its own list")


def test_answers(base):
    Fake.status = 200
    a1 = worker.bot_answers(base, FILE_TOKEN)
    a2 = worker.bot_answers(base, BAD_TOKEN)
    Fake.status = 500
    a3 = worker.bot_answers(base, FILE_TOKEN)
    Fake.status = 200
    a4 = worker.bot_answers("http://127.0.0.1:9", FILE_TOKEN, timeout=2)
    ok((a1, a2, a3, a4) == ("ok", "bad_token", "down", "down"), "getMe: ok, 401 = bad_token, 500 and a closed port = down",
       (a1, a2, a3, a4))


def test_read_file(tmp):
    d = os.path.join(tmp, "bots")
    os.makedirs(d, mode=0o700)
    os.chmod(d, 0o700)
    good = os.path.join(d, "ana.env")
    write(good, f"# comment\nTELEGRAM_BOT_TOKEN={FILE_TOKEN}\nTELEGRAM_ALLOWED_USERS={','.join(FILE_USERS)}\nOTHER=x\n")
    bot, why = worker.read_bot_file(good)
    ok(bot == {"token": FILE_TOKEN, "chats": list(FILE_USERS)} and why == "", "file: a 600 file of this user is read (token, users)",
       (bot, why))
    cases = []
    os.symlink(good, os.path.join(d, "link.env"))
    cases.append(("link.env", "bot_file_unreadable"))
    write(os.path.join(d, "g.env"), f"TELEGRAM_BOT_TOKEN={FILE_TOKEN}\nTELEGRAM_ALLOWED_USERS=1\n", 0o640)
    cases.append(("g.env", "bot_file_mode"))
    os.mkfifo(os.path.join(d, "fifo.env"), 0o600)
    cases.append(("fifo.env", "bot_file_type"))
    write(os.path.join(d, "t.env"), "TELEGRAM_BOT_TOKEN=not a token\nTELEGRAM_ALLOWED_USERS=1\n")
    cases.append(("t.env", "bot_file_token"))
    write(os.path.join(d, "u.env"), f"TELEGRAM_BOT_TOKEN={FILE_TOKEN}\nTELEGRAM_ALLOWED_USERS=@someone\n")
    cases.append(("u.env", "bot_file_users"))
    write(os.path.join(d, "big.env"), f"TELEGRAM_BOT_TOKEN={FILE_TOKEN}\n" + "#" * 5000 + "\n")
    cases.append(("big.env", "bot_file_size"))
    cases.append(("none.env", "bot_file_missing"))
    got = {n: worker.read_bot_file(os.path.join(d, n)) for n, _ in cases}
    ok(all(got[n] == (None, w) for n, w in cases), "file: a link, 640, a FIFO, a bad token, no numeric user, too big, missing: "
       "each refused with its reason", {n: got[n][1] for n, _ in cases})
    ok(worker.read_bot_file("relative/x.env") == (None, "bot_file_path"), "file: a relative path is refused")
    os.chmod(d, 0o770)
    ok(worker.read_bot_file(good) == (None, "bot_file_dir"), "file: a folder others can write is refused (the file could be swapped)")
    os.chmod(d, 0o700)
    return good


def test_config(tmp, base, good):
    sp = os.path.join(tmp, "spaces")
    wd = {s: os.path.join(sp, s, "workdir") for s in ("ana", "bob")}
    raw = {"image": "img:t", "apply": "docker", "state_dir": os.path.join(tmp, "state"), "types": {},
           "people": {"ana": {"local_workdir": wd["ana"], "bot_api": base, "bot_token_file": good},
                      "bob": {"local_workdir": wd["bob"]}}}
    ok(worker.validate(raw) == [], "config: bot_token_file with local_workdir and bot_api is valid", worker.validate(raw))
    rv = json.loads(json.dumps(raw))
    del rv["people"]["ana"]["bot_api"]
    rv["people"]["ana"]["jobs"] = {"revista": {"local_hub": "/srv/hub/ana", "bot_api": base}}
    rv["types"] = {"revista": {"schedule": "*-*-* 07:30:00"}}
    ok(worker.validate(rv) == [], "config: the revista's bot_api counts as the route", worker.validate(rv))
    home = json.loads(json.dumps(raw))
    home["people"]["ana"]["bot_token_file"] = "~/.config/aibridge-workers/bots/ana.env"
    ok(worker.validate(home) == [], "config: ~/... is accepted", worker.validate(home))
    bad_paths = {"in workdir": os.path.join(wd["ana"], "tok.env"), "in persist": os.path.join(sp, "ana", "persist", ".env"),
                 "in other workdir": os.path.join(wd["bob"], "x.env"), "in repo": os.path.join(HERE, "workers", "ana.env"),
                 "relative": "bots/ana.env", "dotdot": "/etc/aibridge-workers/../x.env", "root": "/",
                 "in the person's space": os.path.join(sp, "ana", "bot.env"), "in state_dir": os.path.join(tmp, "state", "ana.env"),
                 "in hub": "/srv/hub/bob/x.env", "through a link into persist": os.path.join(tmp, "lnk", "ana.env")}
    os.makedirs(os.path.join(sp, "ana", "persist"), exist_ok=True)
    os.symlink(os.path.join(sp, "ana", "persist"), os.path.join(tmp, "lnk"))
    for what, p in bad_paths.items():
        b = json.loads(json.dumps(raw))
        b["people"]["ana"]["bot_token_file"] = p
        b["people"]["bob"]["jobs"] = {"revista": {"local_hub": "/srv/hub/bob"}}
        errs = worker.validate(b)
        ok(any("people.ana.bot_token_file" in e for e in errs), f"config: a bot_token_file {what} is refused", errs)
    b = json.loads(json.dumps(raw))
    del b["people"]["ana"]["bot_api"]
    ok(any("needs local_workdir and a bot_api" in e for e in worker.validate(b)), "config: bot_token_file without bot_api is refused")
    b = json.loads(json.dumps(raw))
    b["people"]["cid"] = {"remote_workdir": "aibridge/stacks/cid/workdir", "bot_token_file": "/etc/x/cid.env", "jobs": {}}
    ok(any("people.cid.bot_token_file" in e for e in worker.validate(b)), "config: bot_token_file without local_workdir is refused")
    b = json.loads(json.dumps(raw))
    b["people"]["bob"].update(bot_api=base, bot_token_file=good)
    ok(any("one file per bot" in e for e in worker.validate(b)), "config: one file for two stacks is refused")
    return raw, wd


def test_send(tmp, raw, wd, good):
    shims, ctl = os.path.join(tmp, "shims"), os.path.join(tmp, "ctl")
    os.makedirs(shims)
    os.makedirs(ctl)
    write(os.path.join(shims, "docker"), FAKE_DOCKER, 0o755)
    os.environ.update(PATH=shims + os.pathsep + os.environ.get("PATH", ""), FAKE_CTL=ctl, HOME=os.path.join(tmp, "home"),
                      BUS_CONFIG=os.path.join(tmp, "no-bus.json"))
    for s in ("ana", "bob"):
        os.makedirs(wd[s], exist_ok=True)
        write(os.path.join(os.path.dirname(wd[s]), "persist", ".env"),
              f"TELEGRAM_BOT_TOKEN={PERSIST_TOKEN}\nTELEGRAM_ALLOWED_USERS=7770001\nNVIDIA_API_KEY=never\n")
    path = os.path.join(tmp, "workers.json")
    json.dump(raw, open(path, "w"))
    cfg = worker.load_config(path)
    Fake.seen.clear()
    bot, reason, counts = worker.send_ready(cfg, "ana")
    ok(bot and bot["token"] == FILE_TOKEN and bot["chats"] == list(FILE_USERS) and reason == "",
       "send: with bot_token_file the token and users come from the file, not from persist", (reason, counts))
    st = worker.send_state(cfg, "ana", now=int(time.time()))
    calls = open(os.path.join(ctl, "docker.log")).read() if os.path.exists(os.path.join(ctl, "docker.log")) else ""
    ok(st == "ok" and calls == "" and [x["path"] for x in Fake.seen] == [f"/bot{FILE_TOKEN}/getMe"],
       "send: the delivery check is one getMe with the file's token and starts no container", (st, calls, Fake.seen))
    e = {"id": "r1", "type": "recordatorio", "params": {"text": "tomar agua"}, "label": "agua", "tz": "America/Argentina/Buenos_Aires"}
    Fake.seen.clear()
    state, why, counts, info = worker.run_recordatorio(cfg, "ana", e, "agua", "09:00", "es")
    sends = [x for x in Fake.seen if x["path"].endswith("/sendMessage")]
    ok(state == "listo" and {x["body"]["chat_id"] for x in sends} == set(FILE_USERS) and all(FILE_TOKEN in x["path"] for x in sends)
       and not os.path.exists(os.path.join(ctl, "docker.log")) and no_secret(json.dumps(counts)),
       "send: a reminder goes to the file's users with the file's token, no container, no token in its counts", (state, why, counts))
    os.chmod(good, 0o644)
    worker.note_send(cfg, "ana", "ok", now=1)          # stale: the next look checks again
    bot, reason, counts = worker.send_ready(cfg, "ana")
    st = worker.send_state(cfg, "ana", now=int(time.time()))
    ok(bot is None and reason == "no_bot" and counts.get("bot_file") == "bot_file_mode" and st == "no_bot",
       "send: a file that became 644 is not used: no_bot (gateway aviso refuses), never a fallback to persist", (reason, counts, st))
    os.chmod(good, 0o600)
    write(good, f"TELEGRAM_BOT_TOKEN={BAD_TOKEN}\nTELEGRAM_ALLOWED_USERS={FILE_USERS[0]}\n")
    worker.note_send(cfg, "ana", "ok", now=1)
    st = worker.send_state(cfg, "ana", now=int(time.time()))
    ok(st == "no_bot", "send: a token the server answers 401 to (revoked) is no_bot at the first check", st)
    write(good, f"TELEGRAM_BOT_TOKEN={FILE_TOKEN}\nTELEGRAM_ALLOWED_USERS={','.join(FILE_USERS)}\n")
    twin = os.path.join(os.path.dirname(good), "bob.env")
    write(twin, f"TELEGRAM_BOT_TOKEN={FILE_TOKEN}\nTELEGRAM_ALLOWED_USERS=7770009\n")
    cfg["people"]["bob"].update(bot_api=cfg["people"]["ana"]["bot_api"], bot_token_file=twin)
    ra, rb = worker.send_ready(cfg, "ana"), worker.send_ready(cfg, "bob")
    out0 = io.StringIO()
    with contextlib.redirect_stdout(out0):
        rc0 = worker.cmd_check(cfg, False, try_send=True)
    ok(ra[0] is None and rb[0] is None and ra[2].get("bot_file") == rb[2].get("bot_file") == "bot_file_shared" and rc0 == 4
       and "bot_file_shared (the same bot as bob's file" in out0.getvalue() and no_secret(out0.getvalue()),
       "send: two stacks' files with the same bot are both refused (one was made from the wrong .env)", (ra[1:], rb[1:], out0.getvalue()))
    os.unlink(twin)
    del cfg["people"]["bob"]["bot_token_file"], cfg["people"]["bob"]["bot_api"]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc1 = worker.cmd_check(cfg, False, try_send=True)
    os.chmod(good, 0o640)
    out2 = io.StringIO()
    with contextlib.redirect_stdout(out2):
        rc2 = worker.cmd_check(cfg, False, try_send=False)
        rc3 = worker.cmd_check(cfg, False, try_send=True)
    os.chmod(good, 0o600)
    ok(rc1 == 0 and "bot file ana: ok (2 allowed user(s)); getMe ok" in out.getvalue() and no_secret(out.getvalue()),
       "check --send: the file's state and getMe, no token or chat id", out.getvalue())
    ok(rc2 == 0 and rc3 == 4 and "bot file ana: NOT USED: bot_file_mode" in out2.getvalue(),
       "check: a bad file is reported (rc 0, so install.sh goes on); with --send it fails (rc 4)", (rc2, rc3, out2.getvalue()))
    return cfg


def test_tool(tmp, cfg):
    me = pwd.getpwuid(os.getuid()).pw_name
    env = os.path.join(tmp, "stack", "persist", ".env")
    write(env, f"TELEGRAM_BOT_TOKEN={FILE_TOKEN}\nTELEGRAM_ALLOWED_USERS={FILE_USERS[0]}, {FILE_USERS[1]}\nNVIDIA_API_KEY=keep-out\n"
               "GEMINI_API_KEY=keep-out\n")
    os.makedirs(os.path.join(tmp, "etc"), mode=0o755)
    to = os.path.join(tmp, "etc", "bots", "ana.env")
    rc, out = tool("create", "--env", env, "--to", to, "--owner", me)
    st = os.stat(to) if os.path.exists(to) else None
    dst = os.stat(os.path.dirname(to))
    body = open(to).read() if st else ""
    ok(rc == 0 and st and oct(st.st_mode & 0o777) == "0o600" and oct(dst.st_mode & 0o777) == "0o750"
       and body == f"TELEGRAM_BOT_TOKEN={FILE_TOKEN}\nTELEGRAM_ALLOWED_USERS={','.join(FILE_USERS)}\n",
       "tool create: a 600 file in a new 750 folder, only the two variables (no provider key)", (rc, out, body.count("\n")))
    want = hashlib.sha256(FILE_TOKEN.encode()).hexdigest()[:12]
    ok(f"token_sha256={want} (the .env's: {want}) users=2" in out and no_secret(out), "tool create: prints the read-back hash and a count, "
       "never the token or a chat id", out)
    ok(worker.read_bot_file(to)[0] is not None, "tool create: the runner accepts the file it made")
    rc, out = tool("check", "--env", env, "--to", to)
    ok(rc == 0 and out.startswith("same:") and no_secret(out), "tool check: same", out)
    write(env, f"TELEGRAM_BOT_TOKEN={FILE_TOKEN}\nTELEGRAM_ALLOWED_USERS={FILE_USERS[0]}\n")
    rc, out = tool("check", "--env", env, "--to", to)
    ok(rc == 1 and out.startswith("differs (users)") and no_secret(out), "tool check: a changed allowed-users list differs (rc 1)", out)
    link = os.path.join(tmp, "stack", "persist", "link.env")
    os.symlink(env, link)
    rc, out = tool("create", "--env", link, "--to", to, "--owner", me)
    ok(rc == 2 and "link is refused" in out, "tool create: a linked .env is refused", out)
    web = os.path.join(tmp, "stack", "persist", "web.env")
    write(web, "WEB_ONLY=1\n")
    rc, out = tool("create", "--env", web, "--to", os.path.join(tmp, "etc", "bots", "web.env"), "--owner", me)
    ok(rc == 2 and "web-only" in out and not os.path.exists(os.path.join(tmp, "etc", "bots", "web.env")),
       "tool create: a .env without a bot token (a web-only stack) is refused, no file made", out)
    os.chmod(os.path.dirname(to), 0o770)
    rc, out = tool("create", "--env", env, "--to", to, "--owner", me)
    os.chmod(os.path.dirname(to), 0o750)
    ok(rc == 2 and "writable by nobody else" in out, "tool create: a folder others can write is refused", out)
    rc, out = tool("create", "--env", env, "--to", "etc/rel.env", "--owner", me)
    ok(rc == 2, "tool create: a relative --to is refused", out)
    ok(not [n for n in os.listdir(os.path.dirname(to)) if ".tmp-" in n], "tool create: no temp file left behind")
    other = os.path.join(tmp, "etc", "bots", "notes.txt")
    write(other, "not a bot file\n", 0o644)
    rc, out = tool("create", "--env", env, "--to", other, "--owner", me)
    rc2, out2 = tool("remove", "--to", other)
    ok(rc == 2 and rc2 == 2 and open(other).read() == "not a bot file\n" and "refused to replace" in out and "refused to remove" in out2,
       "tool: create never replaces and remove never deletes a file that is not a bot token file", (out, out2))
    hard = os.path.join(tmp, "stack", "persist", "hard.env")
    os.link(env, hard)
    rc, out = tool("create", "--env", hard, "--to", to, "--owner", me)
    os.unlink(hard)
    ok(rc == 2 and "hard links" in out, "tool create: a .env with another hard link is refused", out)
    rc, out = tool("remove", "--to", to)
    rc2, out2 = tool("remove", "--to", to)
    ok(rc == 0 and not os.path.exists(to) and rc2 == 1, "tool remove: removes the file; a second remove says nothing to remove", out2)
    cfg["people"]["ana"]["bot_token_file"] = to
    worker.note_send(cfg, "ana", "ok", now=1)
    ok(worker.send_state(cfg, "ana", now=int(time.time())) == "no_bot", "tool remove: the runner then says no_bot for that stack")


def main():
    tmp = tempfile.mkdtemp(prefix="botfile-selftest-")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        test_allowlist(base)
        test_answers(base)
        good = test_read_file(tmp)
        raw, wd = test_config(tmp, base, good)
        cfg = test_send(tmp, raw, wd, good)
        test_tool(tmp, cfg)
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    if FAILS:
        print(f"{len(FAILS)} FAILED")
        return 1
    print("all send-only route checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
