#!/usr/bin/env python3
"""Know about a provider's maintenance or outage before people do, and route around it.

Why: a provider can announce a maintenance window on its status page days ahead, and nobody running an installation reads those
pages. The status pages of most providers we use have a public, machine-readable form, so this reads them every 15 minutes
(provider-status.timer) and:
  * tells the operator (ops bot) once when a maintenance is announced or an incident opens, again an hour before a
    maintenance that touches what we use, and when an incident ends. Each message says what is affected and whether
    it matters to us: a dashboard or console window does not, the API or a model we use does;
  * writes provider-status.json into every stack's gateways directory (/etc/aibridge in the container) with the hosts
    to avoid while an incident or a maintenance that touches the API is on (from 15 minutes before a window starts).
    router.py tries those backends last, never drops them: if every other one fails, they are still tried.
Sources: OpenRouter (Datadog status page config.json), Groq (incident.io RSS), Hugging Face (Better Stack index.json),
Google (Cloud status incidents.json: Vertex Gemini API, the nearest public signal for the AI Studio API). NVIDIA and
Token Harbor publish no machine-readable status: the router's own timeouts and cooldowns cover them.
A status page is what the provider says; ops/provider_uptime.py measures what we see (real calls and probes, Zabbix alert, fallback plan).
NVIDIA has no status page, so its API host goes into the avoid list from provider_uptime's verdict instead (UPTIME_AVOID): only while
it says "down" because its CHAT probe failed (inference down), never on the reach probe alone, a 429 or a rejected probe key, and never
from a stale verdict. Such an entry lasts UPTIME_HOLD unless renewed: provider-uptime.service runs `provider_status.py --avoid-only`
after each of its runs (every 5 min), which rewrites the avoid files from the last status-page list plus that verdict, with no fetch.
People are not messaged: when the router can route around a provider they do not notice, and when it cannot the
operator decides what to tell them.

  provider_status.py            check all sources, notify, write the avoid files
  provider_status.py --dry-run  print the events found; no messages, no files
  provider_status.py --avoid-only   rewrite the avoid files from the saved status-page list and provider_uptime's verdict (no fetch)
Never sends message text, keys or chat ids; only provider names, titles and times from public status pages.
"""
import argparse, datetime as dt, email.utils, glob, html, json, os, re, sys, time, urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # provider_uptime (its thresholds)
STATE = os.path.expanduser(os.environ.get("PROVIDER_STATUS_STATE", "~/.local/state/provider_status.json"))
UPTIME_STATE = os.path.expanduser(os.environ.get("PROVIDER_UPTIME_STATE", "~/.local/state/provider_uptime.json"))
GATEWAY_DIRS = os.environ.get("PROVIDER_STATUS_DIRS", "~/aibridge/gateways-user50:~/aibridge/stacks/*/gateways")
TZ = dt.timezone(dt.timedelta(hours=float(os.environ.get("AIBRIDGE_TZ_HOURS", "-3"))))
LEAD = 15 * 60          # avoid a host from this long before a maintenance window that touches its API
REMIND = 3600           # remind the operator this long before such a window
# provider_uptime key -> (label, API hosts the routers avoid while its chat probe says inference is down). NVIDIA only: the others have
# a status page above, and a second source for them would only add false alarms.
UPTIME_AVOID = {"nvidia": ("NVIDIA", ["integrate.api.nvidia.com"])}
UPTIME_FRESH = 1800     # a chat probe older than this (its timer stopped, the host slept) is no evidence: nothing is avoided on it
UPTIME_HOLD = 1800      # an avoid from the chat probe lasts this long unless a later run renews it
KEEP = 14 * 86400       # forget events older than this
STALE = 3 * 86400       # an RSS item (no end time) dated longer ago than this is over

# provider: (kind of page, url, page for people, API hosts, components we use besides the API itself)
SOURCES = {
    "OpenRouter": ("datadog", "https://status.openrouter.ai/config.json", "https://status.openrouter.ai",
                   ["openrouter.ai"], r"."),
    "Groq": ("incidentio", "https://groqstatus.com/feed.rss", "https://groqstatus.com", ["api.groq.com"], r"whisper"),
    "Hugging Face": ("betterstack", "https://status.huggingface.co/index.json", "https://status.huggingface.co",
                     ["router.huggingface.co", "api-inference.huggingface.co"], r"inference"),
    "Google Gemini": ("gcloud", "https://status.cloud.google.com/incidents.json", "https://aistudio.google.com/status",
                      ["generativelanguage.googleapis.com"], r"gemini"),
}
WEB = re.compile(r"web|site|console|dashboard|billing|account|docs|application services|hub\b|spaces|jobs|cdn|"
                 r"download|sign.?in|login|status page", re.I)
