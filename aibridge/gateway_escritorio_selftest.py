#!/usr/bin/env python3
"""Offline checks for `gateway escritorio` and its jobwatch notice against a fake gate /place/* (loopback only). Run: python3 -I gateway_escritorio_selftest.py"""
import contextlib, importlib.machinery, importlib.util, io, json, os, subprocess, sys, tempfile, threading, time
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))

fails = []
TOKEN = "place-token-for-tests"
ST = {"place": "alpha", "state": "exited", "running": False, "urls": {"http": "http://10.0.8.7:3010", "https": "https://10.0.8.7:3011"}, "idle_limit_min": 30, "warn_min": 10}
CALLS = []
SW = {"code": 200}


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        fails.append(name)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _go(self, method):
        n = int(self.headers.get("Content-Length", "0"))
        if n:
            self.rfile.read(n)
        if self.headers.get("Authorization") != "Bearer " + TOKEN:
            code, out = 401, {"why": "token"}
        elif SW["code"] != 200:
            code, out = SW["code"], {"why": "x"}
        else:
            CALLS.append((method, self.path))
            if self.path == "/place/start":
                ST.update(state="running", running=True, idle_min=0, closes_in_min=30, others_running=SW.get("others", 0))
            elif self.path == "/place/stop":
                ST.update(state="exited", running=False, closed_reason="person")
            elif self.path == "/place/screen":
                if SW.get("assistant") is False:
                    code, out = 403, {"why": "assistant_off"}
                else:
                    img = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 4
                    self.send_response(200); self.send_header("Content-Type", "image/jpeg"); self.send_header("Content-Length", str(len(img))); self.end_headers()
                    return self.wfile.write(img)
                b = json.dumps(out).encode()
                self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); return self.wfile.write(b)
            elif self.path == "/place/diag":
                import time as _t
                b = json.dumps({"running": True, "opened_at": _t.time() - 720, "game": {"id": "steam:286690", "name": "Metro 2033 Redux"},
                                "now": {"ts": _t.time() - 20, "gpu_sm_pct": 62.0, "gpu_power_w": 118.4, "gpu_temp_c": 61.0, "place_vram_mb": 3174.0,
                                        "cpu_pct": 190.5, "mem_mb": 4177.0, "net_tx_kbps": 2259.8},
                                "session": {"samples": 12, "minutes": 11, "gpu_sm_pct": {"avg": 55.0, "peak": 80.0}, "gpu_power_w": {"avg": 105.2, "peak": 130.0},
                                            "gpu_wh": 21.4, "shared": False},
                                "spec": {"gpu": "NVIDIA GeForce RTX 3060", "vram_gb": 12.0, "cores": 11, "mem_gb": 9},
                                "fps": {"now": 118, "avg": 97, "low1": 61, "seconds": 600, "age_s": 3}}).encode()
                self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); return self.wfile.write(b)
            elif self.path == "/place/killgame":
                code, out = (403, {"why": "assistant_off"}) if SW.get("assistant") is False else (200, {"closed": SW.get("closed", 2)})
                b = json.dumps(out).encode()
                self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); return self.wfile.write(b)
            elif self.path == "/place/games":
                b = json.dumps({"games": [{"store": "steam", "id": "12210", "name": "Grand Theft Auto IV"}, {"store": "epic", "id": "Calluna", "name": "Control"}]}).encode()
                self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); return self.wfile.write(b)
            code, out = 200, dict(ST)
        b = json.dumps(out).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    do_GET = lambda self: self._go("GET")
    do_POST = lambda self: self._go("POST")


srv = HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
tmp = tempfile.mkdtemp()
URL = f"http://127.0.0.1:{srv.server_port}"
os.environ.update(AIBRIDGE_LUGAR_SHOTS=f"{tmp}/shots", GATEWAYS_CONFIG=f"{tmp}/gw.json", AIBRIDGE_PREFS=f"{tmp}/prefs.json", GATEWAY_LOG=f"{tmp}/log", AIBRIDGE_JOBS_DIR=f"{tmp}/jobs")
json.dump({"lang": "es"}, open(f"{tmp}/prefs.json", "w"))   # the replies checked below are the Spanish ones


def write_cfg(c):
    json.dump(c, open(f"{tmp}/gw.json", "w"))


write_cfg({"escritorio": {"url": URL, "token": TOKEN}})
spec = importlib.util.spec_from_file_location("gw", os.path.join(HERE, "gateway.py"))
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)
ES, RU = (gw.L.data("gateway_escritorio_selftest", code) for code in ("es", "ru"))   # what is typed and expected, per language


