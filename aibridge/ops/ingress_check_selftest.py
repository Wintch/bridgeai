#!/usr/bin/env python3
"""Offline selftest of ops/ingress_check.py (declared ways into the Docker host against what is open) and its after_batch wiring.
Fake command outputs in the shapes the real ones have (aibridge-pinhole list, nft list ruleset, docker ps, ss -ltnH / -lunH, the allow
list); only documentation addresses (RFC 5737) and made-up ports and names."""
import contextlib, datetime, importlib.util, io, ipaddress, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ic = load("ingress_check")
fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


TODAY = datetime.date(2026, 6, 15)
PINHOLES = "198.51.100.0/24 192.0.2.10 7001\n198.51.100.0/24 192.0.2.10 7001\n198.51.101.0/24 192.0.2.11 7002\n"
NFT = """table ip nat {
\tchain DOCKER {
\t\tiifname != "br-0" meta l4proto tcp ip daddr 192.0.2.64 tcp dport 7010 counter packets 0 bytes 0 dnat to 172.30.0.2:8080
\t}
}
table ip filter {
\tchain FORWARD {
\t\ttype filter hook forward priority filter; policy drop;
\t\tjump DOCKER-USER
\t}

\tchain DOCKER-USER {
\t\tct state related,established counter packets 10 bytes 900 return
\t\tiifname "lo" counter packets 0 bytes 0 return
\t\tip saddr 198.51.100.0/24 ip daddr 192.0.2.10 tcp dport 7001 counter packets 4 bytes 240 return
\t\tip saddr 198.51.101.0/24 ip daddr 192.0.2.11 tcp dport 7002 counter packets 0 bytes 0 return
\t\tip saddr 198.51.0.0/16 ip daddr 192.168.0.0/16 counter packets 0 bytes 0 drop
\t\tip saddr 198.51.0.0/16 counter packets 0 bytes 0 return
\t\tip saddr 203.0.113.0/24 counter packets 0 bytes 0 return
\t\tcounter packets 0 bytes 0 drop
\t}

\tchain INPUT {
\t\ttype filter hook input priority filter; policy accept;
\t\tip saddr 198.51.100.0/24 ip daddr 198.51.100.1 tcp dport 3099 counter packets 3 bytes 180 accept
\t\tip saddr 198.51.101.0/24 ip daddr 198.51.101.1 tcp dport 3099 counter packets 0 bytes 0 accept
\t\tip saddr 198.51.101.0/24 ip daddr 192.0.2.64 tcp dport 7300 counter packets 0 bytes 0 accept comment "aibridge-hostpin"
\t\tip saddr 198.51.0.0/16 ct state related,established counter packets 0 bytes 0 accept
\t\tip saddr 198.51.0.0/16 counter packets 0 bytes 0 drop
\t}
}
table ip6 filter {
\tchain DOCKER-USER {
\t}
}
table inet sleepwatch {
\tcounter seen_in {
\t\tpackets 5 bytes 600
\t}

\tchain entrada {
\t\ttype filter hook input priority raw; policy accept;
\t\tip saddr 192.0.2.66 ip daddr 192.0.2.64 tcp dport 7999 counter name "seen_in" accept
\t}
}
"""
DOCKER = """elated_shannon
web-a 80/tcp, 192.0.2.64:7010->8080/tcp
db-x 0.0.0.0:7432->5432/tcp, [::]:7432->5432/tcp
local-only 127.0.0.1:7500->7500/tcp
range-y 192.0.2.64:7600-7601->7600-7601/udp
bot-api 80/tcp
"""
SS_T = """LISTEN 0      5      192.0.2.64:7661  0.0.0.0:*
LISTEN 0      4096   192.0.2.64:7010  0.0.0.0:*
LISTEN 0      128         0.0.0.0:22    0.0.0.0:*
LISTEN 0      5      198.51.100.1:3099  0.0.0.0:*
LISTEN 0      4096        0.0.0.0:7432  0.0.0.0:*
LISTEN 0      4096           [::]:7432     [::]:*
LISTEN 0      128            [::]:22       [::]:*
LISTEN 0      4096              *:10050       *:*
LISTEN 0      4096      127.0.0.1:7777  0.0.0.0:*
LISTEN 0      4096          [::1]:7778     [::]:*
LISTEN 0      4096   127.0.0.53%lo:53   0.0.0.0:*
"""
SS_U = """UNCONN 0      0      0.0.0.0:111 0.0.0.0:*
UNCONN 0      0      127.0.0.1:323 0.0.0.0:*
UNCONN 0      0      [fe80::1]%eth0:546 [::]:*
"""
ALLOW = "# root's list: IP PORT that aibridge-pinhole may open\n192.0.2.10 7001\n192.0.2.11 7002\n\n"
SRC = {"pinholes": (0, PINHOLES), "nft": (0, NFT), "docker": (0, DOCKER), "ss_tcp": (0, SS_T), "ss_udp": (0, SS_U), "allow": (0, ALLOW)}