API = re.compile(r"\bapi\b|chat|completion|inference|embedding|gateway|transcri|speech|audio", re.I)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "aibridge-provider-status/1"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def ts(s):
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        d = email.utils.parsedate_to_datetime(s)
    # a page may write "no date yet" as year 1: taken as a date it crashes the whole run
    return d.timestamp() if d.year > 1970 else None


def ev(provider, eid, kind, title, start, end, state, comps):
    return {"id": f"{provider}:{eid}", "provider": provider, "kind": kind, "title": title.strip(), "start": start,
            "end": end, "state": state, "components": sorted(set(c.strip() for c in comps if c.strip()))}


def parse_datadog(provider, text):
    d, out = json.loads(text), []
    for m in d.get("maintenances") or []:
        st = {"scheduled": "scheduled", "in_progress": "active"}.get(m.get("currentStatus"), "done")
        out.append(ev(provider, m["id"], "maintenance", m.get("title", ""), ts(m.get("startDate")),
                      ts(m.get("completedDate")), st, [c.get("name", "") for c in m.get("componentsAffected") or []]))
    for i in d.get("incidents") or []:
        out.append(ev(provider, i["id"], "incident", i.get("title", ""), ts(i.get("publishedDate")),
                      ts(i.get("resolvedDate")), "done" if i.get("resolved") else "active",
                      [c.get("name", "") for c in i.get("componentsAffected") or []]))
    return out


def parse_incidentio(provider, text):
    out = []
    for it in re.findall(r"<item>(.*?)</item>", text, re.S):
        title = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", (re.search(r"<title>(.*?)</title>", it, re.S) or ["", ""])[1]))
        guid = (re.search(r"<guid[^>]*>(.*?)</guid>", it, re.S) or ["", title])[1]
        pub = (re.search(r"<pubDate>(.*?)</pubDate>", it) or [None, None])[1]
        status = ((re.search(r"Status: ([^<]+)", it) or [None, ""])[1]).strip().lower()
        comps = [re.sub(r"\s*\([^)]*\)\s*$", "", html.unescape(c)) for c in re.findall(r"<li>([^<]+)</li>", it)]
        maint = title.lower().startswith("maintenance") or status in ("scheduled", "in progress")
        state = "done" if status in ("complete", "completed", "resolved") else (
            "scheduled" if status == "scheduled" else "active")
        # The feed keeps an item's first status and has no end time: a window or an issue dated over STALE ago is
        # history, not news (otherwise a first run announces maintenances from weeks ago as new)
        if state != "done" and ts(pub) and ts(pub) < time.time() - STALE:
            state = "done"
        out.append(ev(provider, guid.rsplit("/", 1)[-1], "maintenance" if maint else "incident",
                      re.sub(r"^Maintenance:\s*", "", title), ts(pub), None, state, comps))
    return out


def parse_betterstack(provider, text):
    d = json.loads(text)
    inc = d.get("included") or []
    names = {i["id"]: i["attributes"].get("public_name", "") for i in inc if i["type"] == "status_page_resource"}
    out = []
    for i in inc:
        if i["type"] != "status_report":
            continue
        a = i["attributes"]
        start, end, now = ts(a.get("starts_at")), ts(a.get("ends_at")), time.time()
        if a.get("aggregate_state") == "resolved" or (end and end < now):
            state = "done"
        else:
            state = "scheduled" if start and start > now else "active"
        out.append(ev(provider, i["id"], "maintenance" if a.get("report_type") == "maintenance" else "incident",
                      a.get("title", ""), start, end, state,
                      [names.get(str(r.get("status_page_resource_id")), "") for r in a.get("affected_resources") or []]))
    return out


def parse_gcloud(provider, text):
    out = []
    for i in json.loads(text):
        prods = [p.get("title", "") for p in i.get("affected_products") or []]
        if not any(re.search(r"gemini", p, re.I) for p in prods):
            continue
        out.append(ev(provider, i["id"], "incident", i.get("external_desc", "")[:120], ts(i.get("begin")),
                      ts(i.get("end")), "done" if i.get("end") else "active", prods))
    return out


PARSERS = {"datadog": parse_datadog, "incidentio": parse_incidentio, "betterstack": parse_betterstack,
           "gcloud": parse_gcloud}


