"""The collectors the hub knows: `youtube` (channel captions, through subs-fetch), `rss` (news and any RSS/Atom feed), `telegram` (a public
channel's web preview, no login) and `security` (the operator's own advisory watch, system.json only).

A new kind (the job scan is the next one, designed in another session) is one more Collector subclass registered in
`registry()`: `canonical()` validates what a person asked for, `collect()` does the work and returns items. See hubcore.Collector.
"""
import datetime
import email.utils
import hashlib
import html.parser
import http.client
import ipaddress
import json
import os
import re
import shlex
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

try:
    from hubcore import Collector, Throttled, load_modules, module_allows
except ImportError:   # imported as a package in tests
    from .hubcore import Collector, Throttled, load_modules, module_allows

CODE = os.environ.get("HUB_CODE", os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [CODE, os.path.dirname(CODE)]   # in the container subs_digest.py sits next to this file; in the repo, one level up

YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}
YT_PATH = re.compile(r"^/(@[A-Za-z0-9._-]{1,60}|channel/UC[A-Za-z0-9_-]{22}|c/[A-Za-z0-9._-]{1,60}|user/[A-Za-z0-9._-]{1,60})(/(videos|streams|featured|shorts))?/?$")
CAPTIONS = re.compile(r"^[a-z]{2,3}(-orig)?$")
SRT_NAME = re.compile(r"^(?P<title>.*?)\s*\[(?P<id>[A-Za-z0-9_-]{11})\](?:\.[A-Za-z0-9_-]+)*\.(?:srt|vtt)$")
SUBS_TIMEOUT_S = 50 * 60
RSS_MAX_BYTES = 2_000_000        # what other readers here take whole (an advisory page); a feed is read in streaming instead
RSS_STREAM_MAX_BYTES = 40_000_000   # a feed is read only until its first RSS_ITEMS entries; some publishers put every advisory they ever
RSS_CHUNK = 65_536                  # wrote, in full, into one feed of several MB, so the cap is on what is read before those entries
RSS_PROLOG_MAX = 65_536             # what may come before the root element (declaration, comments)
RSS_ITEMS = 40
EXCERPT_CHARS = 6000
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")   # control and bidi-override characters never belong in a title


