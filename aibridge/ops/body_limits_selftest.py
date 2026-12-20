#!/usr/bin/env python3
"""ops/body_limits.py: the repo's own web path passes (per-person stack, main stack, guest), and each rule fails on a made-up layer that
breaks it. No Docker, no network: python3 -I ops/body_limits_selftest.py"""
import os, sys
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, tempfile
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: sys.exit(143))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import body_limits as B

fails = []
def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok: fails.append(name)

rows = {r["stack"]: r for r in B.repo_rows()}
print(B.table(rows.values()))
check("the repo's three shapes pass", all(not r["problems"] for r in rows.values()) and set(rows) == {"main", "stack", "guest"})
st = rows["stack"]
check("per-person stack: nginx 2 GB > shrunk photo > request 96 MB, transport 256 MB", st["nginx"] == 2 * 1024 ** 3 and st["request"] == 96 * B.MB
      and st["transport"] == 256 * B.MB and st["photo"] and st["photo"] + B.TEXT_HEADROOM <= st["request"])
check("main stack: no image box, the image's default request cap", rows["main"]["photo"] is None and rows["main"]["request"] == 32 * B.MB)
facts = B.patch_facts()
check("the patches refuse in es/ru/en and drop old images", facts["translated"] and facts["drops_old_images"] and facts["transport_default"] == 256 * B.MB)

untranslated = dict(facts, translated=False)
check("a request cap below nginx with an English refusal fails", any("not translated" in p for p in B.layers("x", 2 * 1024 ** 3, None, 256 * B.MB, 96 * B.MB, None, untranslated)["problems"]))
check("the same cap with the translated refusal passes", not B.layers("x", 2 * 1024 ** 3, None, 256 * B.MB, 96 * B.MB, None, facts)["problems"])
check("no web front (a guest): nothing to translate for", not B.layers("g", None, None, 256 * B.MB, 96 * B.MB, None, untranslated)["problems"])
check("a shrunk photo that does not fit the request cap fails", any("does not fit" in p for p in B.layers("x", 2 * 1024 ** 3, (2560, 2560), 256 * B.MB, 20 * B.MB, None, facts)["problems"]))
check("nginx below a shrunk photo fails (its 413 is English)", any("nginx" in p for p in B.layers("x", 10 * 1024 ** 2, (2560, 2560), 256 * B.MB, 96 * B.MB, None, facts)["problems"]))
check("transport below the request cap is raised to it (the patch does the same), never a smaller transport",
      B.layers("x", None, None, 10 * B.MB, 96 * B.MB, None, facts)["transport"] == 96 * B.MB)
check("a transport cap that needs more than half the brain's memory fails", any("memory" in p or "MB, over half" in p for p in B.layers("x", None, None, 1000 * B.MB, 96 * B.MB, 2560 * 1024 ** 2, facts)["problems"]))

check("sizes parse like nginx", B.parse_size("2g") == 2 * 1024 ** 3 and B.parse_size("64m") == 64 * 1024 ** 2 and B.parse_size("1k") == 1024 and B.parse_size("x") is None)
check("nginx default when the directive is missing is 1 MB", B.nginx_cap("server { listen 80; }") == 1024 ** 2)
block = '    environment:\n      A: "${A:-96}"\n      B: "${B}"\n      C: "2560"\n'
check("compose values: default of ${VAR:-x}, none for ${VAR}, a literal", B.env_value(block, "A") == "96" and B.env_value(block, "B") is None
      and B.env_value(block, "C") == "2560" and B.env_value(block, "D") is None)

print("\n".join(fails) or "body_limits_selftest: all ok")
sys.exit(1 if fails else 0)
