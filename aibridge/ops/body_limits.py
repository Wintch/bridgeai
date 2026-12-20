#!/usr/bin/env python3
"""Body-size limits of every layer on the web chat path, outer to inner, and the rule between them: an inner layer may be smaller than
what the layer outside it lets through ONLY when its refusal is clear and in the person's language. Otherwise a message is lost behind
an English error (a chat with a dozen photos can lose every later message to Hermes's 413).

The path of one chat message with photos, outer to inner:
  1. nginx front of the stack (web/nginx.conf, client_max_body_size): the browser's uploads and chat posts. Its 413 is nginx's English page.
  2. Open WebUI: an attached photo is shrunk in the browser to the FILE_IMAGE_COMPRESSION_WIDTH x HEIGHT box (PersistentConfig: the
     stack's database keeps what it was first seeded with); RAG_FILE_MAX_SIZE caps other files (unset = no cap). With no box a photo is
     as big as the phone made it.
  3. Hermes API server, transport cap (AIBRIDGE_API_MAX_TRANSPORT_MB, patches/api_old_images.py): what a chat request may ARRIVE as.
  4. Hermes API server, request cap (AIBRIDGE_API_MAX_REQUEST_MB, patches/api_max_request.py): what is left after the earlier photos
     were replaced by a line naming their file. Its 413 is translated (es/ru/en) and says what to do.
  5. Router (Hermes -> model): no body cap of its own.

Failures:
  * the transport cap below the request cap;
  * a photo Open WebUI has already shrunk to its box (worst case: an uncompressed RGBA PNG of the box, as base64) plus 1 MB of text
    does not fit the request cap, or nginx refuses it (English page);
  * an inner cap smaller than the outer layer's while its refusal is not translated (the patches lost their texts or no longer use them);
  * the transport cap times 3 (raw bytes, text, parsed JSON) above half of the brain's memory limit.

  body_limits.py                 the repo's three shapes (main stack, per-person stack, guest): table + failures; exit 1 on a failure
  body_limits.py --live          on the Docker host, from ~/aibridge: every stack of ops/wake/stacks.json as it really runs (its brain's
                                 environment, read with docker inspect, and the box its Open WebUI database stores, read-only), as
                                 `CHECK limits.<stack> ok|fail ...` lines for ops/after_batch.py
"""
import ast, json, os, re, sqlite3, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("BODY_LIMITS_ROOT") or os.path.dirname(HERE)
MB = 1_000_000
TEXT_HEADROOM = 1 * MB            # the message's own text, the system prompt and the history without photos


def parse_size(v):
    """nginx-style size ('2g', '64m', '1k', '1048576') in bytes, or None."""
    m = re.fullmatch(r"\s*(\d+)\s*([kKmMgG]?)\s*", str(v or ""))
    if not m:
        return None
    return int(m.group(1)) * {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}[m.group(2).lower()]


def nginx_cap(text):
    m = re.search(r"^\s*client_max_body_size\s+([^;\s]+)\s*;", text or "", re.M)
    return parse_size(m.group(1)) if m else 1024 ** 2          # nginx's own default is 1 MB


def compose_service(text, name):
    """The block of one service of a compose file (2-space service keys), '' when absent."""
    m = re.search(rf"^  {re.escape(name)}:\s*$(.*?)(?=^  [A-Za-z0-9_-]+:\s*$|^[A-Za-z]|\Z)", text, re.M | re.S)
    return m.group(1) if m else ""


def env_value(block, key):
    """The value a compose block gives `key`: a literal, or the default of "${VAR:-default}"; None when unset or with no default."""
    m = re.search(rf"^\s+{re.escape(key)}:\s*\"?([^\"\n#]*)\"?", block, re.M)
    if not m:
        return None
    v = m.group(1).strip()
    d = re.fullmatch(r"\$\{[A-Za-z0-9_]+:?-([^}]*)\}", v)
    if d:
        return d.group(1) or None
    return None if v.startswith("${") else (v or None)


def memory_limit(block):
    m = re.search(r"^\s+memory:\s*\"?(\d+)([MG])", block, re.M)
    return int(m.group(1)) * (1024 ** 2 if m.group(2) == "M" else 1024 ** 3) if m else None