def parse_date(text):
    """A feed's or a page's date (RFC 822 as in RSS, ISO 8601 as in Atom and HTML) as epoch seconds, or None. No timezone = UTC."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        try:
            dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    try:
        return dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


# ---------------------------------------------------------------- youtube
class YouTube(Collector):
    kind = "youtube"
    default_interval_min = 180
    priority = 60   # the slow one: after feeds and system checks

    def canonical(self, key, params):
        u = urllib.parse.urlparse(key.strip())
        if u.scheme not in ("http", "https") or (u.hostname or "").lower() not in YT_HOSTS or u.username or u.port:
            raise ValueError("a YouTube channel address (youtube.com/@name or /channel/UC...)")
        m = YT_PATH.match(u.path)
        if not m:
            raise ValueError("that is not a channel address (youtube.com/@name, /channel/UC..., /c/name or /user/name)")
        captions = (params or {}).get("captions")
        if not isinstance(captions, str) or not CAPTIONS.match(captions):
            raise ValueError("say the language of the channel's OWN captions, like es-orig, ru-orig or en-orig (a wrong one downloads almost nothing)")
        return f"https://www.youtube.com/{m.group(1)}", {"captions": captions}, m.group(1).split("/")[-1]

    @staticmethod
    def dirname(source):
        return "yt-" + re.sub(r"[^A-Za-z0-9._-]", "_", source["key"].rsplit("/", 1)[-1])[:60]

    def fetch_cmd(self):
        env = os.environ.get("HUB_SUBS_FETCH")
        if env:
            return shlex.split(env)
        local = os.path.join(CODE, "subs_fetch.py")
        return [sys.executable, local] if os.path.isfile(local) else ["subs-fetch"]

    def collect(self, ctx, source):
        d = ctx.store("youtube", self.dirname(source))
        cmd = self.fetch_cmd() + [source["key"], d, "--lang", source["params"]["captions"], "--new"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=SUBS_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise RuntimeError("subs-fetch took more than 50 minutes")
        out = (r.stdout or "") + (r.stderr or "")
        if r.returncode == 75:   # rate limit or soft block: subs-fetch keeps its own (shared, extend-only) pause file next to the folders
            raise Throttled(self.cooldown_minutes(d), "subs-fetch reported a rate limit or soft block")
        if r.returncode not in (0, 3):
            raise RuntimeError(f"subs-fetch exit {r.returncode}: {' | '.join(out.strip().splitlines()[-2:])[:160]}")
        return self.items_from_folder(ctx, source, d)

    @staticmethod
    def cooldown_minutes(directory):
        try:
            left = float(open(os.path.join(os.path.dirname(os.path.abspath(directory)), ".subs-cooldown")).read().strip()) - time.time()
        except (OSError, ValueError):
            left = 0
        return max(60.0, left / 60 + 1)

    def items_from_folder(self, ctx, source, d):
        """Items for the captions on disk that the hub has not stored yet (newest first, by subs-fetch's own listing)."""
        import subs_digest
        have = ctx.known_ext_ids(source["id"])
        try:
            order = json.load(open(os.path.join(d, ".ids.cache"))).get("ids", [])
        except (OSError, ValueError):
            order = []
        rank = {vid: i for i, vid in enumerate(order)}
        files = {}
        for name in os.listdir(d):
            m = SRT_NAME.match(name)
            if m:
                files.setdefault(m.group("id"), (name, m.group("title")))
        textdir = os.path.join(d, "text")
        os.makedirs(textdir, exist_ok=True)
        items = []
        for vid, (name, title) in sorted(files.items(), key=lambda kv: rank.get(kv[0], 10 ** 6)):
            if vid in have:
                continue
            try:
                lines, secs = subs_digest.clean_srt(open(os.path.join(d, name), encoding="utf-8", errors="replace").read())
            except OSError:
                continue
            if not lines:
                continue
            excerpt, cut = subs_digest.excerpts(lines, EXCERPT_CHARS)
            rel = os.path.join("youtube", os.path.basename(d), "text", f"{vid}.txt")
            tmp = os.path.join(textdir, f".{vid}.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            os.replace(tmp, os.path.join(textdir, f"{vid}.txt"))
            items.append({"ext_id": vid, "title": title or vid, "url": f"https://www.youtube.com/watch?v={vid}", "duration": secs,
                          "excerpt": ("[sample spread over the whole video] " if cut else "") + excerpt, "fulltext": rel,
                          "rank": rank.get(vid, 10 ** 6)})
        return items


# ---------------------------------------------------------------- rss
def public_addresses(host):
    """The addresses the name resolves to, in the resolver's order, or [] when it does not resolve or any answer is private, loopback,
    link-local, shared (CGNAT), multicast or reserved (the hub network is internet-only anyway; this is the second lock)."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        return []
    addrs = list(dict.fromkeys(i[4][0] for i in infos))
    for addr in addrs:
        ip = ipaddress.ip_address(addr.split("%")[0])
        if not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return []
    return addrs


def host_is_public(host):
    """False for anything public_addresses refuses."""
    return bool(public_addresses(host))


def open_public(host, port, timeout):
    """A TCP connection to an address of `host` that passes public_addresses, never to the name: the name is resolved here, once per
    connection, and the socket goes to what was checked. Resolving it again would let a name answer a public address to the check and
    an internal one to the connection (DNS rebinding)."""
    addrs = public_addresses(host)
    if not addrs:
        raise OSError("that address does not resolve to a public server")
    error = None
    for ip in addrs[:8]:
        try:
            return socket.create_connection((ip, port), timeout)
        except OSError as exc:
            error = exc
    raise error


class _PublicHTTP(http.client.HTTPConnection):
    """HTTP to a checked address; the Host header carries the name."""
    def connect(self):
        self.sock = open_public(self.host, self.port, self.timeout)


class _PublicHTTPS(http.client.HTTPSConnection):
    """HTTPS to a checked address; SNI, the certificate name check and the Host header use the name."""
    def __init__(self, host, **kwargs):
        self.tls = ssl.create_default_context()
        self.tls.set_alpn_protocols(["http/1.1"])
        super().__init__(host, context=self.tls, **kwargs)

    def connect(self):
        raw = open_public(self.host, self.port, self.timeout)
        try:
            self.sock = self.tls.wrap_socket(raw, server_hostname=self.host)
        except OSError:   # ssl errors are OSError too
            raw.close()
            raise


class _PublicHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PublicHTTP, req)


class _PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PublicHTTPS, req)


def public_opener(*handlers):
    """An opener for addresses a person typed (and whatever they redirect to): every connection goes through open_public. No proxy from
    the environment: a proxy would resolve the name itself, after the check."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _PublicHTTPHandler, _PublicHTTPSHandler, *handlers)


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlparse(newurl)
        if u.scheme not in ("http", "https") or not RSS.public_check(u.hostname or ""):
            raise urllib.error.URLError("redirect to a non-public address refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# The same rule hubcore.clean_url applies on the way into the store: one token, no whitespace or control or bidi characters, no quotes or angle brackets.
URL_OK = re.compile(r"https?://[^\s<>\"\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2028\u2029\u2066-\u2069]{1,300}")


class RSS(Collector):
    kind = "rss"
    default_interval_min = 120
    priority = 30
    public_check = staticmethod(host_is_public)   # tests replace it
    opener_factory = staticmethod(lambda: public_opener(_CheckedRedirect))

    def canonical(self, key, params):
        u = urllib.parse.urlparse(key.strip())
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            raise ValueError("an http(s) address of a feed, without a user or password in it")
        if u.port not in (None, 80, 443):
            raise ValueError("feeds on a non-standard port are not accepted")
        if not self.public_check(u.hostname):
            raise ValueError("that address does not resolve to a public server")
        clean = urllib.parse.urlunparse((u.scheme, u.netloc.lower(), u.path or "/", "", u.query, ""))
        return clean, {}, u.hostname

    def open_feed(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; feed-reader)", "Accept": "application/rss+xml, application/atom+xml, text/xml"})
        try:
            return self.opener_factory().open(req, timeout=25)
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 503):
                raise Throttled(60, f"HTTP {exc.code}")
            raise

    def collect(self, ctx, source):
        with self.open_feed(source["key"]) as r:
            return self.parse_stream(iter(lambda: r.read(RSS_CHUNK), b""), salt=source["key"])

    @staticmethod
    def parse(raw, salt=""):
        """A whole feed already in memory: the same reading as a download (see parse_stream)."""
        return RSS.parse_stream([raw], salt=salt)

    @staticmethod
    def parse_stream(chunks, salt=""):
        """Reads a feed chunk by chunk and stops at its first RSS_ITEMS entries, so a feed of any size costs about the same: the
        rest is never downloaded. More than RSS_STREAM_MAX_BYTES before those entries is refused.
        No DTD and no entities (a feed never needs them): the prolog, the only place XML allows a DTD, may hold only the XML
        declaration, processing instructions and comments; an advisory that quotes "<!ENTITY" inside its text is still read.
        Item ids are global (rs:<hash>), so the hash includes the feed's own address: two feeds that carry the same article
        each keep their own copy of the item instead of the second one being silently dropped."""
        parser = ET.XMLPullParser(events=("end",))
        ns = lambda t: t.rsplit("}", 1)[-1]
        items, seen, total, prolog, rooted = [], 0, 0, b"", False
        for chunk in chunks:
            total += len(chunk)
            if total > RSS_STREAM_MAX_BYTES:
                raise RuntimeError(f"feed larger than {RSS_STREAM_MAX_BYTES // 1_000_000} MB before its first {RSS_ITEMS} entries")
            if not rooted:
                prolog += chunk
                if RSS._prolog_end(prolog) is not None:
                    rooted, prolog = True, b""
                elif len(prolog) > RSS_PROLOG_MAX:
                    raise ValueError("feed has no root element in its first 64 KB: refused")
            parser.feed(chunk)
            for event, e in parser.read_events():
                if ns(e.tag) not in ("item", "entry"):
                    continue
                seen += 1
                item = RSS._item(e, ns, salt)
                e.clear()
                if item:
                    items.append(item)
                if seen >= RSS_ITEMS:
                    return items
        parser.close()   # a feed cut short or broken raises here, as a whole-document parse did
        for event, e in parser.read_events():
            if event == "end" and ns(e.tag) in ("item", "entry") and seen < RSS_ITEMS:
                seen += 1
                item = RSS._item(e, ns, salt)
                if item:
                    items.append(item)
        return items

    @staticmethod
    def _prolog_end(buf):
        """Where the root element starts in the bytes seen so far, or None while more are needed. Raises on a DTD (<!DOCTYPE, or any
        other <! that is not a comment) before it."""
        i = 0
        while True:
            j = buf.find(b"<", i)
            if j < 0 or len(buf) - j < 4:
                return None
            if buf.startswith(b"<?", j):
                k = buf.find(b"?>", j + 2)
                if k < 0:
                    return None
                i = k + 2
            elif buf.startswith(b"<!--", j):
                k = buf.find(b"-->", j + 4)
                if k < 0:
                    return None
                i = k + 3
            elif buf[j + 1:j + 2] == b"!":
                raise ValueError("feed uses a DTD or entities: refused")
            else:
                return j

    @staticmethod
    def _item(e, ns, salt):
        f = {ns(c.tag): c for c in e}
        title = (f["title"].text or "").strip() if "title" in f else ""
        link = ""
        if "link" in f:
            link = (f["link"].get("href") or f["link"].text or "").strip()
        guid = ((f["guid"].text if "guid" in f else None) or (f["id"].text if "id" in f else None) or link or title or "").strip()
        body = ""
        for tag in ("encoded", "content", "description", "summary"):
            if tag in f and (f[tag].text or "").strip():
                body = f[tag].text
                break
        body = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body)).strip()
        if not guid:
            return None
        if link and (urllib.parse.urlparse(link).scheme not in ("http", "https") or not URL_OK.fullmatch(link)):
            link = ""   # not http(s), or whitespace/control characters/quotes inside, or too long: a link is never repaired, only dropped
        published = None
        for tag in ("pubDate", "published", "date", "updated"):
            if tag in f and f[tag].text:
                published = parse_date(f[tag].text)
                if published:
                    break
        return {"ext_id": hashlib.sha1((salt + "\n" + guid).encode()).hexdigest()[:16], "title": title or link, "url": link or None,
                "excerpt": body[:2000], "published": published}


