#!/usr/bin/env python3
"""Offline checks for jobpush.py with a fake scan, a fake triage and temp prefs (no node, no network, no tokens).
Run: python3 -I jobpush_selftest.py
The expected texts in other languages are in locales/<tag>/jobpush_selftest.data.json. Most cases run for a stack whose "lang" is "es"."""
import fcntl, importlib.util, json, os, subprocess, sys, tempfile, textwrap, time
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
for _v in ("AIBRIDGE_LOCALES_DIR", "AIBRIDGE_LANGS", "JOBPUSH_LANG"):
    os.environ.pop(_v, None)
ES, RU, EN = (json.load(open(f"{HERE}/locales/{c}/jobpush_selftest.data.json", encoding="utf-8")) for c in ("es", "ru", "en"))
os.environ["TZ"] = "UTC"; time.tzset()   # the night job refuses 12:00-21:00 local: the default test time (08:00 UTC) must not depend on the machine's zone
import atexit, shutil
tmp = tempfile.mkdtemp(prefix="jp-")
atexit.register(shutil.rmtree, tmp, True)
MARKER = "jp-fake-scan-marker-" + os.path.basename(tmp)   # unique per run: two selftests at once never see each other's sleeper   # no "jobpush" in any path: scan_running ignores command lines that have it
fails = []
def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")

PIPE0 = "# Pipeline - Pending URLs\n\n## Pending\n\n## Processed\n"
# The fake scan: appends FAKE_SCAN_NEW (lines separated by \\n) to data/pipeline.md like scan.mjs does, prints a summary.
open(f"{tmp}/fakescan.py", "w").write(textwrap.dedent('''
    import os, sys, time
    n = os.environ.get("FAKE_SCAN_NEW", "")
    lines = [l for l in n.split("\\n") if l]
    if os.environ.get("FAKE_SCAN_SLEEP"):
        time.sleep(float(os.environ["FAKE_SCAN_SLEEP"]))
    open("data/ran", "a").write("x")
    open("data/sawrunning", "w").write("1" if os.path.exists("data/.jobpush-running") else "0")
    open("data/sawprescan", "w").write("1" if os.path.exists("data/.jobpush-prescan.json") else "0")
    if lines:
        t = open("data/pipeline.md").read()
        i = t.index("\\n## Processed")
        open("data/pipeline.md", "w").write(t[:i] + "\\n" + "\\n".join(lines) + "\\n" + t[i:])
    if os.environ.get("FAKE_SCAN_NOSUMMARY") != "1":
        print("Companies scanned:     9")
        print("Total jobs found:      15130")
        print("New offers added:      " + os.environ.get("FAKE_SCAN_SUMMARY", str(len(lines))))
    sys.exit(int(os.environ.get("FAKE_SCAN_RC", "0")))
'''))
# The fake triage: JSON like buscar-empleos --revisar --json; the verdict of a url comes from FAKE_VERDICTS (json), default ok.
open(f"{tmp}/fakerev.py", "w").write(textwrap.dedent('''
    import json, os, sys
    if os.environ.get("FAKE_REVISAR_FAIL") == "1":
        sys.exit(3)
    if os.environ.get("FAKE_REVISAR_KILLPARENT") == "1":
        import signal
        os.kill(os.getppid(), signal.SIGKILL)
        import time; time.sleep(5)
        sys.exit(0)
    if os.environ.get("FAKE_REVISAR_RAW") is not None:
        print(os.environ["FAKE_REVISAR_RAW"])
        sys.exit(0)
    v = json.loads(os.environ.get("FAKE_VERDICTS", "{}"))
    urls = [a for a in sys.argv[1:] if a.startswith("http")]
    open(os.environ["FAKE_REVISAR_LOG"], "a").write(str(len(urls)) + "\\n")
    texts = json.loads(os.environ.get("FAKE_TEXTS", "{}"))
    print(json.dumps([dict({"url": u, "title": "t", "verdict": v.get(u, "ok"), "why": "fake"},
                           **({"text": "posting " + u + " " + texts.get(u, "")} if "--texto" in sys.argv and v.get(u, "ok") == "ok" else {}))
                      for u in urls]))
'''))
# The fake chain (scheduled-chain.mjs): records its arguments, appends FAKE_SCAN_NEW to data/pipeline.md, prints FAKE_CHAIN_OUT
# (the whole stdout, set by the test) and exits with FAKE_CHAIN_RC.
open(f"{tmp}/fakechain.py", "w").write(textwrap.dedent('''
    import os, sys, time
    open("data/chainargs", "a").write(" ".join(sys.argv[1:]) + "\\n")
    open("data/sawrunning", "w").write("1" if os.path.exists("data/.jobpush-running") else "0")
    if os.environ.get("FAKE_SCAN_SLEEP"):
        time.sleep(float(os.environ["FAKE_SCAN_SLEEP"]))
    lines = [l for l in os.environ.get("FAKE_SCAN_NEW", "").split("\\n") if l]
    if lines:
        t = open("data/pipeline.md").read()
        i = t.index("\\n## Processed")
        open("data/pipeline.md", "w").write(t[:i] + "\\n" + "\\n".join(lines) + "\\n" + t[i:])
    print(os.environ.get("FAKE_CHAIN_OUT", ""))
    sys.exit(int(os.environ.get("FAKE_CHAIN_RC", "0")))
'''))
SECRET = "Zeta Secret Corp"   # stands for a label of the person's own application history: it may reach the chat, never the log


def chain_json(status="ok", new=0, steps=None, closing=(), expired=(), **kw):
    d = {"status": status, "startedAt": "2030-01-01T00:00:00.000Z", "finishedAt": "2030-01-01T00:19:00.000Z",
         "newAdded": {"scan": new, "navent": None}, "newAddedTotal": new, "pendingBefore": 0, "pendingInbox": new,
         "expired": list(expired), "closingSoon": list(closing), "overdue": [],
         "steps": steps or [{"name": "scan", "ok": True, "exitCode": 0, "signal": None, "timedOut": False, "seconds": 578.3},
                            {"name": "liveness", "ok": True, "exitCode": 1, "signal": None, "timedOut": False, "seconds": 301.2},
                            {"name": "closing", "ok": True, "exitCode": 0, "signal": None, "timedOut": False, "seconds": 0.4}]}
    d.update(kw)
    return json.dumps(d)


def closing_row(num, days, company=SECRET, role="Secret Role"):
    return {"num": num, "company": company, "role": role, "status": "Evaluated", "source": "notes", "closes": "2030-01-07", "daysLeft": days, "marker": "closes"}


def expired_row(i):
    return {"label": f"#{i} {SECRET} {i} · Secret Role (Applied)", "url": f"https://example.com/applied/{i}", "reason": "ATS API 404"}


def offer(i, role=None, company=None):
    return f"- [ ] https://example.com/jobs/{i} | {company or 'Acme ' + str(i)} | {role or 'Role ' + str(i)} | Remote"


class Case:
    def __init__(self, avisos=None, lang=None, gw_lang=None, chain=False, portals=None):
        self.root = tempfile.mkdtemp(dir=tmp, prefix="jf-")
        os.makedirs(f"{self.root}/data")
        open(f"{self.root}/scan.mjs", "w").write("")
        if chain:
            open(f"{self.root}/scheduled-chain.mjs", "w").write("")
        if portals is not None:
            open(f"{self.root}/portals.yml", "w").write(portals)
        open(f"{self.root}/data/pipeline.md", "w").write(PIPE0)
        self.prefs = f"{self.root}/prefs.json"
        p = {k: v for k, v in (("avisos", avisos), ("lang", lang)) if v}
        json.dump(p, open(self.prefs, "w"))
        self.gw = f"{self.root}/gw.json"
        json.dump({"lang": gw_lang or "es"}, open(self.gw, "w"))
        self.revlog = f"{self.root}/revisar.log"

    def run(self, new=(), rc=0, verdicts=None, now=1_800_000_000, args=(), **env):
        e = dict(os.environ, JOBPUSH_ROOT=self.root, JOBPUSH_PREFS=self.prefs, GATEWAYS_CONFIG=self.gw, JOBPUSH_NOW=str(now),
                 JOBPUSH_SCAN_CMD=f"{sys.executable} {tmp}/fakescan.py", JOBPUSH_CHAIN_CMD=f"{sys.executable} {tmp}/fakechain.py",
                 JOBPUSH_REVISAR_CMD=f"{sys.executable} {tmp}/fakerev.py",
                 JOBPUSH_SCAN_PATTERN=MARKER, FAKE_SCAN_NEW="\n".join(new), FAKE_SCAN_RC=str(rc),
                 FAKE_VERDICTS=json.dumps(verdicts or {}), FAKE_REVISAR_LOG=self.revlog, JOBPUSH_HERMES_CONFIG=f"{tmp}/no-hermes-config.yaml")   # hermetic: never the dev machine's ~/.hermes
        e.update({k: str(v) for k, v in env.items()})
        r = subprocess.run([sys.executable, "-I", f"{HERE}/jobpush.py", *args], env=e, capture_output=True, text=True, timeout=60)
        self.stderr = r.stderr
        return r.stdout

    def data(self, name):
        try:
            return open(f"{self.root}/data/{name}", encoding="utf-8").read()
        except OSError:
            return None

    def ran(self):
        return len(self.data("ran") or "")

    def state(self):
        return json.loads(self.data(".jobpush-state.json") or "{}")


