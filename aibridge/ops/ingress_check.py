#!/usr/bin/env python3
"""Ways into the Docker host: what is DECLARED (with a purpose) against what is REALLY open; anything open without a purpose fails.

Runs ON the Docker host, from ~/aibridge, read-only (the ssh user's sudo lines for `aibridge-pinhole list` and `nft list ruleset` only):
  python3 ops/ingress_check.py --check           CHECK lines (ingress.declared, ingress.pinholes, ingress.published, ingress.listen,
                                                 ingress.allow_list), then every undeclared/expired item in full, indented
  python3 ops/ingress_check.py --print-current   a starter declared file from what is open now, every purpose "TO REVIEW", on stdout
ops/after_batch.py sends this file over ssh on every pass (only the CHECK lines are taken, through mask_token), and
`ops/after_batch.py --ingress-print-current` prints the starter from the operator's machine (the file does not have to be deployed yet).

What is open (read each time, nothing cached):
  pinhole    a guest subnet -> one address:port exception: `ip saddr S ip daddr D tcp|udp dport P return|accept` rules in the ip filter
             DOCKER-USER and INPUT chains (`nft list ruleset`), plus `aibridge-pinhole list` (lines `SUBNET IP PORT`)
  published  a container port published on the host (`docker ps`, `HOST_IP:PORT->CPORT/PROTO`); container-only ports are ignored
  listen     a listening TCP socket or bound UDP socket (`ss -ltnH`, `ss -lunH`) that is not a published port (those are judged above);
             loopback (127.0.0.0/8, ::1, %lo) is ignored
  allow      a line `IP PORT` of root's /etc/aibridge-pinhole.allow: what aibridge-pinhole may open (a missing file is no finding)

REACH (ingress.reach): the other direction. Each stack's gateways file (stacks/NAME/gateways/gateways.json, written by
ops/gateways_sync.py) names the GPU gates its jobs call and the wake service that wakes a sleeping GPU host ("gates": {host: {"url",
"wake_url"}}). Every one of those addresses needs a pinhole from the stack's network (stack-NAME_default) or the call times out: a
wake_url with no pinhole to it leaves a voice note that finds the GPU host asleep unable to wake it. A gate or
wake address no pinhole covers -> FAIL, said as stack: IP:PORT (what). Stacks with no gateways file or no such network are skipped.

DECLARED: ops/ingress.json on the Docker host (git-ignored: addresses and ports of an installation never go in the repo; the shape is
ops/ingress.json.example). JSON {"entries": [...]}, one entry per allowed way in:
  {"kind": "pinhole",   "src": CIDR|IP|"*", "dst": IP|CIDR|"own-gateway"|"*", "port": N|"A-B", "proto": "tcp"|"udp", ...}
  {"kind": "published", "container": NAME or glob (stack-*-web), "port": N|"A-B" (the host port), "bind": IP|CIDR|"*", "proto": ...}
  {"kind": "listen",    "bind": IP|CIDR|"*", "port": N|"A-B", "proto": ...}
  {"kind": "allow",     "dst": IP|CIDR, "port": N|"A-B"}
  every entry: "purpose": why it is open (free text, required); "temporary_until": "YYYY-MM-DD" (optional, the last day it may be open)
proto defaults to tcp; a missing bind/src/dst or "*" matches any; a CIDR covers every address (a pinhole's src: every subnet) inside it;
"own-gateway" is the first address of the pinhole's own source subnet (each stack's nginx -> its own waker). A wildcard listener
(0.0.0.0, ::, *) is covered only by a bind that is missing, "*", or the same wildcard.

Rules: open and covered by no entry -> FAIL (said as IP:PORT). An entry whose purpose is "TO REVIEW" (the starter's) covers nothing.
An entry past its temporary_until that still covers something open -> FAIL. A declared entry with nothing open is a note, never a
failure. No declared file -> ONE fail, ingress.declared, saying how to make it; invalid entries are listed in ingress.declared and
cover nothing. A source that cannot be read fails its own check (the wrapper's list alone is only a note: nft is the truth).
"""
import datetime, fnmatch, ipaddress, json, os, re, subprocess, sys