ALL = [
    {"kind": "pinhole", "src": "198.51.100.0/24", "dst": "192.0.2.10", "port": 7001, "purpose": "stack A to its model server"},
    {"kind": "pinhole", "src": "198.51.101.0/24", "dst": "192.0.2.11", "port": 7002, "purpose": "stack B to its desktop"},
    {"kind": "pinhole", "src": "*", "dst": "own-gateway", "port": 3099, "purpose": "each stack's nginx to its own waker"},
    {"kind": "pinhole", "src": "198.51.0.0/16", "dst": "192.0.2.64", "port": 7300, "purpose": "the gate on this host"},
    {"kind": "published", "container": "web-*", "bind": "192.0.2.64", "port": 7010, "purpose": "web chat"},
    {"kind": "published", "container": "db-x", "port": 7432, "purpose": "shared database"},
    {"kind": "published", "container": "range-y", "port": "7600-7601", "proto": "udp", "purpose": "media"},
    {"kind": "listen", "bind": "192.0.2.64", "port": 7661, "purpose": "waker"},
    {"kind": "listen", "port": 22, "purpose": "ssh"},
    {"kind": "listen", "bind": "198.51.0.0/16", "port": 3099, "purpose": "wakers on the stack gateways"},
    {"kind": "listen", "bind": "*", "port": 10050, "purpose": "monitoring agent"},
    {"kind": "listen", "port": 111, "proto": "udp", "purpose": "rpcbind"},
    {"kind": "listen", "bind": "fe80::/10", "port": 546, "proto": "udp", "purpose": "dhcpv6 client"},
    {"kind": "allow", "dst": "192.0.2.0/24", "port": "7000-7099", "purpose": "model servers and desktops"},
]


def decl(entries):
    return json.dumps({"entries": entries})


def res(entries, src=SRC, today=TODAY):
    return {n: (ok, d, full) for n, ok, d, full in ic.run_check(src, decl(entries) if entries is not None else None, today)}


# ---- parsers, on the real output shapes
found, problem, notes = ic.open_items(SRC)
pins = sorted(ic.show(i) for i in found["pinhole"])
check("pinholes: nft DOCKER-USER and INPUT exceptions plus the wrapper's list, a duplicate line counted once; drops, generic returns and "
      "other tables are not pinholes", pins,
      sorted(["192.0.2.10:7001 from 198.51.100.0/24", "192.0.2.11:7002 from 198.51.101.0/24", "198.51.100.1:3099 from 198.51.100.0/24",
              "198.51.101.1:3099 from 198.51.101.0/24", "192.0.2.64:7300 from 198.51.101.0/24"]))
check("published: HOST:PORT->... only (container-only ports and loopback binds ignored), a range expanded, [::] read as ::",
      sorted((i["container"], i["bind"], i["port"], i["proto"]) for i in found["published"]),
      sorted([("web-a", "192.0.2.64", 7010, "tcp"), ("db-x", "0.0.0.0", 7432, "tcp"), ("db-x", "::", 7432, "tcp"),
              ("range-y", "192.0.2.64", 7600, "udp"), ("range-y", "192.0.2.64", 7601, "udp")]))
check("listen: loopback (127/8, ::1, %lo) ignored, a published port's own listener left to the published check, * and fe80%iface read",
      sorted((i["bind"], i["port"], i["proto"]) for i in found["listen"]),
      sorted([("192.0.2.64", 7661, "tcp"), ("0.0.0.0", 22, "tcp"), ("198.51.100.1", 3099, "tcp"), ("::", 22, "tcp"), ("*", 10050, "tcp"),
              ("0.0.0.0", 111, "udp"), ("fe80::1", 546, "udp")]))