U = lambda i: f"https://example.com/jobs/{i}"

# off: missing key, "no" -> nothing printed, no scan at all
for av in (None, "no"):
    c = Case(avisos=av)
    check(f"off ({av}): silent", c.run(new=[offer(1)]), "")
    check(f"off ({av}): the scan did not run", c.ran(), 0)

c = Case(avisos="nuevo")
os.unlink(f"{c.root}/scan.mjs")
check("no scan.mjs: silent and nothing created", (c.run(new=[offer(1)]), c.ran()), ("", 0))

# nuevo, 2 new, one kept
c = Case(avisos="nuevo")
out = c.run(new=[offer(1, "Environment Artist", "Studio One"), offer(2, "3D Render Artist", "Studio Two")], verdicts={U(2): "excluida"})
check("nuevo: first line", out.splitlines()[0], ES["found_one"])
check("nuevo: the kept offer as role — company — full url", f"Environment Artist — Studio One — {U(1)}" in out, True)
check("nuevo: the dropped one is not named", "Studio Two" in out or U(2) in out, False)
check("nuevo: the offer to evaluate and how to change", (ES["evaluate_word"] in out, ES["alerts_choices"] in out), (True, True))
check("nuevo: plain text, no markdown table or bold", any(ch in out for ch in ("|||", "**", "---")), False)
pl = c.data("push-last.md")
check("push-last.md: both urls, one offered", (U(1) in pl, U(2) in pl, pl.count("offered: yes"), "excluida" in pl), (True, True, 1, True))
log = c.data("jobpush.log")
check("jobpush.log: one metadata line, counts only", (len(log.splitlines()), "new=2 kept=1" in log, "Studio" in log or "example.com" in log), (1, True, False))
check("state: last message time", c.state().get("last_message"), 1_800_000_000)
check("triage got the urls once", open(c.revlog).read().split(), ["2"])

# the diff, not the summary's number, decides what is new
c = Case(avisos="nuevo")
out = c.run(new=[offer(1)], FAKE_SCAN_SUMMARY=5)
check("diff beats the summary number", (ES["found_one_start"] in out, "new=1 " in c.data("jobpush.log")), (True, True))
# checked and struck lines are not new offers
c = Case(avisos="nuevo")
out = c.run(new=["- [x] https://example.com/jobs/9 | Old | Done", "- [ ] ~~https://example.com/jobs/8 | Gone | Role~~"])
check("checked / struck lines are not offers", out, "")

# nuevo with nothing: silent; diario with nothing: one line with the count
c = Case(avisos="nuevo")
check("nuevo, 0 new: silent", c.run(), "")
check("nuevo, 0 new: the scan did run", c.ran(), 1)
c = Case(avisos="diario")
out = c.run()
check("diario, 0 new: one line with the number checked", out, ES["checked_none"] + "\n")
c = Case(avisos="diario")
out = c.run(new=[offer(1)], verdicts={U(1): "muerta"})
check("diario, new but none passes: one line", out, ES["checked_filtered"] + "\n")
c = Case(avisos="nuevo")
check("nuevo, new but none passes: silent", c.run(new=[offer(1)], verdicts={U(1): "muerta"}), "")

# languages
c = Case(avisos="nuevo", lang="ru")
out = c.run(new=[offer(1), offer(2), offer(3)])
check("ru: header", out.splitlines()[0], RU["found_three"])
check("ru: asks to evaluate and how to change", (RU["evaluate_word"] in out, RU["alerts_choices"] in out), (True, True))
c = Case(avisos="diario", lang="ru")
check("ru: diario, nothing", c.run(), RU["checked_none"] + "\n")
c = Case(avisos="nuevo", lang="en")
out = c.run(new=[offer(1), offer(2)])
check("en: header and ask", (out.splitlines()[0], 'Reply "evaluate"' in out), ("Found 2 new jobs that fit:", True))
c = Case(avisos="nuevo", lang="auto", gw_lang="ru")
check("lang auto: the stack's lang from gateways.json", c.run(new=[offer(1)]).startswith(RU["found_one_start"]), True)
c = Case(avisos="nuevo", lang="en", gw_lang="ru")
check("the person's /idioma beats the stack's lang", c.run(new=[offer(1)]).startswith("Found 1 new job"), True)
spec = importlib.util.spec_from_file_location("jp", f"{HERE}/jobpush.py")
jp = importlib.util.module_from_spec(spec); spec.loader.exec_module(jp)
check("ru plurals", [jp.found_header("ru", n, True).split()[1:3] for n in (1, 2, 5, 11, 21, 22, 25)],
      [[str(n), RU["plural_new"][form]] for n, form in ((1, 0), (2, 1), (5, 2), (11, 2), (21, 0), (22, 1), (25, 2))])
def messages(code, name):
    return json.load(open(f"{HERE}/locales/{code}/{name}", encoding="utf-8"))
check("every language has the same texts", {c: sorted(messages(c, "jobpush.json")) for c in ("es", "ru", "en")},
      {c: sorted(messages("en", "jobpush.json")) for c in ("es", "ru", "en")})
# no language set anywhere, or one the installation does not offer: English, or the installation's first
c = Case(avisos="nuevo")
json.dump({}, open(c.gw, "w"))
out = c.run(new=[offer(1)])
check("no language set anywhere: English", (out.splitlines()[0], EN["evaluate_word"] in out, EN["alerts_choices"] in out), (EN["found_one"], True, True))
c = Case(avisos="nuevo", lang="ru")
json.dump({"langs": ["es"]}, open(c.gw, "w"))
check("the person's language is taken inside the installation's set", c.run(new=[offer(1)]).splitlines()[0], ES["found_one"])
c = Case(avisos="nuevo", lang="es")
check("without the language packs: English", c.run(new=[offer(1)], AIBRIDGE_LOCALES_DIR=f"{tmp}/no-packs").splitlines()[0], EN["found_one"])

# more than five: five named, "+N more", all of them in push-last.md
c = Case(avisos="nuevo")
out = c.run(new=[offer(i) for i in range(1, 8)])
check("7 offers: five lines and +2", (sum(1 for l in out.splitlines() if "example.com" in l), ES["more_two"] in out), (5, True))
check("7 offers: push-last.md has all", c.data("push-last.md").count("offered: yes"), 7)

# the triage cannot run: the offers go out unverified, and the message says so
c = Case(avisos="nuevo")
out = c.run(new=[offer(1)], FAKE_REVISAR_FAIL=1)
check("triage failure: unverified, said so", (ES["unverified"] in out, U(1) in out), (True, True))

# scan failure: silent once, one message the second time, silent again, and again after a success
c = Case(avisos="nuevo")
r1 = c.run(rc=1, now=1_800_000_000)
r2 = c.run(rc=1, now=1_800_086_400)
r3 = c.run(rc=1, now=1_800_172_800)
check("failure 1 silent", r1, "")
check("failure 2: one message", r2, ES["daily_failed"] + "\n")
check("failure 3 silent", r3, "")
check("failure counters", (c.state()["failures"], c.state()["failure_notified"]), (3, True))
check("failure goes to stderr for the operator", "scan failed" in c.stderr, True)
c.run(now=1_800_259_200)
check("success resets the failure state", (c.state()["failures"], c.state()["failure_notified"]), (0, False))
c.run(rc=1, now=1_800_345_600)
check("a new streak is silent at first and speaks at the second", (c.run(rc=1, now=1_800_432_000) != ""), True)
c = Case(avisos="nuevo")
check("exit 0 but no summary counts as a failure", (c.run(FAKE_SCAN_NOSUMMARY=1), c.state()["failures"]), ("", 1))
# a timeout is a failure and the scan is killed
c = Case(avisos="nuevo")
t0 = time.time()
check("timeout: failure, silent the first time", (c.run(JOBPUSH_SCAN_TIMEOUT=1, FAKE_SCAN_SLEEP=30), c.state()["failures"]), ("", 1))
check("timeout: the scan was killed, not waited for", time.time() - t0 < 20, True)
check("timeout: the log says so", "exit=timeout" in c.data("jobpush.log"), True)
# offers a failed scan wrote before dying are not lost
c = Case(avisos="nuevo")
c.run(rc=1, new=[offer(1)])
out = c.run()
check("offers from a failed scan are offered by the next run", (U(1) in out, c.data(".jobpush-carry.json")), (True, "[]"))

