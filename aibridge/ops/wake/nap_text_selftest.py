#!/usr/bin/env python3
"""Offline test of the line a person gets when they write to a sleeping bot (waker.py nap_text): the operator's wording in es/ru/en, the
time in words with each language's plural, and English for an unknown language. No docker, no server.

Run from anywhere:  python3 -I ops/wake/nap_text_selftest.py
"""
import importlib.util, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("waker", os.path.join(HERE, "waker.py"))
w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
ES, RU = (w.L.data("ops.wake.nap_text_selftest", code) for code in ("es", "ru"))   # what is expected in a language that is not English
ok = True
def chk(got, want, what):
    global ok; good = got == want; ok &= good
    print(("ok   " if good else "FAIL ") + what + ("" if good else f": got {got!r}, want {want!r}"), flush=True)

chk(w.nap_text("es", 25), ES["nap_25"], "es: the operator's wording, seconds in words")
chk(w.nap_text("es", 1), ES["nap_1"], "es: one second is singular")
chk(w.nap_text("es", 150), ES["nap_150"], "es: from 90 s on, whole minutes")
chk(w.nap_text("ru", 21), RU["nap_21"], "ru: 21 takes the singular accusative")
chk(w.nap_text("ru", 62), RU["nap_62"], "ru: 2-4 take the paucal")
chk(w.nap_text("ru", 25), RU["nap_25"], "ru: 5-20 take the genitive plural")
chk(w.nap_eta("ru", 11 * 60), RU["eta_11min"], "ru: 11 is plural, not singular")
chk(w.nap_eta("ru", 12 * 60), RU["eta_12min"], "ru: 12-14 are plural, not paucal")
chk(w.nap_eta("ru", 21 * 60), RU["eta_21min"], "ru: 21 minutes singular")
chk(w.nap_text("en", 1), "😴 I took a nap, give me 1 second and I'm here.", "en: singular")
chk(w.nap_text("en", 600), "😴 I took a nap, give me 10 minutes and I'm here.", "en: minutes")
chk(w.nap_text("pt", 30), w.nap_text("en", 30), "an unknown language gets English")
chk(w.nap_eta("es", 0), ES["eta_1s"], "never zero")
# the waker runs on the Docker host, outside the image: the ops deploy sends the language module and its packs, and it writes without them
S = w.wake_lang._English
chk((S.choose("es"), S.tr("back in {n} s", "es", n=3), S.trc("x", "a", "es"), S.trnc("x", "{n} second", "{n} seconds", 2, "es")),
    ("en", "back in 3 s", "a", "2 seconds"), "without aibridge_lang.py the stand-in writes the English source")
chk("git ls-files ops stacks guests aibridge_lang.py locales " in open(os.path.join(HERE, "..", "deploy_ops.sh")).read(), True,
    "the ops deploy sends aibridge_lang.py and locales/ to the Docker host")
print("all nap text tests passed" if ok else "SOME NAP TEXT TESTS FAILED")
sys.exit(0 if ok else 1)