DECLARED = os.environ.get("INGRESS_FILE", "ops/ingress.json")
ALLOW_FILE = "/etc/aibridge-pinhole.allow"
TO_REVIEW = "TO REVIEW"
CHECK_OF = {"pinhole": "ingress.pinholes", "published": "ingress.published", "listen": "ingress.listen", "allow": "ingress.allow_list"}
CMDS = {"pinholes": ["sudo", "-n", "/usr/local/sbin/aibridge-pinhole", "list"],
        "nft": ["sudo", "-n", "/usr/sbin/nft", "list", "ruleset"],
        "docker": ["docker", "ps", "--format", "{{.Names}} {{.Ports}}"],
        "ss_tcp": ["ss", "-ltnH"],
        "ss_udp": ["ss", "-lunH"]}
WILD = ("0.0.0.0", "::", "*")
HOW_TO = ("ops/ingress.json missing on the Docker host: there, python3 ops/ingress_check.py --print-current > ops/ingress.json.new, "
          "write each purpose (TO REVIEW = undeclared), mv it to ops/ingress.json")


# ---------- reading what is open ----------
STACKS_DIR = os.environ.get("INGRESS_STACKS_DIR", "stacks")


def gather_reach():
    """[(stack, subnet, [(ip, port, what)])]: the gate and wake addresses of each stack's gateways file, with its network's subnet."""
    out = []
    try:
        names = sorted(os.listdir(STACKS_DIR))
    except OSError:
        return out
    for st in names:
        path = os.path.join(STACKS_DIR, st, "gateways", "gateways.json")
        try:
            gates = json.load(open(path)).get("gates") or {}
        except (OSError, ValueError, AttributeError):
            continue
        want = []
        for host, g in gates.items() if isinstance(gates, dict) else ():
            g = g or {}
            for key, what in (("url", f"{host} gate"), ("wake_url", "wake service")):
                url = str(g.get(key) or "")
                if key == "url" and g.get("proxied"):
                    # behind the credential proxy the url names the proxy; the proxy, on the same network, still needs the gate's pinhole
                    url = f"http://{g.get('upstream_host')}:{g.get('port')}"
                m = re.match(r"https?://(\d+\.\d+\.\d+\.\d+):(\d+)", url)
                if m and (m.group(1), int(m.group(2))) not in [(w[0], w[1]) for w in want]:
                    want.append((m.group(1), int(m.group(2)), what))
        if not want:
            continue
        try:
            r = subprocess.run(["docker", "network", "inspect", "-f", "{{range .IPAM.Config}}{{.Subnet}} {{end}}", f"stack-{st}_default"],
                               capture_output=True, text=True, timeout=30)
            subnet = r.stdout.split()[0] if r.returncode == 0 and r.stdout.split() else ""
        except (OSError, subprocess.TimeoutExpired):
            subnet = ""
        if subnet:
            out.append((st, subnet, want))
    return out


def check_reach(pins, reach):
    """-> (name, ok, detail, full): every gate / wake address of a stack covered by a pinhole from its subnet."""
    missing = []
    for st, subnet, want in reach:
        try:
            net = ipaddress.ip_network(subnet, strict=False)
        except ValueError:
            continue
        for ip, port, what in want:
            ok = False
            for it in pins:
                try:
                    src_ok = it["src"] in ("*", "0.0.0.0/0") or net.subnet_of(ipaddress.ip_network(it["src"], strict=False))
                except (ValueError, TypeError):
                    src_ok = False
                if src_ok and it["dst"] == ip and it["proto"] == "tcp" and it["port"] == port:
                    ok = True
                    break
            if not ok:
                missing.append(f"{st}: {ip}:{port} ({what})")
    n = sum(len(w) for _, _, w in reach)
    if missing:
        return ("ingress.reach", False, f"{len(missing)} of {n} gate/wake addresses have no pinhole from their stack: {few(missing)}"
                " (open with aibridge-pinhole add SUBNET IP PORT, as the operator)", missing)
    return ("ingress.reach", True, f"{n} gate/wake addresses of {len(reach)} stacks, each with its pinhole", [])


