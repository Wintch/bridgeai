#!/usr/bin/env python3
"""Credential proxy (S11 part 2, SEC-POL-15/16): the bot never holds a service token.

ops/gateways_sync.py calls split() for a stack with "credproxy": true in the master. Every entry of the stack's config that has an http(s)
"url" and a "token" (GPU services, gates, desktop places, Zabbix, the confirmer...) is rewritten in the AGENT's copy:
  url   -> http://credproxy:8080/s/<id>        (the stack's own nginx container, same compose project)
  token -> the stack's proxy token              (one per stack, random, kept in <stack>/credproxy/stack.token, 0600)
  port  -> the real service port                (the gateway asks the GPU gate to start a service by its port)
  proxied: true
The real URL and token go to <stack>/credproxy/credproxy.env (0600: read by docker compose only, never mounted anywhere) and the nginx
template (no secrets, 0644) refers to them as ${UP_<id>_URL} / ${UP_<id>_TOKEN}; nginx's own entrypoint fills the template at start.

What the proxy does, per route /s/<id>/...:
  - only a request carrying "Authorization: Bearer <stack proxy token>" is passed on (403 otherwise), with the header replaced by the real
    token; a GET or HEAD of a health path (healthz, health) passes without it (nothing behind it changes anything);
  - bodies stream both ways (video uploads and downloads: no buffering, no size cap, 1 h timeouts);
  - connect refused -> 502 at once, no answer in 3 s -> 504: the gateway reads these as "service stopped" / "machine off" (port_reach).
A token copied out of the bot is useless elsewhere: the proxy is reachable only on the stack's own Docker network, and the token only
lets you do what the gateway can already do. Pure functions here; tested by ops/credproxy_selftest.py.
"""
import copy
import hashlib
import re
import secrets
import urllib.parse

PROXY_BASE = "http://credproxy:8080/s/"
SAFE_TOKEN = re.compile(r"^[A-Za-z0-9._~+/=:-]{8,512}$")          # what nginx may quote and envsubst may fill: no quote, $, space, ;
SAFE_URL = re.compile(r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?$")
HEALTH = re.compile(r"/(healthz|health)$")


def route_id(path):
    """A stable, short id for an entry, from where it sits in the config ("image.0", "gates.aishur"): [a-z0-9]{10}."""
    return hashlib.sha256(path.encode()).hexdigest()[:10]


def split(cfg, stack_token):
    """(agent_cfg, routes): the agent's copy with every url+token entry pointing at the proxy, and the routes the proxy needs
    [{"id", "url", "token", "port", "where"}]. cfg is not changed."""
    agent = copy.deepcopy(cfg)
    routes = []

    def walk(x, path):
        if isinstance(x, dict):
            url, tok = x.get("url"), x.get("token")
            if isinstance(url, str) and url.startswith(("http://", "https://")) and isinstance(tok, str) and tok:
                if not SAFE_URL.match(url.rstrip("/")) or not SAFE_TOKEN.match(tok):
                    raise ValueError(f"{path}: url or token with characters nginx cannot take safely (fix the entry; nothing written)")
                u = urllib.parse.urlparse(url)
                rid = route_id(path)
                routes.append({"id": rid, "url": url.rstrip("/"), "token": tok, "where": path,
                               "port": u.port or (443 if u.scheme == "https" else 80)})
                x["url"], x["token"], x["port"], x["proxied"] = PROXY_BASE + rid, stack_token, routes[-1]["port"], True
                return
            for k, v in x.items():
                walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(x, list):
            for i, v in enumerate(x):
                walk(v, f"{path}.{i}")
    walk(agent, "")
    return agent, routes


def env_file(routes, stack_token):
    """credproxy.env: STACK_TOKEN and, per route, its real URL and token. Values never contain a newline (checked)."""
    lines = [f"STACK_TOKEN={stack_token}"]
    for r in routes:
        for k, v in (("URL", r["url"]), ("TOKEN", r["token"])):
            if "\n" in v or "\r" in v:
                raise ValueError(f"route {r['where']}: a newline in its {k.lower()}")
            lines.append(f"UP_{r['id']}_{k}={v}")
    return "\n".join(lines) + "\n"


def template(routes):
    """The nginx server block (default.conf.template): no secrets, only ${...} names that nginx's entrypoint fills from the env."""
    out = ["# Written by ops/gateways_sync.py (credproxy, S11): no secrets here; the values come from credproxy.env at start.",
           "map $http_authorization $credproxy_ok { default 0; \"Bearer ${STACK_TOKEN}\" 1; }",
           "server {",
           "    listen 8080;",
           "    server_tokens off;",
           "    resolver 127.0.0.11 valid=30s ipv6=off;",
           "    client_max_body_size 0;",
           "    proxy_request_buffering off;",
           "    proxy_buffering off;",
           "    proxy_http_version 1.1;",
           "    proxy_set_header Connection \"\";",
           "    proxy_connect_timeout 3s;",
           "    proxy_read_timeout 3600s;",
           "    proxy_send_timeout 3600s;",
           "    location = /healthz { return 200 \"ok credproxy\\n\"; }"]
    for r in routes:
        rid = r["id"]
        out += [f"    location ~ ^/s/{rid}/(healthz|health)$ {{",
                "        limit_except GET HEAD { deny all; }",
                f"        proxy_pass ${{UP_{rid}_URL}}/$1;",
                "        proxy_set_header Authorization \"\";",
                "    }",
                f"    location /s/{rid}/ {{",
                "        if ($credproxy_ok = 0) { return 403; }",
                f"        proxy_pass ${{UP_{rid}_URL}}/;",
                f"        proxy_set_header Authorization \"Bearer ${{UP_{rid}_TOKEN}}\";",
                "    }",
                f"    location = /s/{rid} {{ return 301 /s/{rid}/; }}"]
    out += ["    location / { return 404; }", "}"]
    return "\n".join(out) + "\n"


def new_token():
    return "cp-" + secrets.token_urlsafe(30)