def run(*argv):
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        rc = gw.cmd_escritorio(list(argv))
    return rc, b.getvalue()


job = f"{tmp}/jobs/escritorio.json"

write_cfg({})
rc, out = run("estado")
check("without an escritorio block it says so and calls nothing", rc == 1 and ES["no_desktop"] in out and not CALLS, out)
check("the watch (aviso) is silent and done without a block", run("aviso") == (3, "\n") or run("aviso") == (3, ""), run("aviso"))
write_cfg({"escritorio": {"url": URL, "token": TOKEN}})

rc, out = run("estado")
check("estado of a closed place: closed, files safe, how to open", rc == 0 and ES["is_closed"] in out and ES["open_word"] in out and ES["files_word"] in out, out)
CALLS.clear()
rc, out = run(ES["open_word"])
check("abrir opens it and gives both addresses, the 30 min rule and the warning promise", rc == 0 and "http://10.0.8.7:3010" in out and "https://10.0.8.7:3011" in out and "30 min" in out and ES["ten_before"] in out, out)
check("abrir called only /place/start with the person's token", CALLS == [("POST", "/place/start")], CALLS)
check("abrir registers no watch job (the gate sends the warnings through the wake service; a watch kept the stack awake)", not os.path.exists(job), os.path.exists(job))
os.makedirs(os.path.dirname(job), exist_ok=True); open(job, "w").write('{"watch": "escritorio", "started": 1, "timeout_min": 1440}')
rc, out = run(ES["open_word"])
check("abrir drops a watch job left by an older version", not os.path.exists(job), os.path.exists(job))
SW["others"] = 1
rc, out = run(ES["open_word"])
check("another place open on the machine: told that the card is shared, without saying whose", ES["other_desktop"] in out and ES["card_shared"] in out, out)
SW["others"] = 0
rc, out = run("seguir")
check("seguir keeps it and says a full turn of time", rc == 0 and ES["full_turn"] in out and CALLS[-1] == ("POST", "/place/keep"), out)

# the notice (what jobwatch asks)
ST.update(warned_at=2000, closes_in_min=9)
rc, out = run("aviso")
check("aviso: the warning once, with the minutes left and the save-your-work hint", rc == 0 and ES["closes_9"] in out and ES["keep_command"] in out and ES["save_it"] in out, out)
rc, out = run("aviso")
check("aviso: the same warning is not repeated", rc == 0 and out.strip() == "", out)
ST.update(warned_at=2600)
rc, out = run("aviso")
check("aviso: a new warning (after being kept and idle again) is given again", ES["closes_about"] in out, out)
ST.update(state="exited", running=False, closed_reason="idle", closed_at=3000)
rc, out = run("aviso")
check("aviso: the idle close is told once, files safe, and the watch ends (rc 3, entry removed)", rc == 3 and ES["idle_closed"] in out and ES["files_safe"] in out and not os.path.exists(job), (rc, out))
rc, out = run("aviso")
check("aviso: nothing more after that", rc == 3 and out.strip() == "", out)
ST.update(closed_reason="person", closed_at=3500, warned_at=None)
run(ES["open_word"]); run("cerrar")
check("cerrar: stops it, says files stay, removes the watch", not os.path.exists(job), os.path.exists(job))
rc, out = run("cerrar")
check("cerrar text", rc == 0 and ES["i_closed"] in out and ES["files_stay"] in out, out)
ST.update(closed_reason="person", closed_at=3600)
rc, out = run("aviso")
check("a close the person asked for is never announced as an idle close", rc == 3 and out.strip() == "", out)

