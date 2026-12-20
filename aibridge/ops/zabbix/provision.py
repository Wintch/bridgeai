#!/usr/bin/env python3
"""Create (and undo) the Zabbix 7.0 objects of the bridgeai ops hook, through the API. A Zabbix action posts each problem and recovery to
ops/zabbix_hook.py, which sends it through the ops bot. Monitoring only: Zabbix watches, it never acts.

What the two actions page: a High or Disaster problem at once, an Average one after about 5 minutes (never, if it clears first);
Warning and below stay on the dashboard. A problem without a `unit` tag is not delivered: put `project` and `unit` on hosts,
`service` and `tier` on templates or triggers.

  python3 ops/zabbix/provision.py plan                  what `apply` would create, changes nothing
  python3 ops/zabbix/provision.py apply                 media type, secret macro, user + group, test group, the two actions (DISABLED)
  python3 ops/zabbix/provision.py test                  throwaway host with a trapper item and a High trigger: opens a problem, closes it,
                                                        reports what Zabbix sent (needs the actions enabled: `enable` first)
  python3 ops/zabbix/provision.py enable|disable        switch the two actions on / off
  python3 ops/zabbix/provision.py tag-hosts --group G --project P --unit U     put project and unit tags on every host of group G
  python3 ops/zabbix/provision.py untag-hosts --group G                        remove them again
  python3 ops/zabbix/provision.py agent-timeout --group G --value 10m   host-level {$AGENT.TIMEOUT} on every host of group G, so a one-minute
                                                        stall of the Zabbix server does not fire "Active checks are not available" (--remove undoes it)
  python3 ops/zabbix/provision.py disk-alert --name H [--fs /] [--value 25G] [--pused 50]   page earlier for one host's filesystem:
                                                        host macros so "Disk space is critically low" fires when less than VALUE is free
                                                        (once the disk is at least PUSED % used) instead of the template's 90 % and 5G
                                                        (--remove drops the overrides)
  python3 ops/zabbix/provision.py targets --master M [--dry-run]   monitor the bridgeai machines in the master gateways.json M: one Zabbix host
                                                        per machine (grouped by address), one HTTP check per service (/healthz), no agent to install
  python3 ops/zabbix/provision.py untargets             delete the hosts `targets` created
  python3 ops/zabbix/provision.py adopt-host --name H --group G   add an existing host H (e.g. one whose Zabbix agent registered itself
                                                        under its own name) to the bridgeai host group G as well, so the agents that read G
                                                        see its items and problems; its other groups, tags and templates are left alone
  python3 ops/zabbix/provision.py provider-hosts [--import-template] [--sender-addr IP] [--providers a,b] [--remove]
                                                        one host per cloud provider (provider-<name>, group bridgeai/provider-<name>, tags
                                                        project:bridgeai unit:provider-<name>) linked to the template "Cloud provider uptime";
                                                        --import-template loads ops/zabbix/template_provider_uptime.yaml first; --sender-addr is the
                                                        Docker host's address, the only one the trapper items accept (macro {$PROV.TRAPPER.HOSTS});
                                                        --remove deletes those hosts and groups (operator steps: ops/PROVIDER_UPTIME.md)
  python3 ops/zabbix/provision.py heat-host --name H --unit U --addr IP [--import-template] [--remove]
                                                        heat of a GPU desktop host: host H (no interface, group bridgeai/U, tags project:bridgeai unit:U) linked to the
                                                        template "GPU host heat" (ops/zabbix/template_gpu_heat.yaml); IP is the only address its trapper items accept
                                                        (macro {$HEAT.TRAPPER.HOSTS}); an existing host H only gets the template; --remove undoes it
                                                        (the GPU gate pushes once a minute when HOST_ZBX_SERVER and HOST_ZBX_HOST are set: gpu-host/gate/README.md)
  python3 ops/zabbix/provision.py gpu-usage-host --name H --unit U --addr IP [--import-template] [--remove]
                                                        what runs on a GPU host's card: the same as heat-host with the template "GPU host usage"
                                                        (ops/zabbix/template_gpu_usage.yaml, macro {$GPU.TRAPPER.HOSTS}); one host per machine can carry both
                                                        (gpu-host/gpu_outside.py pushes when GPU_ZBX_SERVER and GPU_ZBX_HOST are set in gpu-host/host.env: gpu-host/GPU_WATCH.md)
  python3 ops/zabbix/provision.py stacks-host --name H --unit U --addr IP [--import-template] [--remove]
                                                        each person's stack on the Docker host (awake, subagents, CPU, memory, pushed by
                                                        ops/telemetry.py collect, which needs STACKS_ZBX_SERVER and STACKS_ZBX_HOST in ops/ops.env): the same as gpu-usage-host with the template "bridgeai stacks"
                                                        (ops/zabbix/template_bridgeai_stacks.yaml, macro {$STACKS.TRAPPER.HOSTS}); IP is the Docker host
  python3 ops/zabbix/provision.py builds-host --name H --unit U --addr IP [--import-template] [--remove] [--apply]
                                                        the build each stack and place runs (ops/after_batch.py pushes it): the same as stacks-host
                                                        with the template "bridgeai builds" (ops/zabbix/template_bridgeai_builds.yaml, macro
                                                        {$BUILDS.TRAPPER.HOSTS}); IP is the machine that runs after_batch.py. DRY RUN unless --apply:
                                                        prints the items and triggers (with their severity) it would load, touches nothing
  python3 ops/zabbix/provision.py fleet-dashboard [--groups h1,h2] [--remove]
                                                        the dashboard "bridgeai · fleet": problems of the bridgeai groups, each GPU machine's card side
                                                        by side (load, power, VRAM, temperature), VRAM per service bucket, use outside the gate, heat;
                                                        --groups here is the list of Zabbix host names (default: every host that carries the template
                                                        "GPU host usage" or "GPU host heat"); repeatable
  python3 ops/zabbix/provision.py stacks-dashboard [--name H] [--remove]
                                                        the dashboard "bridgeai · stacks": per stack (one line each) context tokens per model
                                                        call, provider cache hit, compactions, waits, model/tool calls per turn, tool errors,
                                                        tokens, estimated cost, CPU, memory; H defaults to the host(s) linked to "bridgeai stacks"
  python3 ops/zabbix/provision.py rollback              delete everything this script created (the test host included)

Environment (never in git): ZBX_URL (the api_jsonrpc.php address), ZBX_TOKEN (API token of a Super admin), HOOK_TOKEN (the
receiver's ZBX_HOOK_TOKEN), HOOK_URL (http://<docker-host>:8660/event). Secrets are sent, never printed.
Everything is found by name, so `apply` can be repeated. Only objects named `bridgeai*` / `{$BRIDGEAI_HOOK_TOKEN}` are touched, plus
the tags `project` and `unit` on the hosts of the group named in tag-hosts / untag-hosts, and the one group membership adopt-host adds.
"""
import argparse, json, os, re, secrets, string, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "bridgeai ops hook"
MACRO = "{$BRIDGEAI_HOOK_TOKEN}"
USER = "bridgeai-ops"
TEST_GROUP, TEST_HOST = "bridgeai/test", "bridgeai-test-hook"
ACTIONS = ("bridgeai notify-critical", "bridgeai notify-normal")
TAGS = ("project", "unit")
TIMEOUT_MACRO = "{$AGENT.TIMEOUT}"
SEV_HIGH, SEV_AVERAGE = "4", "3"


def env(name):
    v = os.environ.get(name)
    if not v:
        sys.exit(f"{name} is not set")
    return v


