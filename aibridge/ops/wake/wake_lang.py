"""aibridge_lang for the waker and its modules, which run on the Docker host, outside the bot's image.

Messages are written in English in the code and translated by the language packs (locales/README.md). aibridge_lang.py
and locales/ are the repository's (aibridge/ on the host, sent by ops/deploy_ops.sh and ops/redeploy_router.sh), else
the copy installed in /usr/local/lib/aibridge. Without them every message stays in English.
"""
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLACES = (os.path.dirname(os.path.dirname(HERE)), "/usr/local/lib/aibridge")


class _English:
    """Stands in for aibridge_lang where it is not installed: every message is the source text, English."""
    mark = staticmethod(lambda text: text)
    markc = staticmethod(lambda context, text: text)
    choose = staticmethod(lambda *wanted, langs=None: "en")

    @staticmethod
    def data(area, code):
        """A language's <area>.data.json (what code matches, such as old formats), read without aibridge_lang."""
        for folder in PLACES:
            try:
                with open(os.path.join(folder, "locales", code, f"{area}.data.json"), encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, ValueError):
                pass
        return {}

    @staticmethod
    def tr(text, code=None, /, **values):
        return re.sub(r"\{([A-Za-z_]\w*)\}", lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)

    @classmethod
    def trc(cls, context, text, code=None, /, **values):
        return cls.tr(text, code, **values)

    @classmethod
    def trnc(cls, context, one, other, n, code=None, /, **values):
        values.setdefault("n", n)
        return cls.tr(one if abs(n) == 1 else other, code, **values)


def _load(places=PLACES):
    for folder in places:
        path = os.path.join(folder, "aibridge_lang.py")
        if os.path.isfile(path):
            try:
                spec = importlib.util.spec_from_file_location("aibridge_lang", path)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
            except Exception as exc:     # a broken copy never stops the waker: it speaks English
                print(f"wake_lang: cannot load {path}: {type(exc).__name__}", file=sys.stderr, flush=True)
    return _English()


L = _load()
