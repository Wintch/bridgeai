#!/usr/bin/env python3
"""inventory.py: what the GPU host holds, for the operator's overview page (GET /host/inventory, the view or the host token). Stdlib only.

Two reads, both made by the gate's own background loop and kept in memory, so a request never makes the host do work:
  - containers (every GATE_INVENTORY_S, default 60 s): `docker ps -aq` then ONE `docker inspect` of all of them and ONE `docker image
    inspect` of their images. Per container: name, kind (service of the gate's table, place NAMEdoc, other), Docker state, the short
    image id, its tag, when that image was built, whether the tag still names it (False: a newer build waits for a recreate), when it
    started or stopped, its exit code and whether the kernel killed it for memory. For the llm container only, the model file it
    loads (-m) and its vision projector (--mmproj), read from its arguments: the base name of the file, nothing else of them.
  - models on disk (every GATE_MODELS_SCAN_S, default 600 s): the folders host.env gives the services (MODELS_DIR for llm,
    IMGGEN_CKPT_BASE, IMGGEN_CKPT_GPU, IMGGEN_DIT for imggen, VIDGEN_MODELS, VIDPOST_MODELS, STT_MODELS_DIR, TTS_HQ_MODELS_DIR), with
    run_services.sh's defaults. Files by name (relative to their folder, at most two levels) and size only: never read, never hashed,
    no folder path in the answer. A Hugging Face cache (hub/models--ORG--NAME) is one model "ORG/NAME" with the size of its blobs.
    One file seen from two folders (the same real path) is listed once with every service that reads it. Hidden files, links to
    folders and names with characters outside [A-Za-z0-9._+-] are left out (counted in "skipped"); at most MAX_FILES files.
Nothing here starts, stops or changes anything; a docker or disk error leaves the last good read with its time.
"""
import datetime
import json
import os
import re

MODEL_EXT = (".gguf", ".safetensors", ".ckpt", ".pth", ".pt", ".bin", ".onnx")
# service -> host.env keys of its folders, in order (with run_services.sh's defaults, relative to MODELS_DIR)
MODEL_DIRS = (("llm", (("MODELS_DIR", None),)),
              ("imggen", (("IMGGEN_CKPT_BASE", "comfyui/checkpoints"), ("IMGGEN_CKPT_GPU", "../gpu-media/models/checkpoints"),
                          ("IMGGEN_DIT", "../videogen/models"))),
              ("vidgen", (("VIDGEN_MODELS", "../videogen/models"),)),
              ("vidpost", (("VIDPOST_MODELS", "../videogen/models"),)),
              ("stt", (("STT_MODELS_DIR", ""),)),            # "" = no default: a named Docker volume, not readable from here
              ("tts-hq", (("TTS_HQ_MODELS_DIR", ""),)))
MODELS_DIR_DEFAULT = "/mnt/nvme/bridgeai-models"
PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,150}")
HF_NAME = re.compile(r"models--([A-Za-z0-9][A-Za-z0-9._-]{0,80})--([A-Za-z0-9][A-Za-z0-9._-]{0,120})")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
TAG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@-]{0,120}")
HEX_RE = re.compile(r"(sha256:)?([0-9a-f]{12,64})")
MAX_FILES = 400
MAX_CONTAINERS = 200
# the place images (gpu-host/places/build-*.sh): their tag says the place's type, in fixed words
PLACE_TYPES = (("bridgeai-place-steam", "steam"), ("bridgeai-place-resolve", "resolve"), ("bridgeai-place-quake", "quake"),
               ("bridgeai-place:", "desktop"))
INSPECT_FMT = ('{{.Name}}\t{{.Image}}\t{{.Config.Image}}\t{{.State.Status}}\t{{.State.StartedAt}}\t{{.State.FinishedAt}}\t'
               '{{.State.ExitCode}}\t{{.State.OOMKilled}}\t{{if eq .Name "/llm"}}{{json .Args}}{{end}}\t{{index .Config.Labels "bridgeai.account"}}')