check("allow list: comments and blank lines skipped", sorted(ic.show(i) for i in found["allow"]), ["192.0.2.10:7001", "192.0.2.11:7002"])
check("no loopback anywhere in what is judged", any(ipaddress.ip_address(i.get("bind", i.get("dst"))).is_loopback
                                                     for k in found for i in found[k] if i.get("bind", i.get("dst")) not in ic.WILD), False)
check("the INPUT policy is said with the listeners; every source read", (notes["listen"], set(problem.values())), (["INPUT policy accept"], {""}))

# ---- no declared file: one failure, with the way to make it, and nothing is read
r = res(None)
check("missing file: ONE fail (ingress.declared) that says how to make the starter", (list(r), r["ingress.declared"][0],
      "--print-current" in r["ingress.declared"][1], "TO REVIEW" in r["ingress.declared"][1], len(r["ingress.declared"][1]) <= 200),
      (["ingress.declared"], False, True, True, True))
saved = ic.gather, ic.DECLARED
ic.gather, ic.DECLARED = (lambda: (_ for _ in ()).throw(AssertionError("read the host with no declared file"))), "/nonexistent/ingress.json"
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = ic.main(["--check"])
ic.gather, ic.DECLARED = saved
check("missing file from the command line: one CHECK line, exit 0, the host is not read", (rc, buf.getvalue().count("CHECK "),
      buf.getvalue().startswith("CHECK ingress.declared fail ")), (0, 1, True))

# ---- everything declared
r = res(ALL)
check("all declared: five checks, all ok", {n: v[0] for n, v in r.items()},
      {"ingress.declared": True, "ingress.pinholes": True, "ingress.published": True, "ingress.listen": True, "ingress.allow_list": True})
check("all declared: counts in the details", (r["ingress.pinholes"][1], r["ingress.declared"][1].startswith("14 entries (pinhole 4,")),
      ("5 open, all declared", True))

# ---- an undeclared pinhole fails, said as IP:PORT
r = res([e for e in ALL if e.get("port") != 7002])
check("undeclared pinhole: ingress.pinholes fails and names it as IP:PORT", (r["ingress.pinholes"][0], r["ingress.pinholes"][1],
      r["ingress.pinholes"][2]), (False, "1 open without a declared purpose: 192.0.2.11:7002 from 198.51.101.0/24",
                                  ["undeclared 192.0.2.11:7002 from 198.51.101.0/24"]))
check("undeclared pinhole: the other kinds are not affected", (r["ingress.published"][0], r["ingress.listen"][0], r["ingress.allow_list"][0]),
      (True, True, True))

# ---- temporary entries
tmp = [dict(e, temporary_until="2026-06-10") if e.get("port") == 7300 else e for e in ALL]
r = res(tmp)
check("expired temporary_until, still open: fails, with the date", (r["ingress.pinholes"][0], r["ingress.pinholes"][1]),
      (False, "1 past temporary_until, still open: 192.0.2.64:7300 from 198.51.101.0/24 (until 2026-06-10)"))
check("temporary_until today or later: still covered", (res(tmp, today=datetime.date(2026, 6, 10))["ingress.pinholes"][0],
      res(tmp, today=datetime.date(2026, 6, 9))["ingress.pinholes"][0]), (True, True))
gone = ALL + [{"kind": "listen", "port": 7999, "purpose": "test server", "temporary_until": "2026-01-01"}]
r = res(gone)
check("an expired entry with nothing open is only a note", (r["ingress.listen"][0], "1 declared not open now (entry 15)" in r["ingress.listen"][1]),
      (True, True))

# ---- TO REVIEW covers nothing
rv = [dict(e, purpose="TO REVIEW") if e["kind"] == "published" and e["container"] == "db-x" else e for e in ALL]
r = res(rv)
check("TO REVIEW counts as undeclared (both binds of the port), and says so",
      (r["ingress.published"][0], r["ingress.published"][1].startswith("2 open without a declared purpose (2 still TO REVIEW): "),
       "0.0.0.0:7432 (db-x)" in r["ingress.published"][1], "[::]:7432 (db-x)" in r["ingress.published"][1], r["ingress.declared"][1].endswith("1 still TO REVIEW")),
      (False, True, True, True, True))

# ---- declared but not open: a note, never a failure
extra = ALL + [{"kind": "published", "container": "old-app", "port": 7800, "purpose": "retired"}]
r = res(extra)
check("declared but not open: ok with a note", (r["ingress.published"][0], r["ingress.published"][1]),
      (True, "5 open, all declared; 1 declared not open now (entry 15)"))