# ---------------------------------------------------------------- telegram: a public channel's web preview
TG_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
TG_RESERVED = {"joinchat", "addstickers", "addemoji", "addtheme", "share", "proxy", "socks", "setlanguage", "login", "iv", "boost",
               "invoice", "bg", "confirmphone", "telegram", "contact"}
TG_MAX_BYTES = 1_500_000
TG_POSTS = 40       # newest posts kept from one look (the preview shows about 20 anyway)
TG_TEXT = 2000      # characters of a post kept as the excerpt


class NoPreview(RuntimeError):
    """The channel has no public web preview (the owner turned it off) or does not exist: nothing can be read without a login."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None   # t.me/s/<name> answers a channel without a preview with a redirect to t.me/<name>: that is the signal, not a page to follow


class _TgParser(html.parser.HTMLParser):
    """Reads the posts of https://t.me/s/<channel>. Only what it needs: per post the data-post attribute, the date of the date link and the
    text of the message-text block (not a reply preview's, not a forwarded header's). Everything else on the page is ignored."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.history, self.posts = False, []
        self.cur = None
        self.depth = self.text_depth = 0
        self.in_text = self.in_date = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        if "tgme_channel_history" in cls:   # a <section> on the real page, a <div> in older ones
            self.history = True
        if tag == "div":
            if self.cur is not None:
                self.depth += 1
                if self.in_text:
                    self.text_depth += 1
                elif "js-message_text" in cls and "tgme_widget_message_text" in cls and self.cur["text"] is None:
                    self.in_text, self.text_depth, self.cur["parts"] = True, 1, []
            elif "tgme_widget_message" in cls and a.get("data-post"):
                self.cur = {"post": a["data-post"], "date": None, "parts": [], "text": None}
                self.depth = 1
        elif self.cur is not None:
            if tag == "br" and self.in_text:
                self.cur["parts"].append("\n")
            elif tag == "a" and "tgme_widget_message_date" in cls:
                self.in_date = True
            elif tag == "time" and self.in_date and self.cur["date"] is None:
                self.cur["date"] = a.get("datetime")

    def handle_endtag(self, tag):
        if tag == "a":
            self.in_date = False
        if tag != "div" or self.cur is None:
            return
        if self.in_text:
            self.text_depth -= 1
            if self.text_depth == 0:
                self.in_text = False
                self.cur["text"] = "".join(self.cur["parts"])
        self.depth -= 1
        if self.depth == 0:
            self.posts.append(self.cur)
            self.cur = None

    def handle_data(self, data):
        if self.in_text:
            self.cur["parts"].append(data)