def gather():
    """{source: (rc, text)}; the allow list: rc 0 read, 2 missing, 1 unreadable."""
    out = {}
    for k, cmd in CMDS.items():
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            out[k] = (r.returncode, r.stdout)
        except (OSError, subprocess.TimeoutExpired):
            out[k] = (127, "")
    try:
        out["allow"] = (0, open(ALLOW_FILE).read())
    except FileNotFoundError:
        out["allow"] = (2, "")
    except OSError:
        out["allow"] = (1, "")
    out["reach"] = gather_reach()
    return out


def bare(addr):
    """'[::]' -> '::'; '0.0.0.0%lo' -> ('0.0.0.0', 'lo')."""
    addr, _, iface = addr.partition("%")
    return addr.strip("[]"), iface.strip("[]")


def is_loopback(addr, iface=""):
    if iface == "lo":
        return True
    try:
        a = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return a.is_loopback or bool(getattr(a, "ipv4_mapped", None) and a.ipv4_mapped.is_loopback)


def pin(src, dst, proto, port, where):
    return {"kind": "pinhole", "src": src, "dst": dst, "proto": proto, "port": int(port), "where": where}


def parse_pinhole_list(text):
    """aibridge-pinhole list: `SUBNET IP PORT` per line (tcp)."""
    items = []
    for line in text.splitlines():
        f = line.split("#")[0].split()
        if len(f) == 3 and f[2].isdigit():
            items.append(pin(f[0], f[1], "tcp", f[2], "DOCKER-USER"))
    return items


def parse_nft(text):
    """-> (pinhole items of the ip filter DOCKER-USER and INPUT chains, {chain: policy} of the ip filter base chains)."""
    stack, items, policy = [], [], {}
    for raw in text.splitlines():
        line = raw.strip()
        if line.endswith("{"):
            stack.append(line[:-1].strip())
            continue
        if line == "}":
            if stack:
                stack.pop()
            continue
        table = next((s for s in stack if s.startswith("table ")), "")
        chain = next((s[6:] for s in stack if s.startswith("chain ")), "")
        if table != "table ip filter" or chain not in ("DOCKER-USER", "INPUT"):
            continue
        m = re.search(r"\bpolicy (accept|drop);", line)
        if m:
            policy[chain] = m.group(1)
        m = re.search(r"\bip saddr (\S+) ip daddr (\S+) (tcp|udp) dport (\d+)(?:-(\d+))?\b.*\b(accept|return)\b", line)
        if m:
            lo, hi = int(m.group(4)), int(m.group(5) or m.group(4))
            items += [pin(m.group(1), m.group(2), m.group(3), p, chain) for p in range(lo, min(hi, lo + 1023) + 1)]
    return items, policy


PUB = re.compile(r"(\[[^\]]*\]|[^\s:\[\]]+):(\d+)(?:-(\d+))?->(\d+)(?:-(\d+))?/(tcp|udp|sctp)")


def parse_docker(text):
    """`NAME PORTS` lines of docker ps: only HOST:PORT->... parts are published; `80/tcp` alone is the container's own."""
    items = []
    for line in text.splitlines():
        name, _, ports = line.strip().partition(" ")
        for part in ports.split(","):
            m = PUB.fullmatch(part.strip())
            if not m:
                continue
            bind = bare(m.group(1))[0]
            if is_loopback(bind):
                continue
            lo, hi = int(m.group(2)), int(m.group(3) or m.group(2))
            items += [{"kind": "published", "container": name, "bind": bind, "proto": m.group(6), "port": p}
                      for p in range(lo, min(hi, lo + 1023) + 1)]
    return items