# ---- matching rules
wild = [e for e in ALL if e.get("port") != 10050] + [{"kind": "listen", "bind": "192.0.2.64", "port": 10050, "purpose": "agent"}]
check("a wildcard listener is not covered by a specific bind", res(wild)["ingress.listen"][:2],
      (False, "1 open without a declared purpose: *:10050; INPUT policy accept; 1 declared not open now (entry 14)"))
nogw = [e for e in ALL if e.get("dst") != "own-gateway"] + [{"kind": "pinhole", "src": "*", "dst": "198.51.100.1", "port": 3099, "purpose": "one"}]
check("own-gateway: each subnet to its OWN first address only; a fixed dst covers just that one", res(nogw)["ingress.pinholes"][:2],
      (False, "1 open without a declared purpose: 198.51.101.1:3099 from 198.51.101.0/24"))
narrow = [e for e in ALL if e.get("port") != 7001] + [{"kind": "pinhole", "src": "198.51.100.128/25", "dst": "192.0.2.10", "port": 7001, "purpose": "x"}]
check("a declared src narrower than the open subnet does not cover it", res(narrow)["ingress.pinholes"][0], False)
udp = [e for e in ALL if e.get("port") != 111] + [{"kind": "listen", "port": 111, "purpose": "tcp only"}]
check("proto matters (a tcp entry does not cover a udp socket)", res(udp)["ingress.listen"][:2],
      (False, "1 open without a declared purpose: 0.0.0.0:111/udp; INPUT policy accept; 1 declared not open now (entry 14)"))

# ---- invalid entries and files
bad = ALL + [{"kind": "door", "port": 1, "purpose": "x"}, {"kind": "listen", "port": 70000, "purpose": "x"}, {"kind": "listen", "port": 1},
             {"kind": "allow", "dst": "not-an-ip", "port": 1, "purpose": "x"}, {"kind": "listen", "port": 1, "purpose": "x", "temporary_until": "soon"}]
r = res(bad)
check("invalid entries: ingress.declared fails and lists them; they cover nothing",
      (r["ingress.declared"][0], r["ingress.declared"][2][:4], len(r["ingress.declared"][2]), r["ingress.pinholes"][0]),
      (False, ["entry 15: kind 'door'", "entry 16: port 70000", "entry 17: no purpose", "entry 18: dst 'not-an-ip'"], 5, True))
r = ic.run_check(SRC, "{not json", TODAY)
check("a file that is not JSON: one fail, nothing else judged", [(x[0], x[1]) for x in r], [("ingress.declared", False)])

# ---- sources that cannot be read
r = res(ALL, src=dict(SRC, nft=(1, "")))
check("nft unreadable: ingress.pinholes fails (the wrapper's list alone is not the truth)", (r["ingress.pinholes"][0],
      r["ingress.pinholes"][1].startswith("cannot read the firewall")), (False, True))
r = res(ALL, src=dict(SRC, pinholes=(1, "")))
check("the wrapper's list unreadable: only a note", (r["ingress.pinholes"][0], "aibridge-pinhole list not read (rc 1)" in r["ingress.pinholes"][1]),
      (True, True))
r = res(ALL, src=dict(SRC, allow=(2, "")))
check("no allow list on the host: ok, said", (r["ingress.allow_list"][0], r["ingress.allow_list"][1].startswith("0 open, all declared; no allow list")),
      (True, True))
check("allow list unreadable, docker or ss failing: their checks fail", (res(ALL, src=dict(SRC, allow=(1, "")))["ingress.allow_list"][0],
      res(ALL, src=dict(SRC, docker=(1, "")))["ingress.published"][0], res(ALL, src=dict(SRC, ss_udp=(127, "")))["ingress.listen"][0]),
      (False, False, False))

# ---- the starter file
st = ic.starter(found)
ents = json.loads(st)["entries"]
check("starter: valid JSON, every purpose TO REVIEW, the own-gateway pinholes collapsed into one entry, first",
      (all(e["purpose"] == "TO REVIEW" for e in ents), ents[0], sum(e["kind"] == "pinhole" for e in ents)),
      (True, {"kind": "pinhole", "src": "*", "dst": "own-gateway", "port": 3099, "purpose": "TO REVIEW"}, 4))