class Telegram(Collector):
    """Public Telegram channels through the preview page https://t.me/s/<name>: no login, no API key, no bot. One request per channel per run, a
    pause between channels, newest ~20 posts. The text of a post is untrusted outside text (kept as a short excerpt, never executed or followed);
    the link of every item is built here from the channel name and the post number, never taken from the page. A post with no text (a picture
    alone) is skipped. Channels whose owner turned the preview off cannot be read: the source fails with a clear reason and the person sees it
    as failing."""
    kind = "telegram"
    default_interval_min = 360
    priority = 35   # after the feeds, before the slow YouTube backlog
    public_check = staticmethod(host_is_public)   # tests replace it
    min_gap_s = 3.0                                # politeness between two channels (tests set 0)
    _last = [0.0]

    def canonical(self, key, params):
        raw = key.strip()
        if raw.startswith("@"):
            raw = "https://t.me/" + raw[1:]
        elif "/" not in raw and "." not in raw:
            raw = "https://t.me/" + raw
        elif "://" not in raw:
            raw = "https://" + raw
        u = urllib.parse.urlparse(raw)
        if u.scheme not in ("http", "https") or (u.hostname or "").lower() not in ("t.me", "telegram.me", "www.t.me") or u.username or u.port:
            raise ValueError("a public channel like https://t.me/name or @name")
        segs = [x for x in u.path.split("/") if x]
        if segs[:1] == ["s"]:
            segs = segs[1:]
        if not segs or len(segs) > 2 or (len(segs) == 2 and not segs[1].isdigit()):
            raise ValueError("a public channel like https://t.me/name or @name (not an invite link or a private chat)")
        name = segs[0]
        if not TG_NAME.match(name) or name.lower() in TG_RESERVED:
            raise ValueError("that is not a public channel name (5 to 32 letters, digits or _)")
        return f"https://t.me/s/{name.lower()}", {}, "@" + name.lower()

    @staticmethod
    def name_of(key):
        return key.rstrip("/").rsplit("/", 1)[-1]

    def fetch_html(self, name):
        if not self.public_check("t.me"):
            raise RuntimeError("t.me does not resolve to a public server")
        wait = self._last[0] + self.min_gap_s - time.time()
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(f"https://t.me/s/{name}", headers={"User-Agent": "Mozilla/5.0 (compatible; feed-reader)", "Accept": "text/html"})
        try:
            with public_opener(_NoRedirect).open(req, timeout=25) as r:
                raw = r.read(TG_MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                try:
                    wait_s = int(exc.headers.get("Retry-After", "") or 0)
                except ValueError:
                    wait_s = 0
                raise Throttled(min(max(wait_s / 60, 15), 720), "HTTP 429")
            if exc.code in (301, 302, 303, 307, 308):
                raise NoPreview("no web preview for this channel (its owner turned it off, or the name does not exist)")
            if exc.code == 503:
                raise Throttled(60, "HTTP 503")
            raise
        finally:
            self._last[0] = time.time()
        if len(raw) > TG_MAX_BYTES:
            raise RuntimeError("page larger than 1.5 MB")
        return raw.decode("utf-8", "replace")

    def collect(self, ctx, source):
        name = self.name_of(source["key"])
        return self.parse(self.fetch_html(name), name)

    @staticmethod
    def parse(page, name):
        """-> items, newest first. Raises NoPreview when the page is not a channel's message history at all."""
        name = name.lower()
        p = _TgParser()
        p.feed(page)
        p.close()
        if p.cur is not None and p.cur["text"] is not None:   # a page cut short: keep the post that was complete enough to have its text
            p.posts.append(p.cur)
        if not p.history and not p.posts:
            raise NoPreview("no web preview for this channel (its owner turned it off, or the name does not exist)")
        items = []
        for post in p.posts:
            chan, _, num = post["post"].partition("/")
            if chan.lower() != name or not num.isdigit() or len(num) > 12:
                continue   # a post of another channel on the page (a forward, an ad) is not this channel's
            text = CONTROL.sub("", post["text"] or "")
            text = "\n".join(re.sub(r"[ \t ]+", " ", ln).strip() for ln in text.replace("\r", "").split("\n"))
            text = re.sub(r"\n{2,}", "\n", text).strip()
            if not text:
                continue
            first = text.split("\n", 1)[0]
            title = first if len(first) <= 120 else first[:117].rsplit(" ", 1)[0].rstrip(",;: ") + "…"
            items.append({"ext_id": f"{name}-{num}", "title": title, "url": f"https://t.me/{name}/{num}",
                          "excerpt": re.sub(r"\s*\n\s*", " ", text)[:TG_TEXT], "published": parse_date(post["date"]), "_n": int(num)})
        items.sort(key=lambda it: it["_n"])
        for it in items:
            del it["_n"]
        return items[-TG_POSTS:][::-1]


# ---------------------------------------------------------------- security (operator-only)
DSA_FEED = "https://www.debian.org/security/dsa"   # RSS 1.0 (RDF); dsa.en.rdf is a 404
YTDLP_FEED = "https://github.com/yt-dlp/yt-dlp/releases.atom"
DSA_TITLE = re.compile(r"^(DSA-\d+(?:-\d+)?)\s+([A-Za-z0-9+._-]+)")


def version_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:5])