def docker_time(s):
    """Docker's RFC 3339 time (nanoseconds, Z or an offset) as epoch seconds; None for its zero time or anything else."""
    if not isinstance(s, str) or s.startswith("0001-"):
        return None
    m = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)", s.strip())
    if not m:
        return None
    try:
        tz = datetime.timezone.utc if m.group(2) == "Z" else datetime.datetime.strptime(m.group(2).replace(":", ""), "%z").tzinfo
        return int(datetime.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=tz).timestamp())
    except ValueError:
        return None


def short_id(s):
    m = HEX_RE.fullmatch(s.strip()) if isinstance(s, str) else None
    return m.group(2)[:12] if m else None


def place_type(tag):
    for prefix, kind in PLACE_TYPES:
        if isinstance(tag, str) and tag.startswith(prefix):
            return kind
    return "other"


def llm_files(args_json):
    """{"model": base name, "mmproj": base name or None} from the llm container's arguments (JSON list); {} when unreadable."""
    try:
        args = json.loads(args_json) if args_json else None
    except ValueError:
        return {}
    if not isinstance(args, list):
        return {}
    out = {}
    for flag, key in (("-m", "model"), ("--model", "model"), ("--mmproj", "mmproj")):
        if flag in args and args.index(flag) + 1 < len(args) and isinstance(args[args.index(flag) + 1], str):
            base = os.path.basename(args[args.index(flag) + 1])
            if PART.fullmatch(base):
                out[key] = base
    return out


def containers(run, service_names):
    """[row] of every container, or None when docker does not answer. run(argv, timeout) -> (rc, stdout)."""
    rc, out = run(["docker", "ps", "-aq", "--no-trunc"], 30)
    if rc != 0:
        return None
    ids = [x for x in out.split() if HEX_RE.fullmatch(x)][:MAX_CONTAINERS]
    if not ids:
        return []
    rc, out = run(["docker", "inspect", "-f", INSPECT_FMT, *ids], 60)
    rows, refs = [], set()
    for line in out.splitlines():               # a container removed meanwhile only drops its own line (rc 1, the others printed)
        f = line.split("\t")
        if len(f) not in (9, 10):
            continue
        name = f[0].lstrip("/")
        if not NAME_RE.fullmatch(name):
            continue
        tag = f[2] if TAG_RE.fullmatch(f[2]) else None
        kind = "service" if name in service_names else "place" if name.endswith("doc") and len(name) > 3 else "other"
        row = {"name": name, "kind": kind, "state": f[3] if f[3] in ("created", "running", "paused", "restarting", "removing", "exited", "dead") else "unknown",
               "image": short_id(f[1]), "tag": tag, "started": docker_time(f[4]), "finished": docker_time(f[5]),
               "exit_code": int(f[6]) if re.fullmatch(r"-?\d{1,4}", f[6]) else None, "oom": f[7] == "true"}
        if kind == "place":
            place = name[:-3]
            # The account is not guessed from the name: a desktop and a Hermes stack of the same account are independent and named apart.
            # It comes from the container's bridgeai.account label when place.py sets one; otherwise it is unknown.
            acct = f[9].strip() if len(f) > 9 else ""
            row.update(place=place, account=acct if NAME_RE.fullmatch(acct or "-") and acct else None, type=place_type(tag))
        if name == "llm":
            row["llm"] = llm_files(f[8])
        rows.append(row)
        refs.update(x for x in (f[1].strip(), tag) if x)
    imgs = {}
    if refs:
        rc, out = run(["docker", "image", "inspect", "-f", "{{.Id}}\t{{.Created}}\t{{json .RepoTags}}", *sorted(refs)], 60)
        for line in out.splitlines():
            f = line.split("\t")
            if len(f) != 3 or not short_id(f[0]):
                continue
            try:
                tags = [t for t in json.loads(f[2]) or [] if isinstance(t, str)]
            except ValueError:
                tags = []
            imgs[short_id(f[0])] = {"created": docker_time(f[1]), "tags": tags}
    by_tag = {t: i for i, v in imgs.items() for t in v["tags"]}
    for r in rows:
        meta = imgs.get(r["image"]) or {}
        r["created"] = meta.get("created")
        r["current"] = (by_tag[r["tag"]] == r["image"]) if r["tag"] in by_tag and r["image"] else None
    return sorted(rows, key=lambda r: ({"service": 0, "place": 1}.get(r["kind"], 2), r["name"]))


