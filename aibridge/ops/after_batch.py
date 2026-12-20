#!/usr/bin/env python3
"""After every batch of changes: one pass over what people use, compared with the last pass, so we know what is still broken and what
broke unexpectedly, and tell people about it (ops/feature_status.py) when the fix needs work we cannot do right now.

  ops/after_batch.py                 read-only checks of the Docker host, the wake service, the registry, and the GPU host if it is awake
  ops/after_batch.py --wake          also the wake drill: wake the GPU host through the wake service (timed), its gate, and back to sleep on its own
  ops/after_batch.py --wake --place NAME
                                     and open + close that place through the gate with its own token (timed; the desktop must answer)
  ops/after_batch.py --chat          also one short message to the guest stack's API (a real model call; a few tokens)
  ops/after_batch.py --battery chat|full|auto [--battery-since REV] [--battery-if-gpu-awake]
                                     also the guest test battery (ops/ask_guest.py, ops/guest_battery.json): guest.battery.<task> checks.
                                     auto: full when a file of media, the gateway, the gate or the router changed since REV, else chat.
                                     It wakes the guest (test wake); full also uses the GPU host, unless --battery-if-gpu-awake
  ops/after_batch.py --ingress-print-current
                                     only print a starter for the Docker host's declared ways in (ops/ingress_check.py --print-current,
                                     run there over ssh, read-only; every purpose "TO REVIEW"): save it, write the purposes, put it in
                                     ~/aibridge/ops/ingress.json on that host. No checks, no baseline.

Every pass also compares the ways into the Docker host that are DECLARED (its git-ignored ops/ingress.json, each with a purpose) with
what is really open there (pinholes in the firewall, published container ports, listening sockets, root's pinhole allow list):
ingress.pinholes / .published / .listen / .allow_list fail on anything open with no purpose or past its temporary_until;
ingress.declared fails once, saying how to make the file, while it is missing. Rules and format: ops/ingress_check.py.

Every pass also reads the unlocks (gpu-host/unlocks.py, read-only, no root): unlock.<machine>.<item> for this PC when it runs the home
model (bridgeai-llm-pc), the Docker host (in its ssh pass) and the GPU host when it is awake. Expected values: BUILD_DIR/unlocks.json, else
ops/unlocks.json.example; only drift fails. Every pass also judges the pipeline's phase times in deploys.log against ops/stage_expect.json (slow.pipeline.<phase>: slow in each of the
last 2 deploys that ran it). Each check prints ok / FAIL with a short detail. Against the previous pass (BUILD_DIR/out/after-batch.json) a failure is NEW (was ok:
the batch probably broke it), STILL (known), or a check is FIXED. A failure that matches a person-facing feature prints the
feature_status.py line to tell people, for the operator to run (or not). Exit 1 when anything NEW failed.

Exit codes: 0 complete pass, nothing NEW; 1 complete pass, something NEW failed; 2 usage error (argparse); 3 INCOMPLETE pass.
An incomplete pass is one where a host the pass needs (the Docker host, the GPU host once it answered) was asleep at the start or stopped
answering partway (ssh exit 255 / timeout after it had answered, or the wake service saying it sleeps). It prints "INCOMPLETE: <host> went
away during the pass" with the checks that ran and those that did not, marks every check it could not run as "not run" (never a failure,
never NEW), and does NOT write the baseline (BUILD_DIR/out/after-batch.json): a half pass is no evidence (a host that falls asleep midway
would show as a NEW failure and replace the baseline). The one test of "did the host answer" is HostLink (below).

Build age: every pass also reads which build each stack's brain and each desktop place runs and since when
(docker_host.build.<stack>, gpu.build.<place>), and tells the ops bot (notify on the Docker host, deduplicated, resolved when fine again):
builds older than BUILD_MAX_AGE_D days (by the rev's commit date; one alert for all such stacks and one for all such places), a unit behind the newest build (BUILD_DIR/out/DEPLOYED, or a place's
rebuilt tag) for more than BEHIND_H hours, and, for a unit behind for REVIEW_H hours while in use the whole time (the waker's update waits
for an idle moment that never comes, a desktop that never closes), one review with a proposal: tell the person, a scheduled window, or
recreate when idle (not for a stack whose update the waker tried and failed: the waker alerted that). A stack on a newer build than
DEPLOYED (a guest after a failed deploy) is not behind. Nothing is recreated by this script.
Between passes the same judgement runs alone on the always-on machine every 6 h (ops/build_watch.py, BUILD_WATCH.md), on the rows the
Docker host pushes there while it is awake; with BUILD_ALERTS=watch this pass then sends only the places' build alerts (the watch has
the stacks), so the operator does not get each stack alert twice.
Zabbix (optional): with BUILDS_ZBX_HOST and BUILDS_ZBX_SERVER (else ZBX_SERVER; BUILDS_ZBX_PORT / ZBX_PORT, ZBX_SENDER for PSK) every
pass also pushes, per unit checked, bridgeai.build.age_days / behind / behind_h / id (template ops/zabbix/template_bridgeai_builds.yaml,
host made by `ops/zabbix/provision.py builds-host`). When Zabbix took the values it owns the age alert (High per unit, the existing hook
action) and the ops bot's build-age alert is not sent (an open one is closed saying Zabbix follows it); otherwise this script sends it as
before. build-behind and build-review stay here (Zabbix shows behind as Warning: yellow, dashboard only). Skipped quietly when unset.
Both together (BUILD_ALERTS=watch and Zabbix): one source per unit. This pass pushes only the places' numbers and keeps only the places'
ops-bot alerts; the watch pushes the stacks' numbers itself with the same settings (build_watch.py run) and applies the same ownership to
its own alerts. Two sources for a stack would make its High flap (this pass dates a build by its commit, the watch by the image build
time, days apart for a rebuilt rev) and, with Zabbix set only here, tell a stack's age twice (Zabbix's High and the watch's alert).

Host details stay out of the repo: the environment or the untracked BUILD_DIR/after_batch.env (KEY=VALUE, read, never run):
  AIBRIDGE_HOST     user@host of the Docker host
  GPU_HOST          user@host of the GPU host (ssh; one sudoers line for bridgeai-place-token, to read a place's gate token)
  GPU_SSH_ALIAS     its HostKeyAlias, when the plain name has a stale key
  GPU_MACHINE       the GPU host's name at the wake service (default: the part after @ in GPU_HOST)
  GPU_ADDR          its LAN address (default: the part after @ in GPU_HOST)
  WAKE_URL          the wake service's base URL (…/despertar, …/estado)
  GATE_PORT         the GPU gate's port on the GPU host
  PLACES_DIR        where the places live on the GPU host (NAME/.gate.token)
  REGISTRY, REGISTRY_CA   as in ops/lib/pipeline_env.sh (BUILD_DIR/pipeline.env is read too)
  DESIGN_TOOLS_DIR  optional: a clone of the sites guide that SKILL_design_guide.md was derived from (a separate repository, not part of
                    this one). The design_guide.sites check then says when its GUIDE_PATHS changed after the commit named by the
                    guia-sitios@SHA mark in that skill; unset, the check is skipped. With a guide of your own: point this at its clone,
                    set GUIDE_PATHS to its files and put its commit in the mark
  FRONTEND_DESIGN_DIR  the installed frontend-design plugin's folder (versions inside; default under ~/.claude/plugins/cache), compared
                    with skills_vendor/frontend-design (skipped when the folder is not there)
  ARCHIVE_EXEMPT    stacks never flagged for 7 days without use (the operator's own, business bots whose crons are their work)
  GPU_REPO          the repo checkout on the GPU host: its unlocks are read with that copy and its host.env (unset: unlocks.py and this
                    repo's power_profiles.conf are sent; the service flags are unknown then, the host's host.env is not seen from here)
  DOCKER_HOST_MACHINE  the Docker host's name in unlock.<machine> and at the wake service (default hv4)
  BUILD_ALERTS      send (default): this pass sends every build alert; watch: only the places' (ops/build_watch.py sends the stacks')
  The battery's own settings (GUEST_URL, GUEST_KEY_FILE, ...) are read by ops/ask_guest.py from the same files.
  DOOR_SSH          user@host of the door machine (reads the installed door, never writes); DOOR_URL its public address: the door is
                    checked two ways, the installed program is the repo's gpu-host/door/door.py and the live page carries its design mark
Never prints a token or a key: the place token is read and used on the GPU host itself, the guest's key on the Docker host itself.
"""
import argparse
import socket, datetime, importlib.util, json, os, re, shlex, subprocess, sys, time, urllib.request, ssl

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD_DIR = os.environ.get("BUILD_DIR", "/var/lib/bridgeai-build")
STATE = os.path.join(BUILD_DIR, "out", "after-batch.json")
KEYS = ("AIBRIDGE_HOST", "ARCHIVE_EXEMPT", "GPU_HOST", "GPU_SSH_ALIAS", "GPU_MACHINE", "GPU_ADDR", "WAKE_URL", "GATE_PORT", "PLACES_DIR", "REGISTRY", "REGISTRY_CA", "DESIGN_TOOLS_DIR",
        "FRONTEND_DESIGN_DIR", "DOOR_SSH", "DOOR_URL", "GPU_REPO", "DOCKER_HOST_MACHINE", "BUILD_ALERTS")


class _English:
    """Stands in for aibridge_lang where it is not there (build_watch.py imports this file on other machines): English only."""
    mark = staticmethod(lambda text: text)
    tr = staticmethod(lambda text, code=None: text)


