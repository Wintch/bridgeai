#!/usr/bin/env python3
"""start_hermes.sh prompt refresh: when what builds the system prompt changed since the last boot (SOUL.md, the skills block of
config.yaml, the image's skill list), the boot runs `hermes sessions refresh-prompts` once, so continuing conversations on any platform
(a web chat too) stop offering a retired skill or following an old SOUL; nothing runs on an ordinary wake, a brand-new stack only
writes the stamp, and a failed refresh is tried again at the next boot. The block runs on its own with a stub `hermes`.

Run from anywhere:  python3 -I start_hermes_prompt_refresh_selftest.py
"""
import os, re, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SH = open(os.path.join(HERE, "start_hermes.sh")).read()
FAIL = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        FAIL.append(name)


m = re.search(r"^PROMPT_VIEW_STAMP=.*?^unset _pv\n", SH, re.S | re.M)
check("the prompt refresh block is found", m is not None)
if not m:
    print("\n".join(FAIL))
    sys.exit(1)
block = m.group(0)
check("it runs after the skill packs are applied (skills.disabled is final) and before the gateway starts",
      SH.index("paquetes apply --first-boot") < m.start() < SH.index("hermes gateway run &"))
check("it runs after SOUL.md is written", SH.rindex('> "$HOME/.hermes/SOUL.md"', 0, m.start()) < m.start())
check("its CLI call is not a cfg_set line (the boot-config stamp, which skips the whole set block, must not hide it)",
      not re.search(r"^\s*(cfg_set|hermes config set)", block, re.M))

with tempfile.TemporaryDirectory() as tmp:
    home, per = os.path.join(tmp, "home"), os.path.join(tmp, "persist")
    os.makedirs(os.path.join(home, ".hermes"))
    os.makedirs(per)
    log = os.path.join(tmp, "calls")

    def write(name, text):
        with open(os.path.join(home, ".hermes", name), "w") as f:
            f.write(text)

    def boot(first=0, rc=0):
        stub = f'hermes() {{ echo "$*" >> {log}; return {rc}; }}\ntimeout() {{ shift; "$@"; }}\n'
        env = {"PATH": os.environ["PATH"], "HOME": home}
        r = subprocess.run(["bash", "-uc", stub + f'PERSIST_DIR={per}; FIRST_BOOT={first}\n' + block], env=env,
                           capture_output=True, text=True, timeout=30)
        calls = open(log).read().splitlines() if os.path.exists(log) else []
        if os.path.exists(log):
            os.unlink(log)
        return r.returncode, calls, r.stderr

    def stamp():
        try:
            return open(os.path.join(per, ".prompt-view")).read().strip()
        except OSError:
            return None

    write("SOUL.md", "rules v1\n")
    write("config.yaml", "model:\n  default: x\nskills:\n  disabled:\n  - claude-design\n  - docx\ndisplay:\n  language: es\n")
    rc, calls, _ = boot(first=1)
    check("a brand-new stack: no refresh (nothing to refresh), the stamp is written", rc == 0 and calls == [] and stamp())
    rc, calls, _ = boot()
    check("an ordinary wake with nothing changed: no CLI call at all", rc == 0 and calls == [])

    write("config.yaml", "model:\n  default: x\nskills:\n  disabled:\n  - claude-design\n  - docx\n  - airtable\ndisplay:\n  language: es\n")
    before = stamp()
    rc, calls, err = boot()
    check("skills.disabled changed (a skill retired, a pack switched off): every continuing conversation is asked to refresh",
          rc == 0 and calls == ["sessions refresh-prompts"] and stamp() != before and "rebuild their system prompt" in err, f"{calls}")
    rc, calls, _ = boot()
    check("and only once: the next wake does nothing", calls == [])

    write("config.yaml", "model:\n  default: y\nskills:\n  disabled:\n  - claude-design\n  - docx\n  - airtable\ndisplay:\n  language: ru\n")
    rc, calls, _ = boot()
    check("other config keys (model, language) do not count: they are not the prompt's skills or rules", calls == [])

    write("SOUL.md", "rules v2\n")
    rc, calls, _ = boot(rc=1)
    check("SOUL changed but the refresh failed: the boot goes on, says so, and the stamp is left for the next boot",
          rc == 0 and calls == ["sessions refresh-prompts"])
    rc, calls, _ = boot()
    check("the next boot tries again and then stamps", calls == ["sessions refresh-prompts"])
    rc, calls, _ = boot()
    check("then nothing", calls == [])

    with open(os.path.join(per, ".image-skills.json"), "w") as f:
        f.write('{"devops/hub/SKILL.md": "abc"}')
    rc, calls, _ = boot()
    check("the image's skill list changed (a new image with other skills): refresh", calls == ["sessions refresh-prompts"])

    os.unlink(os.path.join(home, ".hermes", "config.yaml"))
    rc, calls, _ = boot()
    check("a missing config.yaml never breaks the boot", rc == 0)

print("\n".join(FAIL) or "start_hermes_prompt_refresh_selftest: all ok")
sys.exit(1 if FAIL else 0)