def api(method, params, auth=True):
    url = env("ZBX_URL").rstrip("/")
    if not url.endswith(".php"):
        url += "/api_jsonrpc.php"   # accept the site root as the URL
    req = urllib.request.Request(url, data=json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": 1}).encode(),
                                 headers={"Content-Type": "application/json-rpc", **({"Authorization": "Bearer " + env("ZBX_TOKEN")} if auth else {})})
    raw = urllib.request.urlopen(req, timeout=30).read()
    try:
        d = json.loads(raw)
    except ValueError:
        sys.exit(f"{method}: {url} did not answer JSON (first bytes: {raw[:60]!r}); check ZBX_URL")
    if "error" in d:
        sys.exit(f"{method}: {d['error'].get('message')} {d['error'].get('data', '')}")
    return d["result"]


def one(method, params):
    r = api(method, {**params, "output": "extend"} if "output" not in params else params)
    return r[0] if r else None


def require_super_admin():
    me = api("user.checkAuthentication", {"token": env("ZBX_TOKEN")}, auth=False)
    if str(me.get("type")) != "3":
        sys.exit("the token's user is not a Super admin")


def ensure(label, found, create):
    if found:
        print(f"  = {label}: exists")
        return found
    print(f"  + {label}: created")
    return create()


def media_params():
    return [{"name": n, "value": v} for n, v in [
        ("url", env("HOOK_URL")), ("token", MACRO), ("event_id", "{EVENT.ID}"), ("status", "{EVENT.STATUS}"),
        ("name", "{EVENT.NAME}"), ("severity", "{EVENT.SEVERITY}"), ("host", "{HOST.NAME}"), ("tags", "{EVENT.TAGSJSON}")]]


def apply(plan_only=False):
    require_super_admin()
    if plan_only:
        print("would create: host group", TEST_GROUP, "| secret macro", MACRO, "| media type", NAME, "| user group + user", USER,
              "(read on", TEST_GROUP, "and the groups named in READ_GROUPS) | actions", ", ".join(ACTIONS), "(disabled)")
        return
    tg = ensure("host group " + TEST_GROUP, one("hostgroup.get", {"filter": {"name": TEST_GROUP}}), lambda: {"groupid": api("hostgroup.create", {"name": TEST_GROUP})["groupids"][0]})
    ensure("macro " + MACRO, one("usermacro.get", {"globalmacro": True, "filter": {"macro": MACRO}}),
           lambda: api("usermacro.createglobal", {"macro": MACRO, "value": env("HOOK_TOKEN"), "type": 1, "description": "bridgeai ops hook: receiver token"}))
    script = open(os.path.join(HERE, "webhook_media_type.js")).read()
    mt_fields = {"name": NAME, "type": 4, "status": 0, "script": script, "parameters": media_params(), "timeout": "15s", "process_tags": 0, "show_event_menu": 0,
                 "maxattempts": 3, "attempt_interval": "10s", "description": "Posts problems and recoveries to the ops bot receiver (ops/zabbix_hook.py)",
                 "message_templates": [{"eventsource": 0, "recovery": 0, "subject": "{EVENT.NAME}", "message": "{EVENT.NAME}"},
                                       {"eventsource": 0, "recovery": 1, "subject": "{EVENT.NAME}", "message": "{EVENT.NAME}"}]}
    mt = ensure("media type " + NAME, one("mediatype.get", {"filter": {"name": NAME}}), lambda: {"mediatypeid": api("mediatype.create", mt_fields)["mediatypeids"][0]})
    cur = one("mediatype.get", {"filter": {"name": NAME}, "output": ["script", "status"]})
    if cur["script"] != script or cur["status"] != "0":   # a media type made through the API came out disabled: it must be on to send
        api("mediatype.update", {"mediatypeid": mt["mediatypeid"], "script": script, "parameters": media_params(), "status": 0})
        print("  ~ media type script, parameters and status (enabled) updated")
    read_names = [x for x in os.environ.get("READ_GROUPS", "").split(",") if x]
    found = api("hostgroup.get", {"output": ["groupid", "name"], "filter": {"name": read_names}}) if read_names else []   # an empty filter would match EVERY group
    if len(found) != len(read_names):
        sys.exit(f"READ_GROUPS names not all found: wanted {read_names}, found {[g['name'] for g in found]}")
    rights = [{"id": tg["groupid"], "permission": 2}] + [{"id": g["groupid"], "permission": 2} for g in found]
    ug = ensure("user group " + USER, one("usergroup.get", {"filter": {"name": USER}}),
                lambda: {"usrgrpid": api("usergroup.create", {"name": USER, "gui_access": 3, "hostgroup_rights": rights})["usrgrpids"][0]})
    have = {r["id"]: r["permission"] for r in api("usergroup.get", {"usrgrpids": ug["usrgrpid"], "selectHostGroupRights": "extend", "output": ["usrgrpid"]})[0]["hostgroup_rights"]}
    for r in rights:   # add to the rights the targets and agent-host runs granted; never drop them
        have[r["id"]] = r["permission"]
    api("usergroup.update", {"usrgrpid": ug["usrgrpid"], "hostgroup_rights": [{"id": i, "permission": p} for i, p in have.items()]})
    pw = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(40))
    media = [{"mediatypeid": mt["mediatypeid"], "sendto": ["bridgeai"], "active": 0, "severity": 63, "period": "1-7,00:00-24:00"}]
    user = ensure("user " + USER, one("user.get", {"filter": {"username": USER}}),
                  lambda: {"userid": api("user.create", {"username": USER, "passwd": pw, "roleid": "1", "usrgrps": [{"usrgrpid": ug["usrgrpid"]}], "medias": media})["userids"][0]})
    def op():   # the same message operation for a problem and for its recovery
        return {"opmessage": {"default_msg": 1, "mediatypeid": mt["mediatypeid"]}, "opmessage_usr": [{"userid": user["userid"]}]}
    for name, sev_op, sev, step in ((ACTIONS[0], 5, SEV_HIGH, 1), (ACTIONS[1], 0, SEV_AVERAGE, 2)):
        ensure("action " + name, one("action.get", {"filter": {"name": name}}), lambda: {"actionid": api("action.create", {
            "name": name, "eventsource": 0, "status": 1, "esc_period": "5m", "pause_suppressed": 1,
            "filter": {"evaltype": 1, "conditions": [{"conditiontype": 4, "operator": sev_op, "value": sev}, {"conditiontype": 25, "operator": 0, "value": "unit"}]},
            "operations": [{"operationtype": 0, "esc_step_from": step, "esc_step_to": step, **op()}],
            "recovery_operations": [{"operationtype": 0, **op()}]})["actionids"][0]})
    print("done. The actions are disabled: run `test` after `enable`, `disable` to stop.")


def set_actions(status):
    for n in ACTIONS:
        a = one("action.get", {"filter": {"name": n}})
        if a:
            api("action.update", {"actionid": a["actionid"], "status": status})
    print("actions", "disabled" if status else "enabled")


def tag_hosts(group, project, unit, remove=False):
    g = one("hostgroup.get", {"filter": {"name": group}})
    if not g:
        sys.exit("no such host group")
    for h in api("host.get", {"groupids": g["groupid"], "output": ["host"], "selectTags": "extend"}):
        keep = [t for t in h["tags"] if t["tag"] not in TAGS]
        new = keep if remove else keep + [{"tag": "project", "value": project}, {"tag": "unit", "value": unit}]
        api("host.update", {"hostid": h["hostid"], "tags": new})
        print(f"  {'-' if remove else '+'} {h['host']}")