r = res(ents)
check("starter as the declared file: everything open is still undeclared (TO REVIEW)",
      {n: v[0] for n, v in r.items() if n != "ingress.declared"},
      {"ingress.pinholes": False, "ingress.published": False, "ingress.listen": False, "ingress.allow_list": False})
r = res([dict(e, purpose="reviewed") for e in ents])
check("starter with every purpose written: all ok", all(v[0] for v in r.values()), True)
check("one line per entry (easy to edit by hand)", st.count("\n    {"), len(ents))

# ---- the repo's sample
ex = open(os.path.join(HERE, "ingress.json.example")).read()
entries, errors = ic.load_declared(ex)
addrs = re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", ex)
doc_nets = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "0.0.0.0/32")]
check("ingress.json.example: every kind, no invalid entry, only documentation addresses (RFC 5737)",
      (sorted({e["kind"] for e in entries}), errors, all(any(ipaddress.ip_address(a) in n for n in doc_nets) for a in addrs), bool(addrs)),
      (sorted(ic.CHECK_OF), [], True, True))

# ---- after_batch: the check on every pass, its lines through mask_token, only ingress.* taken
ab = load("after_batch")
asked = []


def fake(target, remote, alias=None, timeout=60, stdin=None):
    asked.append((target, remote, stdin))
    return 0, ("CHECK ingress.pinholes fail 1 open without a declared purpose: 192.0.2.11:7002 from 198.51.101.0/24\n"
               "    undeclared 192.0.2.11:7002 from 198.51.101.0/24\nCHECK waker ok not mine\nCHECK ingress.listen ok 123456789:AAH-x_y\n"), ""


p = ab.Pass()
with contextlib.redirect_stdout(io.StringIO()):
    ab.check_ingress({"AIBRIDGE_HOST": "u@h"}, p, run=fake)
check("after_batch check_ingress: only the ingress.* CHECK lines, masked; the module goes on stdin with --check",
      (sorted(p.res), p.res["ingress.listen"], asked[0][0], asked[0][1].endswith("python3 -I - --check"), asked[0][2] == open(ab.INGRESS_PY).read()),
      (["ingress.listen", "ingress.pinholes"], (True, "<masked>"), "u@h", True, True))
p = ab.Pass()
with contextlib.redirect_stdout(io.StringIO()):
    ab.check_ingress({"AIBRIDGE_HOST": "u@h"}, p, run=lambda *a, **k: (255, "", "ssh: no route to host"))
check("after_batch check_ingress: a host that did not run it is one failing check", (list(p.res), p.res["ingress.run"][0]), (["ingress.run"], False))
src = open(os.path.join(HERE, "after_batch.py")).read()
i = src.index("check_ingress(conf, p)")
check("after_batch runs it in the Docker host's stage, right after the Bot API check", (src.rfind("with p.stage(conf[\"AIBRIDGE_HOST\"])", 0, i) > 0,
      src.rindex("check_tgapi_read(conf, p)", 0, i) > i - 250), (True, True))
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = ab.ingress_print_current({"AIBRIDGE_HOST": "u@h"}, run=lambda t, r, **k: (0, '{"entries": []}\n', ""))
check("--ingress-print-current prints the host's starter here", (rc, buf.getvalue()), (0, '{"entries": []}\n'))
with contextlib.redirect_stderr(io.StringIO()):
    check("--ingress-print-current without AIBRIDGE_HOST: usage error", ab.ingress_print_current({}, run=fake), 2)

# --- ingress.reach: each stack's gate / wake addresses need a pinhole from its own subnet (without one for its wake_url a GPU job
# cannot wake the sleeping host) ---
P = lambda src, dst, port: ic.pin(src, dst, "tcp", port, "DOCKER-USER")
reach = [("novedades", "172.28.6.0/24", [("192.0.2.71", 8700, "gpuhost gate"), ("192.0.2.65", 8090, "wake service")]),
         ("user40", "172.28.10.0/24", [("192.0.2.65", 8090, "wake service")])]
pins = [P("172.28.6.0/24", "192.0.2.71", 8700), P("172.28.10.0/24", "192.0.2.65", 8090)]
name, ok, detail, full = ic.check_reach(pins, reach)
check("reach: a wake_url with no pinhole from its stack fails, named", (name, ok, full),
      ("ingress.reach", False, ["novedades: 192.0.2.65:8090 (wake service)"]))
