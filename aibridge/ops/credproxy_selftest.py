#!/usr/bin/env python3
"""Offline checks of ops/credproxy.py (S11 part 2): what the bot's copy keeps, what only the proxy gets, the nginx template.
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
cfg = {"image": [{"name": "aishur", "url": "http://172.16.0.9:8660", "token": REAL}],
       "gates": {"aishur": {"url": "http://172.16.0.9:8700/", "token": REAL + "g"}},
       "zabbix": {"url": "https://zbx.example:8443/api", "token": "z" * 64},
       "escritorio": {"url": "http://172.16.0.9:8700", "wake_url": "http://172.16.0.5:8090/despertar?maquina=a"},
       "web": {"repo": "a-repo", "url": "https://site.example"}, "cloud_order": ["A", "B"]}
ST = cp.new_token()
agent, routes = cp.split(cfg, ST)
blob = repr(agent)
check("no real token is left in the bot's copy", REAL not in blob and "z" * 64 not in blob, blob[:200])
check("every url+token entry points at the proxy with the stack token, keeps its real port and says proxied",
      agent["image"][0] == {"name": "aishur", "url": cp.PROXY_BASE + routes[0]["id"], "token": ST, "port": 8660, "proxied": True}, agent["image"][0])
check("a dict entry (gates.aishur) and an https one with a path (zabbix) too", agent["gates"]["aishur"]["port"] == 8700
      and agent["zabbix"]["port"] == 8443 and agent["zabbix"]["url"].startswith(cp.PROXY_BASE), (agent["gates"], agent["zabbix"]))
check("entries without a token stay as they are (a wake url, a site url)", agent["escritorio"] == cfg["escritorio"] and agent["web"] == cfg["web"])
check("the input is not changed", cfg["image"][0]["token"] == REAL)
check("route ids are stable and distinct", cp.split(cfg, ST)[1] == routes and len({r["id"] for r in routes}) == 3, routes)
env = cp.env_file(routes, ST)
check("the env file has the stack token and each real url and token", f"STACK_TOKEN={ST}" in env and REAL in env
      and "UP_" + routes[2]["id"] + "_URL=https://zbx.example:8443/api" in env, env)
tpl = cp.template(routes)
check("the template holds no secret, only names", REAL not in tpl and ST not in tpl and "${UP_" + routes[0]["id"] + "_TOKEN}" in tpl)
check("a request without the stack token gets 403; the real token replaces the header", "return 403" in tpl
      and 'proxy_set_header Authorization "Bearer ${UP_' in tpl and '"Bearer ${STACK_TOKEN}" 1' in tpl)
check("health GETs pass without a token; nothing else does", "limit_except GET HEAD { deny all; }" in tpl and "(healthz|health)$" in tpl)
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