# errors
SW["code"] = 404
rc, out = run("estado")
check("404: the place does not exist yet", rc == 1 and ES["not_yet"] in out, out)
SW["code"] = 502
rc, out = run(ES["open_word"])
check("502 on open: asked to retry, nothing registered", rc == 1 and ES["bad_answer"] in out, out)
SW["code"] = 200
write_cfg({"escritorio": {"url": URL, "token": "wrong"}})
rc, out = run("estado")
check("a token the gate refuses: told to ask the administrator", rc == 1 and ES["refuses_token"] in out, out)
write_cfg({"escritorio": {"url": "http://127.0.0.1:9", "token": TOKEN}})
rc, out = run("estado")
check("host asleep: says so and that waking it from here is not possible yet", rc == 1 and ES["asleep_or_off"] in out, out)
check("the watch stays silent and retries while the host is unreachable", run("aviso")[0] == 1, "")
write_cfg({"escritorio": {"url": URL, "token": TOKEN}})
# Steam compiling a game's shaders in the open place: the same line as the door's
ST.update(state="running", running=True, idle_min=1, closes_in_min=29, shaders={"app": "10090", "pct": 40, "eta_s": 130, "game": "Call of Duty: World at War", "why": "update"})
rc, out = run("estado")
check("estado says the game updated and compiles its shaders, with the estimate", rc == 0 and ES["shaders_named"] in out, out)
ST["shaders"] = {"app": "10090", "eta_s": None, "why": "driver"}
rc, out = run("estado")
check("... no name: 'El juego'; the driver changed; no estimate yet", ES["shaders_unnamed"] in out, out)
ST.pop("shaders")
rc, out = run("estado")
check("... and nothing about shaders when nothing compiles", "shaders" not in out, out)
check("an unknown verb is usage, rc 2", run("fly")[0] == 2, "")
check("the verbs have Spanish and English aliases", [gw.ES_ALIASES[x] for x in (ES["open_word"], "open", "cerrar", "close", "seguir", "keep", "estado", "status")] == [ES["open_word"], ES["open_word"], "cerrar", "cerrar", "seguir", "seguir", "estado", "estado"], "")
check("the command is registered in the gateway table", '"escritorio": cmd_escritorio' in open(os.path.join(HERE, "gateway.py")).read(), "")
check("the English verb `desktop` is registered (the older `escritorio` stays a hidden alias)", gw.VERB_EN.get("desktop") == "escritorio"
      and gw.HELP_AREA.get("escritorio") == "desktop", "")
_b = io.StringIO()
with contextlib.redirect_stdout(_b):
    _rc1 = gw.cmd_help(["desktop"]); _h1 = _b.getvalue(); _b.seek(0); _b.truncate()
    _rc2 = gw.cmd_help(["escritorio"]); _h2 = _b.getvalue()
check("gateway help desktop (and the older escritorio) shows the English verbs only",
      _rc1 == _rc2 == 0 and _h1 == _h2 and _h1.startswith("gateway desktop [NAME] [open|close|keep|status|files|upload|convert|download|delete")
      and not any(w in _h1 for w in (ES["open_word"], "cerrar", "subir", "bajar", "escritorio")), _h1)
_b = io.StringIO()
with contextlib.redirect_stdout(_b):
    _rc = gw.cmd_escritorio(["fly"])
check("the usage line names the English verbs", _rc == 2 and "usage: gateway desktop [NAME] [open|close|keep|status" in _b.getvalue(), _b.getvalue())

# jobwatch: runs a fixed command, relays its text, drops the entry on rc 3
loader = importlib.machinery.SourceFileLoader("jw", os.path.join(HERE, "jobwatch.py")); sp = importlib.util.spec_from_loader("jw", loader)
jw = importlib.util.module_from_spec(sp); loader.exec_module(jw)
jd = tempfile.mkdtemp(); jw.REGISTRY = jd
fakegw = os.path.join(jd, "fakegw"); calls = os.path.join(jd, "calls")
open(fakegw, "w").write(f'#!/bin/sh\necho "$@" >> {calls}\n[ -f {jd}/done ] && {{ echo "💤 cerrado"; exit 3; }}\n[ -f {jd}/warn ] && echo "⏳ aviso"\nexit 0\n')
os.chmod(fakegw, 0o755); jw.GATEWAY = fakegw
p = os.path.join(jd, "escritorio.json")
json.dump({"watch": "escritorio", "title": "Escritorio", "started": time.time(), "timeout_min": 1440, "check_cmd": "touch /tmp/pwned-by-selftest"}, open(p, "w")); os.utime(p, (time.time() - 10,) * 2)
open(os.path.join(jd, "warn"), "w").close()
b = io.StringIO()
with contextlib.redirect_stdout(b):
    jw.main()
check("jobwatch relays the warning text and keeps the entry", "⏳ aviso" in b.getvalue() and os.path.exists(p), b.getvalue())
check("jobwatch runs exactly `gateway escritorio aviso` and nothing from the file", open(calls).read().strip() == "escritorio aviso" and not os.path.exists("/tmp/pwned-by-selftest"), open(calls).read())
os.utime(p, (time.time() - 10,) * 2); open(os.path.join(jd, "done"), "w").close()
b = io.StringIO()
with contextlib.redirect_stdout(b):
    jw.main()