def agent_timeout(group, value, remove=False):
    """Host-level override of {$AGENT.TIMEOUT} (how long "Active checks are not available" must hold before it fires)."""
    g = one("hostgroup.get", {"filter": {"name": group}})
    if not g:
        sys.exit("no such host group")
    for h in api("host.get", {"groupids": g["groupid"], "output": ["host"]}):
        m = one("usermacro.get", {"hostids": h["hostid"], "filter": {"macro": TIMEOUT_MACRO}})
        if remove:
            if m:
                api("usermacro.delete", [m["hostmacroid"]]); print(f"  - {h['host']}")
        elif m:
            api("usermacro.update", {"hostmacroid": m["hostmacroid"], "value": value}); print(f"  = {h['host']} ({m['value']} -> {value})")
        else:
            api("usermacro.create", {"hostid": h["hostid"], "macro": TIMEOUT_MACRO, "value": value}); print(f"  + {h['host']}")


def disk_alert(name, fs, value, pused, remove=False):
    """Host-level overrides of the "Linux by Zabbix agent" filesystem macros for one filesystem. The template's critical trigger
    needs BOTH pused > {$VFS.FS.PUSED.MAX.CRIT} and free < {$VFS.FS.FREE.MIN.CRIT} (90 % and 5G by default), which on a small
    disk is too late to act. With FREE.MIN.CRIT = value and a lower PUSED.MAX.CRIT, the alert comes while there is still room
    to clean up. The context ("/") limits the override to that one filesystem."""
    h = one("host.get", {"filter": {"host": name}, "output": ["host"]})
    if not h:
        sys.exit("no such host")
    wanted = {f'{{$VFS.FS.FREE.MIN.CRIT:"{fs}"}}': value, f'{{$VFS.FS.PUSED.MAX.CRIT:"{fs}"}}': str(pused)}
    for macro, val in wanted.items():
        m = one("usermacro.get", {"hostids": h["hostid"], "filter": {"macro": macro}})
        if remove:
            if m:
                api("usermacro.delete", [m["hostmacroid"]]); print(f"  - {name} {macro}")
        elif m:
            api("usermacro.update", {"hostmacroid": m["hostmacroid"], "value": val}); print(f"  = {name} {macro} ({m['value']} -> {val})")
        else:
            api("usermacro.create", {"hostid": h["hostid"], "macro": macro, "value": val}); print(f"  + {name} {macro} = {val}")
    if not remove:
        print(f"check: the host's trigger \"{fs}: Disk space is critically low\" now reads used > {pused}% and opens below {value} free")


def test():
    require_super_admin()
    tg = one("hostgroup.get", {"filter": {"name": TEST_GROUP}})
    if not tg:
        sys.exit("run apply first")
    host = ensure("test host " + TEST_HOST, one("host.get", {"filter": {"host": TEST_HOST}}), lambda: {"hostid": api("host.create", {
        "host": TEST_HOST, "groups": [{"groupid": tg["groupid"]}], "tags": [{"tag": "project", "value": "bridgeai"}, {"tag": "unit", "value": "test"}]})["hostids"][0]})
    ensure("trapper item", one("item.get", {"hostids": host["hostid"], "filter": {"key_": "test.value"}}), lambda: api("item.create", {
        "hostid": host["hostid"], "name": "test value", "key_": "test.value", "type": 2, "value_type": 3}))
    ensure("High trigger", one("trigger.get", {"hostids": host["hostid"], "output": ["description"]}), lambda: api("trigger.create", {
        "description": "bridgeai hook test", "expression": f"last(/{TEST_HOST}/test.value)>0", "priority": int(SEV_HIGH),
        "tags": [{"tag": "service", "value": "test"}, {"tag": "tier", "value": "critical"}]}))
    def wait_for(label, cond, secs=150):
        end = time.time() + secs
        while time.time() < end:
            r = cond()
            if r:
                return r
            time.sleep(5)
        sys.exit(f"timeout waiting for {label}")
    item = one("item.get", {"hostids": host["hostid"], "filter": {"key_": "test.value"}, "output": ["itemid"]})
    def push_until_seen(value):
        """The server learns a new host/item on its next configuration sync (up to ~60 s) and drops a value pushed before that, silently:
        push again until the item reports a newer value."""
        before = int(one("item.get", {"itemids": item["itemid"], "output": ["lastclock"]})["lastclock"])
        for _ in range(10):
            api("history.push", [{"host": TEST_HOST, "key": "test.value", "value": value}])
            time.sleep(15)
            if int(one("item.get", {"itemids": item["itemid"], "output": ["lastclock"]})["lastclock"]) > before:
                return
            print("  the server has not taken the value yet (configuration sync); pushing again")
        sys.exit("the value never arrived: is the trapper item known to the server?")
    for value, label in ((1, "problem"), (0, "recovery")):
        push_until_seen(value)
        print(f"pushed value {value}, received; waiting for the {label}")
        if value:
            wait_for("a problem", lambda: api("problem.get", {"hostids": host["hostid"], "output": ["eventid"]}))
        else:
            wait_for("the problem to close", lambda: not api("problem.get", {"hostids": host["hostid"], "output": ["eventid"]}))
        time.sleep(15)
        alerts = api("alert.get", {"output": ["status", "error", "retries"], "sortfield": "clock", "sortorder": "DESC", "limit": 2, "mediatypeids": one("mediatype.get", {"filter": {"name": NAME}})["mediatypeid"]})
        print("  alerts (newest first; status 1 = sent, 2 = failed, 0 = in progress):", [(a["status"], a["error"][:100]) for a in alerts])


MARK = "managed by ops/zabbix/provision.py targets"
TIER_SEVERITY = {"critical": 4, "normal": 3, "info": 1}   # info = Information: no action matches it, dashboard only
STATUS_RE = "HTTP\\/[0-9.]+ ([0-9]+)\n\\1"            # retrieve only the headers; keep the status code


def build_targets(master):
    """[{unit, addr, tier, checks: [{service, url}]}] from the master gateways.json. Machines are grouped by address (one machine can have several
    entries); the first entry's name is the unit. A service on a second entry with another port gets that entry's name as a suffix.
    An `always_on: false` machine (a PC that sleeps or runs VR) is tier `info`: it is expected to be off, so it must not page."""
    by_addr = {}
    for key, h in master.get("hosts", {}).items():
        if "addr" not in h:
            continue
        t = by_addr.setdefault(h["addr"], {"unit": key, "addr": h["addr"], "tier": "critical" if h.get("always_on") else "info", "ports": {}})
        if h.get("always_on"):
            t["tier"] = "critical"
        for kind in ("transcode", "upscale", "stt", "tts", "llm"):
            if h.get(kind):
                if h[kind] in t["ports"].values():
                    continue
                t["ports"][kind if kind not in t["ports"] else f"{kind}-{key}"] = h[kind]
    out = []
    for t in by_addr.values():
        checks = [{"service": svc, "url": f"http://{t['addr']}:{port}" + ("/health" if svc.startswith("llm") else "/healthz")} for svc, port in t["ports"].items()]
        out.append({"unit": t["unit"], "addr": t["addr"], "tier": t["tier"], "checks": checks})
    return out