def patch_facts(root=ROOT):
    """What the image's patches do about sizes: their default caps and whether the refusal is translated where it is used."""
    def read(p):
        try:
            return open(os.path.join(root, "patches", p), encoding="utf-8").read()
        except OSError:
            return ""
    req, old = read("api_max_request.py"), read("api_old_images.py")
    # the English text the patch marks, and its es and ru translations in the language packs
    marked = re.search(r'^TOO_LARGE = L\.mark\(((?:\s*"(?:[^"\\\n]|\\.)*")+)\s*\)', req, re.M)
    text = ast.literal_eval("(" + marked.group(1) + ")") if marked else None

    def packed(lang):
        try:
            with open(os.path.join(root, "locales", lang, "patches.api_max_request.json"), encoding="utf-8") as f:
                return bool(text and json.load(f).get(text))
        except (OSError, ValueError):
            return False
    d_req = re.search(r'AIBRIDGE_API_MAX_REQUEST_MB", "(\d+)"', req)
    d_tr = re.search(r'AIBRIDGE_API_MAX_TRANSPORT_MB", "(\d+)"', old)
    return {"request_default": int(d_req.group(1)) * MB if d_req else 10 * MB,
            "transport_default": int(d_tr.group(1)) * MB if d_tr else None,
            "translated": packed("es") and packed("ru") and 'NEW_413 = "_aibridge_too_large_response()"' in req
                          and "return _aibridge_too_large_response()" in old,
            "drops_old_images": "def _aibridge_drop_old_images" in old}


def worst_photo(box):
    """Bytes of the biggest photo Open WebUI can send once shrunk to `box` (w, h): an RGBA PNG that does not compress, as base64."""
    if not box:
        return None
    w, h = box
    return (w * h * 4 + 64 * 1024) * 4 // 3


def layers(name, nginx, box, transport, request, mem, facts):
    """One stack shape's row: the numbers and the failures."""
    transport = max(transport or 0, request) if facts["drops_old_images"] else request
    photo = worst_photo(box)
    row = {"stack": name, "nginx": nginx, "photo": photo, "transport": transport, "request": request, "memory": mem, "problems": []}
    p = row["problems"]
    if facts["drops_old_images"] and transport < request:
        p.append("transport cap below the request cap")
    if photo is not None:
        if photo + TEXT_HEADROOM > request:
            p.append(f"a photo Open WebUI already shrank ({photo / MB:.0f} MB as base64) does not fit the {request / MB:.0f} MB request cap")
        if nginx is not None and photo + TEXT_HEADROOM > nginx:
            p.append(f"nginx ({nginx / MB:.0f} MB) refuses a shrunk photo with its English page")
    # Open WebUI caps neither the number of photos in one message nor (without patches/api_old_images.py) in one chat: what reaches
    # Hermes is bounded only by nginx, so any request cap below nginx's needs the translated refusal.
    if nginx is not None and request < nginx and not facts["translated"]:
        p.append(f"the {request / MB:.0f} MB request cap is below what the outer layer lets through and its 413 is not translated")
    if mem and transport * 3 > mem // 2:
        p.append(f"a request at the {transport / MB:.0f} MB transport cap needs ~{3 * transport / MB:.0f} MB, over half the brain's {mem / MB:.0f} MB")
    return row


def repo_rows(root=ROOT):
    facts = patch_facts(root)
    nginx = nginx_cap(open(os.path.join(root, "web", "nginx.conf")).read())
    rows = []
    for name, path, brain, web in (("main", "docker-compose.yml", "hermes-agent", True),
                                   ("stack", "stacks/docker-compose.stack.yml", "hermes", True),
                                   ("guest", "guests/docker-compose.guest.yml", "hermes", False)):
        text = open(os.path.join(root, path)).read()
        b, ow = compose_service(text, brain), compose_service(text, "open-webui")
        w, h = env_value(ow, "FILE_IMAGE_COMPRESSION_WIDTH"), env_value(ow, "FILE_IMAGE_COMPRESSION_HEIGHT")
        box = (int(w), int(h)) if (w and h and w.isdigit() and h.isdigit()) else None
        req = env_value(b, "AIBRIDGE_API_MAX_REQUEST_MB")
        tr = env_value(b, "AIBRIDGE_API_MAX_TRANSPORT_MB")
        request = int(float(req) * MB) if req else facts["request_default"]
        transport = int(float(tr) * MB) if tr else facts["transport_default"]
        rows.append(layers(name, nginx if web else None, box if web else None, transport, request, memory_limit(b), facts))
    return rows