def parse_ss(text, proto):
    """ss -ltnH / -lunH: State Recv-Q Send-Q Local Peer [Process]; Local is ADDR:PORT, [V6]:PORT, *:PORT, ADDR%IFACE:PORT."""
    items = []
    for line in text.splitlines():
        f = line.split()
        if len(f) < 5:
            continue
        addr, _, port = f[3].rpartition(":")
        if not port.isdigit():
            continue
        addr, iface = bare(addr)
        if is_loopback(addr, iface):
            continue
        items.append({"kind": "listen", "bind": addr or "*", "proto": proto, "port": int(port)})
    return items


def parse_allow(text):
    items = []
    for line in text.splitlines():
        f = line.split("#")[0].split()
        if len(f) == 2 and f[1].isdigit():
            items.append({"kind": "allow", "dst": f[0], "proto": "tcp", "port": int(f[1])})
    return items


def show(it):
    """An item as IP:PORT (a pinhole with its source subnet); nothing else of the host is said."""
    v6 = ":" in it.get("dst", it.get("bind", ""))
    host = it.get("dst") if it["kind"] in ("pinhole", "allow") else it.get("bind")
    hp = (f"[{host}]" if v6 else host) + f":{it['port']}" + ("" if it.get("proto", "tcp") == "tcp" else "/" + it["proto"])
    if it["kind"] == "pinhole":
        return f"{hp} from {it['src']}"
    if it["kind"] == "published":
        return f"{hp} ({it['container']})"
    return hp


def open_items(src):
    """-> ({kind: [items]}, {kind: problem or ''}, notes)."""
    found = {k: [] for k in CHECK_OF}
    problem = {k: "" for k in CHECK_OF}
    notes = {k: [] for k in CHECK_OF}
    rc, text = src.get("nft", (1, ""))
    pins, policy = parse_nft(text) if rc == 0 else ([], {})
    if rc != 0 or not text.strip():
        problem["pinhole"] = f"cannot read the firewall (sudo -n nft list ruleset, rc {rc})"
    rc, text = src.get("pinholes", (1, ""))
    if rc == 0:
        pins += parse_pinhole_list(text)
    else:
        notes["pinhole"].append(f"aibridge-pinhole list not read (rc {rc})")
    seen = set()
    for it in pins:
        k = (it["src"], it["dst"], it["proto"], it["port"])
        if k not in seen:
            seen.add(k)
            found["pinhole"].append(it)
    rc, text = src.get("docker", (1, ""))
    if rc != 0:
        problem["published"] = f"cannot read docker ps (rc {rc})"
    found["published"] = parse_docker(text) if rc == 0 else []
    pubs = {(p["bind"], p["proto"], p["port"]) for p in found["published"]}
    for key, proto in (("ss_tcp", "tcp"), ("ss_udp", "udp")):
        rc, text = src.get(key, (1, ""))
        if rc != 0:
            problem["listen"] = f"cannot read ss ({key}, rc {rc})"
            continue
        found["listen"] += [it for it in parse_ss(text, proto) if (it["bind"], it["proto"], it["port"]) not in pubs]
    if policy.get("INPUT"):
        notes["listen"].append(f"INPUT policy {policy['INPUT']}")
    rc, text = src.get("allow", (2, ""))
    if rc == 0:
        found["allow"] = parse_allow(text)
    elif rc == 2:
        notes["allow"].append("no allow list on this host")
    else:
        problem["allow"] = f"cannot read {ALLOW_FILE}"
    return found, problem, notes


# ---------- the declared file ----------
def port_range(v):
    m = None if isinstance(v, bool) else re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", str(v))
    if not m:
        raise ValueError(f"port {v!r}")
    lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
    if not (0 < lo <= hi <= 65535):
        raise ValueError(f"port {v!r}")
    return lo, hi


def check_addr(v, what, extra=()):
    if v in (None, "", "*") or v in extra:
        return
    try:
        ipaddress.ip_network(str(v), strict=False)
    except ValueError:
        raise ValueError(f"{what} {v!r}")