def targets(master_path, dry):
    require_super_admin()
    try:
        master = json.load(open(master_path))
    except (OSError, ValueError) as e:
        sys.exit(f"cannot read the master gateways.json at {master_path} as JSON ({type(e).__name__}); with a process substitution quote the remote path, e.g. <(ssh host 'cat ~/aibridge/ops/gateways.json')")
    plan = build_targets(master)
    for t in plan:
        print(f"  unit {t['unit']} (tier {t['tier']}): " + ", ".join(c["service"] for c in t["checks"]))
    if dry:
        print("dry run: nothing created")
        return
    ug = one("usergroup.get", {"filter": {"name": USER}, "selectHostGroupRights": "extend", "output": ["usrgrpid"]})
    if not ug:
        sys.exit("run apply first")
    rights = {r["id"]: r["permission"] for r in ug["hostgroup_rights"]}
    for t in plan:
        gname, hname = f"bridgeai/{t['unit']}", f"bridgeai-{t['unit']}"
        grp = ensure("host group " + gname, one("hostgroup.get", {"filter": {"name": gname}}), lambda: {"groupid": api("hostgroup.create", {"name": gname})["groupids"][0]})
        rights[grp["groupid"]] = "2"
        host = ensure("host " + hname, one("host.get", {"filter": {"host": hname}, "output": ["hostid"]}), lambda: {"hostid": api("host.create", {
            "host": hname, "description": MARK, "groups": [{"groupid": grp["groupid"]}],
            "interfaces": [{"type": 1, "main": 1, "useip": 1, "ip": t["addr"], "dns": "", "port": "10050"}],   # never polled: the checks are HTTP agent items
            "tags": [{"tag": "project", "value": "bridgeai"}, {"tag": "unit", "value": t["unit"]}]})["hostids"][0]})
        iface = api("hostinterface.get", {"hostids": host["hostid"], "output": ["interfaceid"]})[0]["interfaceid"]
        for c in t["checks"]:
            key = f"health[{c['service']}]"
            ensure(f"  item {key}", one("item.get", {"hostids": host["hostid"], "filter": {"key_": key}, "output": ["itemid"]}), lambda: api("item.create", {
                "hostid": host["hostid"], "interfaceid": iface, "name": f"{c['service']} health", "key_": key, "type": 19, "value_type": 3, "url": c["url"],
                "request_method": 0, "retrieve_mode": 1, "timeout": "5s", "delay": "1m", "history": "14d", "trends": "90d",
                "preprocessing": [{"type": "5", "params": STATUS_RE, "error_handler": "0", "error_handler_params": ""}]}))
            ensure(f"  trigger {key}", one("trigger.get", {"hostids": host["hostid"], "filter": {"description": f"{c['service']} health check failing"}, "output": ["triggerid"]}), lambda: api("trigger.create", {
                "description": f"{c['service']} health check failing",
                "expression": f"last(/{hname}/{key})<>200 or nodata(/{hname}/{key},5m)", "priority": TIER_SEVERITY[t["tier"]],
                "tags": [{"tag": "service", "value": c["service"]}, {"tag": "tier", "value": t["tier"]}]}))
    api("usergroup.update", {"usrgrpid": ug["usrgrpid"], "hostgroup_rights": [{"id": i, "permission": p} for i, p in rights.items()]})
    print("done. A unit with tier info shows on the dashboard and never sends; critical sends at once.")


def agent_host(name, addr, unit, project, template):
    """A host polled by the Zabbix agent (passive, port 10050) with a template; it carries `project` and `unit`, so its triggers page by severity."""
    require_super_admin()
    ug = one("usergroup.get", {"filter": {"name": USER}, "selectHostGroupRights": "extend", "output": ["usrgrpid"]})
    if not ug:
        sys.exit("run apply first")
    tpl = one("template.get", {"filter": {"host": template}, "output": ["templateid"]})
    if not tpl:
        sys.exit(f"template {template!r} not found")
    gname = f"bridgeai/{unit}"
    grp = ensure("host group " + gname, one("hostgroup.get", {"filter": {"name": gname}}), lambda: {"groupid": api("hostgroup.create", {"name": gname})["groupids"][0]})
    ensure("host " + name, one("host.get", {"filter": {"host": name}, "output": ["hostid"]}), lambda: api("host.create", {
        "host": name, "description": MARK, "groups": [{"groupid": grp["groupid"]}], "templates": [{"templateid": tpl["templateid"]}],
        "interfaces": [{"type": 1, "main": 1, "useip": 1, "ip": addr, "dns": "", "port": "10050"}],
        "tags": [{"tag": "project", "value": project}, {"tag": "unit", "value": unit}]}))
    rights = {r["id"]: r["permission"] for r in ug["hostgroup_rights"]}
    rights[grp["groupid"]] = "2"
    api("usergroup.update", {"usrgrpid": ug["usrgrpid"], "hostgroup_rights": [{"id": i, "permission": p} for i, p in rights.items()]})
    print("done. The agent must list the Zabbix server in its Server= setting; availability shows on the host in a minute or two.")


def adopt_host(name, group):
    """Add host NAME to host group GROUP (a bridgeai/* group), keeping every group it already has. No tag is added: without the `unit`
    tag the host still never pages the ops bot; it only becomes visible to the agents that read GROUP."""
    require_super_admin()
    if not group.startswith("bridgeai/"):
        sys.exit("adopt-host only adds hosts to bridgeai/* groups")
    h = one("host.get", {"filter": {"host": [name]}, "output": ["hostid", "host"], "selectHostGroups": ["name"]})
    if not h:
        sys.exit(f"no host named {name!r}")
    g = one("hostgroup.get", {"filter": {"name": [group]}, "output": ["groupid", "name"]})
    if not g:
        sys.exit(f"no host group named {group!r} (targets/agent-host create the bridgeai/* groups)")
    have = [x["name"] for x in h["hostgroups"]]
    if group in have:
        print(f"  = {name} is already in {group} (groups: {', '.join(have)})")
        return
    api("hostgroup.massadd", {"groups": [{"groupid": g["groupid"]}], "hosts": [{"hostid": h["hostid"]}]})
    print(f"  + {name} added to {group} (it keeps: {', '.join(have)})")


def agent_user(name, groups, days, out):
    """A read-only Zabbix user `agent-<name>` that sees only these host groups, with one API token that expires. The token is written to
    OUT (mode 600), never printed; it goes into that stack's gateways.json under "zabbix"."""
    require_super_admin()
    uname = f"agent-{name}"
    found = api("hostgroup.get", {"output": ["groupid", "name"], "filter": {"name": groups}}) if groups else []   # an empty filter matches every group
    if not groups or len(found) != len(groups):
        sys.exit(f"host groups not all found: wanted {groups}, found {[g['name'] for g in found]}")
    rights = [{"id": g["groupid"], "permission": 2} for g in found]
    ug = ensure("user group " + uname, one("usergroup.get", {"filter": {"name": uname}}), lambda: {"usrgrpid": api("usergroup.create", {"name": uname, "gui_access": 3, "hostgroup_rights": rights})["usrgrpids"][0]})
    api("usergroup.update", {"usrgrpid": ug["usrgrpid"], "hostgroup_rights": rights})
    pw = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(40))
    user = ensure("user " + uname, one("user.get", {"filter": {"username": uname}}), lambda: {"userid": api("user.create", {"username": uname, "passwd": pw, "roleid": "1", "usrgrps": [{"usrgrpid": ug["usrgrpid"]}]})["userids"][0]})
    for t in api("token.get", {"userids": user["userid"], "output": ["tokenid"]}):
        api("token.delete", [t["tokenid"]])   # one live token per harness: a new run rotates it
    tid = api("token.create", {"name": uname, "userid": user["userid"], "expires_at": int(time.time()) + days * 86400})["tokenids"][0]
    tok = api("token.generate", [tid])[0]["token"]
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(tok)
    print(f"  token for {uname} (expires in {days} days) written to {out}; it sees: {', '.join(groups)}")


def agent_test(name, token_file):
    """With the agent's own token: it must see its groups and no other, and no write may succeed."""
    tok = open(token_file).read().strip()
    mine = {g["name"] for g in api("hostgroup.get", {"output": ["name"]})}
    saved = os.environ["ZBX_TOKEN"]
    os.environ["ZBX_TOKEN"] = tok
    try:
        seen = {g["name"] for g in api("hostgroup.get", {"output": ["name"], "with_hosts": True})}
        print("  agent sees host groups:", sorted(seen))
        d = json.load(urllib.request.urlopen(urllib.request.Request(os.environ["ZBX_URL"].rstrip("/") + ("" if os.environ["ZBX_URL"].endswith(".php") else "/api_jsonrpc.php"),
            data=json.dumps({"jsonrpc": "2.0", "method": "hostgroup.create", "params": {"name": "agent-write-probe"}, "id": 1}).encode(),
            headers={"Content-Type": "application/json-rpc", "Authorization": "Bearer " + tok}), timeout=30))
        print("  write attempt:", "REFUSED (good): " + d["error"].get("data", "") if "error" in d else "SUCCEEDED (bad!)")
    finally:
        os.environ["ZBX_TOKEN"] = saved
    print("  hidden from the agent:", sorted(mine - seen) or "nothing")