check("reach: the operator's fix is in the detail", "aibridge-pinhole add" in detail, True)
name, ok, detail, full = ic.check_reach(pins + [P("172.28.6.0/24", "192.0.2.65", 8090)], reach)
check("reach: every address covered -> ok, counted", (ok, detail), (True, "3 gate/wake addresses of 2 stacks, each with its pinhole"))
check("reach: a wider source pinhole (172.28.0.0/16) covers the stack's subnet",
      ic.check_reach([P("172.28.0.0/16", "192.0.2.65", 8090), P("172.28.6.0/24", "192.0.2.71", 8700)], reach)[1], True)
check("reach: another stack's pinhole does not cover it",
      ic.check_reach([P("172.28.10.0/24", "192.0.2.71", 8700), P("172.28.0.0/16", "192.0.2.65", 8090)], reach)[1], False)
check("reach: same address, other port is not covered",
      ic.check_reach([P("172.28.0.0/16", "192.0.2.65", 8091), P("172.28.6.0/24", "192.0.2.71", 8700)], reach)[1], False)
import tempfile
with tempfile.TemporaryDirectory() as td:
    for st, gw in (("novedades", {"gates": {"gpuhost": {"url": "http://192.0.2.71:8700", "token": "x",
                                                         "wake_url": "http://192.0.2.65:8090/despertar?maquina=gpuhost"},
                                             "gpuhost-voz": {"url": "http://192.0.2.71:8700",
                                                             "wake_url": "http://192.0.2.65:8090/despertar?maquina=gpuhost"}}}),
                   ("tecnico", {"stt": [{"url": "http://192.0.2.71:8620"}]}),
                   ("broken", None)):
        os.makedirs(os.path.join(td, st, "gateways"))
        with open(os.path.join(td, st, "gateways", "gateways.json"), "w") as f:
            f.write(json.dumps(gw) if gw is not None else "{not json")
    real_dir, real_run = ic.STACKS_DIR, ic.subprocess.run
    ic.STACKS_DIR = td
    ic.subprocess.run = lambda cmd, **kw: type("R", (), {"returncode": 0, "stdout": "172.28.6.0/24 \n"})()
    try:
        got = ic.gather_reach()
    finally:
        ic.STACKS_DIR, ic.subprocess.run = real_dir, real_run
    check("reach: gather reads gates and wake_url once each; no gates or a broken file is skipped", got,
          [("novedades", "172.28.6.0/24", [("192.0.2.71", 8700, "gpuhost gate"), ("192.0.2.65", 8090, "wake service")])])
    # behind the credential proxy the gate's url names the proxy: the address that needs the pinhole is the upstream
    with open(os.path.join(td, "novedades", "gateways", "gateways.json"), "w") as f:
        json.dump({"gates": {"gpuhost": {"url": "http://credproxy:8080/s/0123456789", "token": "cp-x", "proxied": True,
                                         "upstream_host": "192.0.2.71", "port": 8700},
                             "by-name": {"url": "http://credproxy:8080/s/9876543210", "token": "cp-x", "proxied": True,
                                         "upstream_host": "gpu-name", "port": 8700}}}, f)
    ic.STACKS_DIR = td
    ic.subprocess.run = lambda cmd, **kw: type("R", (), {"returncode": 0, "stdout": "172.28.6.0/24 \n"})()
    try:
        behind = ic.gather_reach()
    finally:
        ic.STACKS_DIR, ic.subprocess.run = real_dir, real_run
    check("reach: a gate behind the credential proxy is checked at its real address",
          behind, [("novedades", "172.28.6.0/24", [("192.0.2.71", 8700, "gpuhost gate")])])
NFT = "table ip filter {\n chain DOCKER-USER {\n  ip saddr 172.28.0.0/16 ip daddr 192.0.2.65 tcp dport 8090 counter return\n }\n}\n"
check("reach: one more CHECK line once the firewall was read",
      [r[0] for r in ic.run_check({"nft": (0, NFT), "reach": reach}, '{"entries": []}', datetime.date(2026, 12, 3))][-1], "ingress.reach")
check("reach: no reach line when the firewall could not be read (that is ingress.pinholes' failure)",
      "ingress.reach" in [r[0] for r in ic.run_check({"nft": (1, ""), "reach": reach}, '{"entries": []}', datetime.date(2026, 12, 3))], False)

if fails:
    print("ingress_check_selftest: FAIL\n  " + "\n  ".join(fails))
    sys.exit(1)
print("ingress_check_selftest: all ok")
