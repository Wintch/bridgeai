#!/usr/bin/env python3
"""Add a per-person stack to ops/wake/stacks.json from its .env (run from ~/aibridge by ops/provision_stack.sh).

  python3 ops/wake/stacks_add.py <name>              no-op when the stack is already listed
  python3 ops/wake/stacks_add.py --guest <name>      a guest (guests/<name>, ops/provision_guest.sh): brain only, no web tier;
                                                     it wakes by Telegram (and cron/task) and sleeps when idle like any stack

Everything the waker needs comes from stacks/<name>/.env: the bind address is the gateway of STACK_SUBNET, container
names follow docker-compose.stack.yml, and a stack with TELEGRAM_BOT_TOKEN gets telegram_env (the waker then wakes
it on a message through the public Bot API). This block used to be was copied and edited by hand.
"""
import json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.join(HERE, "stacks.json")


def env(path):
    out = {}
    for line in open(path):
        k, sep, v = line.rstrip("\n").partition("=")
        if sep and not k.startswith("#"):
            out[k.strip()] = v.strip()
    return out


def main(name, guest=False):
    envf = os.path.join(os.getcwd(), "guests" if guest else "stacks", name, ".env")
    e = env(envf)
    subnet = e["GUEST_SUBNET" if guest else "STACK_SUBNET"]   # 172.28.N.0/24
    bind = subnet.rsplit(".", 1)[0] + ".1"
    if guest:
        name = f"guest-{name}"   # the waker's name = the container's name, apart from a stack that may share the person's name
    cfg = json.load(open(CONF)) if os.path.exists(CONF) else {"stacks": []}
    listed = next((s for s in cfg["stacks"] if s["name"] == name), None)
    if listed is not None:
        # A stack listed before its bot existed gets telegram_env now (ops/stack_telegram.py); nothing else is touched.
        if e.get("TELEGRAM_BOT_TOKEN") and not listed.get("telegram_env"):
            listed["telegram_env"] = envf
            tmp = CONF + ".tmp"
            with open(tmp, "w") as f:
                json.dump(cfg, f, indent=2)
                f.write("\n")
            os.replace(tmp, CONF)
            print(f"stacks.json: {name} already listed, telegram_env added")
        else:
            print(f"stacks.json: {name} already listed")
        return 0
    if guest:   # no "web"/"front": the waker treats it as brain only (no page, no listener); its folders are under guests/
        block = {"name": name, "brain": name, "persist_dir": os.path.join(os.path.dirname(envf), "persist"),
                 "idle_web": 600, "idle_brain": 600, "est_brain_mb": 600, "est_web_mb": 0}
    else:
        block = {"name": name, "bind": bind, "port": 3099, "front": f"stack-{name}-web",
                 "web": [f"stack-{name}-open-webui", f"stack-{name}-voice"], "brain": f"stack-{name}-hermes",
                 "idle_web": 600, "idle_brain": 600, "est_brain_mb": 600, "est_web_mb": 300}
    if e.get("TELEGRAM_BOT_TOKEN"):
        block["telegram_env"] = envf
    cfg["stacks"].append(block)
    tmp = CONF + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    os.replace(tmp, CONF)
    print(f"stacks.json: added {name} ({'brain only' if guest else 'bind ' + bind}{', telegram' if 'telegram_env' in block else ''})")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    guest = args[:1] == ["--guest"]
    if len(args) != 1 + guest:
        sys.exit(__doc__)
    sys.exit(main(args[-1], guest))
