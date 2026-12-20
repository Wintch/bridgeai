#!/usr/bin/env python3
"""files: find what was delivered or downloaded, even when it is gone; delete only with a record (the program is archivo.py, installed as
/usr/local/bin/archivo; `files` is its English name).

  files search <words...> [--audio] [--subs]   files on disk AND everything ever sent in this chat history (MEDIA: lines), plus
                                          deletions made with `files delete`; typos and accents do not matter;
                                          subtitles only if nothing else matches or with --subs
  files list [N]                          the last N deliveries (default 20), newest first
  files delete <path> --reason "text"     the ONLY way to delete a file of the person's: it writes a tombstone first

Why. Once the agent told the person "I have nothing" about two videos that were in /workdir/descargas (its file
search is a case-sensitive whole-name glob), and 33 trailers kept in /tmp vanished when the container was recreated, with
nothing left to say they had existed. 84 % of the 215 files delivered were in places erased on recreate.
The conversation history persists and keeps every `MEDIA:` path with its time, so it is the record: this reads it. A file
that was delivered and is no longer on disk is reported as LOST (with the source link when the name carries a YouTube
id), a deliberate deletion as DELETED (with the reason), and when nothing matches the closest names are listed.
The words of the listing are in the person's language (locales/README.md; English when there is none).
"""
import datetime, difflib, hashlib, importlib.util, json, os, re, sqlite3, sys, unicodedata

DB = os.environ.get("ARCHIVO_DB", "/root/.hermes/state.db")
ROOT = os.environ.get("ARCHIVO_ROOT", "/workdir")
TOMB = os.path.join(ROOT, ".entregas", "borrados.jsonl")
SUBTITLE_EXT = (".srt", ".vtt")
SKIP_DIRS = {"venvs", "node_modules", ".git", "__pycache__", ".copias", ".entregas", ".cache"}
MEDIA = re.compile(r"MEDIA:(/[^\n]+)")
YT_ID = re.compile(r"\[([A-Za-z0-9_-]{11})\]")


