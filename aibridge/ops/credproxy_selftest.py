#!/usr/bin/env python3
"""Offline checks of ops/credproxy.py: what the bot's copy keeps, what only the proxy gets, the nginx template.
Run: python3 -I ops/credproxy_selftest.py"""
import importlib.util, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("credproxy", os.path.join(HERE, "credproxy.py"))
cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        fails.append(name)


REAL = "real-" + "x" * 30
cfg = {"image": [{"name": "accel1", "url": "http://172.24.0.9:8660", "token": REAL}],
       "gates": {"accel1": {"url": "http://172.24.0.9:8700/", "token": REAL + "g"}},
       "zabbix": {"url": "https://zbx.example:8443/api", "token": "z" * 64},
       "escritorio": {"url": "http://172.24.0.9:8700", "wake_url": "http://172.24.0.5:8090/despertar?maquina=a"},
       "web": {"repo": "a-repo", "url": "https://site.example"}, "cloud_order": ["A", "B"]}
ST = cp.new_token()
agent, routes = cp.split(cfg, ST)
blob = repr(agent)
check("no real token is left in the bot's copy", REAL not in blob and "z" * 64 not in blob, blob[:200])
check("every url+token entry points at the proxy with the stack token, keeps its real port and says proxied",
      agent["image"][0] == {"name": "accel1", "url": cp.PROXY_BASE + routes[0]["id"], "token": ST, "port": 8660, "proxied": True,
                            "upstream_host": "172.24.0.9"}, agent["image"][0])
check("the entry's path stays in the bot's url and the upstream is scheme://host:port (zbx_endpoint sees the same path)",
      agent["zabbix"]["url"] == cp.PROXY_BASE + routes[2]["id"] + "/api" and routes[2]["url"] == "https://zbx.example:8443", (agent["zabbix"], routes[2]))
check("a dict entry (gates.accel1) and an https one with a path (zabbix) too", agent["gates"]["accel1"]["port"] == 8700
      and agent["zabbix"]["port"] == 8443 and agent["zabbix"]["url"].startswith(cp.PROXY_BASE), (agent["gates"], agent["zabbix"]))
check("entries without a token stay as they are (a wake url, a site url)", agent["escritorio"] == cfg["escritorio"] and agent["web"] == cfg["web"])
check("the input is not changed", cfg["image"][0]["token"] == REAL)
check("route ids are stable and distinct", cp.split(cfg, ST)[1] == routes and len({r["id"] for r in routes}) == 3, routes)
env = cp.env_file(routes, ST)
check("the env file has the stack token and each real url and token", f"STACK_TOKEN={ST}" in env and REAL in env
      and "UP_" + routes[2]["id"] + "_URL=https://zbx.example:8443" in env, env)
tpl = cp.template(routes)
check("the template holds no secret, only names", REAL not in tpl and ST not in tpl and "${UP_" + routes[0]["id"] + "_TOKEN}" in tpl)
check("a request without the stack token gets 403; the real token replaces the header", "return 403" in tpl
      and 'proxy_set_header Authorization "Bearer ${UP_' in tpl and '"~^Bearer ${STACK_TOKEN}$" 1' in tpl)
check("https upstreams accept a chain with several intermediates (nginx's default allows one)", tpl.count("proxy_ssl_verify_depth 4;") == 2)
check("https upstreams verify the certificate and send SNI; http ones carry no ssl lines", tpl.count("proxy_ssl_verify on;") == 2
      and tpl.count("proxy_ssl_server_name on;") == 2)
leak = {"maquinas": {"url": "https://mq.example", "key": "k" * 20}, "image": [{"url": "http://h:1", "token": "goodtoken1"}]}
check("a credential the proxy does not carry is found (maquinas key)", cp.leftover_secrets(cp.split(leak, ST)[0]) == ["maquinas.key"])
check("a clean copy has none", cp.leftover_secrets(agent) == [])
check("the map bucket fits a real stack token (the default 64 makes nginx refuse to start)",
      "map_hash_bucket_size 256;" in tpl and len("Bearer " + cp.new_token()) + 16 < 256)
check("health GETs pass without a token; nothing else does", "limit_except GET HEAD { deny all; }" in tpl and "(?:healthz|health))$" in tpl)
check("bodies stream and long jobs are not cut", all(x in tpl for x in ("proxy_request_buffering off", "proxy_buffering off",
      "client_max_body_size 0", "proxy_read_timeout 3600s", "proxy_connect_timeout 3s")))
for bad in ({"t": {"url": "http://h:1", "token": 'a"; return 200; #xxxxxxxx'}}, {"t": {"url": "http://h:1/$x", "token": "goodtoken1"}},
            {"t": {"url": "http://h:1", "token": "has space in it"}}):
    try:
        cp.split(bad, ST); ok = False
    except ValueError:
        ok = True
    check(f"refused, nothing written: {list(bad['t'].values())[0][:22]}…", ok)
print("\n".join(fails) or "credproxy_selftest: all ok")
sys.exit(1 if fails else 0)