PROVIDER_TEMPLATE = "Cloud provider uptime"
PROVIDER_HOSTS = ("nvidia", "gemini", "huggingface", "openrouter", "tokenharbor", "groq", "cloudflare")   # = provider_uptime.HOSTED
PROVIDER_MARK = "managed by ops/zabbix/provision.py provider-hosts"


def provider_hosts(providers, sender_addr, import_template, remove=False):
    """One trapper-only host per cloud provider (no interface: nothing is polled), linked to the template, tagged so the hook delivers its
    problems (`project`, `unit`), readable by bridgeai-ops. Repeatable. Only hosts carrying PROVIDER_MARK are ever deleted."""
    require_super_admin()
    if remove:
        for h in api("host.get", {"output": ["host", "description"], "search": {"host": "provider-"}}):
            if h["description"] == PROVIDER_MARK:
                api("host.delete", [h["hostid"]]); print("  - host", h["host"])
        for g in api("hostgroup.get", {"output": ["name"], "search": {"name": "bridgeai/provider-"}}):
            if not api("host.get", {"groupids": g["groupid"], "output": ["hostid"], "limit": 1}):
                api("hostgroup.delete", [g["groupid"]]); print("  - host group", g["name"])
        print("done. The template stays (delete it in the UI if unwanted).")
        return
    if import_template:
        src = open(os.path.join(HERE, "template_provider_uptime.yaml")).read()
        on = {"createMissing": True, "updateExisting": True}
        api("configuration.import", {"format": "yaml", "source": src, "rules": {
            "template_groups": {"createMissing": True}, "templates": on, "items": {**on, "deleteMissing": True},
            "triggers": {**on, "deleteMissing": True}}})
        print("  + template imported:", PROVIDER_TEMPLATE)
    tpl = one("template.get", {"filter": {"host": PROVIDER_TEMPLATE}, "output": ["templateid"]})
    if not tpl:
        sys.exit(f"template {PROVIDER_TEMPLATE!r} not found: run again with --import-template")
    if not sender_addr or not re.fullmatch(r"[0-9a-fA-F:.,/ ]{3,120}", sender_addr):
        sys.exit("--sender-addr is the Docker host's address (IPv4, IPv6, a CIDR or a comma list): the trapper items accept nothing else")
    ug = one("usergroup.get", {"filter": {"name": USER}, "selectHostGroupRights": "extend", "output": ["usrgrpid"]})
    if not ug:
        sys.exit("run apply first")
    rights = {r["id"]: r["permission"] for r in ug["hostgroup_rights"]}
    for p in providers:
        if not re.fullmatch(r"[a-z0-9]{2,20}", p):
            sys.exit(f"odd provider name {p!r}")
        unit, gname = f"provider-{p}", f"bridgeai/provider-{p}"
        grp = ensure("host group " + gname, one("hostgroup.get", {"filter": {"name": gname}}), lambda: {"groupid": api("hostgroup.create", {"name": gname})["groupids"][0]})
        rights[grp["groupid"]] = "2"
        host = ensure("host " + unit, one("host.get", {"filter": {"host": unit}, "output": ["hostid"]}), lambda: {"hostid": api("host.create", {
            "host": unit, "description": PROVIDER_MARK, "groups": [{"groupid": grp["groupid"]}], "templates": [{"templateid": tpl["templateid"]}],
            "tags": [{"tag": "project", "value": "bridgeai"}, {"tag": "unit", "value": unit}]})["hostids"][0]})
        api("host.update", {"hostid": host["hostid"], "macros": [{"macro": "{$PROV.TRAPPER.HOSTS}", "value": sender_addr}]})
    api("usergroup.update", {"usrgrpid": ug["usrgrpid"], "hostgroup_rights": [{"id": i, "permission": p} for i, p in rights.items()]})
    print("done. Set ZBX_SERVER (and ZBX_PROVIDERS if you made fewer hosts) in ops/ops.env, then `python3 ops/provider_uptime.py run --dry-run`.")


HEAT_TEMPLATE = "GPU host heat"
HEAT_MARK = "managed by ops/zabbix/provision.py heat-host"


def _trapper_host(name, addr, unit, import_template, remove, template, yaml_name, macro, mark, done):
    """A host NAME with no interface in bridgeai/<unit>, tags project:bridgeai and unit:<unit> (so its Average problems reach the ops bot),
    linked to a trapper-only template (the host pushes, nothing is polled); the macro limits the trapper items to the host's address.
    A host NAME that already exists only gets the template, the tags and the macro; --remove unlinks the template from it and deletes it
    only when this script made it with the same mark. Repeatable. Used by heat-host, gpu-usage-host and stacks-host."""
    require_super_admin()
    cur = one("host.get", {"filter": {"host": name}, "output": ["hostid", "description"], "selectParentTemplates": ["templateid"], "selectTags": ["tag", "value"]})
    if remove:
        if not cur:
            print("  . no host", name); return
        tpl = one("template.get", {"filter": {"host": template}, "output": ["templateid"]})
        if cur["description"] == mark:
            api("host.delete", [cur["hostid"]]); print("  - host", name)
        elif tpl:
            api("host.update", {"hostid": cur["hostid"], "templates_clear": [{"templateid": tpl["templateid"]}],
                                "templates": [{"templateid": t["templateid"]} for t in cur["parentTemplates"] if t["templateid"] != tpl["templateid"]]})
            print("  - template unlinked from", name)
        print("done. The template stays (delete it in the UI if unwanted)."); return
    if import_template:
        src = open(os.path.join(HERE, yaml_name)).read()
        on = {"createMissing": True, "updateExisting": True}
        api("configuration.import", {"format": "yaml", "source": src, "rules": {
            "template_groups": {"createMissing": True}, "templates": on, "items": {**on, "deleteMissing": True},
            "triggers": {**on, "deleteMissing": True},
            "valueMaps": on, "discoveryRules": {**on, "deleteMissing": True}}})
        print("  + template imported:", template)
    tpl = one("template.get", {"filter": {"host": template}, "output": ["templateid"]})
    if not tpl:
        sys.exit(f"template {template!r} not found: run again with --import-template")
    if not addr or not re.fullmatch(r"[0-9a-fA-F:.,/ ]{3,120}", addr):
        sys.exit("--addr is the pushing host's address (IPv4, IPv6, a CIDR or a comma list): the trapper items accept nothing else")
    if not re.fullmatch(r"[a-z0-9-]{2,40}", unit):
        sys.exit(f"odd unit name {unit!r}")
    ug = one("usergroup.get", {"filter": {"name": USER}, "selectHostGroupRights": "extend", "output": ["usrgrpid"]})
    if not ug:
        sys.exit("run apply first")
    gname = f"bridgeai/{unit}"
    grp = ensure("host group " + gname, one("hostgroup.get", {"filter": {"name": gname}}), lambda: {"groupid": api("hostgroup.create", {"name": gname})["groupids"][0]})
    want_tags = [("project", "bridgeai"), ("unit", unit)]
    if cur:
        tags = [t for t in cur["tags"] if t["tag"] not in ("project", "unit")] + [{"tag": k, "value": v} for k, v in want_tags]
        tmpls = {t["templateid"] for t in cur["parentTemplates"]} | {tpl["templateid"]}
        api("host.update", {"hostid": cur["hostid"], "templates": [{"templateid": i} for i in sorted(tmpls)], "tags": tags})
        # only this template's macro: host.update with "macros" would replace every macro of the host (the other template's included)
        m = one("usermacro.get", {"hostids": cur["hostid"], "filter": {"macro": macro}, "output": ["hostmacroid"]})
        if m:
            api("usermacro.update", {"hostmacroid": m["hostmacroid"], "value": addr})
        else:
            api("usermacro.create", {"hostid": cur["hostid"], "macro": macro, "value": addr})
        print("  . host", name, "exists: template, tags and macro set")
    else:
        api("host.create", {"host": name, "description": mark, "groups": [{"groupid": grp["groupid"]}], "templates": [{"templateid": tpl["templateid"]}],
                            "tags": [{"tag": k, "value": v} for k, v in want_tags], "macros": [{"macro": macro, "value": addr}]})
        print("  + host", name)
    rights = {r["id"]: r["permission"] for r in ug["hostgroup_rights"]}
    rights[grp["groupid"]] = "2"
    api("usergroup.update", {"usrgrpid": ug["usrgrpid"], "hostgroup_rights": [{"id": i, "permission": p} for i, p in rights.items()]})
    print(done.format(name=name))

