#!/usr/bin/env python3
"""skill_packs.py: what is switched off for which choice, and what it writes. A fake `hermes` stands in. No network: python3 skill_packs_selftest.py
The expected texts in other languages are in locales/<tag>/skill_packs_selftest.data.json. The person of these cases reads Spanish."""
import contextlib, io, json, os, re, stat, sys, tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))
here = os.path.dirname(os.path.abspath(__file__))
def locale_file(code, name):
    with open(os.path.join(here, "locales", code, name), encoding="utf-8") as f:
        return json.load(f)
ES, RU, EN = (locale_file(c, "skill_packs_selftest.data.json") for c in ("es", "ru", "en"))
tmp = tempfile.mkdtemp()
for _v in ("AIBRIDGE_LOCALES_DIR", "AIBRIDGE_LANGS"):
    os.environ.pop(_v, None)
prefs = os.path.join(tmp, "prefs.json")
def speak(lang):
    with open(prefs, "w") as f:
        json.dump({"lang": lang} if lang else {}, f)
speak("es")
os.environ.update(AIBRIDGE_PREFS=prefs, GATEWAYS_CONFIG=os.path.join(tmp, "no-gateways.json"))
fake = os.path.join(tmp, "hermes")
conf = os.path.join(tmp, "disabled.json")
open(fake, "w").write(f"""#!/usr/bin/env python3
import json, os, sys
f = {conf!r}
a = sys.argv[1:]
if a[:3] == ["config", "get", "skills.disabled"]:
    for n in (json.load(open(f)) if os.path.exists(f) else []): print("  - " + n)
    print("warning: not a recognized key")
elif a[:3] == ["config", "set", "--force"] and a[3] == "skills.disabled":
    open(f, "w").write(a[4])
    open(f + ".calls", "a").write("set\\n")
else:
    sys.exit(2)
""")
os.chmod(fake, 0o755)
os.environ.update(PAQUETES_CATALOG=os.path.join(here, "skill_packs.json"), PAQUETES_STATE=os.path.join(tmp, "paquetes.json"), PAQUETES_HERMES=fake,
                  PAQUETES_SOUL=os.path.join(tmp, "SOUL.md"), PAQUETES_GENCAP=os.path.join(here, "gen_capabilities.py"))   # never the real ~/.hermes
sys.path.insert(0, here)
import skill_packs as sp