check("jobwatch relays the closing and removes the entry on rc 3", "💤 cerrado" in b.getvalue() and not os.path.exists(p), b.getvalue())
json.dump({"watch": "escritorio", "started": time.time() - 90000, "timeout_min": 1440}, open(p, "w")); os.utime(p, (time.time() - 10,) * 2)
os.unlink(os.path.join(jd, "done")); os.unlink(os.path.join(jd, "warn"))
with contextlib.redirect_stdout(io.StringIO()):
    jw.main()
check("an entry older than its timeout is dropped even if the gate never answers", not os.path.exists(p), "")

# --- the person's own bot looking at their place (read-only verbs)
write_cfg({"escritorio": {"url": URL, "token": TOKEN}}); SW["code"] = 200
rc, out = run("pantalla")
shot = out.split("MEDIA:")[1].split(".", 1)[0] + ".jpg" if "MEDIA:" in out else ""
check("escritorio pantalla saves the picture privately and says how to send it (MEDIA:)", rc == 0 and shot and os.path.exists(shot) and oct(os.stat(shot).st_mode)[-3:] == "600", out)
rc, out = run("captura")
check("captura is the same verb", rc == 0 and "MEDIA:" in out, out)
SW["assistant"] = False
rc, out = run("pantalla")
check("when the operator has not turned it on, it says so", rc == 1 and ES["off"] in out, out)
SW.pop("assistant")
rc, out = run("juegos")
check("escritorio juegos lists the installed games with their store", rc == 0 and "Grand Theft Auto IV (Steam)" in out and "Control (Epic)" in out, out)

# force-closing a hung game: asks first, does it only with the person's yes, and "close game" never closes the whole desktop
CALLS.clear()
rc, out = run("close-game")
check("close-game without yes only explains and calls nothing", rc == 5 and ES["killgame_ask"] in out and not CALLS, (rc, out, CALLS))
rc, out = run("close", "game")
check("'close game' is the game, not the desktop: it asks too and never posts /place/stop", rc == 5 and ES["killgame_ask"] in out and ("POST", "/place/stop") not in CALLS, (rc, out, CALLS))
rc, out = run("close-game", "yes")
check("close-game yes posts /place/killgame and says how many programs it closed", rc == 0 and ES["killgame_done"] in out and CALLS == [("POST", "/place/killgame")], (rc, out, CALLS))
rc, out = run("cerrarjuego", "si")
check("the Spanish word for yes and the English one do the same", rc == 0 and ES["killgame_done"] in out, (rc, out))
SW["closed"] = 0
rc, out = run("close-game", "yes")
check("with nothing running it says so", rc == 0 and ES["killgame_none"] in out, (rc, out))
SW.pop("closed"); SW["assistant"] = False
rc, out = run("close-game", "yes")
check("when the operator has not turned the assistant on, it says so", rc == 1 and ES["killgame_off"] in out, (rc, out))
SW.pop("assistant"); SW["code"] = 502
rc, out = run("close-game", "yes")
check("an image without kill-game is told as such, with the menu as the way out", rc == 1 and ES["killgame_old"] in out, (rc, out))
SW["code"] = 200

# several places (a machine per purpose): listed, picked by label or alias, never guessed
MULTI = {"escritorios": [
    {"name": "escu1res", "label": "resolve", "aliases": [ES["edit_alias"]], "purpose": {"es": ES["purpose_edit"], "ru": RU["purpose_edit"]}, "url": URL, "token": TOKEN},
    {"name": "escu1games", "label": "gamer", "aliases": [RU["games"]], "purpose": {"es": ES["games_purpose"]}, "url": "http://127.0.0.1:9", "token": "other-place-token"}]}
write_cfg(MULTI)
ST.update(state="exited", running=False)
CALLS.clear()
rc, out = run()
check("several places: the bare command lists how many, what each is for and its state", rc == 0 and ES["has_two"] in out and ES["place_closed_line"] in out
      and ES["gamer_line"] in out and ES["open_now_0"] in out, out)
check("several places: each asked with its own token (only the reachable one answered)", CALLS == [("GET", "/place/state")], CALLS)
CALLS.clear()
rc, out = run(ES["open_word"])
check("several places and none named: it asks which, opens nothing", rc == 2 and ES["which_one"] in out and ES["place_in_list"] in out and not CALLS, (rc, out, CALLS))
rc, out = run("close", "game")
check("several places and \"close game\" with none named: the example it gives is close-game, never the close that shuts the desktop",
      rc == 2 and " close-game`" in out and " close`" not in out and not CALLS, (rc, out, CALLS))