class Security(Collector):
    """What the operator wants to hear about without anyone asking: new Debian security advisories (DSA) for packages that are installed in
    THIS image (the hub runs the same image as the stacks), and a newer yt-dlp than the pinned one. Only system.json can create these
    (person_ok False). Findings go to the admin bot, never to a person. Host packages (docker-ce, the VM's own apt) are not visible from a
    container: hub_start.py checks those on the host."""
    kind = "security"
    default_interval_min = 720
    priority = 10
    person_ok = False
    KEYS = {"debian-dsa": "Debian security advisories (packages of the image)", "ytdlp-release": "yt-dlp"}
    fetch_url = staticmethod(lambda url: urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; advisory-watch)"}), timeout=25).read(RSS_MAX_BYTES))

    def canonical(self, key, params):
        if key not in self.KEYS:
            raise ValueError("known: " + ", ".join(sorted(self.KEYS)))
        return key, {}, self.KEYS[key]

    def installed_sources(self):
        """Source-package names of everything installed (a DSA names the source package: openssl covers libssl3)."""
        env = os.environ.get("HUB_DPKG_CMD")   # tests
        cmd = shlex.split(env) if env else ["dpkg-query", "-W", "-f", "${Package} ${source:Package}\\n"]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=60).stdout
        except (OSError, subprocess.TimeoutExpired):
            return set()
        names = set()
        for line in out.splitlines():
            parts = line.split()
            names.update(p.split("(")[0] for p in parts[:2])
        return {n for n in names if n}

    def installed_ytdlp(self):
        try:
            return subprocess.run(shlex.split(os.environ.get("HUB_YTDLP_CMD", "yt-dlp --version")), capture_output=True, text=True, timeout=30).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return ""

    def collect(self, ctx, source):
        if source["key"] == "debian-dsa":
            return self.dsa(ctx, source)
        return self.ytdlp(ctx, source)

    def dsa(self, ctx, source):
        have = ctx.known_ext_ids(source["id"])
        mine = self.installed_sources()
        if not mine:
            raise RuntimeError("cannot list the installed packages (dpkg-query)")
        quiet = not have   # first look: the feed's older advisories may be long patched; store them, announce only what comes after
        items = []
        for it in RSS.parse(self.fetch_url(DSA_FEED)):
            m = DSA_TITLE.match(it["title"] or "")
            if m and m.group(2) in mine:
                items.append({"ext_id": m.group(1), "title": f"{m.group(1)}: {m.group(2)} (installed in the image; confirm with ops/image_audit.sh)",
                              "url": it["url"], "excerpt": it["excerpt"][:600], "quiet": quiet, "published": it.get("published")})
        return items

    def ytdlp(self, ctx, source):
        mine = self.installed_ytdlp()
        entries = [e for e in RSS.parse(self.fetch_url(YTDLP_FEED)) if e.get("url")]
        tags = []
        for e in entries:
            tag = e["url"].rstrip("/").rsplit("/", 1)[-1]
            if version_tuple(tag):
                tags.append((version_tuple(tag), tag, e["url"]))
        if not tags or not version_tuple(mine):
            raise RuntimeError("could not read the yt-dlp releases or the installed version")
        newest = max(tags)
        if newest[0] > version_tuple(mine):
            return [{"ext_id": "yt-dlp-" + newest[1], "title": f"yt-dlp {newest[1]} available (the image has {mine}); raise the pin in Dockerfile.hermes-agent-base",
                     "url": newest[2], "excerpt": ""}]
        return []