# heartbeat after 7 days without any message (nuevo only)
c = Case(avisos="nuevo")
json.dump({"first_run": 1_800_000_000 - 9 * 86400, "last_message": 1_800_000_000 - 8 * 86400}, open(f"{c.root}/data/.jobpush-state.json", "w"))
out = c.run()
check("heartbeat after 8 silent days", out.startswith(ES["heartbeat_start"]), True)
check("no second heartbeat the next day", c.run(now=1_800_086_400), "")
c = Case(avisos="nuevo")
json.dump({"last_message": 1_800_000_000 - 3 * 86400}, open(f"{c.root}/data/.jobpush-state.json", "w"))
check("no heartbeat after 3 days", c.run(), "")
c = Case(avisos="nuevo")
check("first run: silent (the clock starts)", c.run(), "")
check("a week after the first run: heartbeat", c.run(now=1_800_000_000 + 7 * 86400).startswith(ES["heartbeat_start"]), True)
c = Case(avisos="nuevo", lang="ru")
c.run()
check("heartbeat in Russian", c.run(now=1_800_000_000 + 8 * 86400).startswith(RU["heartbeat_start"]), True)

# another scan running: silent, the scan is not started, a log line says why
c = Case(avisos="nuevo")
sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", MARKER])
time.sleep(0.3)
try:
    check("another scan running: silent", c.run(new=[offer(1)]), "")
    check("another scan running: not started, logged", (c.ran(), "skip-scan-running" in c.data("jobpush.log")), (0, True))
    check("scan_running() sees a process by its command line", jp.scan_running(MARKER), True)
finally:
    sleeper.kill()
sleeper.wait()
check("scan_running() is false when nothing matches", jp.scan_running("jp-no-such-process-marker"), False)