def fmt(v):
    return "-" if v is None else f"{v / MB:.0f} MB"


def table(rows):
    out = [f"{'stack':<14}{'nginx':>10}{'photo(b64)':>12}{'transport':>11}{'request':>10}{'memory':>10}  result"]
    for r in rows:
        out.append(f"{r['stack']:<14}{fmt(r['nginx']):>10}{fmt(r['photo']) if r['photo'] else 'no box':>12}{fmt(r['transport']):>11}"
                   f"{fmt(r['request']):>10}{fmt(r['memory']):>10}  " + ("ok" if not r["problems"] else "FAIL: " + "; ".join(r["problems"])))
    return "\n".join(out)


# ------------------------------------------------------------------------------------------------- live, on the Docker host
def _env_of(container):
    r = subprocess.run(["docker", "inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", container], capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        return None
    return dict(l.split("=", 1) for l in r.stdout.splitlines() if "=" in l)


def _mem_of(container):
    r = subprocess.run(["docker", "inspect", "-f", "{{.HostConfig.Memory}}", container], capture_output=True, text=True, timeout=20)
    try:
        return int(r.stdout.strip()) or None
    except ValueError:
        return None


def _stored_box(db):
    """The box Open WebUI's database stores (it wins over the environment), None when unset or unreadable."""
    try:
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        try:
            v = dict(c.execute("select key, value from config where key in ('file.image_compression_width', 'file.image_compression_height')").fetchall())
        finally:
            c.close()
        w, h = (json.loads(str(v.get(k))) if v.get(k) is not None else None for k in ("file.image_compression_width", "file.image_compression_height"))
        return (int(w), int(h)) if isinstance(w, int) and isinstance(h, int) else None
    except (sqlite3.Error, ValueError, TypeError):
        return "unknown"


def live(root=ROOT):
    facts = patch_facts(root)
    nginx = nginx_cap(open(os.path.join(root, "web", "nginx.conf")).read())
    for s in json.load(open(os.path.join(root, "ops", "wake", "stacks.json")))["stacks"]:
        n = s["name"]
        brain = s.get("brain") or f"stack-{n}-hermes"
        env = _env_of(brain)
        if env is None:
            print(f"CHECK limits.{n} fail no brain container to read")
            continue
        owui = next((c for c in s.get("web") or [] if c.endswith("open-webui")), None)
        def num(k, d):
            try:
                return int(float(env[k]) * MB) if env.get(k) else d
            except ValueError:
                return d
        request, transport = num("AIBRIDGE_API_MAX_REQUEST_MB", facts["request_default"]), num("AIBRIDGE_API_MAX_TRANSPORT_MB", facts["transport_default"])
        box = None
        if owui:
            db = os.path.join(root, "openwebui-data" if owui == "aibridge-open-webui" else f"stacks/{n}/owui-data", "webui.db")
            box = _stored_box(db)
        if box == "unknown":
            box = None
        r = layers(n, nginx if owui else None, box, transport, request, _mem_of(brain), facts)
        detail = (f"nginx {fmt(r['nginx'])}, photo {fmt(r['photo']) if r['photo'] else 'no box'}, transport {fmt(r['transport'])}, "
                  f"request {fmt(r['request'])}" + ("" if facts["translated"] else ", 413 NOT translated"))
        print(f"CHECK limits.{n} " + ("ok " + detail if not r["problems"] else "fail " + "; ".join(r["problems"])))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--live"]:
        live()
        return 0
    rows = repo_rows()
    print(table(rows))
    return 1 if any(r["problems"] for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
