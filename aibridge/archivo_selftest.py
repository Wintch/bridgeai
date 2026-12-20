#!/usr/bin/env python3
"""archivo.py against a fake history and a fake /workdir. No network: python3 archivo_selftest.py"""
import io, os, sqlite3, sys, tempfile, contextlib
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))
tmp = tempfile.mkdtemp()
os.environ["ARCHIVO_DB"] = os.path.join(tmp, "state.db")
os.environ["ARCHIVO_ROOT"] = os.path.join(tmp, "workdir")
os.environ["AIBRIDGE_PREFS"] = os.path.join(tmp, "prefs.json")       # no language chosen: the listing is in English
os.environ["GATEWAYS_CONFIG"] = os.path.join(tmp, "gateways.json")
os.environ.pop("AIBRIDGE_LANGS", None)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import archivo as a

fails = []
def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok: fails.append(name)

def run(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = a.main(list(argv))
    return code, buf.getvalue()

d = os.path.join(tmp, "workdir", "descargas")
os.makedirs(d)
alive = os.path.join(d, "Johnny Mnemonic - Trailer (Upscaled 4K) [qWal76WdV7U].mp4")
open(alive, "wb").write(b"x" * 2048)
open(os.path.join(d, "synced_pip.mp4"), "wb").write(b"y")
os.makedirs(os.path.join(tmp, "workdir", "venvs", "v"))
open(os.path.join(tmp, "workdir", "venvs", "v", "Johnny.py"), "w").write("skip me")
db = sqlite3.connect(os.environ["ARCHIVO_DB"])
db.execute("create table messages (role text, content text, timestamp real)")
msgs = [("assistant", f"MEDIA:{alive}", 1793000000.0),
        ("assistant", "MEDIA:/tmp/trailers/lowq/Dark City (1998) Official Trailer [abcdefghijk].mp4", 1792990000.0),
        ("assistant", "MEDIA:/root/.hermes/cache/audio/tts_20261105_1.ogg\n\n[[audio_as_voice]]", 1793000500.0),
        ("user", "MEDIA:/tmp/not-from-the-assistant.mp4", 1793000600.0)]
db.executemany("insert into messages values (?,?,?)", msgs); db.commit()

code, out = run("buscar", "jonny", "mnemonic")          # typo + lower case
check("typo and case still find an existing file", "EXISTS" in out and "Johnny Mnemonic - Trailer" in out and "venvs" not in out)
code, out = run("buscar", "dark", "city")
check("a delivered file that is gone is LOST, says why and gives the source link", "LOST" in out and "lost when the container is recreated" in out and "https://youtu.be/abcdefghijk" in out)
check("never says nothing when a LOST line exists", "Never say there is nothing" in out)
open(os.path.join(d, "Johnny Mnemonic review [zzzzzzzzzzz].en.srt"), "w").write("s")
code, out = run("buscar", "johnny", "mnemonic")
check("subtitles do not bury a film that matches", "Trailer" in out and ".srt" not in out)
code, out = run("buscar", "johnny", "mnemonic", "--subs")
check("--subs brings them back", ".srt" in out)
code, out = run("buscar", "tts")
check("voice replies are left out unless asked", "LOST" not in out)
code, out = run("buscar", "tts", "--audio")
check("--audio includes them", "tts_20261105_1.ogg" in out)
code, out = run("buscar", "not-from-the-assistant")
check("only what the assistant sent counts as delivered", "NO exact MATCH" in out)
code, out = run("buscar", "mnemonik", "trailr")
check("close spellings of both words match", "EXISTS" in out)
code, out = run("buscar", "blade", "runner")
check("no match says so and lists nothing invented", "NO exact MATCH" in out and "EXISTS" not in out)
code, out = run("lista", "5")
check("lista shows newest first, without voice", out.splitlines()[0].startswith(a.when(1793000000.0)) and "tts_" not in out)
# English sub-commands (shown) and the older Spanish ones (hidden) answer the same
check("search and list (English) = buscar and lista (older)", run("search", "johnny", "mnemonic") == run("buscar", "johnny", "mnemonic") and run("list", "5") == run("lista", "5"))
code, out = run("delete", alive)
check("delete without --reason is refused, says so in English, deletes nothing", code == 2 and "--reason is required" in out and os.path.exists(alive))
check("the help shows the English names only", all(w in a.__doc__ for w in ("files search", "files list", "files delete", "--reason"))
      and not any(w in a.__doc__ for w in ("archivo buscar", "archivo borrar", "--motivo")))
code, out = run("borrar", alive)
check("borrar without a reason is refused and deletes nothing", code == 2 and os.path.exists(alive))
code, out = run("borrar", "/etc/passwd", "--motivo", "x")
check("borrar refuses paths outside the workdir", code == 2)
code, out = run("delete", alive, "--reason", "disk at 90 percent")
check("delete --reason (English) deletes and writes a tombstone", code == 0 and not os.path.exists(alive) and os.path.exists(a.TOMB))
code, out = run("buscar", "johnny", "mnemonic")
check("after borrar the search reports LOST and DELETED with the reason", "DELETED" in out and "disk at 90 percent" in out and "LOST" in out)
print("\n".join(fails) or "archivo_selftest: all ok")
sys.exit(1 if fails else 0)