rc, out = run("resolve", ES["open_word"])
check("named by its label: that one opens, with its own token", rc == 0 and CALLS == [("POST", "/place/start")] and "http://10.0.8.7:3010" in out, (rc, out, CALLS))
CALLS.clear()
rc, out = run(RU["games"], ES["open_word"])
check("named by an alias (another language): that machine is tried (asleep here), the other is not touched", rc == 1 and ES["asleep_or_off"] in out and not CALLS, (rc, out, CALLS))
rc, out = run(ES["edit_alias"])
check("a name alone gives that place's state", rc == 0 and ES["desktop_open"] in out, out)
check("es_conf (used by the watch) is the first place when only a list exists", gw.es_conf()["token"] == TOKEN)
write_cfg({"escritorio": {"url": URL, "token": TOKEN}})
CALLS.clear()
rc, out = run("estado")
check("one place: unchanged (no list, no names needed)", rc == 0 and ES["desktop_open"] in out and CALLS == [("GET", "/place/state")], out)

CALLS.clear()
rc, out = run("estado")                                      # whatever the earlier tests left: only to reach the same single-place setup below
for word in ("diag", "fps", ES["diag_word"]):
    CALLS.clear()
    rc, out = run(word)
    check(f"'{word}': one call to /place/diag, the game by name, now, the session with Wh, the machine, and FPS said as not measured",
          rc == 0 and CALLS == [("GET", "/place/diag")] and "Metro 2033 Redux" in out and "118 W" in out and "~21,4 Wh" in out
          and ES["gpu_line"] in out and ES["fps_line"] in out and ES["minutes_ago"] in out, (rc, out, CALLS))

# a sleeping host is woken the way the door does it (hosts.<h>.wake_url), then the start is retried until it answers
WOKEN = []


class WakeH(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        WOKEN.append(self.path); self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}")


wsrv = HTTPServer(("127.0.0.1", 0), WakeH)
threading.Thread(target=wsrv.serve_forever, daemon=True).start()
WAKE = f"http://127.0.0.1:{wsrv.server_port}/despertar?maquina=gpu1"
DOWN = "http://127.0.0.1:9"                                   # nothing listens: the host "sleeps"
gw.ES_WAKE_POLL, gw.ES_WAKE_WAIT = 0.05, 2
ST.update(state="exited", running=False)
write_cfg({"escritorio": {"url": DOWN, "token": TOKEN}})
rc, out = run(ES["open_word"])
check("without a wake address a sleeping host is still 'ask the administrator'", rc == 1 and ES["ask_admin"] in out and not WOKEN, out)
tries = {"n": 0}
_real_req = gw.lg_req
def wakes_on_third(h, method, path, body=None, timeout=8):
    tries["n"] += 1
    if tries["n"] < 3:
        raise gw.LgError("unreachable")
    return _real_req(dict(h, url=URL), method, path, body, timeout)
gw.lg_req = wakes_on_third
write_cfg({"escritorio": {"url": DOWN, "token": TOKEN, "wake_url": WAKE, "name": "gamer"}})
CALLS.clear()
rc, out = run(ES["open_word"])
check("with wake_url, abrir wakes the host (one call to the wake service, with a reason), waits and opens",
      rc == 0 and len(WOKEN) == 1 and WOKEN[0].startswith("/despertar?maquina=gpu1&motivo=escritorio-") and ES["waking_it"] in out
      and "http://10.0.8.7:3010" in out and CALLS == [("POST", "/place/start")], (rc, out, WOKEN, CALLS))
gw.lg_req = lambda *a, **k: (_ for _ in ()).throw(gw.LgError("unreachable"))
WOKEN.clear()
rc, out = run(ES["open_word"])
check("a host that does not come up in time: said once, no loop", rc == 1 and len(WOKEN) == 1 and ES["not_answering_yet"] in out, out)
rc, out = run("estado")
check("estado of a sleeping host with a wake address says abrir wakes it", rc == 1 and ES["open_wakes"] in out, out)
write_cfg({"escritorio": {"url": DOWN, "token": TOKEN, "wake_url": "http://127.0.0.1:9/despertar?maquina=gpu1"}})
rc, out = run(ES["open_word"])
check("the wake service out of reach (no firewall pinhole): said plainly, the door is offered", rc == 1 and ES["no_wake_service"] in out and ES["web_door"] in out, out)
gw.lg_req = _real_req

print("\n%s" % ("all passed" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