def load_declared(text):
    """-> (entries, errors). Each entry gets n (its place in the file, from 1), lo/hi, until (date or None), review."""
    data = json.loads(text)
    raw = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise ValueError('no "entries" list')
    entries, errors = [], []
    for n, e in enumerate(raw, 1):
        try:
            if not isinstance(e, dict):
                raise ValueError("not an object")
            kind = e.get("kind")
            if kind not in CHECK_OF:
                raise ValueError(f"kind {kind!r}")
            purpose = str(e.get("purpose") or "").strip()
            if not purpose:
                raise ValueError("no purpose")
            lo, hi = port_range(e.get("port"))
            proto = e.get("proto") or "tcp"
            if proto not in ("tcp", "udp", "sctp"):
                raise ValueError(f"proto {proto!r}")
            if kind == "pinhole":
                check_addr(e.get("src"), "src")
                check_addr(e.get("dst"), "dst", ("own-gateway",))
            elif kind == "allow":
                check_addr(e.get("dst"), "dst")
            else:
                check_addr(e.get("bind"), "bind")
            if kind == "published" and not e.get("container"):
                raise ValueError("no container")
            until = e.get("temporary_until")
            until = datetime.date.fromisoformat(until) if until else None
            entries.append({**e, "n": n, "lo": lo, "hi": hi, "proto": proto, "until": until,
                            "review": purpose.upper().startswith(TO_REVIEW)})
        except (ValueError, TypeError) as ex:
            errors.append(f"entry {n}: {ex}")
    return entries, errors


def within(addr, spec):
    """An open address/subnet inside a declared spec (missing or * = any)."""
    if spec in (None, "", "*"):
        return True
    if addr == spec:
        return True
    try:
        return ipaddress.ip_network(addr, strict=False).subnet_of(ipaddress.ip_network(str(spec), strict=False))
    except (ValueError, TypeError):
        return False


def bind_ok(addr, spec):
    if addr in WILD:
        return spec in (None, "", "*") or bare(str(spec))[0] == addr
    return within(addr, spec)


def own_gateway(src):
    try:
        net = ipaddress.ip_network(src, strict=False)
        return str(net.network_address + 1)
    except ValueError:
        return None


def matches(e, it):
    if e["kind"] != it["kind"] or e["proto"] != it["proto"] or not e["lo"] <= it["port"] <= e["hi"]:
        return False
    if it["kind"] == "pinhole":
        dst_ok = it["dst"] == own_gateway(it["src"]) if e.get("dst") == "own-gateway" else within(it["dst"], e.get("dst"))
        return within(it["src"], e.get("src")) and dst_ok
    if it["kind"] == "published":
        return fnmatch.fnmatchcase(it["container"], str(e["container"])) and bind_ok(it["bind"], e.get("bind"))
    if it["kind"] == "listen":
        return bind_ok(it["bind"], e.get("bind"))
    return within(it["dst"], e.get("dst"))


def few(items, k=3):
    return ", ".join(items[:k]) + (f" (+{len(items) - k} more)" if len(items) > k else "")


def judge(found, entries, today, problem=None, notes=None):
    """-> [(check name, ok, detail, [full lines])] for the four kinds."""
    out = []
    for kind, name in CHECK_OF.items():
        mine = [e for e in entries if e["kind"] == kind]
        used, undeclared, expired, review = set(), [], [], 0
        for it in found.get(kind, []):
            cand = [e for e in mine if matches(e, it)]
            used.update(e["n"] for e in cand)
            live = [e for e in cand if not e["review"] and not (e["until"] and today > e["until"])]
            if live:
                continue
            old = [e for e in cand if not e["review"] and e["until"] and today > e["until"]]
            if old:
                expired.append(f"{show(it)} (until {max(e['until'] for e in old)})")
            else:
                undeclared.append(show(it))
                review += any(e["review"] for e in cand)
        idle = [e for e in mine if e["n"] not in used]
        extra = list((notes or {}).get(kind, []))
        if idle:
            extra.append(f"{len(idle)} declared not open now (entr{'y' if len(idle) == 1 else 'ies'} {few([str(e['n']) for e in idle], 5)})")
        tail = ("; " + "; ".join(extra)) if extra else ""
        prob = (problem or {}).get(kind)
        full = [f"undeclared {s}" for s in undeclared] + [f"expired {s}" for s in expired]
        if prob:
            out.append((name, False, prob + tail, full))
        elif undeclared or expired:
            parts = []
            if undeclared:
                parts.append(f"{len(undeclared)} open without a declared purpose" + (f" ({review} still TO REVIEW)" if review else "")
                             + f": {few(undeclared)}")
            if expired:
                parts.append(f"{len(expired)} past temporary_until, still open: {few(expired)}")
            out.append((name, False, "; ".join(parts) + tail, full))
        else:
            out.append((name, True, f"{len(found.get(kind, []))} open, all declared" + tail, full))
    return out