def heat_host(name, addr, unit, import_template, remove=False):
    """The heat of a GPU desktop host (the gate pushes it): template "GPU host heat"."""
    _trapper_host(name, addr, unit, import_template, remove, HEAT_TEMPLATE, "template_gpu_heat.yaml", "{$HEAT.TRAPPER.HOSTS}", HEAT_MARK,
                  "done. On the GPU host set HOST_ZBX_SERVER=<zabbix address> and HOST_ZBX_HOST={name} in the gate's environment, restart the gate; values arrive within a minute.")


USAGE_TEMPLATE = "GPU host usage"
USAGE_MARK = "managed by ops/zabbix/provision.py gpu-usage-host"


def usage_host(name, addr, unit, import_template, remove=False):
    """What runs on a GPU host's card (gpu-host/gpu_outside.py pushes it once a minute): template "GPU host usage". The same host as the
    heat (one host per machine) is fine: an existing host only gets this template too."""
    _trapper_host(name, addr, unit, import_template, remove, USAGE_TEMPLATE, "template_gpu_usage.yaml", "{$GPU.TRAPPER.HOSTS}", USAGE_MARK,
                  "done. On the GPU host put GPU_ZBX_SERVER=<zabbix address> and GPU_ZBX_HOST={name} in gpu-host/host.env (GPU_NO_GATE=1 on a host "
                  "with no gate); the next look of bridgeai-gpu-outside.timer (one a minute) sends the first values.")

STACKS_TEMPLATE = "bridgeai stacks"
STACKS_MARK = "managed by ops/zabbix/provision.py stacks-host"


def stacks_host(name, addr, unit, import_template, remove=False):
    """Each person's stack on the Docker host (ops/telemetry.py collect pushes it every 5 minutes): template "bridgeai stacks", one
    discovered set of items per stack. An existing host (e.g. the Docker host's agent host) only gets this template too."""
    _trapper_host(name, addr, unit, import_template, remove, STACKS_TEMPLATE, "template_bridgeai_stacks.yaml", "{$STACKS.TRAPPER.HOSTS}",
                  STACKS_MARK, "done. On the Docker host put STACKS_ZBX_SERVER=<zabbix address> and STACKS_ZBX_HOST={name} in ops/ops.env; "
                  "the next telemetry collect (every 5 minutes, while the host is awake) sends the first values.")


BUILDS_TEMPLATE = "bridgeai builds"
BUILDS_MARK = "managed by ops/zabbix/provision.py builds-host"
BUILDS_YAML = "template_bridgeai_builds.yaml"


def builds_plan(name, addr, unit, import_template, remove=False, path=None):
    """What builds-host would do, from the template file itself (its item keys and trigger prototypes with severity and tier); no API call."""
    src = open(path or os.path.join(HERE, BUILDS_YAML)).read()
    keys = re.findall(r"^\s+key: '([^']+)'", src, re.M)
    trig = re.findall(r"name: '([^']+)'\n\s+priority: (\w+)\n(?:.*\n)*?\s+- tag: tier\n\s+value: (\w+)", src)
    lines = [f"dry run (add --apply to do it): builds-host --name {name} --unit {unit}" + (" --remove" if remove else ""),
             f"  host {name}: group bridgeai/{unit}, tags project:bridgeai unit:{unit}, template {BUILDS_TEMPLATE!r}, macro {{$BUILDS.TRAPPER.HOSTS}}={addr or '?'}"]
    if remove:
        lines[1] = f"  host {name}: template {BUILDS_TEMPLATE!r} unlinked; the host deleted only when builds-host made it (the template stays)"
    else:
        lines += [f"  import {BUILDS_YAML}" if import_template else "  template not imported (add --import-template the first time)"]
        lines += [f"  item {k}" for k in keys]
        lines += [f"  trigger {n}: {sev} (tier:{tier})" for n, sev, tier in trig]
    print("\n".join(lines))
    return lines


def builds_host(name, addr, unit, import_template, remove=False):
    """The build each stack and place runs (ops/after_batch.py pushes it after each pass): template "bridgeai builds", one discovered set of
    items per unit. An existing host only gets this template too."""
    _trapper_host(name, addr, unit, import_template, remove, BUILDS_TEMPLATE, BUILDS_YAML, "{$BUILDS.TRAPPER.HOSTS}", BUILDS_MARK,
                  "done. Where after_batch.py runs, put BUILDS_ZBX_SERVER=<zabbix address> and BUILDS_ZBX_HOST={name} in BUILD_DIR/after_batch.env; "
                  "its next pass sends the first values (the first one may be refused while the discovery creates the items: after_batch "
                  "then sends the age alert itself, once).")


FLEET_DASHBOARD = "bridgeai · fleet"
FLEET_DASHBOARD_OLD = "bridgeai · flota"   # the name earlier versions used: found too, so it is renamed or removed, not left behind
FLEET_COLORS = ("1A7DC9", "F2A33A", "59DB8F", "E15759", "9C6ADE", "B4B4B4")


def _f(t, name, value):
    return {"type": str(t), "name": name, "value": value}


def _graph(name, x, y, w, h, series):
    """An SVG graph widget from [(host, item name pattern, color)]: item NAME patterns (Zabbix 7.0 dataset_type 1), so no item ids are
    needed and a bucket that appears later (LLD) shows by itself."""
    fields = []
    for i, (host, item, color) in enumerate(series):
        fields += [_f(0, f"ds.{i}.dataset_type", 1), _f(1, f"ds.{i}.hosts.0", host), _f(1, f"ds.{i}.items.0", item), _f(1, f"ds.{i}.color", color)]
    return {"type": "svggraph", "name": name, "x": x, "y": y, "width": w, "height": h, "fields": fields}