# ---------------------------------------------------------------- jobfetch (operator-only): the shared job-board fetcher
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
REMOTE_VALUES = ("latam", "worldwide", "friendly")
PORTALS_SKELETON = "tracked_companies:\n\njob_boards:\n\ntitle_filter:\n  positive: []\n  negative: []\n"


class JobFetch(Collector):
    """One fetcher for everybody's job scans (jobfinder docs/SHARED_FETCH.md): it reads each board ONCE and keeps the public answer in
    <data>/shared/jobs-http, which every stack mounts read-only; each person's own scan (jobpush) then parses what was kept without
    touching the sites. Hub-owned code only: the jobfinder checkout in <data>/fetcher is installed by the operator (ops/hub_fetcher_install.sh),
    never taken from a person. What a person sends is a PROFILE (regions, sectors, remote, roles), checked against the catalog's own tags;
    the fetcher builds their employer list with select-portals.mjs from the operator's catalog, so no person can make it request an address
    of their own. The union of the profiles (plus the operator's `profiles` in system.json) is what gets fetched."""
    kind = "jobfetch"
    default_interval_min = 1440
    priority = 40
    person_ok = False
    person_ops = ("jobs_profile",)
    TTL_MS = 108_000_000   # 30 h: outlives a daily fetch by six hours; a night that failed leaves readers a clear miss, not stale postings
    _tags = None

    def canonical(self, key, params):
        if key != "union":
            raise ValueError("the only job fetch is 'union'")
        profiles = (params or {}).get("profiles", [])
        if not isinstance(profiles, list) or len(profiles) > 20:
            raise ValueError("params.profiles is a short list of profiles")
        clean = [self.clean_profile(p) for p in profiles]
        return key, {"profiles": clean}, "Job boards: one shared fetch for everybody"

    @staticmethod
    def checkout():
        return os.environ.get("HUB_FETCHER_DIR", "/data/fetcher")

    @staticmethod
    def node():
        return shlex.split(os.environ.get("HUB_NODE", "node"))

    def run_node(self, script, args, env=None, timeout=300):
        return subprocess.run(self.node() + [os.path.join(self.checkout(), script)] + args, cwd=self.checkout(), env=env or os.environ,
                              capture_output=True, text=True, timeout=timeout)

    def catalog_tags(self):
        """(regions, sectors, roles) the catalog offers, from the fetcher's own select-portals.mjs; cached for the process."""
        if JobFetch._tags is None:
            tags = json.loads(self.run_node("select-portals.mjs", ["--list-tags"], timeout=60).stdout)
            roles = json.loads(self.run_node("select-portals.mjs", ["--list-roles"], timeout=60).stdout)
            JobFetch._tags = (set(tags["regions"]), set(tags["sectors"]), set(roles))
            try:   # public: people read it (`hub jobs-profile --list`) to know which words are valid
                d = os.path.join(os.environ.get("HUB_DATA", "/data"), "shared")
                os.makedirs(d, exist_ok=True)
                tmp = os.path.join(d, ".jobs-tags.tmp")
                open(tmp, "w").write(json.dumps({"regions": sorted(tags["regions"]), "sectors": sorted(tags["sectors"]), "roles": sorted(roles),
                                                 "remote": list(REMOTE_VALUES)}))
                os.chmod(tmp, 0o644)
                os.replace(tmp, os.path.join(d, "jobs-tags.json"))
            except OSError:
                pass
        return JobFetch._tags

    def clean_profile(self, p):
        """-> a normalised profile or ValueError. Every word must be a tag the catalog really has."""
        if not isinstance(p, dict) or set(p) - {"regions", "sectors", "remote", "roles"}:
            raise ValueError("a profile has regions, sectors, remote and roles, nothing else")
        try:
            regions, sectors, roles = self.catalog_tags()
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            raise ValueError("the catalog's tags cannot be read (is the fetcher installed?)")
        out = {}
        for field, allowed in (("regions", regions), ("sectors", sectors), ("roles", roles), ("remote", set(REMOTE_VALUES))):
            vals = p.get(field, [])
            if not isinstance(vals, list) or len(vals) > 20 or not all(isinstance(v, str) and SLUG.match(v) for v in vals):
                raise ValueError(f"{field} is a short list of tags")
            bad = sorted(set(vals) - allowed)
            if bad:
                raise ValueError(f"unknown {field}: {', '.join(bad[:5])} (the catalog's own words: hub jobs-profile --list)")
            if vals:
                out[field] = sorted(set(vals))
        if not (out.get("roles") or (out.get("regions") and out.get("sectors"))):
            raise ValueError("give regions AND sectors (the employers), or roles (titles only)")
        return out

    def handle_op(self, db, person, req, now):
        if not os.path.isfile(os.path.join(self.checkout(), "select-portals.mjs")):
            return "rejected", "the shared job fetch is not enabled on this server yet"
        try:
            prof = self.clean_profile({k: req.get(k) for k in ("regions", "sectors", "remote", "roles") if req.get(k) is not None})
        except (ValueError, subprocess.SubprocessError, OSError, KeyError) as exc:
            return "rejected", str(exc) if isinstance(exc, ValueError) else "could not read the catalog's tags"
        db.execute("INSERT OR REPLACE INTO kv(k, v) VALUES (?, ?)", (f"jobs-profile:{person}", json.dumps(prof, sort_keys=True)))
        db.execute("UPDATE sources SET next_due = MIN(next_due, ?) WHERE kind = 'jobfetch'", (now,))   # tonight's fetch must cover it
        return "ok", "job profile saved: the next fetch (tonight) covers it"

    def profiles(self, db, source, data=None):
        """The operator's own profiles plus those of people who still have the jobfinder module (a person switched off stops costing fetches)."""
        out = list(source["params"].get("profiles", []))
        modules = load_modules(data) if data else None
        for k, v in db.execute("SELECT k, v FROM kv WHERE k LIKE 'jobs-profile:%' ORDER BY k"):
            if not module_allows(modules, k.split(":", 1)[1], op="jobs_profile"):
                continue
            try:
                out.append(json.loads(v))
            except ValueError:
                pass
        return out

    def collect(self, ctx, source):
        profiles = self.profiles(ctx.db, source, ctx.data)
        co = self.checkout()
        have_code = all(os.path.isfile(os.path.join(co, f)) for f in ("scan.mjs", "union-portals.mjs", "select-portals.mjs"))
        if not profiles:
            return []   # nobody (and no operator profile) needs a fetch: nothing to keep fresh
        if not have_code:
            raise RuntimeError(f"no jobfinder checkout in {co}: run ops/hub_fetcher_install.sh")
        work = ctx.store("jobs", "profiles")
        for old in os.listdir(work):
            os.unlink(os.path.join(work, old))
        files = []
        for i, p in enumerate(profiles):
            path = os.path.join(work, f"p{i}.yml")
            open(path, "w").write(PORTALS_SKELETON)
            args = ["--into", path, "--write"]
            for flag, field in (("--regions", "regions"), ("--sectors", "sectors"), ("--remote", "remote"), ("--roles", "roles")):
                if p.get(field):
                    args += [flag, ",".join(p[field])]
            r = self.run_node("select-portals.mjs", args, timeout=120)
            if r.returncode != 0:
                raise RuntimeError(f"select-portals failed ({r.returncode}): {(r.stderr or r.stdout).strip().splitlines()[-1:]}")
            files.append(path)
        extra = shlex.split(os.environ.get("HUB_JOBFETCH_UNION_ARGS", ""))   # e.g. a switch that leaves keyword-built requests out of the shared store
        r = self.run_node("union-portals.mjs", ["--from", ",".join(files), "--out", os.path.join(co, "portals.yml")] + extra, timeout=120)
        if r.returncode != 0:
            raise RuntimeError(f"union-portals failed ({r.returncode})")
        store = os.path.join(ctx.data, "shared", "jobs-http")
        os.makedirs(store, exist_ok=True)
        env = {**os.environ, "CAREER_OPS_ROOT": co, "CAREER_OPS_HTTP_CACHE_DIR": store, "CAREER_OPS_HTTP_CACHE_TTL_MS": str(self.TTL_MS)}
        if os.environ.get("HUB_JOBS_STORE_NO_STORE", "1") != "0":   # keep Workday's no-store answers, fetcher only
            env["CAREER_OPS_HTTP_CACHE_STORE_NO_STORE"] = "1"
        minutes = float(os.environ.get("HUB_JOBFETCH_TIMEOUT_MIN", "180"))
        try:
            r = self.run_node("scan.mjs", ["--quiet"], env=env, timeout=minutes * 60)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"the fetch took more than {minutes:.0f} minutes")
        if r.returncode != 0:
            raise RuntimeError(f"scan.mjs exit {r.returncode}: {(r.stderr or r.stdout).strip().splitlines()[-1:]}")
        mark = os.path.join(store, ".fetched")
        tmp = mark + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"at": ctx.now, "ttl_ms": self.TTL_MS, "profiles": len(profiles)}, f)   # counts only: nothing about who asked for what
        os.chmod(tmp, 0o644)
        os.replace(tmp, mark)
        return []


def registry():
    return {c.kind: c for c in (YouTube(), RSS(), Telegram(), Security(), JobFetch())}