# two jobpush runs never overlap
c = Case(avisos="nuevo")
# The lock is POSIX (lockf: it must hold across NFS, workers/WORKERS.md), and POSIX locks never block their own process: the other run
# is a separate process here, as it is in life (the stack's own jobpush, or the night worker on the always-on machine).
holder = subprocess.Popen([sys.executable, "-c", "import fcntl, sys; f = open(sys.argv[1], 'w'); fcntl.lockf(f, fcntl.LOCK_EX); "
                           "print('locked', flush=True); sys.stdin.read()", f"{c.root}/data/.jobpush.lock"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
holder.stdout.readline()
check("lock held by another process: silent, nothing run", (c.run(new=[offer(1)]), c.ran(), "skip-locked" in c.data("jobpush.log")), ("", 0, True))
holder.stdin.close(); holder.wait(timeout=10)
check("lock free: runs", c.run(new=[offer(1)]).startswith(ES["found_word"]), True)

# more offers than the cap: the rest waits for the next run
c = Case(avisos="nuevo")
c.run(new=[offer(i) for i in range(1, 6)], JOBPUSH_MAX_TRIAGE=3)
check("cap: three triaged, two carried", (open(c.revlog).read().split(), len(json.loads(c.data(".jobpush-carry.json")))), (["3"], 2))
out = c.run(JOBPUSH_MAX_TRIAGE=3)
check("cap: the carried ones are offered the next day", (out.splitlines()[0], U(4) in out, U(5) in out), (ES["found_two"], True, True))

# --dry-run: prints the message, changes nothing, and what it found is still offered by the real run
c = Case(avisos="nuevo")
out = c.run(new=[offer(1)], args=["--dry-run"])
check("dry-run prints the message", out.startswith(ES["found_one_start"]), True)
check("dry-run: no state, no push-last, no log", (c.data(".jobpush-state.json"), c.data("push-last.md"), c.data("jobpush.log")), (None, None, None))
check("the real run after a dry run still offers it", c.run().startswith(ES["found_one_start"]), True)
c = Case(avisos="no")
out = c.run(args=["--dry-run", "--mode", "diario"])
check("dry-run --mode previews another mode", out, ES["checked_none"] + "\n")
check("--mode is ignored without --dry-run", Case(avisos="no").run(args=["--mode", "diario"]), "")

# a portal that would not open a posting ("sin-verificar") is offered, marked unverified; only real rejections drop it
c = Case(avisos="nuevo")
out = c.run(new=[offer(1), offer(2), offer(3)], verdicts={U(1): "sin-verificar", U(2): "sospechosa", U(3): "sin-requisito"})
check("sin-verificar is offered as unverified", (U(1) in out, f"[{ES['unverified']}]" in out, U(2) in out, U(3) in out), (True, True, False, False))
check("sin-verificar: push-last says offered", c.data("push-last.md").count("offered: yes"), 1)
c = Case(avisos="diario")
out = c.run(new=[offer(1), offer(2)], verdicts={U(1): "sin-verificar", U(2): "sin-verificar"})
check("diario: unverified offers are not 'none passed your filters'", (ES["none_passed"] in out, ES["new_unverified_two"] in out), (False, True))

# the busy marker exists during the scan and is gone after; the prescan file likewise
c = Case(avisos="nuevo")
c.run(new=[offer(1)])
check("busy marker held during the scan, prescan written before it", (c.data("sawrunning"), c.data("sawprescan")), ("1", "1"))
check("busy marker and prescan removed after the run", (c.data(".jobpush-running"), c.data(".jobpush-prescan.json")), (None, None))
c = Case(avisos="nuevo")
c.run(rc=1)
check("busy marker and prescan removed after a failed scan too", (c.data(".jobpush-running"), c.data(".jobpush-prescan.json")), (None, None))

# a run killed during the triage (the stack stopped): the offers are in pipeline.md, but the next run still offers them
c = Case(avisos="nuevo")
c.run(new=[offer(1), offer(2)], FAKE_REVISAR_KILLPARENT=1)
check("killed during triage: prescan kept, carry untouched", (c.data(".jobpush-prescan.json") is not None, c.data(".jobpush-carry.json")), (True, None))
out = c.run()
check("next run offers what the killed run had written", (U(1) in out, U(2) in out, c.data(".jobpush-prescan.json")), (True, True, None))
# a run killed during the scan: lines it appended are new against the saved prescan list, not against the current pipeline
c = Case(avisos="nuevo")
json.dump([], open(f"{c.root}/data/.jobpush-prescan.json", "w"))
open(f"{c.root}/data/pipeline.md", "w").write(PIPE0.replace("## Pending\n", "## Pending\n" + offer(7) + "\n"))
check("killed during the scan: the next run offers the lines it appended", U(7) in c.run(), True)

# buscar-empleos prints valid JSON that is not a list: no crash, offers go out unverified, nothing is lost
c = Case(avisos="nuevo")
out = c.run(new=[offer(1)], FAKE_REVISAR_RAW="5")
check("non-list triage output: unverified offer, no crash", (U(1) in out, ES["unverified"] in out, c.data(".jobpush-carry.json")), (True, True, "[]"))
check("non-list triage output: exit 0", "unexpected" in c.stderr, False)

# the time budget: batches it does not reach are carried, then offered by the next run
c = Case(avisos="nuevo")
out = c.run(new=[offer(1), offer(2)], JOBPUSH_RUN_BUDGET=-1)
check("budget spent: nothing triaged, both carried, silent", (out, c.revlog and os.path.exists(c.revlog), len(json.loads(c.data(".jobpush-carry.json")))), ("", False, 2))
out = c.run()
check("budget: the carried offers go out on the next run", (U(1) in out, U(2) in out), (True, True))

# ---------------------------------------------------------------- scheduled-chain.mjs (the jobfinder's one-command chain)
NAV = "navent_searches:\n  - site: bumeran\n    keywords: [devops]\n    max_pages: 2\n"
c = Case(avisos="nuevo", chain=True)
out = c.run(new=[offer(1, "Environment Artist", "Studio One")], FAKE_CHAIN_OUT="log line before\n" + chain_json(new=1, closing=[closing_row(7, 2)]) + "\nlog line after")
args = c.data("chainargs").split()
check("chain: run instead of scan.mjs, liveness on, no navent without portals.yml, step timeout",
      (c.ran(), args), (0, ["--with-liveness", "--step-timeout", "1500"]))
def closing_text(key, lang=ES):
    """The closing-soon block with one row of the person's (SECRET)."""
    return f"{lang['closing_head']}\n- {SECRET} — Secret Role: {lang[key]}"
check("chain: new offers come from the pipeline diff", (out.splitlines()[0], f"Environment Artist — Studio One — {U(1)}" in out), (ES["found_one"], True))
check("chain: closing-soon block before the ask", (closing_text("in_two_days") in out, out.index(ES["closing_head"]) < out.index(ES["evaluate_word"])), (True, True))
log = c.data("jobpush.log")
check("chain: log has per-step seconds/ok and counts", ("chain=scan:578s:ok,liveness:301s:ok,closing:0s:ok" in log, "chain_new=1" in log, "diff=1" in log, "chain_closing=1" in log), (True,) * 4)
check("chain: no label, company or url in jobpush.log", (SECRET in log, "Secret" in log, "example.com" in log), (False, False, False))
check("chain: busy marker held during the run, scratch stdout deleted", (c.data("sawrunning"), c.data(".jobpush-chain.out"), c.data(".jobpush-running")), ("1", None, None))
check("chain: told hashes only in the state file", (SECRET in (c.data(".jobpush-state.json") or ""), len(c.state()["closing_told"])), (False, 1))
# nothing new at all: a closing-soon item alone makes a "nuevo" message, once; again in its last day; never twice at the same stage
c = Case(avisos="nuevo", chain=True)
out = c.run(FAKE_CHAIN_OUT=chain_json(closing=[closing_row(7, 5)]))
check("chain: closing-soon alone makes a nuevo message", out, closing_text("in_five_days") + "\n")
check("chain: same item the next day is not repeated", c.run(FAKE_CHAIN_OUT=chain_json(closing=[closing_row(7, 4)]), now=1_800_086_400), "")
out = c.run(FAKE_CHAIN_OUT=chain_json(closing=[closing_row(7, 1)]), now=1_800_172_800)
check("chain: and it is told once more in its last day", out, closing_text("tomorrow") + "\n")
check("chain: last-day reminder is not repeated", c.run(FAKE_CHAIN_OUT=chain_json(closing=[closing_row(7, 0)]), now=1_800_259_200), "")
c = Case(avisos="nuevo", chain=True)
out = c.run(FAKE_CHAIN_OUT=chain_json(closing=[closing_row(i, i % 3) for i in range(1, 6)]))
check("chain: at most three closing lines and +2", (sum(1 for l in out.splitlines() if l.startswith("- ")), ES["more_two"] in out), (3, True))
out2 = c.run(FAKE_CHAIN_OUT=chain_json(closing=[closing_row(i, i % 3) for i in range(1, 6)]), now=1_800_086_400)
check("chain: the closing items past the cap are not marked told, they ride on the next message",
      (len(c.state()["closing_told"]), sum(1 for l in out2.splitlines() if l.startswith("- ")), "+" in out2), (5, 2, False))
# no company/role/days: defensive output
c = Case(avisos="nuevo", chain=True)
out = c.run(FAKE_CHAIN_OUT=chain_json(closing=[{"num": 4}, {"closes": "2030-01-09"}, "junk", None, 5]))
check("chain: odd closing rows do not crash", (ES["odd_row_soon"] in out, ES["odd_row_date"] in out, "unexpected" in c.stderr), (True, True, False))
# expired: never a message by itself in nuevo, but it rides on the next one, once
c = Case(avisos="nuevo", chain=True)
exp = [expired_row(1), expired_row(2), expired_row(3), expired_row(4)]
check("chain: expired alone is silent in nuevo", c.run(FAKE_CHAIN_OUT=chain_json(expired=exp), now=1_800_000_000), "")
out = c.run(new=[offer(1)], FAKE_CHAIN_OUT=chain_json(new=1, expired=exp), now=1_800_086_400)
check("chain: expired rides on the next message: count, three labels, +1", (ES["expired_four"] in out, f"- #1 {SECRET} 1 · Secret Role (Applied)" in out,
      f"#4 {SECRET}" in out, ES["more_one"] in out, "example.com/applied" in out), (True, True, False, True, False))
out = c.run(new=[offer(2)], FAKE_CHAIN_OUT=chain_json(new=1, expired=exp), now=1_800_172_800)
check("chain: ... the one past the cap rides on the following message, the three told are not repeated", (ES["expired_one"] in out, f"#4 {SECRET}" in out, "#1 " in out), (True, True, False))
check("chain: ... and then nothing is repeated", c.run(new=[offer(4)], FAKE_CHAIN_OUT=chain_json(new=1, expired=exp), now=1_800_216_000).count(ES["closed_stem"]), 0)
out = c.run(new=[offer(3)], FAKE_CHAIN_OUT=chain_json(new=1, expired=exp + [expired_row(9)]), now=1_800_259_200)
check("chain: only the newly closed one is told", (ES["expired_one"] in out, "#9" in out, "#1 " in out), (True, True, False))
c = Case(avisos="nuevo", chain=True)
exp5 = [expired_row(i) for i in range(1, 6)]
out = c.run(new=[offer(1)], FAKE_CHAIN_OUT=chain_json(new=1, expired=exp5), now=1_800_000_000)
out2 = c.run(new=[offer(2)], FAKE_CHAIN_OUT=chain_json(new=1, expired=exp5), now=1_800_086_400)
check("chain: expired items past the cap are named on a later message, not lost",
      ("#4 " in out, "#4 " in out2, "#5 " in out2, "#1 " in out2, len(c.state()["expired_told"])), (False, True, True, False, 5))
c = Case(avisos="diario", chain=True)
out = c.run(FAKE_CHAIN_OUT=chain_json(expired=[expired_row(1)]))
check("chain: diario nothing new + expired in one message", out, f"{ES['checked_today_none']}\n\n{ES['expired_one']}\n- #1 {SECRET} 1 · Secret Role (Applied)\n")
c = Case(avisos="nuevo", chain=True)
c.run(FAKE_CHAIN_OUT=chain_json(closing=[closing_row(7, 5)]), args=["--dry-run"])
check("chain: a dry run tells nothing for good", c.data(".jobpush-state.json"), None)
c = Case(avisos="nuevo", lang="ru", chain=True)
out = c.run(FAKE_CHAIN_OUT=chain_json(closing=[closing_row(1, 0), closing_row(2, 1), closing_row(3, 5)], expired=[expired_row(1)]))
check("chain: ru texts", tuple(RU[k] in out for k in ("closing_head", "today", "tomorrow", "in_five_days_short", "expired_one")), (True,) * 5)
c = Case(avisos="nuevo", lang="en", chain=True)
out = c.run(FAKE_CHAIN_OUT=chain_json(closing=[closing_row(1, 3)], expired=[expired_row(1), expired_row(2)]), new=[offer(1)], FAKE_SCAN_NEW=offer(1))
check("chain: en texts", (EN["closing_head"] in out, "closes in 3 days (2030-01-07)" in out, "2 of your evaluated or applied jobs closed:" in out), (True,) * 3)
# busy: silent, logged, no failure counted, nothing left behind
c = Case(avisos="nuevo", chain=True)
c.run(FAKE_CHAIN_OUT='{"status":"busy"}', now=1_800_000_000)
out = c.run(FAKE_CHAIN_OUT='{"status":"busy"}', now=1_800_086_400)
check("chain busy: silent, no failure counted, logged, prescan and marker gone",
      (out, c.state().get("failures"), c.data("jobpush.log").count("skip-chain-busy"), c.data(".jobpush-prescan.json"), c.data(".jobpush-running"), c.stderr), ("", None, 2, None, None, ""))
c.run(FAKE_CHAIN_OUT=chain_json(), now=1_800_172_800)
check("chain busy: no failure streak either way", c.state()["failures"], 0)
# a prescan left by a dead run survives a busy skip
c = Case(avisos="nuevo", chain=True)
json.dump([], open(f"{c.root}/data/.jobpush-prescan.json", "w"))
open(f"{c.root}/data/pipeline.md", "w").write(PIPE0.replace("## Pending\n", "## Pending\n" + offer(7) + "\n"))
c.run(FAKE_CHAIN_OUT='{"status":"busy"}')
check("chain busy: the dead run's prescan is kept", c.data(".jobpush-prescan.json"), "[]")
check("chain busy: ... so the next real run offers its lines", U(7) in c.run(FAKE_CHAIN_OUT=chain_json()), True)
# failures: outage, non-zero exit, unparseable, timeout all use the failure state machine
c = Case(avisos="nuevo", chain=True)
r1 = c.run(FAKE_CHAIN_OUT=chain_json("outage"), FAKE_CHAIN_RC=2, now=1_800_000_000)
r2 = c.run(FAKE_CHAIN_OUT=chain_json("outage"), FAKE_CHAIN_RC=2, now=1_800_086_400)
check("chain outage: silent once, a message the second time", (r1, r2.startswith(ES["daily_failed_start"])), ("", True))
check("chain outage: failure counted, logged with exit and steps", (c.state()["failures"], "result=scan-failed exit=2" in c.data("jobpush.log"), "chain=scan:578s:ok" in c.data("jobpush.log")), (2, True, True))
c = Case(avisos="nuevo", chain=True)
check("chain: status outage with exit 0 is a failure too", (c.run(FAKE_CHAIN_OUT=chain_json("outage")), c.state()["failures"], "exit=outage" in c.data("jobpush.log")), ("", 1, True))
c = Case(avisos="nuevo", chain=True)
check("chain: ok JSON but non-zero exit is a failure", (c.run(FAKE_CHAIN_OUT=chain_json(), FAKE_CHAIN_RC=1), c.state()["failures"]), ("", 1))
for name, raw in (("garbage", "Error: something broke"), ("empty", ""), ("truncated", chain_json()[:60]), ("no status", '{"steps":[]}'), ("unknown status", chain_json("weird"))):
    c = Case(avisos="nuevo", chain=True)
    check(f"chain {name}: failure, silent the first time", (c.run(FAKE_CHAIN_OUT=raw), c.state().get("failures")), ("", 1))
c = Case(avisos="nuevo", chain=True)
c.run(FAKE_CHAIN_OUT="not json", new=[offer(1)])
check("chain unparseable: exit=nojson logged, offers the chain wrote are carried", ("exit=nojson" in c.data("jobpush.log"), c.data(".jobpush-carry.json") == json.dumps([U(1)])), (True, True))
c = Case(avisos="nuevo", chain=True)
t0 = time.time()
check("chain timeout: failure, killed", (c.run(JOBPUSH_CHAIN_TIMEOUT=1, FAKE_SCAN_SLEEP=30, FAKE_CHAIN_OUT=chain_json()), c.state()["failures"], time.time() - t0 < 20), ("", 1, True))
check("chain timeout: logged", "exit=timeout" in c.data("jobpush.log"), True)
# a dead scan step beside a working liveness step is a scan failure, not a clean run
dead_scan = [{"name": "scan", "ok": False, "exitCode": None, "signal": "SIGTERM", "timedOut": True, "seconds": 1500.0, "stderrTail": "scan boom line"},
             {"name": "liveness", "ok": True, "exitCode": 1, "signal": None, "timedOut": False, "seconds": 301.2, "stderrTail": "liveness " + SECRET},
             {"name": "closing", "ok": False, "exitCode": 1, "signal": None, "timedOut": False, "seconds": 0.4, "stderrTail": "closing " + SECRET}]
c = Case(avisos="diario", chain=True)
r1 = c.run(new=[offer(1)], FAKE_CHAIN_OUT=chain_json(steps=dead_scan), now=1_800_000_000)
r2 = c.run(FAKE_CHAIN_OUT=chain_json(steps=dead_scan), now=1_800_086_400)
check("chain scan step failed (status ok): failure counted, no false 'nothing new', the second day says it could not run",
      (r1, r2.startswith(ES["daily_failed_start"]), c.state()["failures"], "exit=scanstep" in c.data("jobpush.log")), ("", True, 2, True))
check("chain scan step failed: the offers it wrote are carried", c.data(".jobpush-carry.json") == json.dumps([U(1)]), True)
check("chain: failed scan step -> its stderr tail in jobpush-scan.log, never the closing / liveness tails",
      ("scan boom line" in (c.data("jobpush-scan.log") or ""), SECRET in (c.data("jobpush-scan.log") or ""), SECRET in (c.data("jobpush.log") or "")), (True, False, False))
c = Case(avisos="nuevo", chain=True)
c.run(FAKE_CHAIN_OUT="Error [ERR_MODULE_NOT_FOUND]: cannot find lib/dir-lock.mjs\n{\"x\": \"" + SECRET + "\"", FAKE_CHAIN_RC=1)
lg = c.data("jobpush-scan.log") or ""
check("chain nojson: the plain error line is logged, JSON-looking lines are not", ("ERR_MODULE_NOT_FOUND" in lg, SECRET in lg), (True, False))
c = Case(avisos="nuevo", chain=True)
c.run(FAKE_CHAIN_OUT=chain_json())
check("chain ok: nothing added to jobpush-scan.log", (c.data("jobpush-scan.log") or "").strip(), "")

# a pretty-printed JSON among log lines is found, and the last object with a status wins
check("parse_chain_json: pretty-printed between log lines", jp.parse_chain_json("x {not json\n" + json.dumps(json.loads(chain_json(new=2)), indent=2) + "\ntail {")["newAddedTotal"], 2)
check("parse_chain_json: nothing", (jp.parse_chain_json(""), jp.parse_chain_json('{"a":1}')), (None, None))
# fallback: no scheduled-chain.mjs (an older jobfinder) -> the plain scan, exactly as before
c = Case(avisos="nuevo", chain=False)
out = c.run(new=[offer(1)], FAKE_CHAIN_OUT=chain_json())
check("fallback: chain file missing -> scan.mjs path", (c.ran(), c.data("chainargs"), out.startswith(ES["found_one_start"])), (1, None, True))
check("fallback: log has no chain fields", "chain" in c.data("jobpush.log"), False)
# --with-navent only when portals.yml has an enabled Bumeran/ZonaJobs search
def navent_args(portals):
    c = Case(avisos="nuevo", chain=True, portals=portals)
    c.run(FAKE_CHAIN_OUT=chain_json())
    return "--with-navent" in c.data("chainargs").split()
check("navent: bumeran search -> flag", navent_args(NAV), True)
check("navent: zonajobs search, quoted, between other keys -> flag", navent_args("title_filter:\n  positive: [a]\nnavent_searches:\n  - site: \"zonajobs\"  # mirror\n    keywords:\n      - devops\njob_boards:\n  - name: X\n"), True)
check("navent: no portals.yml -> no flag", navent_args(None), False)
check("navent: empty / inline-empty section -> no flag", (navent_args("navent_searches: []\n"), navent_args("navent_searches:\njob_boards:\n  - name: Bumeran\n    enabled: true\n")), (False, False))
check("navent: commented-out section -> no flag", navent_args("# navent_searches:\n#   - site: bumeran\n#     keywords: [devops]\n"), False)
check("navent: entry switched off -> no flag", navent_args(NAV + "    enabled: false\n"), False)
check("navent: a Bumeran board elsewhere (job_boards / search queries) is not enough", navent_args("job_boards:\n  - name: Bumeran\n    enabled: true\nsearch_queries:\n  - name: Bumeran x\n    enabled: true\n"), False)
check("navent: entry without keywords or with another site -> no flag", (navent_args("navent_searches:\n  - site: bumeran\n"), navent_args("navent_searches:\n  - site: computrabajo\n    keywords: [a]\n")), (False, False))
for name, por in (("keywords: []", "navent_searches:\n  - site: bumeran\n    keywords: []\n"), ("bare keywords:", "navent_searches:\n  - site: bumeran\n    keywords:\nportals: x\n"),
                  ("keywords: ''", "navent_searches:\n  - site: bumeran\n    keywords: ''\n"), ("empty block list", "navent_searches:\n  - site: bumeran\n    keywords:\n    max_pages: 2\n"),
                  ("query nested under another key", "navent_searches:\n  - site: bumeran\n    filters:\n      query: x\n")):
    check(f"navent: {name} -> no flag (scan-navent would throw)", navent_args(por), False)
check("navent: query, scalar keywords and a block list at the key's own indent -> flag",
      (navent_args("navent_searches:\n  - site: bumeran\n    query: devops\n"), navent_args("navent_searches:\n  - site: zonajobs\n    keywords: sre\n"),
       navent_args("navent_searches:\n  - site: bumeran\n    keywords:\n    - devops\n")), (True, True, True))
check("navent: a bad entry beside a good one -> flag for the good one", navent_args("navent_searches:\n  - site: bumeran\n    keywords: []\n  - site: zonajobs\n    keywords: [sre]\n"), True)
check("navent: one of several entries off, another on -> flag", navent_args(NAV + "  - site: zonajobs\n    keywords: [x]\n    enabled: no\n  - site: zonajobs\n    keywords: [y]\n"), True)

# the waker keeps a stack with a fresh jobpush busy marker awake (docker mocked)
wspec = importlib.util.spec_from_file_location("waker", f"{HERE}/ops/wake/waker.py")
wk = importlib.util.module_from_spec(wspec); wspec.loader.exec_module(wk)
class R:
    def __init__(self, rc, out): self.returncode, self.stdout, self.stderr = rc, out, ""
calls = []
def fake_docker(*a, **k):
    calls.append(a)
    if a[:2] == ("exec", "brain") and a[2] == "find":
        return R(0, "/workdir/jobfinder/data/.jobpush-running\n" if fake_docker.fresh else "")
    return R(0, "")
fake_docker.fresh = True
wk.docker = fake_docker
st = wk.Stack.__new__(wk.Stack)
st.brain, st.busy_marker, st.busy_marker_minutes = "brain", "/workdir/jobfinder/data/.jobpush-running", 90
check("waker: fresh busy marker", st.marker_fresh(), True)
fake_docker.fresh = False
check("waker: no or stale busy marker", st.marker_fresh(), False)
check("waker: asks find for a recent mtime", [a for a in calls if a[2] == "find"][0][3:], ("/workdir/jobfinder/data/.jobpush-running", "-mmin", "-90"))
st.busy_marker = ""
check("waker: marker check can be disabled", st.marker_fresh(), False)

# ---- the shared store: used only while the fetcher's marker says it is fresh ----
_spec = importlib.util.spec_from_file_location("jobpush_store_t", os.path.join(HERE, "jobpush.py"))
_jp = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(_jp)
_store = os.path.join(tmp, "shared-store"); os.makedirs(_store)
def _env(**kw):
    return {"JOBPUSH_SHARED_STORE": _store, **kw}
_now = 1_000_000.0
check("store: no marker -> own", _jp.use_shared_store({"now": _now}, _env()), "own")
json.dump({"at": _now - 3600, "ttl_ms": 108000000}, open(os.path.join(_store, ".fetched"), "w"))
e = _env()
check("store: fresh marker -> shared", _jp.use_shared_store({"now": _now}, e), "shared")
check("store: cache-only on, pointed at the store", (e["CAREER_OPS_HTTP_CACHE_ONLY"], e["CAREER_OPS_HTTP_CACHE_DIR"], e["CAREER_OPS_HTTP_CACHE_TTL_MS"]), ("1", _store, "108000000"))
check("store: never asks to keep no-store bodies (that is the fetcher's option)", "CAREER_OPS_HTTP_CACHE_STORE_NO_STORE" in e, False)
e = _env()
check("store: marker older than its TTL -> own, env untouched", (_jp.use_shared_store({"now": _now + 31 * 3600}, e), "CAREER_OPS_HTTP_CACHE_ONLY" in e), ("own", False))
check("store: a marker from the future is not trusted", _jp.use_shared_store({"now": _now - 7200}, _env()), "own")
open(os.path.join(_store, ".fetched"), "w").write("{broken")
check("store: a broken marker -> own", _jp.use_shared_store({"now": _now}, _env()), "own")
json.dump({"at": _now, "ttl_ms": 108000000}, open(os.path.join(_store, ".fetched"), "w"))
check("store: hand-set operator variables are respected", _jp.use_shared_store({"now": _now}, _env(CAREER_OPS_HTTP_CACHE_DIR="/x")), "own")

# ---- mode "noche": the scan at night prints nothing, the summary waits for the next wake (--pending peek / ack)
def ready_case(**kw):
    c = Case(portals="x: 1\n", **kw)
    os.makedirs(f"{c.root}/config", exist_ok=True)
    open(f"{c.root}/config/profile.yml", "w").write("name: x\n")
    return c

def peek(c, **env):
    return json.loads(c.run(args=("--pending", "peek"), **env) or "null")

c = Case()   # never chose, jobfinder not set up: still off, also for the night job
check("noche: not set up + never chose -> off", (c.run(new=[offer(1)], args=("--night",)), c.ran()), ("", 0))
c = ready_case()   # never chose, set up: noche by default
check("noche: the morning job does nothing for a noche person", (c.run(new=[offer(1)]), c.ran(), "skip-other-job" in c.data("jobpush.log")), ("", 0, True))
out = c.run(new=[offer(1, "Environment Artist", "Studio One"), offer(2, "Rigger", "Studio Two")], verdicts={U(2): "excluida"}, args=("--night",))
check("noche: the night run prints nothing", (out, c.ran()), ("", 1))
check("noche: no push-last.md before delivery", c.data("push-last.md"), None)
pk = peek(c)
def body(t):
    """The summary without its varied first line (night_intro)."""
    ls = t.splitlines()
    return ls[2:] if ls and any(ls[0] == x for texts in (ES, RU, EN) for x in texts["night_intro"]) else ls
check("noche: the summary opens with one of the night lines, the same on a second peek",
      (pk.get("text", "").splitlines()[0] in ES["night_intro"], peek(c).get("text") == pk.get("text")), (True, True))
check("noche: peek has an id and the summary", (bool(pk.get("id")), body(pk.get("text", ""))[:2]),
      (True, [ES["last_night"], ES["found_one"]]))
check("noche: the kept offer is named, the excluded one not", (f"Environment Artist — Studio One — {U(1)}" in pk["text"], "Studio Two" in pk["text"]), (True, False))
check("noche: peek changes nothing", peek(c), pk)
# a second night before the person came: one summary of both nights
c.run(new=[offer(3, "Lighting Artist", "Studio Three")], args=("--night",), now=1_800_086_400)
pk2 = peek(c)
check("noche: two nights merge", (body(pk2["text"])[0], ES["found_two_start"] in pk2["text"], pk2["id"] != pk["id"]),
      (ES["last_two_nights"], True, True))
check("noche: ack with a stale id keeps it", (subprocess.run([sys.executable, "-I", f"{HERE}/jobpush.py", "--pending", "ack", pk["id"]],
      env=dict(os.environ, JOBPUSH_ROOT=c.root, JOBPUSH_PREFS=c.prefs, GATEWAYS_CONFIG=c.gw), capture_output=True).returncode,
      os.path.exists(f"{c.root}/data/.jobpush-pending.json")), (3, True))
check("noche: ack", c.run(args=("--pending", "ack", pk2["id"])), "")
check("noche: after the ack nothing waits", (peek(c), os.path.exists(f"{c.root}/data/.jobpush-pending.json")), ({}, False))
pl = c.data("push-last.md") or ""
check("noche: push-last.md written at delivery (both offered)", (pl.count("offered: yes"), "Mode: noche" in pl), (2, True))
check("noche: delivered logged, no offer text in the log", ("result=delivered" in c.data("jobpush.log"), "Studio" in c.data("jobpush.log")), (True, False))
# nothing found: still one short summary, with how to change it
c = ready_case()
c.run(new=[], args=("--night",))
t = peek(c).get("text", "")
check("noche: nothing new -> one line + how to change", (body(t)[0], ES["checked_none"] in t, ES["alerts_night"] in t),
      (ES["last_night"], True, True))
# failures never message at night; the summary says so
c = ready_case()
check("noche: failed scan is silent at night", (c.run(new=[], rc=1, args=("--night",)), c.run(new=[], rc=1, args=("--night",), now=1_800_086_400)), ("", ""))
t = peek(c).get("text", "")
check("noche: all failed -> the failure sentence", (ES["night_failed_start"] in t, ES["two_nights"] in t), (True, True))
c.run(new=[offer(4)], args=("--night",), now=1_800_172_800)
t = peek(c).get("text", "")
check("noche: some failed -> offers plus a note", (ES["found_one_start"] in t, ES["one_check_failed"] in t), (True, True))
# one scan per night: the waker's early run (23:30) and Hermes's own 04:30 run of the same night scan once
c = ready_case()
T0 = time.mktime((2030, 3, 4, 23, 30, 0, 0, 0, -1))
c.run(new=[offer(1)], args=("--night",), now=T0)
c.run(new=[offer(2)], args=("--night",), now=T0 + 5 * 3600)
check("noche: the second run of the same night is skipped", (c.ran(), "skip-night-done" in c.data("jobpush.log")), (1, True))
c.run(new=[offer(3)], args=("--night",), now=T0 + 24 * 3600)
check("noche: the next night runs", c.ran(), 2)
# the container runs in UTC; the night is the person's (Hermes's timezone): a catch-up run the next morning at 10:00 is the same night
c = ready_case()
cfgy = f"{c.root}/hermes-config.yaml"
open(cfgy, "w").write("model: x\ntimezone: America/Argentina/Buenos_Aires\n")
T1 = 1_900_000_000 - (1_900_000_000 % 86400) + 2 * 3600 + 30 * 60   # 02:30 UTC = 23:30 in Buenos Aires (UTC-3)
c.run(new=[offer(1)], args=("--night",), now=T1, JOBPUSH_HERMES_CONFIG=cfgy, TZ="UTC")
c.run(new=[offer(2)], args=("--night",), now=T1 + 10.5 * 3600, JOBPUSH_HERMES_CONFIG=cfgy, TZ="UTC")
check("noche: in the person's zone a 10:00 catch-up belongs to the night before", c.ran(), 1)
c.run(new=[offer(3)], args=("--night",), now=T1 + 24 * 3600, JOBPUSH_HERMES_CONFIG=cfgy, TZ="UTC")
check("noche: the next evening is a new night", c.ran(), 2)
c = ready_case()
open(cfgy, "w").write("timezone: Nowhere/Invented\n")
c.run(new=[offer(1)], args=("--night",), now=T1, JOBPUSH_HERMES_CONFIG=cfgy)
check("noche: an unknown zone falls back to local time (still runs)", c.ran(), 1)
c = ready_case()
c.run(new=[], rc=1, args=("--night",), now=T0)
c.run(new=[], args=("--night",), now=T0 + 5 * 3600)
check("noche: a failed early run is tried again the same night", c.ran(), 2)
# a catch-up in the afternoon (Hermes keeps the fixed 04:30 as next_run_at after the early run) must not scan or take tonight's night
c = ready_case()
cfgy = f"{c.root}/hermes-config.yaml"
open(cfgy, "w").write("model: x\ntimezone: America/Argentina/Buenos_Aires\n")
c.run(new=[offer(1)], args=("--night",), now=T1, JOBPUSH_HERMES_CONFIG=cfgy)   # the early run, 23:30 Buenos Aires
done0 = json.load(open(f"{c.root}/data/.jobpush-state.json")).get("night_done")
T_AFT = T1 + 15 * 3600 + 15 * 60   # 17:45 UTC = 14:45 Buenos Aires, the afternoon the container wakes for the person
c.run(new=[offer(2)], args=("--night",), now=T_AFT, JOBPUSH_HERMES_CONFIG=cfgy)
check("noche: a 14:45 catch-up does not scan", (c.ran(), "skip-daytime" in c.data("jobpush.log")), (1, True))
check("noche: nor does it take a night", json.load(open(f"{c.root}/data/.jobpush-state.json")).get("night_done"), done0)
c.run(new=[offer(3)], args=("--night",), now=T1 + 24 * 3600, JOBPUSH_HERMES_CONFIG=cfgy)
check("noche: the next night's run still scans", c.ran(), 2)
midnight = T1 - 23 * 3600 - 30 * 60   # 00:00 Buenos Aires of the early run's day
for hh in (11, 12, 20, 21):   # local hours: [12, 21) refused, 11:xx and 21:xx run (a fresh case each)
    c = ready_case()
    c.run(new=[offer(1)], args=("--night",), now=midnight + hh * 3600 + 600, JOBPUSH_HERMES_CONFIG=cfgy)
    check(f"noche: a run at local hour {hh}", c.ran(), 0 if 12 <= hh < 21 else 1)
# without a known zone the container's own clock decides (TZ=UTC here)
c = ready_case()
c.run(new=[offer(1)], args=("--night",), now=1_800_000_000 + 8 * 3600, JOBPUSH_HERMES_CONFIG=f"{tmp}/no-hermes-config.yaml")   # 16:00 UTC
check("noche: no zone, 16:00 container time is refused", c.ran(), 0)
# an explicit choice wins over the default; noche chosen by hand works without the profile files
c = ready_case(avisos="no")
check("noche: explicit no wins", (c.run(new=[offer(1)], args=("--night",)), c.ran()), ("", 0))
c = Case(avisos="noche", lang="ru")
c.run(new=[offer(1)], args=("--night",))
check("noche: chosen by hand, Russian", body(peek(c).get("text", ""))[0], RU["last_night"])
c = Case(avisos="noche")
check("noche: dry run previews and keeps nothing", (ES["last_night"] in c.run(new=[offer(1)], args=("--dry-run",)), peek(c)), (True, {}))
c = Case(avisos="nuevo")
check("noche: a nuevo person is not run by the night job", (c.run(new=[offer(1)], args=("--night",)), c.ran()), ("", 0))
check("noche: peek with no data dir", json.loads(subprocess.run([sys.executable, "-I", f"{HERE}/jobpush.py", "--pending", "peek"],
      env=dict(os.environ, JOBPUSH_ROOT=f"{tmp}/nowhere"), capture_output=True, text=True).stdout), {})

# ---- optional scoring with Gemini Decision 1, against a fake Decisions endpoint
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
DREQ, DSTATUS = [], {"code": 200}
class DH(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        DREQ.append({"key": self.headers.get("x-goog-api-key"), **body})
        if DSTATUS["code"] != 200:
            self.send_response(DSTATUS["code"]); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}"); return
        t = body["input"]
        fit = float(t.split("FIT=")[1].split()[0]) if "FIT=" in t else 2.0
        ans = {"where": {"type": "noul", "noul": 0.03 if "ZONE=no" in t else 0.9, "confidence": 0.9},
               "fit": {"type": "score", "score": fit, "confidence": 0.7}}
        out = json.dumps({"answers": {k: v for k, v in ans.items() if k in body["questions"]}, "usage": {"total_input_tokens": 100}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
dsrv = HTTPServer(("127.0.0.1", 0), DH)
threading.Thread(target=dsrv.serve_forever, daemon=True).start()
DURL = f"http://127.0.0.1:{dsrv.server_address[1]}/v1beta/decisions"
PROFILE = textwrap.dedent("""
    candidate:
      full_name: "Jane Smith"
      email: "jane@example.com"
      phone: "+1-555-0123"
      years_of_experience: 6
    target_roles:
      primary: ["Senior Backend Engineer"]
      archetypes:
        - {name: "Platform Engineer", level: "Senior", fit: primary}
    compensation:
      target_range: "$150K-200K"
      location_flexibility: "Remote only"
    location:
      country: "Argentina"
      city: "Rosario"
    """)

def decide_case(enabled=True, profile=PROFILE, **kw):
    c = ready_case(avisos="nuevo", **kw)
    open(f"{c.root}/config/profile.yml", "w").write(profile)
    json.dump(dict({"lang": "es"}, **({"job_decide": {"enabled": True}} if enabled else {})), open(c.gw, "w"))
    return c

DENV = dict(JOBPUSH_DECIDE_URL=DURL, GEMINI_API_KEY="fake-key-123", JOBPUSH_HERMES_ENV=f"{tmp}/no-env")
TEXTS = json.dumps({U(1): "FIT=1", U(2): "FIT=3.6", U(3): "ZONE=no FIT=4"})
c = decide_case()
out = c.run(new=[offer(1, "Alpha Role", "Co One"), offer(2, "Beta Role", "Co Two"), offer(3, "Gamma Role", "Co Three")], FAKE_TEXTS=TEXTS, **DENV)
check("decide: the not-from-there one is dropped, the rest ordered by fit with stars",
      [l for l in out.splitlines() if "example.com" in l], [f"Beta Role — Co Two — {U(2)} ★★★★", f"Alpha Role — Co One — {U(1)} ★☆☆☆"])
check("decide: header counts the kept ones", out.splitlines()[0], ES["found_two"])
pl = c.data("push-last.md")
check("decide: push-last says why and keeps the fit", ("fuera-de-zona" in pl, "fit: 3.6/4" in pl), (True, True))
log = c.data("jobpush.log")
check("decide: the log has codes and counts only", ("decide=ok" in log, "decided=3" in log, "dropped=1" in log, "tokens=300" in log,
                                                    "fake-key" in log, "Co Two" in log), (True, True, True, True, False, False))
q = DREQ[-1]
sent = json.dumps(q["questions"])
check("decide: the key travels in the header, the model is decision-1", (q["key"], q["model"]), ("fake-key-123", "models/gemini-decision-1"))
check("decide: questions built from the whitelist (country, roles, years, arrangement)",
      all(w in sent for w in ("Argentina", "Senior Backend Engineer", "Platform Engineer (Senior)", "6 years", "Remote only")), True)
check("decide: never the name, contacts, city or pay", any(w in sent for w in ("Jane", "jane@", "555", "Rosario", "150K")), False)
check("decide: the posting text is the input", q["input"].startswith("posting https://example.com/jobs/"), True)

n0 = len(DREQ)
c = decide_case(enabled=False)
c.run(new=[offer(1)], FAKE_TEXTS=TEXTS, **DENV)
check("decide: off unless the operator turned it on", (len(DREQ) - n0, "decide=" in c.data("jobpush.log")), (0, False))
c = decide_case()
out = c.run(new=[offer(1)], FAKE_TEXTS=TEXTS, **dict(DENV, GEMINI_API_KEY=""))
check("decide: no key -> offers as before, logged", (ES["found_one_start"] in out, "decide=no-key" in c.data("jobpush.log"), len(DREQ) - n0), (True, True, 0))
open(f"{tmp}/hermes.env", "w").write("GOOGLE_API_KEY=from-env-file\n")
c = decide_case()
c.run(new=[offer(1)], FAKE_TEXTS=TEXTS, **dict(DENV, GEMINI_API_KEY="", JOBPUSH_HERMES_ENV=f"{tmp}/hermes.env"))
check("decide: the key may come from the Hermes .env", DREQ[-1]["key"], "from-env-file")
DSTATUS["code"] = 429
c = decide_case()
n0 = len(DREQ)
out = c.run(new=[offer(1), offer(2), offer(3)], FAKE_TEXTS=TEXTS, **DENV)
check("decide: a 429 stops at once and nothing is dropped", (len(DREQ) - n0, out.count("example.com"), "decide=http429" in c.data("jobpush.log")), (1, 3, True))
DSTATUS["code"] = 200
c = decide_case(profile="candidate: {full_name: x}\n")
out = c.run(new=[offer(1)], FAKE_TEXTS=TEXTS, **DENV)
check("decide: a profile without country or roles -> skipped", (ES["found_one_start"] in out, "decide=no-profile-fields" in c.data("jobpush.log")), (True, True))
c = decide_case()
out = c.run(new=[offer(1)], verdicts={U(1): "sin-verificar"}, FAKE_TEXTS=TEXTS, **DENV)
check("decide: an unverified one has no text: offered unscored", (f"[{ES['unverified']}]" in out, "★" in out, "decide=nothing" in c.data("jobpush.log")), (True, False, True))
# night mode: the fit survives into the summary
c = decide_case()
os.unlink(c.prefs); json.dump({}, open(c.prefs, "w"))
c.run(new=[offer(1, "Alpha Role", "Co One"), offer(2, "Beta Role", "Co Two")], FAKE_TEXTS=TEXTS, args=("--night",), **DENV)
t = peek(c).get("text", "")
check("decide + noche: summary ordered by fit with stars", [l for l in t.splitlines() if "example.com" in l],
      [f"Beta Role — Co Two — {U(2)} ★★★★", f"Alpha Role — Co One — {U(1)} ★☆☆☆"])

# ---- early alert: five night runs in a row with nothing to offer -> one scan_zero line with the streak (counts only)
def sink_lines(path):
    try:
        return [json.loads(x) for x in open(path).read().splitlines()]
    except OSError:
        return []

c = ready_case()
sink = f"{c.root}/early.jsonl"
DAY = 86400
for i in range(4):
    c.run(new=[], args=("--night",), now=1_800_000_000 + i * DAY, JOBPUSH_EARLY_SIGNALS=sink)
check("scan_zero: four empty nights emit nothing", sink_lines(sink), [])
c.run(new=[], args=("--night",), now=1_800_000_000 + 4 * DAY, JOBPUSH_EARLY_SIGNALS=sink)
got = sink_lines(sink)
check("scan_zero: the fifth empty night emits scan_zero v=5", [(x["cat"], x.get("v"), x["n"], x["src"]) for x in got], [("scan_zero", 5, 1, "jobpush")])
check("scan_zero: only whitelisted fields, 0644", (set(got[0]) <= {"ts", "cat", "n", "k", "v", "src"}, os.stat(sink).st_mode & 0o777), (True, 0o644))
c.run(new=[], args=("--night",), now=1_800_000_000 + 5 * DAY, JOBPUSH_EARLY_SIGNALS=sink)
check("scan_zero: while it holds, one line per run (streak 6)", [x.get("v") for x in sink_lines(sink)], [5, 6])
c.run(new=[offer(1)], args=("--night",), now=1_800_000_000 + 6 * DAY, JOBPUSH_EARLY_SIGNALS=sink)
check("scan_zero: a night with an offer emits nothing and resets", [x.get("v") for x in sink_lines(sink)], [5, 6])
for i in range(7, 11):
    c.run(new=[], args=("--night",), now=1_800_000_000 + i * DAY, JOBPUSH_EARLY_SIGNALS=sink)
check("scan_zero: after the reset four empty nights are still quiet", [x.get("v") for x in sink_lines(sink)], [5, 6])
c.run(new=[], args=("--night", "--dry-run"), now=1_800_000_000 + 11 * DAY, JOBPUSH_EARLY_SIGNALS=sink)
check("scan_zero: a dry run emits nothing", [x.get("v") for x in sink_lines(sink)], [5, 6])
c.run(new=[], args=("--night",), now=1_800_000_000 + 11 * DAY, JOBPUSH_EARLY_SIGNALS=sink)
check("scan_zero: the real fifth one after the reset emits v=5", [x.get("v") for x in sink_lines(sink)], [5, 6, 5])
# a failed or skipped night in between is not a run of the search: the streak neither grows nor breaks
c = ready_case()
sink = f"{c.root}/early.jsonl"
for i in range(3):
    c.run(new=[], args=("--night",), now=1_800_000_000 + i * DAY, JOBPUSH_EARLY_SIGNALS=sink)
c.run(new=[], rc=1, args=("--night",), now=1_800_000_000 + 3 * DAY, JOBPUSH_EARLY_SIGNALS=sink)
for i in (4, 5):
    c.run(new=[], args=("--night",), now=1_800_000_000 + i * DAY, JOBPUSH_EARLY_SIGNALS=sink)
check("scan_zero: a failed scan in the middle does not break the streak", [x.get("v") for x in sink_lines(sink)], [5])
check("scan_zero: no offer text, url or company reached the sink", b"example.com" in open(sink, "rb").read(), False)
# a symlink planted at the sink is not followed
c = ready_case()
victim = f"{c.root}/victim"
os.symlink(victim, f"{c.root}/early.jsonl")
for i in range(5):
    c.run(new=[], args=("--night",), now=1_800_000_000 + i * DAY, JOBPUSH_EARLY_SIGNALS=f"{c.root}/early.jsonl")
check("scan_zero: a symlink at the sink is not followed", os.path.exists(victim), False)
# the mode matters: the daytime digest of a "nuevo" person never emits scan_zero
c = ready_case(avisos="nuevo")
sink = f"{c.root}/early.jsonl"
for i in range(6):
    c.run(new=[], now=1_800_000_000 + i * DAY, JOBPUSH_EARLY_SIGNALS=sink)
check("scan_zero: only night runs emit it", (sink_lines(sink), c.ran() > 0, "mode=nuevo result=ok" in (c.data("jobpush.log") or "")), ([], True, True))

# the streak counts nights (mode=noche) only: several nuevo/diario runs with new=0 within a day are not days of a broken scan
_zd = tempfile.mkdtemp(prefix="jp-zs-")
open(f"{_zd}/jobpush.log", "w").write("".join(
    f"2030-01-0{d}T{h}:00:00Z mode={m} result=ok exit=0 new=0 kept=0 secs=5 sent=0\n"
    for d, runs in ((1, (("08", "noche"), ("10", "nuevo"), ("12", "nuevo"), ("14", "diario"))), (2, (("08", "noche"), ("09", "nuevo"), ("11", "nuevo"))))
    for h, m in runs))
check("zero_streak: two nights with six daytime runs in between count 2, not 7", jp.zero_streak({"data": _zd}), 2)
open(f"{_zd}/jobpush.log", "a").write("2030-01-03T09:00:00Z mode=nuevo result=ok exit=0 new=3 kept=3 secs=5 sent=1\n")
check("zero_streak: a daytime run that found something does not reset the nights", jp.zero_streak({"data": _zd}), 2)
open(f"{_zd}/jobpush.log", "a").write("2030-01-03T08:00:00Z mode=noche result=ok exit=0 new=2 kept=2 secs=5 sent=1\n")
check("zero_streak: a night with an offer resets it", jp.zero_streak({"data": _zd}), 0)
shutil.rmtree(_zd, ignore_errors=True)


# ---------------------------------------------------------------- the queue: unchecked entries that were already in pipeline.md
# (never-offered entries can sit unchecked for days while the night summary says "nothing new")
def seed_queue(c, lines):
    path = f"{c.root}/data/pipeline.md"
    t = open(path).read()
    i = t.index("\n## Processed")
    open(path, "w").write(t[:i] + "\n" + "\n".join(lines) + "\n" + t[i:])

QHEAD_ES = ES["queue_head_start"]
c = Case(avisos="nuevo")
seed_queue(c, [offer(11, "Old Open", "Q Co"), offer(12, "Old Dead", "Q Co"), offer(13, "Old Unverified", "Q Co")])
out = c.run(new=[offer(1, "Fresh Role", "Fresh Co")], verdicts={U(12): "muerta", U(13): "sin-verificar"})
check("queue: the new offer keeps its header", out.splitlines()[0], ES["found_one"])
check("queue: the open queued offer is named under its own header, after the new one",
      (QHEAD_ES in out, out.index(U(1)) < out.index(QHEAD_ES) < out.index(U(11))), (True, True))
check("queue: a dead or unverified queued entry is not offered", (U(12) in out, U(13) in out), (False, False))
check("queue: the new offer is not repeated under the queue header", sum(1 for l in out.splitlines() if l.endswith(U(1))), 1)
st = c.state().get("queue_done") or []
check("queue: reviewed entries (open or dead) and the triaged new one are remembered, the unverified one is not",
      (U(11) in st, U(12) in st, U(1) in st, U(13) in st), (True, True, True, False))
check("queue: push-last.md lists the queued offer as offered", ("url: " + U(11) in (c.data("push-last.md") or ""), c.data("push-last.md").count("offered: yes")), (True, 2))
check("queue: the log has a count and no text", ("queue=1" in c.data("jobpush.log"), "Old Open" in c.data("jobpush.log")), (True, False))
open(c.revlog, "w").write("")
out = c.run(verdicts={U(13): "ok"})
check("queue: next run only retries the entry that could not be opened", open(c.revlog).read().split(), ["1"])
check("queue: with nothing new, the queued offer alone makes a message (no 'new' header)",
      (out.startswith(QHEAD_ES), ES["found_word"] in out, U(13) in out, U(11) in out), (True, False, True, False))
open(c.revlog, "w").write("")
check("queue: after that nothing is left: silent, nothing triaged", (c.run(), open(c.revlog).read() if os.path.exists(c.revlog) else ""), ("", ""))

c = Case(avisos="nuevo")
seed_queue(c, [offer(21), offer(22)])
c.run(args=("--dry-run",))
check("queue: a dry run remembers nothing", c.state().get("queue_done"), None)
check("queue: so the real run still offers them", QHEAD_ES in c.run(), True)

c = Case(avisos="nuevo")
seed_queue(c, [offer(31)])
out = c.run(new=[offer(1)], JOBPUSH_QUEUE_MAX=0)
check("queue: JOBPUSH_QUEUE_MAX=0 turns it off", (QHEAD_ES in out, U(31) in out, "queue_done" in c.state()), (False, False, False))

c = Case(avisos="nuevo")
seed_queue(c, [offer(40 + i) for i in range(15)])
c.run()
check("queue: at most JOBPUSH_QUEUE_MAX (10) per run, newest first", sorted(u[len("https://example.com/jobs/"):] for u in c.state()["queue_done"]),
      sorted(str(40 + i) for i in range(5, 15)))

for lg, head in (("ru", RU["queue_head_start"]), ("en", EN["queue_head_start"])):
    c = Case(avisos="nuevo", lang=lg)
    seed_queue(c, [offer(51)])
    check(f"queue: {lg} header", head in c.run(), True)

c = Case(avisos="noche")
seed_queue(c, [offer(61, "Night Queue", "Q Co")])
check("queue, noche: nothing is printed at night", c.run(args=("--night",)), "")
peek = json.loads(c.run(args=("--pending", "peek")) or "{}")
check("queue, noche: the summary names it under the queue header", (QHEAD_ES in peek.get("text", ""), U(61) in peek.get("text", "")), (True, True))

print("\n".join(fails) or "jobpush_selftest: all checks passed")
sys.exit(1 if fails else 0)