def fleet_widgets(hosts, groupids):
    """The fleet dashboard's widgets (pure: tested offline). One row of problems of the bridgeai groups, then the whole card of every GPU
    machine side by side (load, power, VRAM, temperature, use outside the gate), then the VRAM per bucket (gate service, places, host)
    of each machine, then the heat level."""
    col = {h: FLEET_COLORS[i % len(FLEET_COLORS)] for i, h in enumerate(hosts)}
    w = [{"type": "problems", "name": "bridgeai problems", "x": 0, "y": 0, "width": 72, "height": 4,
          "fields": [_f(2, f"groupids.{i}", g) for i, g in enumerate(groupids)] + [_f(0, "show_tags", 3)]}]
    y = 4
    for i, (title, item) in enumerate((("GPU load (%)", "GPU load"), ("GPU power draw (W)", "GPU power draw"),
                                       ("VRAM used", "GPU VRAM used"), ("GPU temperature (C)", "GPU temperature"))):
        w.append(_graph(title, (i % 2) * 36, y + (i // 2) * 5, 36, 5, [(h, item, col[h]) for h in hosts]))
    y += 10
    width = max(1, 72 // max(1, len(hosts)))
    for i, h in enumerate(hosts):
        w.append(_graph(f"{h}: VRAM per service", i * width, y, width, 5, [(h, "GPU *: VRAM", col[h])]))
    y += 5
    w.append(_graph("GPU use outside the gate (0 ok, 1 pending, 2 outside)", 0, y, 36, 4, [(h, "Outside the gate: status", col[h]) for h in hosts]))
    w.append(_graph("Heat (0 ok, 1 warm, 2 hot)", 36, y, 36, 4, [(h, "Heat level*", col[h]) for h in hosts]))
    return w


def fleet_hosts():
    """The Zabbix hosts that carry a GPU host template (gpu-usage-host, heat-host), sorted by name."""
    names = set()
    for template in (USAGE_TEMPLATE, HEAT_TEMPLATE):
        tpl = one("template.get", {"filter": {"host": template}, "output": ["templateid"]})
        if tpl:
            names |= {h["host"] for h in api("host.get", {"output": ["host"], "templateids": [tpl["templateid"]]})}
    return sorted(names)


def fleet_dashboard(hosts=None, remove=False):
    """The operator's fleet view in Zabbix, made or replaced by name (repeatable): what each GPU machine is doing, what holds its card,
    and the bridgeai problems. Reads what the hosts already push (templates GPU host usage and GPU host heat); nothing is polled.
    Without `hosts`: every host that carries one of those templates."""
    require_super_admin()
    cur = one("dashboard.get", {"filter": {"name": FLEET_DASHBOARD}, "output": ["dashboardid"]}) \
        or one("dashboard.get", {"filter": {"name": FLEET_DASHBOARD_OLD}, "output": ["dashboardid"]})
    if remove:
        if cur:
            api("dashboard.delete", [cur["dashboardid"]]); print("  - dashboard", FLEET_DASHBOARD)
        else:
            print("  . no dashboard", FLEET_DASHBOARD)
        return
    hosts = list(hosts or fleet_hosts())
    if not hosts:
        sys.exit("no host carries the template 'GPU host usage' or 'GPU host heat': run gpu-usage-host or heat-host first, or give --groups")
    groups = [g["groupid"] for g in api("hostgroup.get", {"output": ["groupid", "name"], "search": {"name": "bridgeai/"}})]
    found = {h["host"] for h in api("host.get", {"output": ["host"], "filter": {"host": list(hosts)}})}
    for h in hosts:
        if h not in found:
            print(f"  ! host {h} not in Zabbix yet: its graphs stay empty until it exists (provision.py gpu-usage-host)")
    pages = [{"name": "Fleet", "widgets": fleet_widgets(hosts, groups)}]
    if cur:
        api("dashboard.update", {"dashboardid": cur["dashboardid"], "name": FLEET_DASHBOARD, "pages": pages}); print("  = dashboard", FLEET_DASHBOARD, "replaced")
    else:
        api("dashboard.create", {"name": FLEET_DASHBOARD, "display_period": 30, "auto_start": 1, "pages": pages}); print("  + dashboard", FLEET_DASHBOARD)
    print(f"done. Dashboards > {FLEET_DASHBOARD}. {len(groups)} bridgeai host group(s) in the problems widget.")

STACKS_DASHBOARD = "bridgeai · stacks"
# (title, [item name patterns], x, y, width) on the 72-column grid, each 5 rows high; "Stack *: X" matches one item per stack (LLD), so
# every stack is a line of its own and a new stack shows by itself
STACKS_GRAPHS = (
    ("Context tokens per model call (avg, last hour)", ["Stack *: context tokens per call"], 0, 0, 36),
    ("Context tokens per model call (max, last hour)", ["Stack *: context tokens per call, max"], 36, 0, 36),
    ("Provider cache hit (%)", ["Stack *: provider cache hit"], 0, 5, 36),
    ("Compactions (last hour)", ["Stack *: compactions"], 36, 5, 36),
    ("Wait p50 (s)", ["Stack *: wait p50"], 0, 10, 24),
    ("Wait p90 (s)", ["Stack *: wait p90"], 24, 10, 24),
    ("Turns and failed turns (last hour)", ["Stack *: turns", "Stack *: failed turns"], 48, 10, 24),
    ("Model calls per turn", ["Stack *: model calls per turn"], 0, 15, 24),
    ("Tool calls per turn", ["Stack *: tool calls per turn"], 24, 15, 24),
    ("Tool errors (last hour)", ["Stack *: tool errors"], 48, 15, 24),
    ("Output tokens (last hour)", ["Stack *: output tokens"], 0, 20, 24),
    ("Reasoning tokens (last hour)", ["Stack *: reasoning tokens"], 24, 20, 24),
    ("Estimated cost (USD, last hour)", ["Stack *: estimated cost"], 48, 20, 24),
    ("CPU (% of one core)", ["Stack *: CPU"], 0, 25, 36),
    ("Memory", ["Stack *: memory"], 36, 25, 36),
    ("Awake (1) or asleep (0)", ["Stack *: awake"], 0, 30, 36),
    ("Subagents running", ["Stack *: subagents running"], 36, 30, 36),
)


def stacks_widgets(hosts):
    """The stacks dashboard's widgets (pure: tested offline): one SVG graph per diagnostic, every stack a line (item name patterns)."""
    w = []
    for title, items, x, y, width in STACKS_GRAPHS:
        series = [(h, item, FLEET_COLORS[(j * len(hosts) + i) % len(FLEET_COLORS)]) for j, item in enumerate(items) for i, h in enumerate(hosts)]
        w.append(_graph(title, x, y, width, 5, series))
    return w


def stacks_dashboard(names=None, remove=False):
    """The people's stacks in Zabbix (what ops/telemetry.py collect pushes every 5 minutes): context per model call, provider cache,
    compactions, waits, calls and tools per turn, tokens, cost, CPU and memory, one line per stack. Made or replaced by name (repeatable).
    The host is the one(s) linked to the template "bridgeai stacks" (provision.py stacks-host), or --name."""
    require_super_admin()
    cur = one("dashboard.get", {"filter": {"name": STACKS_DASHBOARD}, "output": ["dashboardid"]})
    if remove:
        if cur:
            api("dashboard.delete", [cur["dashboardid"]]); print("  - dashboard", STACKS_DASHBOARD)
        else:
            print("  . no dashboard", STACKS_DASHBOARD)
        return
    if not names:
        tpl = one("template.get", {"filter": {"host": STACKS_TEMPLATE}, "output": ["templateid"]})
        names = sorted(h["host"] for h in api("host.get", {"output": ["host"], "templateids": [tpl["templateid"]]})) if tpl else []
    if not names:
        sys.exit("no host carries the template 'bridgeai stacks': run stacks-host first, or give --name")
    pages = [{"name": "Stacks", "widgets": stacks_widgets(list(names))}]
    if cur:
        api("dashboard.update", {"dashboardid": cur["dashboardid"], "pages": pages}); print("  = dashboard", STACKS_DASHBOARD, "replaced")
    else:
        api("dashboard.create", {"name": STACKS_DASHBOARD, "display_period": 30, "auto_start": 1, "pages": pages}); print("  + dashboard", STACKS_DASHBOARD)
    print(f"done. Dashboards > {STACKS_DASHBOARD} ({', '.join(names)}). Re-import the template first when it changed: "
          "stacks-host --import-template.")


def untargets():
    require_super_admin()
    for h in api("host.get", {"output": ["host", "description"], "search": {"host": "bridgeai-"}}):
        if h["description"] == MARK:
            api("host.delete", [h["hostid"]]); print("  - host", h["host"])
    for g in api("hostgroup.get", {"output": ["name"], "search": {"name": "bridgeai/"}}):
        if g["name"] != TEST_GROUP and not api("host.get", {"groupids": g["groupid"], "output": ["hostid"], "limit": 1}):
            api("hostgroup.delete", [g["groupid"]]); print("  - host group", g["name"])


def rollback():
    require_super_admin()
    untargets()
    provider_hosts([], None, False, remove=True)
    for n in ACTIONS:
        a = one("action.get", {"filter": {"name": n}})
        if a:
            api("action.delete", [a["actionid"]]); print("  - action", n)
    for g in api("usergroup.get", {"output": ["usrgrpid", "name"], "selectUsers": ["userid", "username"]}):
        if g["name"].startswith("agent-"):   # ours: a group `agent-<x>` holding exactly the user `agent-<x>`
            if [u["username"] for u in g["users"]] not in ([], [g["name"]]):
                print("  ! kept", g["name"], "(it holds other users)"); continue
            for u in g["users"]:
                api("user.delete", [u["userid"]]); print("  - user", u["username"])
            api("usergroup.delete", [g["usrgrpid"]]); print("  - user group", g["name"])
    for kind, getter, ident, flt, label in (("user", "user.get", "userid", {"username": USER}, USER), ("user group", "usergroup.get", "usrgrpid", {"name": USER}, USER),
                                            ("host", "host.get", "hostid", {"host": TEST_HOST}, TEST_HOST), ("media type", "mediatype.get", "mediatypeid", {"name": NAME}, NAME)):
        o = one(getter, {"filter": flt, "output": [ident]})
        if o:
            api(getter.replace(".get", ".delete"), [o[ident]]); print("  -", kind, label)
    m = one("usermacro.get", {"globalmacro": True, "filter": {"macro": MACRO}})
    if m:
        api("usermacro.deleteglobal", [m["globalmacroid"]]); print("  - macro", MACRO)
    g = one("hostgroup.get", {"filter": {"name": TEST_GROUP}})
    if g:
        api("hostgroup.delete", [g["groupid"]]); print("  - host group", TEST_GROUP)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["plan", "apply", "test", "enable", "disable", "tag-hosts", "untag-hosts", "agent-timeout", "disk-alert", "targets", "untargets", "agent-host", "adopt-host", "agent-user", "agent-test", "provider-hosts", "heat-host", "gpu-usage-host", "stacks-host", "builds-host", "fleet-dashboard", "stacks-dashboard", "rollback"])
    ap.add_argument("--group"); ap.add_argument("--project"); ap.add_argument("--unit"); ap.add_argument("--master"); ap.add_argument("--name"); ap.add_argument("--groups"); ap.add_argument("--days", type=int, default=90); ap.add_argument("--out"); ap.add_argument("--addr"); ap.add_argument("--template", default="Linux by Zabbix agent"); ap.add_argument("--value"); ap.add_argument("--remove", action="store_true"); ap.add_argument("--fs", default="/"); ap.add_argument("--pused", type=int, default=50); ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--import-template", action="store_true"); ap.add_argument("--sender-addr"); ap.add_argument("--providers")
    ap.add_argument("--apply", action="store_true", help="builds-host: do it (default: dry run)")
    a = ap.parse_args()
    if a.cmd == "plan":
        apply(plan_only=True)
    elif a.cmd == "apply":
        apply()
    elif a.cmd == "test":
        test()
    elif a.cmd in ("enable", "disable"):
        require_super_admin(); set_actions(0 if a.cmd == "enable" else 1)
    elif a.cmd == "tag-hosts":
        if not (a.group and a.project and a.unit):
            sys.exit("tag-hosts needs --group --project --unit")
        tag_hosts(a.group, a.project, a.unit)
    elif a.cmd == "agent-timeout":
        if not (a.group and (a.value or a.remove)):
            sys.exit("agent-timeout needs --group and --value (e.g. 10m), or --remove to drop the override")
        agent_timeout(a.group, a.value, a.remove)
    elif a.cmd == "disk-alert":
        if not a.name:
            sys.exit("disk-alert needs --name HOST (optionally --fs /, --value 25G, --pused 50, or --remove)")
        if not re.fullmatch(r"\d+[KMGT]?", a.value or "25G") or not 1 <= a.pused <= 99:
            sys.exit("--value is a size like 25G, --pused a percentage 1-99")
        disk_alert(a.name, a.fs, a.value or "25G", a.pused, a.remove)
    elif a.cmd == "targets":
        if not a.master:
            sys.exit("targets needs --master (the master gateways.json)")
        targets(a.master, a.dry_run)
    elif a.cmd == "agent-host":
        if not (a.name and a.addr and a.unit):
            sys.exit("agent-host needs --name --addr --unit (and optionally --project, --template)")
        agent_host(a.name, a.addr, a.unit, a.project or "bridgeai", a.template)
    elif a.cmd == "adopt-host":
        if not (a.name and a.group):
            sys.exit("adopt-host needs --name HOST --group bridgeai/<unit>")
        adopt_host(a.name, a.group)
    elif a.cmd == "heat-host":
        if not (a.name and a.unit and (a.addr or a.remove)):
            sys.exit("heat-host needs --name HOST --unit U --addr GPU_HOST_IP (optionally --import-template), or --name --unit with --remove")
        heat_host(a.name, a.addr, a.unit, a.import_template, a.remove)
    elif a.cmd == "fleet-dashboard":
        fleet_dashboard([h for h in a.groups.split(",") if h] if a.groups else None, a.remove)
    elif a.cmd == "stacks-dashboard":
        stacks_dashboard([h for h in a.name.split(",") if h] if a.name else None, a.remove)
    elif a.cmd == "gpu-usage-host":
        if not (a.name and a.unit and (a.addr or a.remove)):
            sys.exit("gpu-usage-host needs --name HOST --unit U --addr GPU_HOST_IP (optionally --import-template), or --name --unit with --remove")
        usage_host(a.name, a.addr, a.unit, a.import_template, a.remove)
    elif a.cmd == "stacks-host":
        if not (a.name and a.unit and (a.addr or a.remove)):
            sys.exit("stacks-host needs --name HOST --unit U --addr DOCKER_HOST_IP (optionally --import-template), or --name --unit with --remove")
        stacks_host(a.name, a.addr, a.unit, a.import_template, a.remove)
    elif a.cmd == "builds-host":
        if not (a.name and a.unit and (a.addr or a.remove)):
            sys.exit("builds-host needs --name HOST --unit U --addr AFTER_BATCH_MACHINE_IP (optionally --import-template, --apply), or --name --unit with --remove")
        (builds_host if a.apply else builds_plan)(a.name, a.addr, a.unit, a.import_template, a.remove)
    elif a.cmd == "agent-user":
        if not (a.name and a.groups and a.out):
            sys.exit("agent-user needs --name --groups g1,g2 --out FILE (optionally --days)")
        agent_user(a.name, [g for g in a.groups.split(",") if g], a.days, a.out)
    elif a.cmd == "agent-test":
        if not (a.name and a.out):
            sys.exit("agent-test needs --name and --out (the token file)")
        agent_test(a.name, a.out)
    elif a.cmd == "provider-hosts":
        provider_hosts([x for x in (a.providers.split(",") if a.providers else PROVIDER_HOSTS) if x], a.sender_addr, a.import_template, a.remove)
    elif a.cmd == "untargets":
        untargets()
    elif a.cmd == "untag-hosts":
        if not a.group:
            sys.exit("untag-hosts needs --group")
        tag_hosts(a.group, "", "", remove=True)
    else:
        rollback()