def impact(e):
    """"api" when it touches what we call (the API, or a model we use), "web" when only dashboards and consoles, None
    when it is about models or parts we do not use. An incident that names nothing counts as the API."""
    used = SOURCES[e["provider"]][4]
    comps = e["components"]
    if not comps:
        return "api" if e["kind"] == "incident" else "web"
    if any(API.search(c) and not WEB.search(c) for c in comps) or any(re.search(used, c, re.I) for c in comps
                                                                         if not WEB.search(c)):
        return "api"
    if all(WEB.search(c) for c in comps):
        return "web"
    return None


DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def when(t):
    if not t:
        return "?"
    d = dt.datetime.fromtimestamp(t, TZ)
    return f"{DAYS[d.weekday()]} {d:%d/%m %H:%M}"


def describe(e, imp):
    s = SOURCES[e["provider"]]
    head = ("🛠️ Maintenance" if e["kind"] == "maintenance" else "⚠️ Incident") + f" at {e['provider']}: {e['title']}"
    span = f"{when(e['start'])}" + (f" to {when(e['end'])[-5:]}" if e["end"] else "") + " (local time)"
    comps = ", ".join(e["components"][:5]) or "no detail"
    if imp == "api":
        what = ("It touches what we use: the router puts it last while it lasts"
                + (", from 15 min before" if e["kind"] == "maintenance" else "") + ".")
    elif imp == "web":
        what = "Only the dashboard and console: the API keeps working, nothing needs changing."
    else:
        what = "It does not touch what we use."
    return f"{head}\n{span}. Affects: {comps}.\n{what}\n{s[2]}"


def avoid_list(events, now):
    out = {}
    for e in events:
        if impact(e) != "api" or e["state"] == "done":
            continue
        start, end = e["start"] or now, e["end"]
        if e["state"] == "scheduled" and start - now > LEAD:
            continue
        until = end if end and end > now else now + 3600      # refreshed every run while it lasts
        for h in SOURCES[e["provider"]][3]:
            if until > out.get(h, {}).get("until", 0):
                out[h] = {"host": h, "until": int(until), "why": f"{e['provider']}: {e['title']}"[:120]}
    return sorted(out.values(), key=lambda x: x["host"])


def chat_fails_needed():
    """provider_uptime's UPTIME_CHAT_FAILS (ops.env or the environment), default 2: the same streak that makes it say "down"."""
    try:
        import provider_uptime
        return provider_uptime.thresholds(provider_uptime.load_conf())["chat_fails"]
    except Exception:
        return 2


def uptime_avoid(u, now, chat_fails=2):
    """Avoid entries from provider_uptime's state (UPTIME_AVOID providers only). A provider is avoided only when all hold: its state is
    "down", its chat probe failed chat_fails times in a row within UPTIME_FRESH, that probe was not refused (a rejected probe key is the
    operator's problem, not an outage: it would send every stack to the backups) and the collector's own network was up."""
    if not isinstance(u, dict) or (u.get("net") or {}).get("down"):
        return []
    out = []
    for p, (label, hosts) in UPTIME_AVOID.items():
        prov = (u.get("prov") or {}).get(p) or {}
        chat = ((u.get("probes") or {}).get(p) or {}).get("chat") or {}
        if prov.get("state") != "down" or chat.get("auth") is False or chat.get("cls") in ("auth", "429", "ok"):
            continue
        streak, last = chat.get("streak") or 0, chat.get("last") or 0
        if streak < chat_fails or now - last > UPTIME_FRESH:
            continue
        why = f"{label}: inference down (chat probe failed {streak} times in a row)"
        out += [{"host": h, "until": int(now + UPTIME_HOLD), "why": why} for h in hosts]
    return out


def merge_avoid(*lists):
    """One entry per host, the latest until wins."""
    out = {}
    for lst in lists:
        for a in lst:
            if a["until"] > out.get(a["host"], {}).get("until", 0):
                out[a["host"]] = a
    return sorted(out.values(), key=lambda x: x["host"])


def load_uptime():
    try:
        return json.load(open(UPTIME_STATE))
    except (OSError, ValueError):
        return {}


def current_avoid(exclude=()):
    """The avoid entries of the first provider-status.json found (every stack gets the same file), without the hosts in exclude."""
    for pat in GATEWAY_DIRS.split(":"):
        for d in sorted(glob.glob(os.path.expanduser(pat))):
            try:
                cur = json.load(open(os.path.join(d, "provider-status.json")))
            except (OSError, ValueError):
                continue
            return [x for x in (cur.get("avoid") if isinstance(cur, dict) else None) or [] if isinstance(x, dict) and x.get("host") not in exclude]
    return []


