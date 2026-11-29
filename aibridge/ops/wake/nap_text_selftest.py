#!/usr/bin/env python3
"""Offline test of the line a person gets when they write to a sleeping bot (waker.py nap_text): the operator's wording in es/ru/en, the
time in words with each language's plural, and Spanish for an unknown language. No docker, no server.

Run from anywhere:  python3 -I ops/wake/nap_text_selftest.py
"""
import importlib.util, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("waker", os.path.join(HERE, "waker.py"))
w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
ok = True
def chk(got, want, what):
    global ok; good = got == want; ok &= good
    print(("ok   " if good else "FAIL ") + what + ("" if good else f": got {got!r}, want {want!r}"), flush=True)

chk(w.nap_text("es", 25), "😴 Me eché una siesta, dame 25 segundos y estoy.", "es: the operator's wording, seconds in words")
chk(w.nap_text("es", 1), "😴 Me eché una siesta, dame 1 segundo y estoy.", "es: one second is singular")
chk(w.nap_text("es", 150), "😴 Me eché una siesta, dame 2 minutos y estoy.", "es: from 90 s on, whole minutes")
chk(w.nap_text("ru", 21), "😴 Я вздремнул, дай мне 21 секунду, и я на месте.", "ru: 21 takes the singular accusative")
chk(w.nap_text("ru", 62), "😴 Я вздремнул, дай мне 62 секунды, и я на месте.", "ru: 2-4 take the paucal")
chk(w.nap_text("ru", 25), "😴 Я вздремнул, дай мне 25 секунд, и я на месте.", "ru: 5-20 take the genitive plural")
chk(w.nap_eta("ru", 11 * 60), "11 минут", "ru: 11 is plural, not singular")
chk(w.nap_eta("ru", 12 * 60), "12 минут", "ru: 12-14 are plural, not paucal")
chk(w.nap_eta("ru", 21 * 60), "21 минуту", "ru: 21 minutes singular")
chk(w.nap_text("en", 1), "😴 I took a nap, give me 1 second and I'm here.", "en: singular")
chk(w.nap_text("en", 600), "😴 I took a nap, give me 10 minutes and I'm here.", "en: minutes")
chk(w.nap_text("pt", 30), w.nap_text("es", 30), "an unknown language gets Spanish")
chk(w.nap_eta("es", 0), "1 segundo", "never zero")
print("all nap text tests passed" if ok else "SOME NAP TEXT TESTS FAILED")
sys.exit(0 if ok else 1)
