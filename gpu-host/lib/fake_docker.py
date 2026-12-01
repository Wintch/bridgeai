#!/usr/bin/env python3
"""A fake `docker` for image_tag_selftest.py: images, tags and containers in a JSON file (FAKE_DOCKER_STATE), every call recorded.

Only what image_tag.py calls: build -t REF ... (FAKE_BUILD_ID names the result, FAKE_BUILD_FAIL=1 fails it), image inspect REF, images --no-trunc
--format F REPO, tag SRC DST, rmi REF (refused, like docker, when it would delete an image a container uses), ps -aq --no-trunc (FAKE_PS_FAIL=1
fails it), inspect --type container IDS."""
import json
import os
import sys

P = os.environ["FAKE_DOCKER_STATE"]


def load():
    with open(P) as f:
        return json.load(f)


def save(s):
    with open(P, "w") as f:
        json.dump(s, f, indent=1, sort_keys=True)


def norm(ref):
    if ref.startswith("sha256:"):
        return ref
    return ref if ":" in ref else ref + ":latest"


def find(s, ref):
    ref = norm(ref)
    if ref.startswith("sha256:"):
        return ref if ref in s["images"] else None
    for i, im in s["images"].items():
        if ref in im["tags"]:
            return i
    return None


def untag(s, ref):
    for im in s["images"].values():
        if ref in im["tags"]:
            im["tags"].remove(ref)


def main(a):
    s = load()
    s.setdefault("calls", []).append(a)
    rc = run(s, a)
    save(s)
    return rc


def run(s, a):
    if a[0] == "build":
        if os.environ.get("FAKE_BUILD_FAIL") == "1":
            print("fake build failed", file=sys.stderr)
            return 1
        ref = norm(a[a.index("-t") + 1])
        iid = "sha256:" + os.environ["FAKE_BUILD_ID"].ljust(64, "0")
        untag(s, ref)
        im = s["images"].setdefault(iid, {"tags": [], "created": os.environ.get("FAKE_CREATED", "2026-12-01T10:00:00Z")})
        im["tags"].append(ref)
        return 0
    if a[:2] == ["image", "inspect"]:
        out, rc = [], 0
        for ref in a[2:]:
            i = find(s, ref)
            if not i:
                print(f"Error: No such image: {ref}", file=sys.stderr)
                rc = 1
                continue
            out.append({"Id": i, "RepoTags": list(s["images"][i]["tags"]), "Created": s["images"][i]["created"]})
        print(json.dumps(out))
        return rc
    if a[0] == "images":
        repo = a[-1]
        for i, im in s["images"].items():
            for t in im["tags"]:
                r, _, tg = t.rpartition(":")
                if r == repo:
                    print(f"{r}|{tg}|{i}")
        return 0
    if a[0] == "tag":
        i = find(s, a[1])
        if not i:
            return 1
        dst = norm(a[2])
        untag(s, dst)
        s["images"][i]["tags"].append(dst)
        return 0
    if a[0] == "rmi":
        ref = norm(a[1])
        i = find(s, ref)
        if not i:
            return 1
        im = s["images"][i]
        if len(im["tags"]) == 1 and any(c["image"] == i for c in s["containers"]):
            print("Error: conflict: image is being used by a container", file=sys.stderr)
            return 1
        im["tags"].remove(ref)
        if not im["tags"]:
            del s["images"][i]
        return 0
    if a[:1] == ["ps"]:
        if os.environ.get("FAKE_PS_FAIL") == "1":
            return 1
        for c in s["containers"]:
            print(c["id"])
        return 0
    if a[:3] == ["inspect", "--type", "container"]:
        print(json.dumps([{"Name": "/" + c["name"], "Image": c["image"], "Config": {"Image": c["config"]}} for c in s["containers"] if c["id"] in a[3:]]))
        return 0
    print("fake docker: unknown call " + " ".join(a), file=sys.stderr)
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