def run_check(src, declared_text, today):
    """-> [(name, ok, detail, full)]: the declared check first; with no declared file it is the only one."""
    if declared_text is None:
        return [("ingress.declared", False, HOW_TO, [])]
    try:
        entries, errors = load_declared(declared_text)
    except (ValueError, TypeError) as ex:
        return [("ingress.declared", False, f"ops/ingress.json unreadable ({ex}): fix it (format: ops/ingress.json.example)", [])]
    rev = sum(e["review"] for e in entries)
    by = {k: sum(e["kind"] == k for e in entries) for k in CHECK_OF}
    head = f"{len(entries)} entries ({', '.join(f'{k} {v}' for k, v in by.items())})" + (f", {rev} still TO REVIEW" if rev else "")
    res = [("ingress.declared", not errors, head + (f"; invalid, covering nothing: {few(errors)}" if errors else ""), errors)]
    found, problem, notes = open_items(src)
    res += judge(found, entries, today, problem, notes)
    if "reach" in src and not problem["pinhole"]:
        res.append(check_reach(found["pinhole"], src["reach"]))
    return res


# ---------- the starter file ----------
def starter(found):
    """A declared file from what is open now: every purpose TO REVIEW. The waker pinholes (a subnet to its own gateway) are one entry."""
    entries, gw = [], set()
    for it in found["pinhole"]:
        if it["dst"] == own_gateway(it["src"]):
            gw.add((it["proto"], it["port"]))
            continue
        entries.append({"kind": "pinhole", "src": it["src"], "dst": it["dst"], "port": it["port"], "proto": it["proto"]})
    entries[:0] = [{"kind": "pinhole", "src": "*", "dst": "own-gateway", "port": p, "proto": pr} for pr, p in sorted(gw)]
    for it in found["published"]:
        entries.append({"kind": "published", "container": it["container"], "bind": it["bind"], "port": it["port"], "proto": it["proto"]})
    for it in found["listen"]:
        entries.append({"kind": "listen", "bind": it["bind"], "port": it["port"], "proto": it["proto"]})
    for it in found["allow"]:
        entries.append({"kind": "allow", "dst": it["dst"], "port": it["port"]})
    for e in entries:
        if e.get("proto") == "tcp":
            del e["proto"]
        e["purpose"] = TO_REVIEW
    return ('{\n  "_doc": "Ways into this Docker host, one entry per way (format: ops/ingress_check.py). Made by --print-current '
            + datetime.date.today().isoformat() + ': write each purpose; TO REVIEW counts as undeclared.",\n  "entries": [\n    '
            + ",\n    ".join(json.dumps(e) for e in entries) + "\n  ]\n}\n")


def main(argv):
    if argv[:1] == ["--print-current"]:
        found, problem, _ = open_items(gather())
        for kind, why in problem.items():
            if why:
                print(f"ingress_check: {kind}: {why} (left out of the starter)", file=sys.stderr)
        sys.stdout.write(starter(found))
        return 0
    if argv[:1] not in ([], ["--check"]):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        text = open(DECLARED).read()
    except FileNotFoundError:
        text = None
    except OSError as ex:
        print(f"CHECK ingress.declared fail cannot read {DECLARED} ({type(ex).__name__})")
        return 0
    for name, ok, detail, full in run_check(gather() if text is not None else {}, text, datetime.date.today()):
        print(f"CHECK {name} {'ok' if ok else 'fail'} {detail}")
        for line in full:
            print("    " + line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