def model_roots(get):
    """[(service, real folder)] from host.env's values (get(key, default)), in MODEL_DIRS order; a folder that does not exist is left out."""
    base = get("MODELS_DIR", "") or MODELS_DIR_DEFAULT
    out = []
    for svc, keys in MODEL_DIRS:
        for key, default in keys:
            path = get(key, "") or (base if default is None else os.path.normpath(os.path.join(base, default)) if default else "")
            if path and os.path.isdir(path):
                out.append((svc, os.path.realpath(path)))
    return out


def _hf_models(root, budget):
    """{"ORG/NAME": bytes} of a Hugging Face cache under root (root/hub/models--*/blobs or root/models--*/blobs)."""
    out = {}
    for hub in (os.path.join(root, "hub"), root):
        try:
            entries = list(os.scandir(hub))
        except OSError:
            continue
        for e in entries:
            m = HF_NAME.fullmatch(e.name)
            if not m or not e.is_dir(follow_symlinks=False):
                continue
            size = 0
            for dp, dns, fns in os.walk(os.path.join(e.path, "blobs")):
                dns[:] = []                     # blobs is flat
                for fn in fns[:budget[0]]:
                    budget[0] -= 1
                    try:
                        st = os.lstat(os.path.join(dp, fn))
                        size += st.st_size if not os.path.islink(os.path.join(dp, fn)) else 0
                    except OSError:
                        pass
            out[f"{m.group(1)}/{m.group(2)}"] = size
    return out


def scan_models(roots):
    """{"models": [{name, bytes, services}], "skipped": n, "truncated": bool} from [(service, real folder)]."""
    seen, budget, skipped = {}, [MAX_FILES * 20], 0           # budget: entries looked at (a huge cache cannot hold the loop)
    for svc, root in roots:
        hf = _hf_models(root, budget)
        for name, size in hf.items():
            key = ("hf", root, name)
            seen.setdefault(key, {"name": name, "bytes": size, "services": []})
            if svc not in seen[key]["services"]:
                seen[key]["services"].append(svc)
        if hf:
            continue
        stack = [(root, "", 0)]
        while stack:
            d, rel, depth = stack.pop()
            try:
                entries = sorted(os.scandir(d), key=lambda e: e.name)
            except OSError:
                continue
            for e in entries:
                budget[0] -= 1
                if budget[0] < 0:
                    break
                if not PART.fullmatch(e.name):
                    skipped += 1
                    continue
                if e.is_dir(follow_symlinks=False):
                    if depth < 1:
                        stack.append((e.path, rel + e.name + "/", depth + 1))
                    continue
                if not e.name.lower().endswith(MODEL_EXT):
                    continue
                try:
                    real = os.path.realpath(e.path)
                    st = os.stat(real)
                except OSError:
                    continue
                if not os.path.isfile(real):
                    continue
                key = ("file", real)
                if key not in seen and len(seen) >= MAX_FILES:
                    skipped += 1
                    continue
                row = seen.setdefault(key, {"name": rel + e.name, "bytes": st.st_size, "services": []})
                if svc not in row["services"]:
                    row["services"].append(svc)
    models = sorted(seen.values(), key=lambda r: (r["services"][0], r["name"]))
    return {"models": models, "skipped": skipped, "truncated": budget[0] < 0}


def loaded(models, conts, svc_states):
    """Marks each model: loaded True (in the card's memory now), False (on disk only), None (its service is up but cannot say which of
    its models it holds: imggen/vidgen/vidpost's ComfyUI loads one per request). The llm row the container loads gets "llm_pick"."""
    llm = next((c.get("llm") or {} for c in conts if c["name"] == "llm"), {})
    for m in models:
        up = [s for s in m["services"] if (svc_states.get(s) or {}).get("state") in ("ready", "busy")]
        if "llm" in m["services"]:
            pick = os.path.basename(m["name"]) in (llm.get("model"), llm.get("mmproj"))
            m["llm_pick"] = pick
            m["loaded"] = bool(pick and up)
        elif any(s in ("stt", "tts-hq") for s in up):
            m["loaded"] = True                    # these load their one model at start
        elif up:
            comfy = [(svc_states.get(s) or {}).get("comfy") for s in up]
            m["loaded"] = None if any(c is True for c in comfy) else False
        else:
            m["loaded"] = False
    return models