def _lang_module():
    """aibridge_lang.py: beside this file (the repo), else where the image installs it."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "aibridge_lang.py"), "/usr/local/lib/aibridge/aibridge_lang.py"):
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("aibridge_lang", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise SystemExit("archivo: aibridge_lang.py is not installed")


L = _lang_module()

def norm(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def score(query_tokens, name):
    """0..1: how well every query word is found in the name (substring or a close spelling)."""
    n = norm(name)
    words = n.split()
    best = []
    for q in query_tokens:
        if q in n:
            best.append(1.0)
        else:
            best.append(max([difflib.SequenceMatcher(None, q, w).ratio() for w in words] or [0.0]))
    return (sum(best) / len(best), min(best)) if best else (0.0, 0.0)


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def when(ts):
    return datetime.datetime.fromtimestamp(ts).strftime("%d/%m %H:%M")


def source_of(path):
    m = YT_ID.search(os.path.basename(path))
    return f"https://youtu.be/{m.group(1)}" if m else None


def deliveries():
    """path -> time of the FIRST time it was sent in the conversation history (oldest first)."""
    seen = {}
    try:
        db = sqlite3.connect(f"file:{DB}?immutable=1", uri=True)
        for ts, content in db.execute("select timestamp, content from messages where role='assistant' and content like '%MEDIA:%' order by timestamp"):
            for p in MEDIA.findall(content or ""):
                seen.setdefault(p.strip(), ts)
    except sqlite3.Error as e:
        print(f"archivo: could not read the history ({e}); showing disk only", file=sys.stderr)
    return seen


def tombstones():
    out = []
    try:
        for line in open(TOMB):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    return out


def disk_files():
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if not f.startswith("."):
                yield os.path.join(base, f)


def is_voice(path):
    return "/audio/" in path or path.endswith((".ogg", ".opus")) and "tts_" in os.path.basename(path)


def buscar(words, audio=False, subs=False):
    q = norm(" ".join(words)).split()
    if not q:
        print("files search: give a few words of the name")
        return 2
    sent = deliveries()
    rows = {}   # path -> dict
    for p in disk_files():
        rows[p] = {"path": p, "exists": True, "sent": sent.get(p), "size": os.path.getsize(p)}
    for p, ts in sent.items():
        if (audio or not is_voice(p)) and p not in rows:
            rows[p] = {"path": p, "exists": os.path.exists(p), "sent": ts, "size": os.path.getsize(p) if os.path.exists(p) else None}
    scored = []
    for r in rows.values():
        mean, low = score(q, os.path.basename(r["path"]))
        scored.append((mean, low, r))
    gone = []
    for t in tombstones():
        mean, low = score(q, t.get("name", ""))
        gone.append((mean, low, t))
    lang = L.for_person()
    exists, lost, deleted = (L.trc("file state", "EXISTS", lang), L.trc("file state", "LOST", lang), L.trc("file state", "DELETED", lang))
    hits = sorted([x for x in scored if x[0] >= 0.8 and x[1] >= 0.75], key=lambda x: (-x[0], x[2]["path"]))
    media = [x for x in hits if not x[2]["path"].endswith(SUBTITLE_EXT)]
    if media and not subs:   # a film search should not be buried under the subtitles of a channel that mentions the title
        hits = media
    ghits = [x for x in gone if x[0] >= 0.8 and x[1] >= 0.75]
    for _, _, r in hits[:20]:
        src = source_of(r["path"])
        if r["exists"]:
            state = exists
            extra = L.tr("sent {when}", lang, when=when(r["sent"])) if r["sent"] else L.tr("no record that it was sent", lang)
        else:
            where = (L.tr("it was outside /workdir and is lost when the container is recreated", lang)
                     if not r["path"].startswith("/workdir") else L.tr("no longer on disk", lang))
            state, extra = lost, L.tr("sent {when}; {where}", lang, when=when(r["sent"]), where=where)
        size = f"  {human(r['size'])}" if r["size"] is not None else ""
        tail = ""
        if src:
            tail = "  " + (L.tr("source {url} (can be downloaded again)", lang, url=src) if not r["exists"] else L.tr("source {url}", lang, url=src))
        print(f"{state}  {r['path']}{size}  {extra}{tail}")
    for _, _, t in ghits:
        note = L.tr("deleted {when}  reason: {reason}", lang, when=when(t["ts"]), reason=t.get("motivo", "?"))
        print(f"{deleted}  {t['path']}  {human(t.get('size', 0))}  {note}" +
              ("  " + L.tr("source {url}", lang, url=t["source"]) if t.get("source") else ""))
    if not hits and not ghits:
        near = sorted([x for x in scored + gone if x[0] >= 0.5], key=lambda x: -x[0])[:5]
        print(L.tr("NO exact MATCH.", lang) + " " + (L.tr("Similar:", lang) if near else L.tr("Nothing similar either.", lang)))
        for _, _, r in near:
            path = r.get("path")
            there = L.tr("(exists)", lang) if os.path.exists(path) else L.tr("(no longer there)", lang)
            print(f"  {L.trc('file state', 'similar', lang)}  {path}  {there}")
    else:
        print("-> Say clearly what exists, what was sent and is gone, and give the source link; offer to resend or download again. "
              f"Never say there is nothing if there are {lost} or {deleted} lines.")
    return 0


def lista(n=20):
    sent = sorted(deliveries().items(), key=lambda kv: -kv[1])
    shown = 0
    lang = L.for_person()
    exists, lost = L.trc("file state", "EXISTS", lang), L.trc("file state", "LOST", lang)
    width = max(len(exists), len(lost))
    for p, ts in sent:
        if is_voice(p):
            continue
        print(f"{when(ts)}  {(exists if os.path.exists(p) else lost).ljust(width)}  {p}")
        shown += 1
        if shown >= n:
            break
    return 0


def borrar(path, motivo):
    path = os.path.abspath(path)
    if not motivo:
        print("files delete: --reason is required (it is written down)")
        return 2
    if not (path.startswith(ROOT.rstrip("/") + "/") and os.path.isfile(path)):
        print(f"files delete: {path} is not a file under {ROOT}")
        return 2
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    rec = {"path": path, "name": os.path.basename(path), "size": os.path.getsize(path), "sha256": h.hexdigest(),
           "ts": datetime.datetime.now().timestamp(), "motivo": motivo, "source": source_of(path)}
    os.makedirs(os.path.dirname(TOMB), exist_ok=True)
    with open(TOMB, "a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    os.remove(path)
    lang = L.for_person()
    print(L.trc("file state", "DELETED", lang) + " " + L.tr("{path} ({size}); recorded in {file}", lang, path=path, size=human(rec["size"]), file=TOMB))
    return 0


# The English sub-commands and --reason (shown); the older Spanish ones stay accepted, hidden (the controls plugin and bots' memories use them).
SUB_EN = {"search": "buscar", "list": "lista", "delete": "borrar"}


def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, rest = SUB_EN.get(argv[0], argv[0]), ["--motivo" if a == "--reason" else a for a in argv[1:]]
    if cmd == "buscar":
        audio, subs = "--audio" in rest, "--subs" in rest
        return buscar([w for w in rest if w not in ("--audio", "--subs")], audio, subs)
    if cmd == "lista":
        return lista(int(rest[0]) if rest and rest[0].isdigit() else 20)
    if cmd == "borrar" and rest:
        motivo = rest[rest.index("--motivo") + 1] if "--motivo" in rest and rest.index("--motivo") + 1 < len(rest) else ""
        return borrar(rest[0], motivo)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