def _lang_module():
    """aibridge_lang.py with locales/ beside it: aibridge/ in the repository, else where the image installs it."""
    for path in (os.path.join(HERE, "..", "aibridge_lang.py"), "/usr/local/lib/aibridge/aibridge_lang.py"):
        if os.path.isfile(path):
            try:
                spec = importlib.util.spec_from_file_location("aibridge_lang", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module
            except Exception as exc:      # a broken copy must not stop the pass
                print(f"after_batch: cannot load {path} ({type(exc).__name__}): the drafts are in English", file=sys.stderr)
    return _English()


L = _lang_module()
# a failing check -> the person-facing feature it means (ops/feature_status.py key) and a draft of the words people would read, in
# each language feature_status.py takes (translated by the language packs, locales/README.md)
FEATURE_OF = {"gpu.wake": ("escritorio", L.mark("The remote desktop is not starting the machine for now.")),
              "place.open": ("escritorio", L.mark("The remote desktop does not open for now.")),
              "gpu.gate": ("escritorio", L.mark("The remote desktop and the features that use the graphics card are not answering for now.")),
              "tgapi_read": ("voice", L.mark("Voice notes, photos and documents sent through Telegram are not being read for now."))}


def settings():
    conf = {}
    for f in (os.path.join(BUILD_DIR, "pipeline.env"), os.path.join(BUILD_DIR, "after_batch.env")):
        try:
            for line in open(f):
                k, sep, v = line.strip().partition("=")
                if sep and k in KEYS and not line.lstrip().startswith("#"):
                    conf[k] = v.strip().strip('"').strip("'")
        except OSError:
            pass
    conf.update({k: os.environ[k] for k in KEYS if os.environ.get(k)})
    gh = conf.get("GPU_HOST", "")
    conf.setdefault("GPU_MACHINE", gh.partition("@")[2])
    conf.setdefault("GPU_ADDR", gh.partition("@")[2])
    conf.setdefault("REGISTRY_CA", os.path.join(BUILD_DIR, "registry/certs/ca.crt"))
    return conf


class Pass:
    def __init__(self):
        self.res = {}          # name -> (ok, detail)
        self.not_run = {}      # name -> why: a check that could not run because its host went away (never a failure)

    def add(self, name, ok, detail=""):
        self.res[name] = (bool(ok), str(detail)[:200])
        print(f"{'ok  ' if ok else 'FAIL'}  {name}" + (f": {detail}" if detail else ""), flush=True)

    def stage(self, *targets):
        return Stage(self, targets)


class Stage:
    """A block of checks that talk to some ssh targets. When one of them went away (HostLink) by the end of the block, the FAILURES the block
    added are not findings (the host stopping is the likely cause: docker_host.ssh, tgapi_read.run, a battery task): they leave the results
    and are listed as not run. The ok lines the block did get stay: they happened."""
    def __init__(self, p, targets):
        self.p, self.targets = p, [t for t in targets if t]

    def __enter__(self):
        self.before = dict(self.p.res)
        return self

    def __exit__(self, *exc):
        if exc[0] is None and any(LINK.gone(t) for t in self.targets):
            for n in [n for n, v in self.p.res.items() if self.before.get(n) is not v and not v[0]]:
                self.p.not_run[n] = "its host went away while it ran"
                if n in self.before:
                    self.p.res[n] = self.before[n]
                else:
                    del self.p.res[n]
                print(f"NOT RUN  {n}: its host went away while it ran")
        return False


def link_lost(rc):
    """True when an ssh call did not reach (or lost) its host rather than the remote command failing: ssh's own exit 255 (No route to
    host, connection refused/reset/closed, no resolve) and our timeout (124). A remote command's own exit codes are anything else."""
    return rc in (255, 124)


class HostLink:
    """The ONE source of truth for "did the host answer" during a pass. Every ssh() call of the pass is noted here. A target is GONE (and never
    called again this pass: its later calls come back at once as 255) when a call fails the link_lost way after it had answered before (or
    spoke before dying: output on a 255), or when the first failure comes while `probe(target)` says it sleeps (the wake service)."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.active, self.probe = False, None
        self.answered, self.lost = {}, {}

    def gone(self, target):
        return bool(target) and target in self.lost

    def note(self, target, rc, out=""):
        if not link_lost(rc):
            self.answered[target] = self.answered.get(target, 0) + 1
        elif target not in self.lost:
            if self.answered.get(target) or (out or "").strip():
                self.lost[target] = "stopped answering after it had answered"
            elif self.probe and self.probe(target):
                self.lost[target] = "asleep (wake service)"


LINK = HostLink()


def ssh(target, script, alias=None, timeout=60, stdin=None):
    """ssh_raw, watched by LINK during a pass: a target that went away is not called again (it answers 255 at once, no 5 s wait per check)."""
    if LINK.active and LINK.gone(target):
        return 255, "", "not tried: the host went away earlier in this pass"
    rc, out, err = ssh_raw(target, script, alias, timeout, stdin)
    if LINK.active:
        LINK.note(target, rc, out)
    return rc, out, err


def ssh_raw(target, script, alias=None, timeout=60, stdin=None):
    """Runs `script` with bash on the target; with `stdin`, `script` is the remote command line and `stdin` is fed to it."""
    remote = script if stdin is not None else "bash -s"
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"] + (["-o", f"HostKeyAlias={alias}"] if alias else []) + [target, remote]
    try:
        r = subprocess.run(cmd, input=stdin if stdin is not None else script, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def http(url, timeout=5, ctx=None):
    try:
        with urllib.request.urlopen(url, timeout=timeout, context=ctx) as r:
            return r.status, r.read(200_000)
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception as e:      # noqa: BLE001 (any network failure is a FAIL line, never a crash)
        return 0, str(e).encode()


def parse_lines(out, p, prefix, tag="CHECK"):
    """Remote scripts print `CHECK name ok|fail detail` lines (unlocks.py: `UNLOCK ...`)."""
    for line in out.splitlines():
        m = re.match(tag + r" (\S+) (ok|fail) ?(.*)$", line)
        if m:
            p.add(f"{prefix}.{m.group(1)}", m.group(2) == "ok", m.group(3))


DOCKER_HOST_SCRIPT = r'''
cd ~/aibridge || exit 1
latest=$(docker image inspect -f '{{.Id}}' aibridge-hermes-agent:latest 2>/dev/null | cut -c8-19)
python3 - "$latest" <<'PY'
import json, os, subprocess, sys, time
latest = sys.argv[1]
stacks = json.load(open("ops/wake/stacks.json"))["stacks"]
names = [s["name"] for s in stacks]
brain_of = {s["name"]: s.get("brain") for s in stacks}   # a guest's brain is guest-<name>, not stack-<name>-hermes
ps = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Image}}\t{{.State}}"], capture_output=True, text=True).stdout
rows = dict((l.split("\t")[0], l.split("\t")[1:]) for l in ps.splitlines() if l)
def img(c):
    return subprocess.run(["docker", "inspect", "-f", "{{.Image}}", c], capture_output=True, text=True).stdout.strip()[7:19]
for n in names:
    c = next((x for x in (brain_of.get(n), f"stack-{n}-hermes", "aibridge-hermes-agent") if x and x in rows and (x != "aibridge-hermes-agent" or n == "user50")), None)
    if not c:
        print(f"CHECK stack.{n} fail no brain container"); continue
    canary = os.path.exists(f"ops/wake/{n}.canary")
    pend = f"ops/wake/{n}.update_pending"
    age = time.time() - os.path.getmtime(pend) if os.path.exists(pend) else 0
    cur = img(c)
    if canary:
        print(f"CHECK stack.{n} ok canary-pinned ({cur})")
    elif cur == latest:
        print(f"CHECK stack.{n} ok latest {latest} ({rows[c][1]})")
    elif age and age < 6 * 3600:
        print(f"CHECK stack.{n} ok update pending {age / 60:.0f} min (the waker applies it when idle)")
    else:
        print(f"CHECK stack.{n} fail runs {cur}, latest is {latest}" + (f", update pending {age / 3600:.1f} h" if age else ", no update pending"))
for d in ["gateways-user50"] + [f"stacks/{n}/gateways" for n in names if n != "user50"]:
    p = os.path.join(d, "provider-status.json")
    if os.path.isdir(d):
        a = time.time() - os.path.getmtime(p) if os.path.exists(p) else None
        if a is None or a > 3600 * 6:
            print(f"CHECK provider_status.{d.split('/')[-2] if d.startswith('stacks') else 'user50'} fail " + ("missing" if a is None else f"{a / 3600:.1f} h old"))
PY
st=$(systemctl --user is-active aibridge-waker.service); [ "$st" = active ] && echo "CHECK waker ok active" || echo "CHECK waker fail $st"
# deploy_ops never restarts the waker (it serves live wakes), so a waker started before its code was replaced keeps running the old code
# in silence (e.g. new fields missing from /__wake/all until a restart). Compare its start with its files' mtimes.
ws=$(systemctl --user show -p ExecMainStartTimestamp --value aibridge-waker.service 2>/dev/null); ws=$(date -d "$ws" +%s 2>/dev/null || echo 0)
# Only the files it loads: ops/wake/*.py and, from ops/lib, notify.py and bus.py (waker.py's imports). Every ops/lib/*.py would give a
# false alarm when a deploy changes one the waker never reads.
wm=$(stat -c %Y ops/wake/*.py ops/lib/notify.py ops/lib/bus.py 2>/dev/null | sort -n | tail -1); wm=${wm:-0}
if [ "$ws" -gt 0 ] && [ "$wm" -gt "$ws" ]; then echo "CHECK waker_code fail running code older than its files (started $(date -d @$ws +%H:%M), files $(date -d @$wm +%H:%M)): systemctl --user restart aibridge-waker when no stack is waking"
else echo "CHECK waker_code ok running the current code"; fi
tb=$(journalctl --user -u aibridge-waker.service --since -2h --no-pager -o cat 2>/dev/null | grep -c Traceback)
[ "$tb" = 0 ] && echo "CHECK waker_tracebacks ok none in 2 h" || echo "CHECK waker_tracebacks fail $tb in 2 h"
failed=$(systemctl --user --failed --plain --no-legend 2>/dev/null | awk '{print $1}' | tr '\n' ' ')
# a timer's run that failed and was not retried yet: say when it last ran (a run cut by a deploy is not the same as a broken unit)
detail=""; for u in $failed; do detail="$detail $u($(systemctl --user show -p ActiveExitTimestamp --value "$u" 2>/dev/null | cut -c5-20))"; done
[ -z "$failed" ] && echo "CHECK user_units ok none failed" || echo "CHECK user_units fail$detail"
free=$(df -BG --output=avail / | tail -1 | tr -dc 0-9); [ "$free" -ge 25 ] && echo "CHECK disk ok ${free} GB free" || echo "CHECK disk fail ${free} GB free (< 25)"
la=$(cut -d' ' -f1 /proc/loadavg); echo "CHECK load ok $la"
# telemetry (and its Zabbix push): ran in the last 15 min, last run succeeded, no refused push in 30 min
tr=$(systemctl --user show telemetry.service -p Result --value 2>/dev/null)
tx=$(systemctl --user show telemetry.service -p ExecMainExitTimestamp --value 2>/dev/null)
# while a run is in progress there is no exit time yet (and `date -d ""` means today 00:00, not an error): count from its start,
# so a run of a few seconds is fine and a stuck one still fails after 15 min
if [ -z "$tx" ]; then case "$(systemctl --user show telemetry.service -p ActiveState --value 2>/dev/null)" in
  activating|active) tx=$(systemctl --user show telemetry.service -p ExecMainStartTimestamp --value 2>/dev/null)
    # systemd sets Result back to success when a run starts: what the last finished run did is in the journal
    case "$(journalctl --user -u telemetry.service --since -30min --no-pager -o cat 2>/dev/null | grep -E 'Failed with result|^Finished ' | tail -1)" in
      *"Failed with result"*) tr=failed ;; esac ;;
esac; fi
te=0; [ -n "$tx" ] && te=$(date -d "$tx" +%s 2>/dev/null || echo 0); ts=$te
age=$(( ($(date +%s) - ${te:-0}) / 60 ))   # wall clock: the host suspends, and a monotonic clock stops meanwhile
zf=$(journalctl --user -u telemetry.service --since -30min --no-pager -o cat 2>/dev/null | grep -c "Zabbix push")
if [ "$tr" = success ] && [ "${ts:-0}" -gt 0 ] && [ "$age" -le 15 ] && [ "$zf" = 0 ]; then echo "CHECK telemetry ok last run ${age} min ago, Zabbix push clean"
else echo "CHECK telemetry fail result=$tr last run ${age} min ago, ${zf} failed Zabbix push(es) in 30 min"; fi
# the keys page of every awake stack answers (keys_server.py on 8700 inside the brain; 403 from localhost is an answer).
# It asks the web UI who is calling (8 s limit): with the web UI asleep that lookup alone takes ~4 s, so wait longer than that
for c in $(docker ps --format '{{.Names}}' | grep -E '^stack-.*-hermes$|^aibridge-hermes-agent$'); do
  docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$c" 2>/dev/null | grep -qx 'HERMES_KEYS_UI=1' || continue   # the page is on only there
  code=$(docker exec "$c" curl -s -m12 -o /dev/null -w '%{http_code}' http://localhost:8700/keys/ 2>/dev/null)
  [ "$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null)" = true ] || continue   # went to sleep meanwhile: nothing to say
  n=${c#stack-}; n=${n%-hermes}; [ "$c" = aibridge-hermes-agent ] && n=user50
  case "$code" in 2??|3??|401|403) echo "CHECK keys_page.$n ok answers $code";; *) echo "CHECK keys_page.$n fail answered ${code:-nothing}";; esac
done
# Done, checked two ways (OBSERVABILITY 7.3). 1. the record: every stack booted the image `latest` points to (a pending update is fine
# until the deploy check calls it late). 2. what runs: every awake router announces the context window its stack should have (106,496 on a
# cloud-only stack, 81,920 with a home model; router.py context_window), asked fresh from inside the brain.
python3 - "$(docker image inspect -f '{{.Id}}' aibridge-hermes-agent:latest 2>/dev/null)" <<'PY'
import json, os, subprocess, sys, time
latest = sys.argv[1].replace("sha256:", "")
try:
    conf = json.load(open("ops/gateways.json")).get("stacks", {})
except (OSError, ValueError):
    conf = {}
running = set(subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True).stdout.split())
for s in json.load(open("ops/wake/stacks.json"))["stacks"]:
    n = s["name"]
    brain = s.get("brain") or f"stack-{n}-hermes"
    try:
        b = open(f"ops/wake/{n}.booted_image").read().strip().replace("sha256:", "")
    except OSError:
        b = ""
    if latest and b == latest:
        print(f"CHECK image.{n} ok on latest {latest[:12]}")
    elif os.path.exists(f"ops/wake/{n}.update_pending"):
        print(f"CHECK image.{n} ok update pending (applied when the stack is idle)")
    else:
        print(f"CHECK image.{n} fail booted {b[:12] or 'unknown'}, latest is {latest[:12] or 'unknown'}")
    if brain not in running:
        continue
    e = conf.get(n) if isinstance(conf.get(n), dict) else {}
    want = 106496 if e.get("cloud_direct") is True and e.get("local_only") is not True else 81920
    # a brain whose model is reached directly (the guest: its config.yaml names the provider, not the local router) has no router on 8650:
    # nothing to ask (asking would be a false failure every time such a brain is awake)
    if subprocess.run(["docker", "exec", brain, "sh", "-c", "grep -qs '127.0.0.1:8650' /root/.hermes/config.yaml"]).returncode == 1:
        print(f"CHECK window.{n} ok no local router (its model is reached directly): nothing to check")
        continue
    got = None
    for attempt in range(10):   # a brain booted a moment ago (a deploy's recreate) has its router up a few seconds later
        r = subprocess.run(["docker", "exec", brain, "curl", "-s", "-m4", "-H", "Cache-Control: no-cache", "http://127.0.0.1:8650/v1/models"],
                           capture_output=True, text=True)
        try:
            got = json.loads(r.stdout)["data"][0]["context_length"]
            break
        except (ValueError, KeyError, IndexError, TypeError):
            if brain not in set(subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True).stdout.split()):
                break   # went to sleep meanwhile: nothing to ask
            time.sleep(3)
    if got is None:
        if brain in set(subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True).stdout.split()):
            print(f"CHECK window.{n} fail the router did not answer /v1/models")
    elif got == want:
        print(f"CHECK window.{n} ok announces {got}")
    else:
        print(f"CHECK window.{n} fail announces {got}, expected {want} (cloud_direct={e.get('cloud_direct') is True})")
PY
[ -x ops/feature_status.py ] || [ -f ops/feature_status.py ] && python3 ops/feature_status.py list | sed 's/^/KNOWN /'
# 7 days without use (the person's own messages, as the waker records them): alert, then archive (ops/ARCHIVE_INACTIVE.md). Stacks whose
# crons are their work, and the operator's own, are listed in ARCHIVE_EXEMPT (BUILD_DIR/after_batch.env), passed in as $1.
python3 - "${ARCHIVE_EXEMPT:-}" <<'PY'
import json, sys, time
exempt = set(sys.argv[1].split())
for s in json.load(open("ops/wake/stacks.json"))["stacks"]:
    n = s["name"]
    if n in exempt:
        continue
    try:
        h = json.load(open(f"ops/wake/{n}.state.json")).get("human_ts")
    except (OSError, ValueError):
        h = None
    if not isinstance(h, (int, float)) or h <= 0:
        print(f"CHECK inactive.{n} fail no use on record: alert, then archive (ARCHIVE_INACTIVE.md)")
    elif time.time() - h >= 7 * 86400:
        print(f"CHECK inactive.{n} fail {(time.time() - h) / 86400:.0f} days without use: alert, then archive (ARCHIVE_INACTIVE.md)")
    else:
        print(f"CHECK inactive.{n} ok used {(time.time() - h) / 86400:.0f} days ago")
PY
if docker ps --format '{{.Names}}' | grep -qx guest-prueba; then   # up to 60 s: a deploy may have just recreated it
  exec 8>ops/wake/guest-prueba.recreate.lock; flock -w 90 8   # the waker must not put it back to sleep mid-check (it may manage the guest)
  g=fail; for i in $(seq 1 20); do docker exec guest-prueba curl -sf -m3 http://localhost:8642/health >/dev/null 2>&1 && { g=ok; break; }; sleep 3; done
  [ "$g" = ok ] && echo "CHECK guest ok answers /health" || echo "CHECK guest fail no /health in 60 s"
  exec 8>&-
fi
# container escape: every running bot container against the hardening profile (ops/container_hardening.py: no new privileges,
# pids limit, only the 7 capabilities), and whether its process runs as root (root inside is root on the host after an escape;
# ops/stack_nonroot.sh moves a stack to an unprivileged uid). One line for all.
cs=$(docker ps --format '{{.Names}}' | grep -E '^(aibridge-hermes-agent|stack-[a-z0-9]+-hermes|guest-prueba)$')
bad=""; root=""
for c in $cs; do
  python3 ops/container_hardening.py "$c" >/dev/null 2>&1 || bad="$bad $c"
  [ "$(docker exec "$c" sh -c 'id -u' 2>/dev/null)" = 0 ] && root="$root $c"
done
n=$(echo $cs | wc -w)
[ -z "$bad" ] && echo "CHECK isolation ok $n running bot container(s) match the hardening profile" || echo "CHECK isolation fail off the profile:$bad"
[ -z "$root" ] && echo "CHECK agents_nonroot ok none of $n runs as root" || echo "CHECK agents_nonroot fail $(echo $root | wc -w) of $n run as root (least privilege: ops/stack_nonroot.sh):$root"
# a container caught in a restart loop (e.g. one that exits at start on a variable its env lacks): nothing else would say so
rl=$(docker ps --filter status=restarting --format '{{.Names}}' | tr '\n' ' ')
[ -z "${rl// /}" ] && echo "CHECK restart_loop ok no container is restarting in a loop" || echo "CHECK restart_loop fail restarting: $rl(docker logs --tail 20 <name> says why)"
# The barrier between the bots and the LAN: docker-user-fw active, and DOCKER-USER still drops guest traffic to the private ranges and ends
# in a drop. Read through the one sudo line for it (ops/sudo/sudoers.docker-host). The unit's state counts too: it can be failed (e.g.
# start-limit-hit after several restarts in a row) while the rules happen to stay loaded.
fw=$(systemctl is-active docker-user-fw.service 2>/dev/null)
rules=$(sudo -n /usr/sbin/nft list ruleset 2>/dev/null | awk '/chain DOCKER-USER \{/{f=1;next} f&&/^[[:space:]]*\}/{f=0} f')
lan=$(printf '%s\n' "$rules" | grep -cE 'ip saddr 172\.28\.0\.0/16 ip daddr (10\.0\.0\.0/8|172\.16\.0\.0/12|192\.168\.0\.0/16) .*drop')
last=$(printf '%s\n' "$rules" | grep -vE '^[[:space:]]*$' | tail -1)
if [ -z "$rules" ]; then echo "CHECK fw_barrier fail cannot read DOCKER-USER (sudo nft list ruleset) or the chain is empty (docker-user-fw: ${fw:-unknown})"
elif [ "$fw" = active ] && [ "$lan" -ge 3 ] && printf '%s' "$last" | grep -qE 'drop$'; then echo "CHECK fw_barrier ok docker-user-fw active, guests dropped to the 3 private ranges, chain ends in drop"
else echo "CHECK fw_barrier fail docker-user-fw: ${fw:-unknown}, private-range drops: $lan of 3, last rule: $(printf '%s' "$last" | sed 's/counter packets [0-9]* bytes [0-9]* //' | cut -c1-80)"; fi
# body-size limits of the web path per stack (ops/body_limits.py): nginx, the photo box Open WebUI's database stores, Hermes's transport and
# request caps; a cap below the outer layer's needs the translated 413 (without it a chat with many photos loses messages)
[ -f ops/body_limits.py ] && python3 ops/body_limits.py --live 2>/dev/null
# what bots suggest for the design guide (SKILL_design_guide.md section 8): counted here, read with ops/design_suggestions.py
n=$(cat stacks/*/workdir/.guia-sugerencias.jsonl 2>/dev/null | grep -c . ); f=$(ls stacks/*/workdir/.guia-sugerencias.jsonl 2>/dev/null | wc -l)
echo "CHECK design_suggestions ok $n waiting from $f stack(s) (ops/design_suggestions.py)"
'''

# A secret the bot can read (a token, key or password in its own gateways.json) must never show up in its history: a bot that
# printed the file or copied a token into its code sent it to the model provider with the turn. Run inside a throwaway
# container of the agent image per stack (the files are root's; mounts read-only, no network). Prints counts only, never a value or
# an excerpt. A fail stays until the secret is rotated and the old value is no longer the one in gateways.json.
HISTORY_SECRETS_PY = r'''
import json, os, re, sqlite3, sys
name = sys.argv[1]
G = os.environ.get("HS_GATEWAYS", "/g/gateways.json")
# behind the credential proxy (ops/credproxy.py) gateways.json holds no service token: the real ones, which may sit in the history from before, are here
E = os.environ.get("HS_PROXY_ENV", "/c/credproxy.env")
DB = os.environ.get("HS_DB", "/p/state.db")
KEY = re.compile(r"token|secret|passw|api_?key|apikey|^key$|_key$|bearer|auth", re.I)
secrets = set()
def walk(x, key=""):
    if isinstance(x, dict):
        for k, v in x.items():
            walk(v, k)
    elif isinstance(x, list):
        for v in x:
            walk(v, key)
    elif isinstance(x, str) and KEY.search(key) and len(x) >= 16 and not re.search(r"\s|^\$|^<|^\{", x):
        secrets.add(x)
try:
    walk(json.load(open(G)))
except (OSError, ValueError) as e:
    print(f"CHECK secrets_in_history.{name} fail gateways.json unreadable ({type(e).__name__})"); sys.exit()
if os.path.exists(E):
    try:
        for line in open(E):
            k, _, v = line.rstrip("\n").partition("=")
            if k.startswith("UP_") and k.endswith("_TOKEN") and len(v) >= 16:
                secrets.add(v)
    except OSError as e:
        print(f"CHECK secrets_in_history.{name} fail credproxy.env unreadable ({type(e).__name__})"); sys.exit()
if not os.path.exists(DB):
    print(f"CHECK secrets_in_history.{name} ok no history yet ({len(secrets)} secret(s) in gateways.json)"); sys.exit()
found, rows = set(), 0
try:
    db = sqlite3.connect(f"file:{DB}?immutable=1", uri=True)
    for content, calls in db.execute("select content, tool_calls from messages"):
        text = (content or "") + "\n" + (calls or "")
        hit = [s for s in secrets if s in text]
        if hit:
            found.update(hit); rows += 1
except sqlite3.Error as e:
    print(f"CHECK secrets_in_history.{name} fail history unreadable ({type(e).__name__})"); sys.exit()
if found:
    print(f"CHECK secrets_in_history.{name} fail {len(found)} of {len(secrets)} secret(s) from its gateways.json appear in {rows} "
          f"message(s): they reached the model provider; rotate them")
else:
    print(f"CHECK secrets_in_history.{name} ok none of {len(secrets)} secret(s) from its gateways.json in the history")
'''
# A person asked a GPU tool and no machine took it ("no_host" in the telemetry). A service can vanish for every bot (a GPU host
# reinstalled without it) and otherwise only a person hitting it would tell. Last 24 h, per tool:
# - nobody tried a host ("" down) and no bot's gateways.json lists that service now: the fleet lost it -> fail;
# - nobody tried a host, but other bots have it: not set up for this bot (may be on purpose) -> ok, with the count;
# - hosts were tried and none answered: they were off or unreachable for a person's request -> fail.
# A hole that is filled since (the bot's file lists the service now) turns ok with "set up since". Counts only, no prompts.
NO_HOST_PY = r"""
import glob, json, os, sqlite3, sys, time
DB, ROOT = sys.argv[1], sys.argv[2]
KEY = {"makevideo": "video", "image": "image", "transcode": "transcode", "upscale": "upscale", "enhance": "vidpost", "mosh": "mosh",
       "stt": "stt", "tts": "tts"}
views = {}
for f in glob.glob(f"{ROOT}/stacks/*/gateways/gateways.json"):
    views[f.split("/")[-3]] = f
for f in glob.glob(f"{ROOT}/guests/*/gateways/gateways.json"):
    views["guest-" + f.split("/")[-3]] = f
views["user50"] = f"{ROOT}/gateways-user50/gateways.json"
has = {}
for n, f in views.items():
    try:
        has[n] = {k for k, v in json.load(open(f)).items() if isinstance(v, list) and v}
    except (OSError, ValueError):
        pass
try:
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = db.execute("select stack, gateway, coalesce(down, '') from gw where error = 'no_host' and ts > ?", (time.time() - 86400,)).fetchall()
except sqlite3.Error as e:
    print(f"CHECK gpu_no_host fail telemetry unreadable ({type(e).__name__})"); sys.exit()
seen = {}
for stack, gw, down in rows:
    tried = [t for t in down.split(",") if t and ":" not in t]        # "groq:no_key" is the cloud step, not a GPU host
    seen.setdefault((gw, stack, bool(tried)), 0)
    seen[(gw, stack, bool(tried))] += 1
fails, notes = [], []
for (gw, stack, tried), c in sorted(seen.items()):
    k = KEY.get(gw, gw)
    if tried:
        fails.append(f"{gw}: {c} request(s) of {stack} found no machine answering")
    elif k in has.get(stack, set()):
        notes.append(f"{gw}: {c} of {stack} before it was set up (set up since)")
    elif not any(k in v for v in has.values()):
        fails.append(f"{gw}: {c} request(s) of {stack}, and no bot has a {k} machine any more")
    else:
        notes.append(f"{gw}: {c} of {stack} (not set up for this bot)")
if fails:
    print("CHECK gpu_no_host fail " + "; ".join(fails + notes))
else:
    print("CHECK gpu_no_host ok " + ("; ".join(notes) if notes else "no GPU request without a machine in 24 h"))
"""
DOCKER_HOST_SCRIPT += r'''
python3 -I - ~/.local/state/telemetry.db "$PWD" <<'NHPY'
''' + NO_HOST_PY + r'''NHPY
'''
# Build age: per stack the image its brain runs, its build tag and times, a pending update and whether it is a canary; judged here by
# judge_builds(). Docker times are passed as docker prints them; nothing but stack names, short ids and revs.
# Shared with ops/build_watch.py (the periodic build watch on the always-on machine), which runs it on the Docker host as it is.
STACK_BUILDS_PY = r'''
import json, os, subprocess, time
def sh(*a):
    r = subprocess.run(list(a), capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""
def rev_of(tags):
    try:
        tags = json.loads(tags or "[]")
    except ValueError:
        return None
    return next((t.split(":build-", 1)[1] for t in tags if isinstance(t, str) and t.startswith("aibridge-hermes-agent:build-")), None)
lat_id, _, lat_tags = sh("docker", "image", "inspect", "-f", "{{.Id}}|{{json .RepoTags}}", "aibridge-hermes-agent:latest").partition("|")
print("BUILDLATEST " + json.dumps({"img": lat_id[7:19], "rev": rev_of(lat_tags)}))
for s in json.load(open("ops/wake/stacks.json"))["stacks"]:
    n = s["name"]
    out = sh("docker", "inspect", "-f", "{{.Image}}|{{.Created}}|{{.State.Running}}|{{.State.StartedAt}}", s.get("brain") or f"stack-{n}-hermes")
    if out.count("|") != 3:
        continue
    img, created, running, started = out.split("|")
    built, _, tags = sh("docker", "image", "inspect", "-f", "{{.Created}}|{{json .RepoTags}}", img).partition("|")
    pend = f"ops/wake/{n}.update_pending"
    try:
        failed = bool(json.load(open(f"ops/wake/{n}.state.json")).get("update_alerted"))   # the waker's update FAILED (it alerted once)
    except (OSError, ValueError, AttributeError):
        failed = False
    print("BUILD " + json.dumps({"kind": "stack", "n": n, "img": img[7:19], "latest": lat_id[7:19], "rev": rev_of(tags), "built": built,
                                 "since": created, "running": running == "true", "started": started,
                                 "pending_s": int(time.time() - os.path.getmtime(pend)) if os.path.exists(pend) else None,
                                 "canary": os.path.exists(f"ops/wake/{n}.canary"), "update_failed": failed}))
'''
DOCKER_HOST_SCRIPT += "\npython3 -I - <<'BLDPY'\n" + STACK_BUILDS_PY.lstrip("\n") + "BLDPY\n"
# The Docker host's unlocks (gpu-host/unlocks.py docker_host: zram, governor, memory; read-only, no root), expected values in $UNLOCKS_EXPECT
UNLOCKS_PY = os.path.join(os.path.dirname(os.path.dirname(HERE)), "gpu-host", "unlocks.py")
try:
    DOCKER_HOST_SCRIPT += 'python3 -I - docker_host --expect-json "$UNLOCKS_EXPECT" <<\'UNLPY\'\n' + open(UNLOCKS_PY, encoding="utf-8").read() + "UNLPY\n"
except OSError:
    pass
DOCKER_HOST_SCRIPT += r'''
for n in $(python3 -c 'import json; print(" ".join(s["name"] for s in json.load(open("ops/wake/stacks.json"))["stacks"]))'); do
  if [ "$n" = user50 ]; then p=hermes-config; g=gateways-user50; c=credproxy; else p=stacks/$n/persist; g=stacks/$n/gateways; c=stacks/$n/credproxy; fi
  [ -f "$g/gateways.json" ] && [ -d "$p" ] || continue
  cm=(); [ -f "$c/credproxy.env" ] && cm=(-v "$PWD/$c:/c:ro")
  docker run --rm -i --network none --entrypoint python3 -v "$PWD/$p:/p:ro" -v "$PWD/$g:/g:ro" "${cm[@]}" aibridge-hermes-agent:latest - "$n" <<'HSPY'
''' + HISTORY_SECRETS_PY + r'''HSPY
done
# what is inside each bot (ops/bot_inventory.py): skills against the image's own list, memories, workdir scripts and third-party trees;
# content_guard over the memories and the skills that are not the image's. Counts and file names only, never content.
if [ -f ops/bot_inventory.py ]; then
  invd=$(mktemp -d)
  python3 -c 'import json; [print(s["name"], s.get("brain") or ("aibridge-hermes-agent" if s["name"] == "user50" else "stack-%s-hermes" % s["name"])) for s in json.load(open("ops/wake/stacks.json"))["stacks"]]' |
  while read -r n brain; do
    if [ "$n" = user50 ]; then p=hermes-config; w=user1-workdir; else p=stacks/$n/persist; w=stacks/$n/workdir; fi
    [ -d "$p" ] || continue
    # the skill list of the image the bot's own container runs: a stack still waiting for an update (it was awake during a deploy) has the
    # previous skills, which the newest list would call changed by the bot. Only the list: the detector stays the newest image's
    list=
    img=$(docker inspect -f '{{.Image}}' "$brain" 2>/dev/null) || img=
    if [ -n "$img" ] && docker run --rm --network none --entrypoint cat "$img" /app/image-skills.json < /dev/null > "$invd/$n.list" 2>/dev/null \
        && [ -s "$invd/$n.list" ]; then list=1; fi
    docker run --rm --network none --entrypoint python3 -v "$PWD/$p:/p:ro" -v "$PWD/$w:/w:ro" -v "$PWD/ops/bot_inventory.py:/inv.py:ro" \
      ${list:+-v "$invd/$n.list:/image-skills.json:ro" -e INV_IMAGE_SKILLS=/image-skills.json} \
      aibridge-hermes-agent:latest -I /inv.py "$n" --json < /dev/null > "$invd/$n.json" 2>/dev/null || : > "$invd/$n.json"
  done
  python3 -I ops/bot_inventory.py --aggregate "$invd"; rm -rf "$invd"
fi
'''


# A Local Bot API server keeps its files on a share from the wake-service VM, mounted read-only in the agent at /var/lib/telegram-bot-api; the
# bot's folder in it (named after the bot's token) is drwxr-x--- owned by the server's uid/gid. When the agent runs as uid 10001
# (ops/stack_nonroot.sh) and cannot list it, every inbound voice, photo and document fails with Hermes's misleading "Failed to cache voice:
# Not Found: method not found", and nothing else notices. Per stack with a telegram_api in the wake registry: a throwaway container
# of the agent image runs with the agent's uid and groups (10001 and STACK_SHARED_GID from the stack's .env, as the nonroot override sets
# them; no capabilities, no network) over the stack's data folder read-only and lists every folder in it. The stack's own container is never
# started or entered (stacks sleep). A stack without the nonroot marker runs as root: it reads it by definition. The folder's name IS the bot's
# token: never printed, every line passes through the mask (digits:characters) before it is said, here and again on the way into the table.
TOKEN_SHAPE = r"\d+:[A-Za-z0-9_-]+"


def mask_token(text):
    """Anything shaped like a bot token (<digits>:<characters>) replaced, for every line this check prints."""
    return re.sub(TOKEN_SHAPE, "<masked>", str(text))


TGAPI_READ_PY = r"""
import json, os, re, subprocess
def say(line):
    print(re.sub(r"@SHAPE@", "<masked>", line))
IMG = os.environ.get("TGAPI_IMG", "aibridge-hermes-agent:latest")
# prints "<folders> <not listable>"; only numbers leave the container, never a name
SH = 'D=/var/lib/telegram-bot-api; t=0; b=0; { test -r "$D" && test -x "$D" && ls "$D" >/dev/null 2>&1; } || { echo "0 -1"; exit 0; }; ' \
     'for f in "$D"/*/; do [ -d "$f" ] || continue; t=$((t+1)); { test -r "$f" && test -x "$f" && ls "$f" >/dev/null 2>&1; } || b=$((b+1)); done; echo "$t $b"'
def env_value(path, key):
    try:
        for line in open(path):
            k, sep, v = line.strip().partition("=")
            if sep and k == key:
                return re.sub(r"[^0-9]", "", v)
    except OSError:
        pass
    return ""
for s in json.load(open("ops/wake/stacks.json"))["stacks"]:
    n = s["name"]
    root = "." if n == "user50" else f"stacks/{n}"
    data = f"{root}/telegram-bot-api-data"
    if not (s.get("telegram_api") or (n == "user50" and os.path.isdir(data))):
        continue
    if not os.path.exists(f"{root}/nonroot"):
        say(f"CHECK tgapi_read.{n} ok the agent still runs as root: it reads the Bot API folder by definition"); continue
    if not os.path.isdir(data):
        say(f"CHECK tgapi_read.{n} fail the Bot API data folder is missing on this host"); continue
    gid = env_value(f"{root}/.env", "STACK_SHARED_GID") or "10001"
    groups = "10001" if gid == "10001" else f"10001 and {gid}"
    cmd = ["docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "64",
           "--user", "10001:10001"] + ([] if gid == "10001" else ["--group-add", gid]) + \
          ["-v", os.path.abspath(data) + ":/var/lib/telegram-bot-api:ro", "--entrypoint", "sh", IMG, "-c", SH]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired:
        say(f"CHECK tgapi_read.{n} fail the throwaway container did not finish in 90 s"); continue
    m = re.fullmatch(r"(\d+) (-?\d+)", r.stdout.strip())
    if r.returncode != 0 or not m:
        say(f"CHECK tgapi_read.{n} fail the throwaway container did not run (exit {r.returncode}): the check could not look")
        continue
    total, bad = int(m.group(1)), int(m.group(2))
    if bad < 0:
        say(f"CHECK tgapi_read.{n} fail uid 10001 (groups {groups}) cannot list the Bot API data folder: voice, photos and documents from Telegram fail")
    elif bad:
        say(f"CHECK tgapi_read.{n} fail uid 10001 (groups {groups}) cannot list {bad} of {total} folder(s) in the Bot API data: voice, photos and documents from Telegram fail")
    elif total == 0:
        say(f"CHECK tgapi_read.{n} ok uid 10001 (groups {groups}) lists the Bot API data folder (no bot folder in it yet)")
    else:
        say(f"CHECK tgapi_read.{n} ok uid 10001 (groups {groups}) lists all {total} folder(s) in the Bot API data")
""".replace("@SHAPE@", TOKEN_SHAPE.replace('"', '\\"'))


def check_tgapi_read(conf, p, run=ssh):
    """Runs TGAPI_READ_PY on the Docker host; one `tgapi_read.<stack>` check per stack with a local Bot API. Masks every line again here."""
    rc, out, err = run(conf["AIBRIDGE_HOST"], "cd ~/aibridge || exit 1\npython3 -I - <<'TGPY'\n" + TGAPI_READ_PY + "TGPY\n", timeout=300)
    seen = 0
    for line in out.splitlines():
        m = re.match(r"CHECK (\S+) (ok|fail) ?(.*)$", mask_token(line))
        if m:
            p.add(m.group(1), m.group(2) == "ok", m.group(3))
            seen += 1
    if rc != 0 and not seen:
        p.add("tgapi_read.run", False, "the check did not run on the Docker host (rc " + str(rc) + ")")


# Ways into the Docker host, declared against open (ops/ingress_check.py). The file is sent on stdin, so a pass checks with the repo's
# rules even before deploy_ops copied it; it reads with the ssh user's two read-only sudo lines and never writes there.
INGRESS_PY = os.path.join(HERE, "ingress_check.py")


def ingress_remote(mode):
    return "cd ~/aibridge || exit 1; python3 -I - " + mode, open(INGRESS_PY).read()


def check_ingress(conf, p, run=ssh):
    """Runs ingress_check.py --check on the Docker host: its ingress.* CHECK lines, each through mask_token (nothing else is taken)."""
    remote, src = ingress_remote("--check")
    rc, out, err = run(conf["AIBRIDGE_HOST"], remote, timeout=120, stdin=src)
    seen = 0
    for line in out.splitlines():
        m = re.match(r"CHECK (ingress\.\S+) (ok|fail) ?(.*)$", mask_token(line))
        if m:
            p.add(m.group(1), m.group(2) == "ok", m.group(3))
            seen += 1
    if not seen:
        p.add("ingress.run", False, f"the check did not run on the Docker host (rc {rc})" + (f": {mask_token(err.strip())[-80:]}" if err.strip() else ""))


def ingress_print_current(conf, run=ssh):
    """--ingress-print-current: the starter declared file, printed here; nothing is written on the host."""
    if not conf.get("AIBRIDGE_HOST"):
        print("AIBRIDGE_HOST is not set (environment or BUILD_DIR/after_batch.env)", file=sys.stderr)
        return 2
    remote, src = ingress_remote("--print-current")
    rc, out, err = run(conf["AIBRIDGE_HOST"], remote, timeout=120, stdin=src)
    sys.stdout.write(out)
    if err.strip():
        sys.stderr.write(err)
    return 0 if rc == 0 else 1


# Shared with ops/build_watch.py (a place's rows, when the GPU host pushes them to the always-on machine).
PLACE_BUILDS_PY = r'''
import json, subprocess
def sh(*a):
    r = subprocess.run(list(a), capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""
# the tag from .Config.Image: `docker ps` prints the bare image id instead once the tag moved to a newer build (the very case looked for)
for name in sh("docker", "ps", "-a", "--format", "{{.Names}}").splitlines():
    if not name.endswith("doc"):
        continue
    out = sh("docker", "inspect", "-f", "{{.Image}}|{{.Created}}|{{.State.Running}}|{{.State.StartedAt}}|{{.Config.Image}}", name)
    if out.count("|") != 4:
        continue
    img, created, running, started, tag = out.split("|")
    if not tag.startswith("bridgeai-place"):
        continue
    cur, _, tag_built = sh("docker", "image", "inspect", "-f", "{{.Id}}|{{.Created}}", tag).partition("|")
    print("BUILD " + json.dumps({"kind": "place", "n": name[:-3], "img": img[7:19], "tag": tag, "current": (cur == img) if cur else None,
                                 "built": sh("docker", "image", "inspect", "-f", "{{.Created}}", img), "since": created,
                                 "running": running == "true", "started": started, "tag_built": tag_built if cur else ""}))
'''
GPU_SCRIPT = r'''
st=$(systemctl --user is-active bridgeai-gate 2>/dev/null); [ "$st" = active ] && echo "CHECK gate ok active" || echo "CHECK gate fail $st"
f=$(systemctl --failed --plain --no-legend 2>/dev/null | awk '{print $1}' | tr '\n' ' '); [ -z "$f" ] && echo "CHECK system_units ok none failed" || echo "CHECK system_units fail $f"
f=$(systemctl --user --failed --plain --no-legend 2>/dev/null | awk '{print $1}' | tr '\n' ' '); [ -z "$f" ] && echo "CHECK user_units ok none failed" || echo "CHECK user_units fail $f"
u=$(df --output=pcent / | tail -1 | tr -dc 0-9); [ "$u" -lt 80 ] && echo "CHECK root_disk ok ${u}% used" || echo "CHECK root_disk fail ${u}% used (keep under 80)"
systemctl is-active gpu-host-sleep.timer >/dev/null 2>&1 && echo "CHECK sleep_timer ok active" || echo "CHECK sleep_timer fail not active"
nvidia-smi --query-gpu=name --format=csv,noheader >/dev/null 2>&1 && echo "CHECK gpu ok $(nvidia-smi --query-gpu=power.draw,temperature.gpu --format=csv,noheader | tr -d ' ')" || echo "CHECK gpu fail nvidia-smi"
# build age: per desktop place, the image its container runs and whether its tag (rebuilt on this host) still names it
python3 -I - <<'BLDPY'
''' + PLACE_BUILDS_PY.lstrip("\n") + r'''BLDPY
'''

PLACE_SCRIPT = r'''
P="$1"; PORT="$2"; DIR="$3"
# the checking helper (gpu-host/sudo/bridgeai_place_token.py, its own sudoers line); the plain cat only until it is installed
T=$(sudo -n /usr/local/sbin/bridgeai-place-token "$P" 2>/dev/null) || T=$(sudo -n cat "$DIR/$P/.gate.token" 2>/dev/null) \
  || { echo "CHECK place_token fail no token readable (install bridgeai-place-token and its sudoers line)"; exit 0; }
g() { curl -s -m90 -X "$1" -H "Authorization: Bearer $T" "http://127.0.0.1:$PORT$2"; }
before=$(g GET /place/state | python3 -c 'import json,sys; print(json.load(sys.stdin).get("state","?"))' 2>/dev/null)
if [ "$before" = running ]; then echo "CHECK open ok already open (in use: not touched)"; exit 0; fi
t0=$(date +%s%N); s=$(g POST /place/start)
echo "$s" | grep -q '"running": true' || { echo "CHECK open fail start answered: $(echo "$s" | head -c 120)"; exit 0; }
url=$(echo "$s" | python3 -c 'import json,sys; print(json.load(sys.stdin)["urls"]["https"])')
for i in $(seq 1 60); do c=$(curl -sk -m3 -o /dev/null -w '%{http_code}' "$url/"); [ "$c" != 000 ] && break; sleep 1; done
t1=$(( ($(date +%s%N)-t0)/1000000 ))
case "$c" in 200|401) echo "CHECK open ok desktop answers $c after ${t1} ms";; *) echo "CHECK open fail desktop answered $c after ${t1} ms";; esac
sleep 5; r=$(docker inspect -f '{{.RestartCount}} {{.State.Running}}' "${P}doc" 2>/dev/null)
[ "${r%% *}" = 0 ] && echo "CHECK steady ok no restart" || echo "CHECK steady fail $r"
t0=$(date +%s%N); s=$(g POST /place/stop); t2=$(( ($(date +%s%N)-t0)/1000000 ))
echo "$s" | grep -q '"running": false' && echo "CHECK close ok in ${t2} ms" || echo "CHECK close fail: $(echo "$s" | head -c 120)"
'''


DEPLOY_SCRIPT = r'''
SINCE="$1"; shift
cd ~/aibridge || exit 0
python3 - "$SINCE" "$@" <<'PY'
import json, os, subprocess, sys, time
since = int(sys.argv[1]); rec, awake = [], []
for a in sys.argv[2:]:
    (rec if a.startswith("ok:") else awake).append(a.split(":", 1)[1])
brains = {s["name"]: s.get("brain") or f"stack-{s['name']}-hermes" for s in json.load(open("ops/wake/stacks.json"))["stacks"]}
running = set(subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True).stdout.split())
log = subprocess.run(["journalctl", "--user", "-u", "aibridge-waker.service", "--since", f"@{since}", "--no-pager", "-o", "cat"],
                     capture_output=True, text=True).stdout.splitlines()
# The waker puts a recreated, unused brain back to sleep within a tick or two of its recreate (sleep_after_recreate): right after a deploy
# the last stacks are still up for that reason. Wait up to 3 minutes for them before calling one "still up" (checked at once, they are
# false NEW failures: asleep a minute later).
t_end = time.time() + 180
while time.time() < t_end:
    up = [n for n in rec if brains.get(n) in running and not any(f"[{n}]" in l and (" wake" in l or "woken" in l) for l in log)]
    if not up:
        break
    time.sleep(10)
    running = set(subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True).stdout.split())
log = subprocess.run(["journalctl", "--user", "-u", "aibridge-waker.service", "--since", f"@{since}", "--no-pager", "-o", "cat"],
                     capture_output=True, text=True).stdout.splitlines()
mins = (time.time() - since) / 60
for n in rec:
    mine = [l for l in log if f"[{n}]" in l]
    woke = [l for l in mine if " wake" in l or "woken" in l]
    if brains.get(n) not in running:
        print(f"CHECK deploy.asleep.{n} ok asleep again" + (" (woken since and back to sleep)" if woke else ""))
    elif woke:
        print(f"CHECK deploy.asleep.{n} ok up: woken since the deploy ({woke[-1].split('] ', 1)[-1][:60]})")
    else:
        print(f"CHECK deploy.asleep.{n} fail still up {mins:.0f} min after its recreate and nobody woke it")
for n in awake:
    mine = [l for l in log if f"[{n}]" in l]
    pend = os.path.exists(f"ops/wake/{n}.update_pending")
    if any("update applied" in l for l in mine):
        print(f"CHECK deploy.update.{n} ok update applied")
    elif any("update" in l and "fail" in l.lower() for l in mine):
        print(f"CHECK deploy.update.{n} fail the update failed (waker log)")
    elif pend and mins > 6 * 60:
        print(f"CHECK deploy.update.{n} fail still pending {mins / 60:.1f} h after the deploy")
    else:
        print(f"CHECK deploy.update.{n} ok " + ("pending (applied when the stack is idle)" if pend else "no update needed"))
PY
'''


RC_INCOMPLETE = 3       # exit code of a pass that lost a host (header)
BUILD_MAX_AGE_D = 7     # a running build older than this: alert
BEHIND_H = 6            # behind the newest build longer than this: alert (the same limit as deploy.update's "still pending")
REVIEW_H = 24           # behind and in use the whole time this long: one review with a proposal, not more waiting
AGE_UNIT = {"stack": "stacks", "place": "places"}    # the build-age alert's unit: one per kind (see judge_builds)
QUIET = {"build-age": 24 * 3600, "build-behind": 6 * 3600, "build-review": 7 * 86400}


def docker_time(v):
    """Epoch of a docker timestamp (2026-11-29T22:19:07.123456789Z or with an offset), or None (also for docker's zero time)."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)?", (v or "").strip())
    if not m or m.group(1).startswith("0001-"):
        return None
    try:
        return datetime.datetime.fromisoformat(m.group(1) + ("+00:00" if m.group(2) in (None, "Z") else m.group(2))).timestamp()
    except ValueError:
        return None


def build_rows(out):
    """The BUILD lines of a remote pass as dicts (times as epochs), and the BUILDLATEST one as (short id, rev)."""
    rows, latest = [], (None, None)
    for line in out.splitlines():
        tag, _, body = line.partition(" ")
        if tag not in ("BUILD", "BUILDLATEST"):
            continue
        try:
            d = json.loads(body)
        except ValueError:
            continue
        if tag == "BUILDLATEST":
            latest = (d.get("img") or None, d.get("rev"))
            continue
        for k in ("built", "since", "started", "tag_built"):
            d[k] = docker_time(d.get(k))
        rows.append(d)
    return rows, latest


def when(t):
    return time.strftime("%d/%m %H:%M", time.localtime(t)) if t else "?"


def span(s):
    return f"{s / 86400:.0f} d" if s >= 2 * 86400 else f"{s / 3600:.0f} h"


def judge_builds(rows, now, deployed=None, deployed_at=None, commit_time=None, units=None):
    """Build age of every stack and place: ([(check, ok, detail)], [(alert key, text, quiet)]); a place's key is place-<name>. Pure.
    Age: the commit date of the build's rev when git knows it, else when the image was built. Behind: a stack whose rev differs from the
    newest deployed build (BUILD_DIR/out/DEPLOYED; by image id against latest when the tag is gone), a place whose tag names a newer image;
    a canary is pinned on purpose and never behind. A unit behind for REVIEW_H while in use the whole time (a stack whose pending update
    waits for an idle moment that never comes, a desktop that never closes) gets one review with a proposal instead of the behind alert.
    units: a list that gets one dict per unit with the same numbers (unit, kind, id, age_days, behind, behind_h) for build_zbx_items."""
    checks, alerts, olds = [], [], {}
    for r in rows:
        n, kind = r["n"], r.get("kind", "stack")
        uid = n if kind == "stack" else f"place-{n}"     # a place may carry its person's stack name (user50 and user50doc)
        t_build = (commit_time(r["rev"]) if commit_time and r.get("rev") else None) or r.get("built")
        age = now - t_build if t_build else None
        what = (f"build-{r['rev']}" if r.get("rev") else f"image {r.get('img') or '?'}") + (f" built {when(t_build)} ({span(age)} old)" if age is not None else "")
        what += f", on it since {when(r.get('since'))}" if r.get("since") else ""
        if kind == "stack":
            ahead = bool(commit_time and deployed and r.get("rev") and r["rev"] != deployed and (commit_time(r["rev"]) or 0)
                         > (commit_time(deployed) or float("inf")))     # a guest left on a newer build by a failed deploy is not behind
            if r.get("canary") or ahead:
                behind = False
            elif deployed and r.get("rev"):
                behind = r["rev"] != deployed
            else:
                behind = bool(r.get("latest") and r.get("img") and r["img"] != r["latest"])
            t0 = deployed_at or (now - r["pending_s"] if r.get("pending_s") is not None else None)
            # an update the waker tried and FAILED is not "in use the whole time": the waker alerted that failure itself
            in_use = bool(r.get("running") and not r.get("update_failed") and r.get("pending_s") is not None and r["pending_s"] >= REVIEW_H * 3600)
            newest = f"build-{deployed}" if deployed else "the newest image"
        else:
            behind = r.get("current") is False
            t0 = r.get("tag_built")
            in_use = bool(r.get("running") and r.get("started") and now - r["started"] >= REVIEW_H * 3600)
            newest = f"a newer {r.get('tag') or 'image'}"
        behind_s = now - t0 if behind and t0 else None
        review = bool(behind and in_use and behind_s is not None and behind_s >= REVIEW_H * 3600)
        old = age is not None and age > BUILD_MAX_AGE_D * 86400
        late = bool(behind and behind_s is not None and behind_s > BEHIND_H * 3600)
        label = f"{'stack' if kind == 'stack' else 'desktop place'} {n}"
        if units is not None:
            units.append(build_unit(uid, kind, r, age, behind, behind_s))
        if review:
            fix = (f"3. recreate it the next time it sleeps (ops/recreate_hermes.sh {n})" if kind == "stack"
                   else f"3. recreate it once it is closed (on the GPU host: sudo bridgeai-place recreate {n})")
            alerts.append((f"build-review:{uid}", f"🔁 Review: the {label} runs {what}, {span(behind_s)} behind {newest}, and it has been in use the "
                           f"whole time, so the update that waits for an idle moment never lands. Proposal, pick one:\n1. tell the person and ask "
                           f"for a short pause\n2. a scheduled window (tonight)\n{fix}\nNothing is done on its own.", QUIET["build-review"]))
        elif late:
            how = "the waker applies it when the stack is idle" if kind == "stack" else f"recreate it while it is closed (sudo bridgeai-place recreate {n})"
            alerts.append((f"build-behind:{uid}", f"⏳ The {label} runs {what}, {span(behind_s)} behind {newest}; {how}.", QUIET["build-behind"]))
        if old:
            olds.setdefault(kind, []).append(f"{n}: {what}")
        bad = old or review or (late and kind == "place")       # a stack behind is already stack.<n> / deploy.update.<n>
        why = [x for x, on in (("older than 7 days", old), ("in use the whole time: review", review), ("behind " + newest, behind)) if on]
        checks.append((("docker_host" if kind == "stack" else "gpu") + f".build.{n}", not bad, what + (" · " + ", ".join(why) if why else "")))
    # Age: ONE alert per kind, not one per unit. When nothing new was built for a week every unit is old at once (all on the newest build, or
    # asleep on it): 13 messages a day would say one thing, "rebuild", and that is done once for all of them.
    for kind, lst in olds.items():
        what = "stacks" if kind == "stack" else "desktop places"
        alerts.append((f"build-age:{AGE_UNIT[kind]}", f"🕰️ {len(lst)} {what} run a build older than {BUILD_MAX_AGE_D} days (a new build and deploy "
                       f"updates them):\n" + "\n".join(lst[:20]), QUIET["build-age"]))
    return checks, alerts


NOTIFY_PY = r"""
import json, os, sys
sys.path.insert(0, os.path.expanduser("~/aibridge/ops/lib"))
import notify
d = json.load(sys.stdin)
keep = set()
for key, text, quiet in d["alerts"]:
    notify.alert(key, text, quiet=quiet)
    keep.add(key)
for k in notify.active("build-"):
    if k not in keep and k.split(":", 1)[1] in d["checked"]:
        if k.split(":", 1)[0] in d.get("handed", ()):
            notify.resolve(k, "Now followed in Zabbix (problem 'Build ... older than 7 days', the ops hook sends it): " + k)
        else:
            notify.resolve(k)
"""


def send_build_alerts(conf, alerts, checked, run=None, handed=()):
    """The build alerts through the ops bot's notify on the Docker host (its dedupe and quiet times; resolved when a unit checked this pass
    is fine again). Units not checked (a host asleep) keep their alerts. handed: alert kinds Zabbix took this pass (zabbix_owned): an open
    one is closed saying so. Returns True when sent."""
    if not conf.get("AIBRIDGE_HOST") or not checked:
        return False
    body = json.dumps({"alerts": alerts, "checked": sorted(checked), "handed": sorted(handed)})
    rc, out, err = (run or ssh)(conf["AIBRIDGE_HOST"], "python3 -I -c " + shlex.quote(NOTIFY_PY), timeout=60, stdin=body)
    return rc == 0


def for_watch(alerts, checked):
    """BUILD_ALERTS=watch: the always-on build watch (ops/build_watch.py) owns the stacks' alerts, so this pass keeps only the places'
    alerts and units (a stack unit left in `checked` would resolve, on the Docker host, an alert the watch keeps open elsewhere)."""
    place = lambda unit: unit.startswith("place-") or unit == AGE_UNIT["place"]
    return [a for a in alerts if place(a[0].split(":", 1)[1])], {u for u in checked if place(u)}


def units_for_watch(units):
    """BUILD_ALERTS=watch: the places' Zabbix numbers only (build_unit dicts); the watch pushes the stacks', so each unit has one source
    (two would flap the High: commit date here, image build time there) and a watch without Zabbix never doubles a stack's age alert."""
    return [u for u in units if u.get("kind") == "place"]


# ---- build age in Zabbix (template "bridgeai builds", ops/zabbix/template_bridgeai_builds.yaml; provision.py builds-host)
# One owner per alert: build-age is Zabbix's (High per unit, through the existing hook action) whenever Zabbix took this pass's values;
# when Zabbix is not configured or refused them, after_batch's own notify sends it as before (the fallback). build-behind and
# build-review stay after_batch's: the Zabbix "behind" trigger is Warning, which no action delivers (dashboard only, yellow).
KEYS += ("BUILDS_ZBX_SERVER", "BUILDS_ZBX_PORT", "BUILDS_ZBX_HOST", "ZBX_SERVER", "ZBX_PORT", "ZBX_SENDER", "ZBX_SENDER_ARGS")
ZBX_OWNS = ("build-age",)


def build_unit(uid, kind, r, age, behind, behind_s):
    """One unit's numbers for Zabbix, from judge_builds: age in days (None when unknown), behind 0/1, hours behind (None when behind for
    an unknown time), the build text (build-<rev> or image <id>)."""
    return {"unit": uid, "kind": kind, "id": f"build-{r['rev']}" if r.get("rev") else f"image {r.get('img') or '?'}",
            "age_days": round(age / 86400, 2) if age is not None else None, "behind": int(bool(behind)),
            "behind_h": round(behind_s / 3600, 2) if behind_s is not None else (0.0 if not behind else None)}


def build_zbx_items(host, units):
    """(host, key, value) of one push: the discovery first ({#UNIT}, {#KIND}), then per unit id, behind, and age and hours behind when
    known. Unit names only (stack names, place-<name>), never anything else."""
    items = [(host, "bridgeai.build.discovery", json.dumps([{"{#UNIT}": u["unit"], "{#KIND}": u["kind"]} for u in units]))]
    for u in units:
        items += [(host, f"bridgeai.build.id[{u['unit']}]", u["id"]), (host, f"bridgeai.build.behind[{u['unit']}]", u["behind"])]
        items += [(host, f"bridgeai.build.{k}[{u['unit']}]", u[k]) for k in ("age_days", "behind_h") if u[k] is not None]
    return items


def send_build_zabbix(conf, units, push=None):
    """Push the units checked this pass to Zabbix (trapper, ops/provider_uptime.py's push: built-in protocol, or ZBX_SENDER for PSK).
    Off (None) without BUILDS_ZBX_HOST and a server (BUILDS_ZBX_SERVER, else ZBX_SERVER); else (True, text) when Zabbix took every value,
    (False, why) otherwise. Never raises, never wakes anything (it only talks to the Zabbix server)."""
    server, host = conf.get("BUILDS_ZBX_SERVER") or conf.get("ZBX_SERVER", ""), conf.get("BUILDS_ZBX_HOST", "")
    if not server or not host or not units:
        return None
    zc = {"ZBX_SERVER": server, "ZBX_PORT": conf.get("BUILDS_ZBX_PORT") or conf.get("ZBX_PORT") or "10051",
          "ZBX_SENDER": conf.get("ZBX_SENDER", ""), "ZBX_SENDER_ARGS": conf.get("ZBX_SENDER_ARGS", "")}
    try:
        if push is None:
            spec = importlib.util.spec_from_file_location("provider_uptime", os.path.join(HERE, "provider_uptime.py"))
            pu = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(pu)
            push = pu.push
        return push(build_zbx_items(host, units), zc)
    except Exception as e:      # noqa: BLE001 (a Zabbix that is down or a broken import never stops the pass: the fallback sends)
        return False, f"{type(e).__name__}: {str(e)[:100]}"


def zabbix_owned(alerts, zbx):
    """(alerts for notify, kinds handed to Zabbix): the ZBX_OWNS kinds leave notify only when Zabbix took this pass's values."""
    if not (zbx and zbx[0]):
        return alerts, ()
    return [a for a in alerts if a[0].split(":", 1)[0] not in ZBX_OWNS], ZBX_OWNS


def commit_time_of(rev, cache={}):
    """Commit time of a rev in this repository (git), or None."""
    if rev not in cache:
        try:
            r = subprocess.run(["git", "-C", HERE, "show", "-s", "--format=%ct", rev], capture_output=True, text=True, timeout=10)
            cache[rev] = int(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip().isdigit() else None
        except (OSError, subprocess.SubprocessError):
            cache[rev] = None
    return cache[rev]


def deployed_rev(path=None):
    try:
        return open(path or os.path.join(BUILD_DIR, "out", "DEPLOYED")).read().strip() or None
    except OSError:
        return None


def last_deploy(path=None):
    """(end epoch, ["ok:stack" | "awake:stack"]) of the newest deploy in deploys.log that recreated stacks, or None. Pure apart from the read."""
    path = path or os.path.join(BUILD_DIR, "out", "deploys.log")
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        return None
    last_id, stacks, end = None, [], None
    for line in lines:
        m = re.search(r" id=(\S+) .*name=recreate .*stack=(\S+) result=(\w+)", line)
        if m:
            if m.group(1) != last_id:
                last_id, stacks = m.group(1), []
            if m.group(3) in ("ok", "awake"):
                stacks.append(f"{m.group(3)}:{m.group(2)}")
        m2 = re.search(r" id=(\S+) .*name=total ", line)
        if m2 and m2.group(1) == last_id:
            try:
                end = int(datetime.datetime.fromisoformat(line.split()[0]).timestamp())
            except ValueError:
                end = None
    return (end, stacks) if last_id and end and stacks else None


STAGE_EXPECT = os.path.join(HERE, "stage_expect.json")


def pipeline_stage(path=None):
    """The pipeline row of ops/stage_expect.json (E per phase, slack, how many deploys in a row), or None."""
    try:
        with open(path or STAGE_EXPECT, encoding="utf-8") as f:
            rows = json.load(f).get("stages") or []
    except (OSError, ValueError, AttributeError):
        return None
    return next((r for r in rows if isinstance(r, dict) and r.get("id") == "pipeline"), None)


def phase_values(dep, uncached_over, skip=()):
    """{phase key: seconds} of one deploy. A build longer than uncached_over is "build_uncached" (its own E); a phase per stack (recreate,
    health, stop) is the median of that deploy's stacks, a recreate only when it was done (result ok); SKIP: phases left out."""
    out, per = {}, {}
    for ph in dep.get("phases") or []:
        try:
            secs = float(ph.get("secs"))
        except (TypeError, ValueError):
            continue
        name = ph.get("name")
        if not name or name in skip:
            continue
        if ph.get("stack"):
            if name != "recreate" or ph.get("result") == "ok":
                per.setdefault(name, []).append(secs)
            continue
        if name == "build" and secs > uncached_over:
            name = "build_uncached"
        out[name] = secs
    for name, v in per.items():
        out[name] = sorted(v)[len(v) // 2]
    return out


def pipeline_phase_checks(deps, row):
    """[(check name, ok, detail)] per pipeline phase: slow when each of the last `consecutive` deploys that ran it took more than
    max(1.5 E, E + a). E is the documented one (e_by), else the median of the earlier deploys (learned; no check until learn_min of them).
    The wait for the machines to sleep (closing.py) happens after the deploy's total and is never a phase."""
    if not row:
        return []
    k, a, learn_min = int(row.get("consecutive", 2)), float(row.get("a", 60)), int(row.get("learn_min", 3))
    e_by, over = row.get("e_by") or {}, float(row.get("uncached_over_s", 120))
    series = {}
    for dep in deps:
        for name, secs in phase_values(dep, over, set(row.get("skip") or ())).items():
            series.setdefault(name, []).append(secs)
    out = []
    for name, vals in sorted(series.items()):
        if len(vals) < k:
            continue
        last, earlier = vals[-k:], vals[:-k]
        if name in e_by:
            e = float(e_by[name])
        elif len(earlier) >= learn_min:
            e = sorted(earlier)[len(earlier) // 2]
        else:
            continue
        limit = max(1.5 * e, e + a)
        slow = all(v > limit for v in last)
        detail = f"last {k}: " + ", ".join(f"{v:.0f} s" for v in last) + f"; expected {e:.0f} s ({'documented' if name in e_by else 'learned'}), " \
                 f"slow over {limit:.0f} s"
        out.append((f"slow.pipeline.{name}", not slow, detail))
    return out


def check_pipeline_phases(p, path=None, row=None):
    path = path or os.path.join(BUILD_DIR, "out", "deploys.log")
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return
    spec = importlib.util.spec_from_file_location("deploy_log", os.path.join(HERE, "deploy_log.py"))
    dl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dl)
    deps = [d for d in dl.parse_log(text) if d.get("format") in ("phased", "classic") and d.get("phases")]
    for name, ok, detail in pipeline_phase_checks(deps, row or pipeline_stage()):
        p.add(name, ok, detail)


def check_registry(conf, p):
    if not conf.get("REGISTRY"):
        return
    ctx = ssl.create_default_context(cafile=conf["REGISTRY_CA"]) if os.path.exists(conf["REGISTRY_CA"]) else None
    if ctx:
        ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    code, _ = http(f"https://{conf['REGISTRY']}/v2/", ctx=ctx)
    p.add("registry", code in (200, 401), f"/v2/ answered {code}")


GUIDE_PATHS = ("docs/GUIA_SITIOS.md", "docs/referencia-ia")


def check_design(conf, p, skill=None, vendored=None):
    """The bots' design guide is derived from the sites guide and the frontend-design plugin: say when either moved on."""
    skill = skill or os.path.join(HERE, "..", "SKILL_design_guide.md")
    vendored = vendored or os.path.join(HERE, "..", "skills_vendor", "frontend-design", "SKILL.md")
    tools = os.path.expanduser(conf.get("DESIGN_TOOLS_DIR", ""))
    if tools:
        m = re.search(r"guia-sitios@([0-9a-f]{7,40})", open(skill).read())
        subprocess.run(["git", "-C", tools, "fetch", "-q"], capture_output=True, timeout=60)
        r = subprocess.run(["git", "-C", tools, "log", "--format=%h", f"{m.group(1)}..origin/HEAD", "--", *GUIDE_PATHS] if m else ["false"],
                           capture_output=True, text=True)
        n = len(r.stdout.split())
        p.add("design_guide.sites", m and r.returncode == 0 and n == 0,
              f"guia-sitios@{m.group(1)} is current" if m and r.returncode == 0 and not n else
              f"the sites guide changed {n} time(s) since guia-sitios@{m.group(1)}: derive SKILL_design_guide.md again" if m and r.returncode == 0 else
              "no guia-sitios@SHA in SKILL_design_guide.md, or it is not in the guide repo")
    root = os.path.expanduser(conf.get("FRONTEND_DESIGN_DIR", "~/.claude/plugins/cache/claude-plugins-official/frontend-design"))
    if os.path.isdir(root):
        vers = sorted((v for v in os.listdir(root) if os.path.isfile(os.path.join(root, v, "skills", "frontend-design", "SKILL.md"))),
                      key=lambda v: [int(x) if x.isdigit() else x for x in re.split(r"[.-]", v)])
        if vers:
            same = open(os.path.join(root, vers[-1], "skills", "frontend-design", "SKILL.md"), "rb").read() == open(vendored, "rb").read()
            p.add("design_guide.plugin", same, f"frontend-design {vers[-1]} " + ("is what the image ships" if same else
                  "differs from skills_vendor/frontend-design: copy it in (SOURCE.md)"))


DOOR_PY = os.path.join(HERE, "..", "..", "gpu-host", "door", "door.py")


def check_door(conf, p, door_py=None, run=subprocess.run, fetch=None):
    """The published door is this repo's, checked two ways (OBSERVABILITY 7.3): 1. the program installed on the door machine has the same
    sha256 as gpu-host/door/door.py; 2. the live login page, read with no cache, carries the same design mark (DESIGN_MARK)."""
    door_py = door_py or DOOR_PY
    try:
        src = open(door_py, "rb").read()
    except OSError:
        return
    import hashlib
    want = hashlib.sha256(src).hexdigest()
    if conf.get("DOOR_SSH"):
        r = run(["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", conf["DOOR_SSH"], "sha256sum /usr/local/sbin/bridgeai-door"],
                capture_output=True, text=True, timeout=30)
        got = (r.stdout.split() or [""])[0]
        p.add("door.code", got == want, "the installed door is the repo's" if got == want else
              f"installed {got[:12] or 'unreadable'}, repo {want[:12]}: publish it (gpu-host/door/publish-door.sh)")
    m = re.search(rb"DESIGN_MARK = '(<meta [^']+>)'", src)
    if conf.get("DOOR_URL") and m:
        mark = m.group(1).decode()
        url = conf["DOOR_URL"].rstrip("/") + f"/_door/login?nc={int(time.time())}"
        if fetch is None:
            try:
                req = urllib.request.Request(url, headers={"Cache-Control": "no-cache", "Pragma": "no-cache"})
                body = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "replace")
            except Exception as exc:
                body = None
                p.add("door.mark", False, f"the live door did not answer ({type(exc).__name__})")
        else:
            body = fetch(url)
        if body is not None:
            live = re.search(r'<meta name="design-guide"[^>]*>', body)
            p.add("door.mark", bool(live) and live.group(0) == mark,
                  "the live page carries the repo's design mark" if live and live.group(0) == mark else
                  f"live mark {live.group(0)[:80] if live else 'missing'}: the page served is not the repo's")


def prompt_budget_lines():
    """The prompt budget in short (ops/prompt_budget.py, offline from the repo): WARN lines first (the SOUL closer than 1500 chars to its
    budget, a model whose fixed prompt is over a third of its window), then one line with the margin and the tightest model. Printed
    only, never a check: an early warning must not count as a failure of the batch."""
    try:
        spec = importlib.util.spec_from_file_location("prompt_budget", os.path.join(HERE, "prompt_budget.py"))
        pb = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pb)
        return pb.summary_lines()
    except Exception as exc:   # a report, not a check: say why and go on
        return [f"prompt budget: not computed ({type(exc).__name__}: {str(exc)[:80]})"]


def docker_host_asleep(conf, fetch=None):
    """True only when the wake service says the Docker host is asleep (DOCKER_HOST_MACHINE, default hv4). No WAKE_URL, no answer, or
    awake: False, so a host that should answer and does not is still a failure, and a host asleep by design is not one."""
    if not conf.get("WAKE_URL"):
        return False
    code, body = (fetch or http)(conf["WAKE_URL"].rstrip("/") + "/estado")
    try:
        m = json.loads(body).get(conf.get("DOCKER_HOST_MACHINE") or os.environ.get("DOCKER_HOST_MACHINE") or "hv4")
    except (ValueError, AttributeError, TypeError):
        return False
    return code == 200 and isinstance(m, dict) and m.get("despierta") is False


def gpu_awake(conf):
    return subprocess.run(["ping", "-c1", "-W1", conf["GPU_ADDR"]], capture_output=True).returncode == 0


# What the bots are offered but cannot get: each gateway service a host offers in the master, to which bots,
# against what that host really has. A gated host starts a service's container on demand, so the container has to exist there; a host
# without a gate (e.g. a desktop PC) starts nothing, so its port has to answer. A service can be offered to bots with no container
# anywhere, and only a person's request would show it (gpu_no_host reports after the fact). Counts only, no tokens.
SVC_CONTAINER = {"transcode": "transcoder", "upscale": "upscaler", "stt": "stt", "tts": "tts", "llm": "llm", "image": "imggen",
                 "video": "vidgen", "vidpost": "vidpost", "mosh": "mosher"}
OFFERED_PY = r"""
import json, os
d = json.load(open(os.path.expanduser("~/aibridge/ops/gateways.json")))
hosts = {h: {"addr": e.get("addr"), "gated": bool(e.get("gate_token")), "svc": {k: v for k, v in e.items() if isinstance(v, int) and not isinstance(v, bool)}}
         for h, e in d.get("hosts", {}).items() if isinstance(e, dict)}
stacks = {n: {"gpu": e.get("gpu") or [], "voice": e.get("voice") or [], "gpu_only": e.get("gpu_only") or {}}
          for n, e in d.get("stacks", {}).items() if isinstance(e, dict)}
print(json.dumps({"hosts": hosts, "stacks": stacks}))
"""


def offered_gaps(master, have):
    """[(host, service, [bots], state)] for every service a host offers to at least one bot. have[host] is the set of container names
    on a gated host, a {service: bool} of answering ports on a host without a gate, or None when it was not looked at (asleep)."""
    out = []
    for h, e in sorted(master.get("hosts", {}).items()):
        for svc, cont in SVC_CONTAINER.items():
            if svc not in e.get("svc", {}):
                continue
            bots = []
            for n, st in sorted(master.get("stacks", {}).items()):
                only = st.get("gpu_only", {}).get(h)
                if h in st.get("gpu", []) and (not isinstance(only, list) or svc in only):
                    bots.append(n)
                elif h in st.get("voice", []) and svc in ("stt", "tts"):
                    bots.append(n)
            if not bots:
                continue
            got = have.get(h)
            state = "unknown" if got is None else ("ok" if (cont in got if isinstance(got, set) else got.get(svc)) else "missing")
            out.append((h, svc, bots, state))
    return out


def uncovered(gaps):
    """{service: [bots]} for the bots that have a service in their list and no host serving it (missing everywhere; a host not looked at
    counts as serving: never a failure from a sleeping host)."""
    served, wanted = {}, {}
    for h, svc, bots, state in gaps:
        for b in bots:
            wanted.setdefault((svc, b), True)
            if state in ("ok", "unknown"):
                served[(svc, b)] = True
    out = {}
    for (svc, b) in sorted(wanted):
        if (svc, b) not in served:
            out.setdefault(svc, []).append(b)
    return out


def check_offered(conf, p, gpu_awake_now):
    if not conf.get("AIBRIDGE_HOST"):
        return
    rc, out, err = ssh(conf["AIBRIDGE_HOST"], "python3 -I -", timeout=30, stdin=OFFERED_PY)
    try:
        master = json.loads(out)
    except ValueError:
        p.add("offered.read", False, (err or out).strip()[-120:]); return
    gh, alias = conf.get("GPU_HOST"), conf.get("GPU_SSH_ALIAS")
    gpu_addr = conf.get("GPU_ADDR") or (gh.split("@")[-1] if gh else "")
    have = {}
    for h, e in master["hosts"].items():
        if not any(k in SVC_CONTAINER for k in e["svc"]):
            continue
        if e["gated"]:
            if e["addr"] == gpu_addr and gpu_awake_now:
                names = ssh(gh, "docker ps -a --format '{{.Names}}'", alias, timeout=20)[1].split()
                have[h] = set(names)
            else:
                have[h] = None                                  # asleep or not our GPU host: never woken for this
        else:
            have[h] = {}
            for svc, port in e["svc"].items():
                if svc in SVC_CONTAINER:
                    try:
                        socket.create_connection((e["addr"], port), timeout=2).close(); have[h][svc] = True
                    except OSError:
                        have[h][svc] = False
    gaps = offered_gaps(master, have)
    for svc, bots in uncovered(gaps).items():
        p.add(f"offered.{svc}", False, f"{len(bots)} bot(s) have it in their list and no machine serves it: {', '.join(bots)}")
    by_host = {}
    for h, svc, bots, state in gaps:
        by_host.setdefault(h, []).append((svc, bots, state))
    for h, rows in sorted(by_host.items()):
        miss = [svc for svc, bots, st in rows if st == "missing"]
        if all(st == "unknown" for _, _, st in rows):
            print(f"      offered.{h}: asleep, not checked ({len(rows)} services offered)")
        elif miss:
            print(f"      offered.{h}: offered here but not running: {', '.join(miss)} (bots that have them elsewhere are not affected)")


UNLOCKS_EXAMPLE = os.path.join(HERE, "unlocks.json.example")


def unlock_expect(path=None):
    """Expected unlock values per role: BUILD_DIR/unlocks.json when it exists, else the shipped example ({} when neither reads)."""
    for f in ([path] if path else [os.path.join(BUILD_DIR, "unlocks.json"), UNLOCKS_EXAMPLE]):
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
            return {k: v for k, v in d.items() if isinstance(v, dict)}
        except (OSError, ValueError):
            continue
    return {}


def load_unlocks():
    spec = importlib.util.spec_from_file_location("after_batch_unlocks", UNLOCKS_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def machine_name(name, fallback):
    """A machine's name for a check: an address is not a name (and stays out of the result)."""
    return fallback if not name or re.fullmatch(r"[0-9.:]+", name) else name


def check_unlocks_local(p, expect=None, u=None, gather=None):
    """This PC's unlocks (unlock.pc.*), only when it runs the home model's unit (the operator's PC); elsewhere nothing is said."""
    try:
        u = u or load_unlocks()
    except OSError:
        return
    e = dict(u.DEFAULTS["pc"], **((expect if expect is not None else unlock_expect()).get("pc") or {}))
    f = (gather or u.gather_pc)(unit=e["llm_unit"])
    if not f.get("unit_found"):
        return
    caps = u.profile_caps(u.read(os.path.join(os.path.dirname(UNLOCKS_PY), "power_profiles.conf")), f["gpu"].get("name"))
    for it in u.judge_pc(f, e, caps):
        p.add(f"unlock.pc.{it['item']}", it["state"] != "drift", it["detail"] if it["state"] == "ok" else f"{it['state']}: {it['detail']}")


def gpu_unlocks_cmd(conf, expect=None, u=None):
    """(remote command, stdin) for the GPU host's unlocks: its own checkout when GPU_REPO is set, else unlocks.py on stdin with this repo's
    power_profiles.conf. Without GPU_REPO the service flags are unknown: run_services.sh's defaults are not what the host runs when its
    host.env sets them (LLM_CTX, LLM_SLOTS, ...), and a false drift on every pass would teach nothing."""
    if conf.get("GPU_REPO"):
        return f"cd {shlex.quote(conf['GPU_REPO'])} && python3 -I gpu-host/unlocks.py gpu_host", None
    u = u or load_unlocks()
    gh = os.path.dirname(UNLOCKS_PY)
    given = {"services": None,
             "profiles": u.read(os.path.join(gh, "power_profiles.conf")) or "",
             "expect": (expect if expect is not None else unlock_expect()).get("gpu_host") or {}}
    return "python3 -I - gpu_host --expect-json " + shlex.quote(json.dumps(given)), open(UNLOCKS_PY, encoding="utf-8").read()


def battery_checks(conf, p, which, since=None, if_gpu_awake=False, ag=None, world=None, files=None):
    """The guest battery (ops/ask_guest.py) as guest.battery.<task> checks; a skipped task (background busy, GPU asleep with
    --battery-if-gpu-awake, a task it depends on failed) adds no check, so its last result stays."""
    if ag is None:
        spec = importlib.util.spec_from_file_location("after_batch_ask_guest", os.path.join(HERE, "ask_guest.py"))
        ag = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ag)
    if which == "auto":
        if files is None and since:
            r = subprocess.run(["git", "-C", os.path.dirname(os.path.dirname(HERE)), "diff", "--name-only", since, "HEAD"], capture_output=True, text=True)
            files = r.stdout.split() if r.returncode == 0 else None
        which = ag.battery_set_for(files) if files is not None else "chat"
        print(f"      battery: {which} (" + ("files changed since " + since if since else "no --battery-since: chat") + ")")
    world = world or ag.World(ag.settings())
    if not world.conf.get("GUEST_URL"):
        print("      battery: no GUEST_URL or AIBRIDGE_HOST: not run")
        return
    try:
        world.key = world.key or ag.read_key(world.conf["GUEST_KEY_FILE"])
        res = ag.run_battery(world, ag.load_battery(), which, if_gpu_awake=if_gpu_awake, out=lambda s: print("      battery " + s, flush=True))
    except (ValueError, RuntimeError, OSError) as e:
        p.add("guest.battery.run", False, str(e)[:160])
        return
    p.add("guest.battery.run", True, f"{which}: {sum(1 for r in res if r['status'] != 'skipped')} of {len(res)} task(s) run")
    for r in res:
        if r["status"] == "skipped":
            continue
        if r.get("secs") is None:
            d = "not asked"
        else:
            d = f"{r['secs']} s" + (f" (E {r['e']:.0f} s, slow over {r['limit']:.0f} s)" if r.get("e") is not None else " (E learning)")
        if r["status"] == "slow":
            d += " slow twice" if r.get("attempts") == 2 else " slow (not re-run: it continues an earlier task's session)"
        if r["why"]:
            d += "; " + "; ".join(r["why"])
        p.add(f"guest.battery.{r['id']}", r["status"] == "pass", d)


def host_label(conf, target):
    """A target's name for people: the Docker host's and the GPU host's machine names, else the target as given."""
    if target and target == conf.get("AIBRIDGE_HOST"):
        return machine_name(conf.get("DOCKER_HOST_MACHINE") or os.environ.get("DOCKER_HOST_MACHINE"), "hv4")
    if target and target == conf.get("GPU_HOST"):
        return machine_name(conf.get("GPU_MACHINE"), "gpu")
    return str(target)


def host_prefixes(conf, target):
    """The check families that need a host (to name, from the last baseline, what could not run when it is gone)."""
    if target and target == conf.get("AIBRIDGE_HOST"):
        return ("docker_host.", "tgapi_read.", "guest.", "offered.", "deploy.",
                "unlock." + machine_name(conf.get("DOCKER_HOST_MACHINE") or os.environ.get("DOCKER_HOST_MACHINE"), "hv4") + ".")
    if target and target == conf.get("GPU_HOST"):
        return ("gpu.", "place.", "unlock." + machine_name(conf.get("GPU_MACHINE"), "gpu") + ".")
    return ()


def report_incomplete(conf, p, prev, gone):
    """Prints the INCOMPLETE report of a pass that lost a host (gone: {target: reason}): which checks ran, which did not. Pure apart from the
    printing; the checks that did not run are those dropped from a stage plus the last baseline's checks of that host that this pass has
    no result for. None of them is a failure and none is compared with the baseline."""
    not_run = dict(p.not_run)
    for t in gone:
        for n in prev:
            if n.startswith(host_prefixes(conf, t)) and n not in p.res:
                not_run.setdefault(n, f"{host_label(conf, t)} went away")
    for t, why in gone.items():
        print(f"\nINCOMPLETE: {host_label(conf, t)} went away during the pass" + (" (asleep at the start)" if why == "asleep at the start" else f" ({why})"))
    print(f"  checks that ran ({len(p.res)}): " + (", ".join(sorted(p.res)) or "none"))
    print(f"  checks that did not run, not a failure ({len(not_run)}): " + (", ".join(sorted(not_run)) or "none known (the baseline has none of that host's)"))
    bad = sorted(n for n, (ok, _) in p.res.items() if not ok)
    if bad:
        print("  failing among those that ran (not compared with the baseline, not NEW or STILL): " + ", ".join(bad))
    print("  the baseline is left as it was; run the pass again with the host awake")
    return not_run


def main(argv):
    """Runs the pass with every ssh watched (LINK); an incomplete pass exits 3 and writes nothing."""
    LINK.reset()
    LINK.active = True
    try:
        return run_pass(argv)
    finally:
        LINK.reset()


def run_pass(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--wake", action="store_true")
    ap.add_argument("--place")
    ap.add_argument("--chat", action="store_true")
    ap.add_argument("--battery", choices=("chat", "full", "auto"))
    ap.add_argument("--battery-since")
    ap.add_argument("--battery-if-gpu-awake", action="store_true")
    ap.add_argument("--ingress-print-current", action="store_true")
    a = ap.parse_args(argv)
    conf = settings()
    if a.ingress_print_current:
        return ingress_print_current(conf)
    p = Pass()
    t_all = time.time()
    known, builds = [], []
    dh_asleep = bool(conf.get("AIBRIDGE_HOST")) and docker_host_asleep(conf)
    LINK.probe = lambda t: t == conf.get("AIBRIDGE_HOST") and docker_host_asleep(conf)   # a first failure while the wake service says asleep
    if dh_asleep:
        # asleep by design: its checks are not run and the last pass's results are kept, not counted as failures
        print("      Docker host asleep (wake service): its checks are not run this time; the pass will be INCOMPLETE")
        LINK.lost[conf["AIBRIDGE_HOST"]] = "asleep at the start"
    elif conf.get("AIBRIDGE_HOST"):
        with p.stage(conf["AIBRIDGE_HOST"]):
            ue = json.dumps({"expect": unlock_expect().get("docker_host") or {}})
            rc, out, err = ssh(conf["AIBRIDGE_HOST"], f"ARCHIVE_EXEMPT={shlex.quote(conf.get('ARCHIVE_EXEMPT', ''))}\nUNLOCKS_EXPECT={shlex.quote(ue)}\n"
                               + DOCKER_HOST_SCRIPT, timeout=120)
            p.add("docker_host.ssh", rc == 0, err.strip()[-120:] if rc else "")
            parse_lines(out, p, "docker_host")
            rows, _ = build_rows(out)
            builds += rows
            parse_lines(out, p, "unlock." + machine_name(conf.get("DOCKER_HOST_MACHINE") or os.environ.get("DOCKER_HOST_MACHINE"), "hv4"), "UNLOCK")
            known = [l[6:] for l in out.splitlines() if l.startswith("KNOWN ") and "no known problems" not in l]
            check_tgapi_read(conf, p)    # a throwaway container as the agent's uid: can it still list the Bot API folder (never the stack's own container)
            check_ingress(conf, p)       # every way into the host has a declared purpose
            dep = last_deploy()
            if dep and time.time() - dep[0] < 12 * 3600:
                script = "set -- " + " ".join(shlex.quote(x) for x in (str(dep[0]), *dep[1])) + "\n" + DEPLOY_SCRIPT
                rc, out, err = ssh(conf["AIBRIDGE_HOST"], script, timeout=260)   # the asleep check may wait up to 3 min for the waker
                parse_lines(out, p, "docker_host")
            elif dep:
                print(f"      last deploy {(time.time() - dep[0]) / 3600:.0f} h ago: its recreates are not checked any more")
    if conf.get("WAKE_URL"):
        code, body = http(conf["WAKE_URL"].rstrip("/") + "/estado")
        try:
            ok = code == 200 and isinstance(json.loads(body), dict)
        except ValueError:
            ok = False
        p.add("wake_service", ok, f"/estado answered {code}")
    check_registry(conf, p)
    check_pipeline_phases(p)
    check_design(conf, p)
    check_door(conf, p)
    check_unlocks_local(p)
    for line in prompt_budget_lines():
        print("      " + line)
    gh, alias = conf.get("GPU_HOST"), conf.get("GPU_SSH_ALIAS")
    if gh:
        awake = gpu_awake(conf)
        if a.wake and not awake and conf.get("WAKE_URL"):
            t0 = time.time()
            code, body = http(conf["WAKE_URL"].rstrip("/") + f"/despertar?maquina={conf['GPU_MACHINE']}&motivo=after-batch-check")
            ssh_s = None
            for _ in range(90):
                if ssh(gh, "true", alias, timeout=4)[0] == 0:
                    ssh_s = time.time() - t0
                    break
                time.sleep(1)
            p.add("gpu.wake", ssh_s is not None and ssh_s < 60, f"ssh after {ssh_s:.1f} s" if ssh_s else f"no ssh in 90 s (wake answered {code})")
            awake = ssh_s is not None
        if awake:
            with p.stage(gh):
                rc, out, err = ssh(gh, GPU_SCRIPT, alias)
                parse_lines(out, p, "gpu")
                rows, _ = build_rows(out)
                builds += rows
                try:
                    remote, stdin = gpu_unlocks_cmd(conf)
                    rc, out, err = ssh(gh, remote, alias, timeout=60, stdin=stdin)
                    parse_lines(out, p, "unlock." + machine_name(conf.get("GPU_MACHINE"), "gpu"), "UNLOCK")
                except OSError as e:
                    print(f"      gpu unlocks: not read ({type(e).__name__})")
                caps = os.path.join(os.path.dirname(os.path.dirname(HERE)), "gpu-host", "host_caps.py")
                if os.path.exists(caps):   # every place image against this host (REQUIREMENTS.md); an image without the label is only noted
                    # :latest only: dated and :prev tags (gpu-host/lib/image_tag.py) name older builds, and the last one checked would win the row
                    imgs = ssh(gh, "docker images --format '{{.Repository}}:{{.Tag}}' | grep '^bridgeai-place[^:]*:latest$' | sort", alias)[1].split()
                    if imgs:
                        rc, out, err = ssh(gh, "python3 - check " + " ".join(shlex.quote(i) for i in imgs), alias, timeout=60, stdin=open(caps).read())
                        for line in out.splitlines():
                            img, _, verdict = line.partition(": ")
                            p.add(f"gpu.requires.{img.split(':')[0]}", not verdict.startswith("MISSING"), verdict)
                if a.place and conf.get("GATE_PORT") and conf.get("PLACES_DIR"):
                    script = "set -- " + " ".join(shlex.quote(x) for x in (a.place, conf["GATE_PORT"], conf["PLACES_DIR"])) + "\n" + PLACE_SCRIPT
                    rc, out, err = ssh(gh, script, alias, timeout=240)
                    parse_lines(out, p, "place")
        else:
            print("      gpu host asleep: not checked (--wake to wake it)")
    with p.stage(conf.get("AIBRIDGE_HOST"), gh):
        check_offered(conf, p, bool(gh) and awake)
    if builds:
        dep = last_deploy()
        units = []
        checks, alerts = judge_builds(builds, time.time(), deployed_rev(), dep[0] if dep else None, commit_time_of, units)
        for name, ok, detail in checks:
            p.add(name, ok, detail)
        checked = {r["n"] if r.get("kind", "stack") == "stack" else f"place-{r['n']}" for r in builds}
        checked |= {AGE_UNIT[r.get("kind", "stack")] for r in builds}      # the per-kind build-age alert
        # Zabbix first, then its ownership (build-age leaves notify when Zabbix took the values), then the watch split. With
        # BUILD_ALERTS=watch both the numbers and the ops-bot alerts here are the places' only: the watch owns the stacks in both.
        watch = conf.get("BUILD_ALERTS") == "watch"
        zbx = send_build_zabbix(conf, units_for_watch(units) if watch else units)
        alerts, handed = zabbix_owned(alerts, zbx)
        if watch:
            alerts, checked = for_watch(alerts, checked)
        sent = send_build_alerts(conf, alerts, checked, handed=handed) if not LINK.lost else False
        print(f"      build age: {len(builds)} checked, {len(alerts)} alert(s)" + (" sent to the ops bot" if sent else " (not sent)")
              + (" (stacks: the build watch)" if watch else "")
              + ("" if zbx is None else f"; Zabbix: {zbx[1]}" + ("" if zbx[0] else " (after_batch sends the age alert itself)")))
    if a.chat and LINK.gone(conf.get("AIBRIDGE_HOST")):
        print("      chat: not run, the Docker host went away")
    elif a.chat and conf.get("AIBRIDGE_HOST"):
        # The guest may be asleep (the waker manages it): start it under its recreate lock (the waker then leaves it alone), wait for /health;
        # once the lock is let go the waker puts it back to sleep. /health is waited for even when the guest looks running: right after a
        # deploy it may be a boot the waker is putting back to sleep, and a chat sent then fails at once. If it stops while
        # we wait, it is started again. After /health, Hermes answers 503 runtime_draining until the API adapter is attached to the
        # runtime (a few more seconds): that answer is retried every 3 s, up to 60 s, like any client would.
        script = r'''cd ~/aibridge && exec 9>ops/wake/guest-prueba.recreate.lock && flock -w 120 9 || { echo "CHECK chat fail the guest's recreate lock stayed busy for 120 s"; exit 0; }
up=0; for i in $(seq 1 60); do [ "$(docker inspect -f '{{.State.Running}}' guest-prueba 2>/dev/null)" = true ] || docker start guest-prueba >/dev/null; docker exec guest-prueba curl -sf -m3 http://localhost:8642/health >/dev/null 2>&1 && { up=1; break; }; sleep 3; done
[ "$up" = 1 ] || { echo "CHECK chat fail the guest did not answer /health in 180 s"; exit 0; }
cd ~/aibridge/guests/prueba && K=$(grep -i "API key" credentials.txt | head -1 | sed "s/.*: *//" | tr -d " ") && U=$(grep -oE "http://[0-9.]+:[0-9]+/v1" credentials.txt | head -1) &&
w=0; while :; do s=$(date +%s%N); r=$(curl -s -m120 -H "Authorization: Bearer $K" -H "Content-Type: application/json" -d '{"model":"hermes-agent","messages":[{"role":"user","content":"Reply only: ok"}]}' "$U/chat/completions"); t=$(( ($(date +%s%N)-s)/1000000 ))
echo "$r" | grep -q runtime_draining && [ "$w" -lt 20 ] || break; w=$((w+1)); sleep 3; done
echo "$r" | grep -q '"content"' && echo "CHECK chat ok answered in ${t} ms (after ${w} retry(ies) while the runtime was attaching)" || echo "CHECK chat fail no answer in ${t} ms: $(echo "$r" | grep -oE '\"code\": *\"[a-z_]+\"' | head -1)"'''
        with p.stage(conf["AIBRIDGE_HOST"]):
            rc, out, err = ssh(conf["AIBRIDGE_HOST"], script, timeout=520)   # lock 120 s + boot 180 s + attach retries 60 s + chat 120 s
            parse_lines(out, p, "guest")
    if a.battery and LINK.gone(conf.get("AIBRIDGE_HOST")):   # the guest lives there: its wake and file reads would fail, and that is no finding
        print("      battery: not run, the Docker host is asleep or went away")
    elif a.battery:
        with p.stage(conf.get("AIBRIDGE_HOST")):
            battery_checks(conf, p, a.battery, a.battery_since, a.battery_if_gpu_awake)

    try:
        prev = json.load(open(STATE)).get("res", {})
    except (OSError, ValueError):
        prev = {}
    if LINK.lost:     # a pass that lost a host is no evidence: nothing NEW, nothing written
        report_incomplete(conf, p, prev, dict(LINK.lost))
        return RC_INCOMPLETE
    new = [n for n, (ok, _) in p.res.items() if not ok and prev.get(n, [True])[0]]
    still = [n for n, (ok, _) in p.res.items() if not ok and n in prev and not prev[n][0]]
    fixed = [n for n, (ok, _) in p.res.items() if ok and n in prev and not prev[n][0]]
    print(f"\n{len(p.res)} checks in {time.time() - t_all:.0f} s: {sum(1 for ok, _ in p.res.values() if ok)} ok, "
          f"{len(new)} NEW failure(s), {len(still)} still failing, {len(fixed)} fixed")
    for label, names in (("NEW (probably this batch)", new), ("STILL failing", still), ("FIXED", fixed)):
        if names:
            print(f"  {label}: {', '.join(names)}")
    if known:
        print("  known problems people are told about:\n    " + "\n    ".join(known))
    for n in new + still:
        for prefix, (key, draft) in FEATURE_OF.items():
            if n.startswith(prefix) and not any(k.startswith(key + ":") for k in known):
                words = " ".join(f"--{code} {shlex.quote(L.tr(draft, code))}" for code in ("es", "ru", "en"))
                print(f"  to tell people (if the fix has to wait): ssh $AIBRIDGE_HOST 'cd ~/aibridge && python3 ops/feature_status.py set {key} "
                      f"--state off {words}'")
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".n", "w") as f:
        # checks not run this time (a host asleep, a stage not asked for) keep their last result: the baseline stays whole
        json.dump({"at": int(time.time()), "res": {**prev, **{n: list(v) for n, v in p.res.items()}}}, f, indent=1)
    os.replace(STATE + ".n", STATE)
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