fails = []
def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok: fails.append(name)
def run(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = sp.main(list(argv))
    return code, buf.getvalue()
def disabled(): return set(json.load(open(conf))) if os.path.exists(conf) else set()
def calls(): return open(conf + ".calls").read().count("set") if os.path.exists(conf + ".calls") else 0

cat = sp.load_catalog()
sp.GATEWAYS = os.path.join(tmp, "gateways.json")          # no "maquinas" block: that config-gated pack (machines) does not exist here
gated = set().union(*[set(p["skills"]) for p in cat["packs"].values() if p.get("gateway_config")])
base, packs = set(cat["base"]["skills"]), cat["packs"]
every = set().union(*[set(p["skills"]) for p in packs.values()])
retired = set(cat.get("retired") or [])          # off everywhere
every |= retired
check("catalog: no skill is both in the base and in a pack", not (base & every))
check("catalog: hermes-agent is in the base (it cannot be switched off)", "hermes-agent" in base)
check("catalog: the base holds what the operator named (browsing, YouTube, speech to text)",
      {"browser-exec", "downloads", "youtube-content", "audio-transcription"} <= base)
check("catalog: microsoft-office is in a pack, not in the base", "microsoft-office" in packs["office"]["skills"] and "microsoft-office" not in base)

code, out = run("apply")
check("legacy (no choice file): only the skills of config-gated packs the stack lacks are disabled", code == 0 and disabled() == gated | retired and "machines" in gated)
code, out = run("list")
check("legacy list says everything is on and hides a config-gated pack", code == 0 and ES["all_on"] in out
      and out.count("✅") == len([p for p in packs.values() if not p.get("gateway_config")]) and "machines" not in out)
code, out = run("on", "machines")
check("a config-gated pack cannot be switched on without its config", code == 2 and ES["unknown"] + "machines" in out)
json.dump({"maquinas": {"url": "x", "machines": {"pc": {}}}}, open(sp.GATEWAYS, "w"))
code, out = run("list")
check("with the operator's config the pack is listed", code == 0 and "machines" in out)
os.unlink(sp.GATEWAYS)
if os.path.exists(conf):
    os.unlink(conf)
code, out = run("apply", "--first-boot")
check("first boot: only the base, every pack skill disabled, and the choice is saved",
      code == 0 and disabled() == every and sp.load_state() == set() and "only the base" in out)
check("first boot: no base skill and no essential skill is ever disabled", not (disabled() & base) and "hermes-agent" not in disabled())
n = calls()
run("apply")
check("apply again: unchanged, nothing written", calls() == n)
code, out = run("on", "jobs")
check("on: that pack's skills are enabled, the rest stay off", code == 0 and not (disabled() & {"job-search", "job-portal-scraping"}) and "microsoft-office" in disabled() and "jobs" in out)
code, out = run("on", "office", "editing")
check("on several at once", code == 0 and not (disabled() & {"microsoft-office", "pdf", "video-processing", "effectcraft"}) and "job-search" not in disabled())
code, out = run("off", "office")
check("off: its skills are disabled again, the others keep their state", code == 0 and {"microsoft-office", "box"} <= disabled() and "video-processing" not in disabled())
check("pdf is in jobs too: it stays on while jobs is on, though office is off", "pdf" not in disabled())
code, out = run("on", "nope")
check("unknown pack: refused with the list, nothing changed", code == 2 and ES["unknown"] + "nope" in out and "jobs" in out and "video-processing" not in disabled())
code, out = run("on")
check("on without a name: refused", code == 2)
code, out = run("set", "creative")
check("set: exactly that pack", code == 0 and sp.load_state() == {"creative"} and "image-requests" not in disabled() and "video-processing" in disabled())
code, out = run("set", "--none")
check("set --none: only the base", code == 0 and sp.load_state() == set() and disabled() == every)
# a skill that lives in two packs stays on while either is on
cat2 = json.loads(json.dumps(cat)); cat2["packs"]["jobs"]["skills"].append("pdf")
check("a skill in two packs is disabled only when both are off",
      "pdf" not in sp.disabled_skills(cat2, {"jobs"}) and "pdf" in sp.disabled_skills(cat2, set()) and "pdf" not in sp.disabled_skills(cat2, {"office"}))
check("a skill in no pack is never in the disabled list", "location-pin-tracking" not in sp.disabled_skills(cat, set()))
os.unlink(sp.STATE)
open(sp.STATE, "w").write("not json")
check("a broken choice file is treated as no choice (legacy), not a crash", sp.load_state() is None)
# packs that need a key of the person's own (CAPABILITIES.md): the catalog names the service, the listing says what is missing
envf = os.path.join(tmp, "env")
sp.ENVFILE = envf
cat3 = json.loads(json.dumps(cat)); cat3["packs"]["qr"]["needs"] = [{"service": "abusech", "env": "ABUSECH_AUTH_KEY", "optional": True}]
cat3["packs"]["sysadmin"].pop("needs", None)   # this block tests one pack's needs; today's catalog is checked on its own below
check("needs: no .env and no variable means the key is missing", sp.missing_keys(cat3["packs"]["qr"]) != [] and sp.missing_keys(cat3["packs"]["jobs"]) == [])
txt = sp.listing(cat3, {"qr"})
check("needs: the listing marks the pack and says the key is personal", ES["missing_abusech"] in txt and ES["keys_are_yours"] in txt)
cat0 = json.loads(json.dumps(cat))
for pk in cat0["packs"].values(): pk.pop("needs", None)
check("needs: a catalog with no needs prints no key line", "🔑" not in sp.listing(cat0, {"qr"}))
check("needs: today's catalog marks the security pack (abusech, optional) and the sysadmin pack (zabbix, optional), nothing else", ES["security_head"] in sp.listing(cat, set())
      and ES["missing_abusech"] in sp.listing(cat, set()) and ES["missing_zabbix"] in sp.listing(cat, set()) and sp.listing(cat, set()).count(ES["missing_key"] + ":") == 2)
open(envf, "w").write("OTHER=1\nABUSECH_AUTH_KEY=\n")
check("needs: an empty value is still missing", sp.missing_keys(cat3["packs"]["qr"]) != [])
open(envf, "w").write('OTHER=1\nABUSECH_AUTH_KEY="abc123abc123abc123"\n')
check("needs: the key in the stack's .env counts, and the listing stops asking", sp.missing_keys(cat3["packs"]["qr"]) == [] and ES["missing_key"] not in sp.listing(cat3, {"qr"}))
check("needs: the key value is never printed", "abc123" not in sp.listing(cat3, {"qr"}))
json.dump(cat3, open(os.path.join(tmp, "cat3.json"), "w")); sp.CATALOG = os.path.join(tmp, "cat3.json"); os.unlink(envf)
sp.save_state(set())
code, out = run("on", "qr")
check("needs: `on` for a pack with a missing key says so, personal and removable, and still switches it on",
      code == 0 and ES["on_missing"] + " abusech" in out and ES["key_is_yours"] in out and "qr" in out and "gateway services" in out)
code, out = run("on", "jobs")
check("needs: `on` for a pack with no needs adds no key line", code == 0 and ES["on_missing"] not in out)
# renamed packs: servidores -> sysadmin
sp.CATALOG = os.path.join(here, "skill_packs.json"); catr = sp.load_catalog()
check("renamed: an old choice file with servidores counts as sysadmin", "sysadmin" in sp.enabled_packs(catr, {"servidores"}) and "servidores" not in sp.enabled_packs(catr, {"servidores"}))
check("renamed: sysadmin's skills stay on for an old choice", "sysadmin" not in sp.disabled_skills(catr, sp.enabled_packs(catr, {"servidores"})) and "proxmox" not in sp.disabled_skills(catr, sp.enabled_packs(catr, {"servidores"})))
code, out = run("on", "servidores")
check("renamed: `on servidores` switches sysadmin on", code == 0 and "sysadmin" in json.load(open(os.environ["PAQUETES_STATE"]))["packs"])
check("renamed: no renamed name is also a live pack", not set(catr.get("renamed", {})) & set(catr["packs"]))
# renamed packs: equipo -> team (the English name); its block in gateways.json may be "tasks" or the older "tareas"
check("renamed: an old choice file with equipo counts as team", sp.canonical(catr, {"equipo", "jobs"}) == {"team", "jobs"})
# renamed packs: every Spanish pack id -> its English id; a choice file or a command with the older id keeps working
OLDER = {"edicion": "editing", "mundo": "world", "revista": "digest", "creativo": "creative", "empleo": "jobs", "presupuesto": "budget",
         "oficina": "office", "investigacion": "research", "programacion": "programming", "codigos": "qr", "seguridad": "security",
         "electricidad": "electricity", "vehiculos": "vehicles", "sitio": "website", "ocio": "idle", "difusion": "broadcast",
         "maquinas": "machines", "lugar": "place"}
check("renamed: every older Spanish pack id maps to its English pack", all(catr["renamed"].get(o) == n and n in catr["packs"] for o, n in OLDER.items()))
check("renamed: no pack id is still Spanish", not set(catr["packs"]) & set(OLDER))
check("renamed: an old choice file keeps the same packs on",
      sp.enabled_packs(catr, {"empleo", "oficina", "creativo", "sitio"}) == {"jobs", "office", "creative", "website"})
check("renamed: the skills of an old choice stay on", sp.disabled_skills(catr, sp.enabled_packs(catr, {"empleo"})) == sp.disabled_skills(catr, {"jobs"}))
code, out = run("on", "oficina")
check("renamed: `on oficina` switches office on, saved under the English id", code == 0 and "office" in json.load(open(os.environ["PAQUETES_STATE"]))["packs"]
      and "oficina" not in json.load(open(os.environ["PAQUETES_STATE"]))["packs"])
code, out = run("off", "office")
check("renamed: `off office` switches it off", code == 0 and "office" not in json.load(open(os.environ["PAQUETES_STATE"]))["packs"])
speak("en")   # a translated title may hold one of these words: the ids are looked for in the English listing
code, out = run("list")
speak("es")
check("renamed: the listing shows the English ids only", code == 0 and "jobs" in out and not any(f" {o}" in out for o in ("empleo", "oficina", "edicion", "creativo")))
_gw = sp.GATEWAYS
for blk_ in ("tasks", "tareas"):
    json.dump({blk_: {"url": "https://g.example", "repo": "o/tareas", "me": "bot-x"}}, open(os.path.join(tmp, "gw-team.json"), "w"))
    sp.GATEWAYS = os.path.join(tmp, "gw-team.json")
    check(f"team pack: available with a \"{blk_}\" block, and an old choice of equipo keeps it on", sp.available(catr["packs"]["team"]) and "team" in sp.enabled_packs(catr, {"equipo"}))
json.dump({"web": {}}, open(os.path.join(tmp, "gw-team.json"), "w"))
check("team pack: absent where neither block is set", not sp.available(catr["packs"]["team"]) and "team" not in sp.enabled_packs(catr, {"equipo"}))
code, out = run("on", "equipo")
check("renamed: `on equipo` is refused like any pack that does not exist here (no board), never saved as equipo", code == 2 and "equipo" not in json.dumps(json.load(open(os.environ["PAQUETES_STATE"]))))
json.dump({"tareas": {"url": "https://g.example", "repo": "o/tareas", "me": "bot-x"}}, open(os.path.join(tmp, "gw-team.json"), "w"))
code, out = run("on", "equipo")
check("renamed: `on equipo` on a stack with a board switches team on", code == 0 and "team" in json.load(open(os.environ["PAQUETES_STATE"]))["packs"])
sp.GATEWAYS = _gw
# the choice file is readable by the host (0644), and an unreadable one is an error, never "nobody chose" (= every pack on)
sp.save_state({"website"})
check("save_state writes the choice readable by the host (0644)", stat.S_IMODE(os.stat(sp.STATE).st_mode) == 0o644)
if os.geteuid() != 0:
    os.chmod(sp.STATE, 0)
    try:
        sp.load_state()
        check("an unreadable choice file stops with an error", False)
    except SystemExit as e:
        check("an unreadable choice file stops with an error", "permission denied" in str(e))
    os.chmod(sp.STATE, 0o644)
# the capabilities index of SOUL.md follows the packs (refresh_soul): only the operator section, only its index span and "Packs on" line
sp.CATALOG = os.path.join(here, "skill_packs.json"); sp.GATEWAYS = os.path.join(tmp, "gateways.json")
catf = sp.load_catalog()
full_idx = open(os.path.join(here, "capabilities_index.md"), encoding="utf-8").read()
top = "person's notes: ## Capabilities index is a phrase they wrote\n- Packs on: their own line\n"
facts_old = ("## This bot now (read at boot)\n- GPU hosts configured: none\n- Packs on: base (nothing chosen yet: all on); off: none\n"
             "- Service keys set: none; missing: groq")
soul0 = (top + "<!-- bridgeai: operator rules, appended at boot by start_hermes.sh -->\n## How you work here\nrules\n\n"
         + full_idx.rstrip("\n") + "\n" + facts_old + "\n\n## Rules for this bot\n\nextra rules\n")
open(sp.SOUL, "w").write(soul0)
os.chmod(sp.SOUL, 0o640)
sp.save_state(set())
code, out = run("on", "jobs")
soul1 = open(sp.SOUL).read()
check("refresh: `on jobs` cuts the SOUL index to base + jobs (job-search rows in, canal and image rows out, no Packs section)",
      code == 0 and "| job-search" in soul1 and "gateway canal" not in soul1 and "gateway image" not in soul1 and "### Packs" not in soul1)
check("refresh: the text above the operator marker is untouched", soul1.startswith(top + "<!-- bridgeai: operator rules"))
check("refresh: the facts' Packs line follows the choice, the other facts lines stay",
      "\n- Packs on: base, jobs; off: " in soul1 and "- GPU hosts configured: none\n" in soul1 and "- Service keys set: none; missing: groq" in soul1)
check("refresh: the per-bot rules after the facts stay, the file mode stays",
      soul1.endswith("\n\n## Rules for this bot\n\nextra rules\n") and stat.S_IMODE(os.stat(sp.SOUL).st_mode) == 0o640)
check("refresh: the layout is the boot's (index, one newline, facts)", "pdftoppm -png`.\n## This bot now" in soul1)
code, out = run("on", "broadcast")
code, out = run("off", "jobs")
soul2 = open(sp.SOUL).read()
check("refresh: `off jobs` takes its rows out again", code == 0 and "| job-search" not in soul2 and "- Packs on: base; off: " in soul2)
run("apply")
check("refresh: apply with nothing changed leaves the file byte-identical", open(sp.SOUL).read() == soul2)
os.unlink(sp.STATE)
run("apply")
check("refresh: legacy (no choice) puts every row back", "| canal" in open(sp.SOUL).read() and "nothing chosen yet: all on" in open(sp.SOUL).read())
open(sp.SOUL, "w").write(soul0)
sp.save_state(set())
_h = sp.HERMES
sp.HERMES = os.path.join(tmp, "no-such-hermes")
code, out = run("on", "jobs")
sp.HERMES = _h
check("refresh: when apply fails the SOUL is left as it was (the next boot applies both)",
      code == 1 and ES["next_start"] in out and open(sp.SOUL).read() == soul0)
open(sp.SOUL, "w").write("no marker here\n## Capabilities index\n- x\n")
sp.save_state({"jobs"})
check("refresh: a SOUL without the operator marker is never touched", sp.refresh_soul(catf, {"jobs"}) is False and open(sp.SOUL).read().startswith("no marker"))
open(sp.SOUL, "w").write(soul0)
_g = sp.GENCAP
sp.GENCAP = os.path.join(tmp, "missing_gencap.py")
check("refresh: a missing generator changes nothing and raises nothing", sp.refresh_soul(catf, {"jobs"}) is False and open(sp.SOUL).read() == soul0)
sp.GENCAP = _g
os.unlink(sp.SOUL)
code, out = run("on", "jobs")
check("refresh: no SOUL.md at all: on still works", code == 0 and not os.path.exists(sp.SOUL))
check("refresh: no temp file is left behind", not [f for f in os.listdir(tmp) if "paquetes-tmp" in f])
# languages: the catalog is English; every other language has each pack's title and about, and its phrases are read from its data file
sp.CATALOG = os.path.join(here, "skill_packs.json")
catl = sp.load_catalog()
entries = {"base": catl["base"], **catl["packs"]}
want = {f"{field}.{n}" for n, p in catl["packs"].items() for field in ("title", "about")} | {"about.base"}
data = {c: locale_file(c, "skill_packs.data.json") for c in ("en", "es", "ru")}
for c, table in data.items():
    check(f"{c}: a title and an about for every pack of the catalog", {k for k in table if not k.startswith("hints.")} == want)
    check(f"{c}: phrases only for packs of the catalog, each a valid pattern", all(k[len("hints."):] in catl["packs"] and all(re.compile(h) for h in v)
                                                                             for k, v in table.items() if k.startswith("hints.")))
check("en data is the catalog's own text", all(data["en"][k] == entries[k.split(".", 1)[1]][k.split(".", 1)[0]] for k in want))
for c, texts in (("es", ES), ("ru", RU)):
    for pack, said in texts["said"].items():
        phrases = catl["packs"][pack].get("hints", []) + data[c].get(f"hints.{pack}", [])
        for line in said:
            check(f"{c}: {pack} phrase {line!r} points to the pack", bool(re.search("|".join(f"(?:{h})" for h in phrases), line, re.I)))
sp.GATEWAYS = os.path.join(tmp, "no-gateways.json")
for c, texts in (("es", ES), ("ru", RU), ("en", EN)):
    speak(c)
    out = sp.listing(catl, set())
    check(f"{c}: the listing is in the person's language", out.startswith(texts["base_head"]) and texts["vehicles_title"] in out)
speak(None)
check("no language set anywhere: English", sp.listing(catl, set()).startswith(EN["base_head"]))
json.dump({"lang": "ru"}, open(sp.GATEWAYS, "w"))
check("with no preference of the person, the stack's language", sp.listing(catl, set()).startswith(RU["base_head"]))
os.unlink(sp.GATEWAYS)
speak("es")
_real = sp.L
sp.L = sp._lang_module(places=(os.path.join(tmp, "no-packs", "aibridge_lang.py"),))
out = sp.listing(catl, set())
check("without the language packs (a host that did not get them): English", out.startswith(EN["base_head"]) and EN["vehicles_title"] in out
      and "{" not in out)
sp.L = _real
print("\n".join(fails) or "skill_packs_selftest: all ok")
_cat = {"base": {"skills": ["a"]}, "retired": ["old"], "packs": {"p": {"skills": ["b", "old"]}}}
check("a retired skill is off even when a pack that lists it is on", "old" in sp.disabled_skills(_cat, ["p"]) and "b" not in sp.disabled_skills(_cat, ["p"]))
check("the real catalog retires claude-design (superseded by frontend-design), even with every pack on", "claude-design" in sp.disabled_skills(cat, list(cat["packs"])))
sys.exit(1 if fails else 0)