def write_avoid(avoid, now):
    body = json.dumps({"updated": int(now), "avoid": avoid}, ensure_ascii=False, indent=1) + "\n"
    for pat in GATEWAY_DIRS.split(":"):
        for d in glob.glob(os.path.expanduser(pat)):
            p = os.path.join(d, "provider-status.json")
            tmp = f"{p}.{os.getpid()}.n"      # a full run and an --avoid-only run may write at the same time
            try:
                if os.path.exists(p) and open(p).read() == body:
                    continue
                with open(tmp, "w") as f:
                    f.write(body)
                os.replace(tmp, p)
            except OSError as e:
                print(f"cannot write {p}: {e}", file=sys.stderr)


def run(events, state, now, notify):
    """Compare with what was seen before and send what is new; returns the new state."""
    seen = state.get("events", {})
    for e in events:
        if e["state"] == "done" and e["id"] not in seen:
            continue                                     # ended before we first saw it: history, not news
        old = seen.get(e["id"], {})
        imp = impact(e)
        key = f"provider:{e['id']}"
        soon = (e["kind"] == "maintenance" and imp == "api" and e["state"] == "scheduled" and e["start"]
                and 0 < e["start"] - now <= REMIND)
        if not old:
            if e["kind"] == "incident" and imp == "api":
                notify.alert(key, describe(e, imp))
            elif not soon:                                # one about to start: the reminder below says it all
                notify.send(describe(e, imp))
        elif e["state"] == "done" and old.get("state") != "done":
            if e["kind"] == "incident" and imp == "api":
                notify.resolve(key, f"✅ {e['provider']}: «{e['title']}» ended")
            elif e["kind"] == "maintenance" and imp == "api":
                notify.send(f"✅ {e['provider']}: maintenance «{e['title']}» ended")
        if soon and not old.get("reminded"):
            notify.send(f"⏰ In {round((e['start'] - now) / 60)} min: {describe(e, imp)}")
            old["reminded"] = int(now)
        seen[e["id"]] = {"state": e["state"], "first": old.get("first", int(now)), "reminded": old.get("reminded"),
                         "last": int(now)}
    seen = {k: v for k, v in seen.items() if now - v.get("last", now) < KEEP}
    return {"events": seen, "checked": int(now)}


def collect():
    events, failed = [], []
    for name, (kind, url, *_rest) in SOURCES.items():
        try:
            events += PARSERS[kind](name, fetch(url))
        except Exception as e:  # a status page down or changed is not an outage of the provider: say so, go on
            failed.append(f"{name}: {type(e).__name__}")
    now = time.time()
    return [e for e in events if e["state"] != "done" or (e["end"] or e["start"] or 0) > now - KEEP], failed


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--avoid-only", action="store_true")
    a = ap.parse_args(argv)
    try:
        state = json.load(open(STATE))
    except (OSError, ValueError):
        state = {}
    if a.avoid_only:
        now = time.time()
        # a state with no full run yet has no pages_avoid: keep the status-page entries the file has now (minus
        # the measured hosts, recomputed below) instead of wiping an ongoing incident's avoid for up to 15 minutes
        saved = state["pages_avoid"] if "pages_avoid" in state else current_avoid(exclude={h for _, hs in UPTIME_AVOID.values() for h in hs})
        pages = [x for x in saved or [] if isinstance(x, dict) and x.get("host") and float(x.get("until") or 0) > now]
        write_avoid(merge_avoid(pages, uptime_avoid(load_uptime(), now, chat_fails_needed())), now)
        return 0
    events, failed = collect()
    now = time.time()
    measured = uptime_avoid(load_uptime(), now, chat_fails_needed())
    if a.dry_run:
        for e in events:
            if e["state"] != "done":
                print(f"[{impact(e)}] {describe(e, impact(e))}\n")
        print(json.dumps({"avoid": merge_avoid(avoid_list(events, now), measured), "failed sources": failed}, ensure_ascii=False, indent=1))
        return 0
    import notify
    state = run(events, state, now, notify)              # the first run announces what is scheduled or on, not history
    state["pages_avoid"] = avoid_list(events, now)       # what --avoid-only reuses between two status-page reads
    for name in [f.split(":")[0] for f in failed]:
        notify.alert(f"provider-page:{name}", f"Could not read the status page of {name} (still trying).",
                     quiet=24 * 3600)
    for k in notify.active("provider-page:"):
        if k.split(":", 1)[1] not in [f.split(":")[0] for f in failed]:
            notify.resolve(k)
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".n", "w") as f:
        json.dump(state, f)
    os.replace(STATE + ".n", STATE)
    write_avoid(merge_avoid(state["pages_avoid"], measured), now)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
