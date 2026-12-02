#!/usr/bin/env python3
"""Offline test of `run_services.sh print` (B3): it shows the docker create lines without running docker, making folders or printing a
single environment value. A scratch copy of the script with a host.env of made-up secrets, and a PATH whose docker/sudo/nvidia-smi only
log that they were called. Run: python3 -I gpu-host/run_services_print_selftest.py"""
import os, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
FAIL = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "  " + detail))
    if not ok:
        FAIL.append(name)


SECRETS = {"IMAGE_TOKEN": "sekret-image-7f3a", "VIDEO_TOKEN": "sekret-video-9c1d", "UPSCALE_TOKEN": "sekret-up-55aa",
           "TRANSCODE_TOKEN": "sekret-tr-31ee", "VIDPOST_TOKEN": "sekret-vp-2b2b", "MOSH_TOKEN": "sekret-mosh-8d8d"}

with tempfile.TemporaryDirectory() as tmp:
    root = os.path.join(tmp, "repo")
    os.makedirs(os.path.join(root, "gpu-host"))
    shutil.copy(os.path.join(HERE, "run_services.sh"), os.path.join(root, "gpu-host", "run_services.sh"))
    models = os.path.join(tmp, "models")
    slots = os.path.join(tmp, "slots-not-to-be-made")
    os.makedirs(models)
    with open(os.path.join(root, "gpu-host", "host.env"), "w") as f:
        for k, v in SECRETS.items():
            f.write(f"{k}={v}\n")
        f.write(f"MODELS_DIR={models}\nLLM_SLOTS_DIR={slots}\nGPU_SVC_UID=10099\nGPU_SVC_GID=10099\nRUN_SERVICES_SETTLE_S=0\n")
    trap, log = os.path.join(tmp, "trap"), os.path.join(tmp, "calls.log")
    os.makedirs(trap)
    for n in ("docker", "sudo", "nvidia-smi"):
        with open(os.path.join(trap, n), "w") as f:
            f.write(f'#!/bin/sh\necho "{n} $*" >> "{log}"\nexit 1\n')
        os.chmod(os.path.join(trap, n), 0o755)
    env = {"PATH": trap + ":" + os.environ["PATH"], "HOME": tmp, "XDG_CONFIG_HOME": os.path.join(tmp, "cfg")}

    def run(*args):
        return subprocess.run(["bash", os.path.join(root, "gpu-host", "run_services.sh"), *args], env=env, cwd=tmp, capture_output=True,
                              text=True, timeout=60)

    r = run("print")
    check("print: exit 0", r.returncode == 0, r.stderr[-300:])
    lines = [l for l in r.stdout.splitlines() if l.startswith("docker create")]
    names = [l.split()[3] for l in lines]
    check("print: one line per service made here (imggen, vidgen, vidpost, mosher need their tokens, set above)",
          {"upscaler", "transcoder", "stt", "tts", "imggen", "vidgen", "vidpost", "mosher", "llm"} <= set(names), str(names))
    out = r.stdout + r.stderr
    leaked = [k for k, v in SECRETS.items() if v in out]
    check("print: no secret value reaches stdout or stderr", not leaked, str(leaked))
    check("print: the names show, as <set>", "-e IMAGE_TOKEN=<set>" in r.stdout and "-e VIDEO_TOKEN=<set>" in r.stdout, r.stdout[:400])
    check("print: not secret settings stay readable (ports, caps)", "-p 8660:8660" in r.stdout and "--cap-drop ALL" in r.stdout)
    check("print: no docker, sudo or nvidia-smi call", not os.path.exists(log), open(log).read() if os.path.exists(log) else "")
    check("print: no folder made (LLM_SLOTS_DIR)", not os.path.exists(slots))
    check("print: the llm line works with its model file missing", any(l.startswith("docker create --name llm ") for l in lines))
    r2 = run("print", "llm")
    check("print llm: only llm", [l.split()[3] for l in r2.stdout.splitlines() if l.startswith("docker create")] == ["llm"], r2.stdout[:300])
    r3 = run("create", "stt")
    calls = open(log).read() if os.path.exists(log) else ""
    check("create (unchanged): talks to docker", "docker create --name stt" in calls, calls[:300] + r3.stderr[-200:])
    open(os.path.join(models, "gemma-4-E4B_q4_0-it.gguf"), "w").close()
    run("create", "llm")
    check("create (unchanged): still makes the slots folder", os.path.isdir(slots) and oct(os.stat(slots).st_mode & 0o7777) == "0o1733",
          oct(os.stat(slots).st_mode & 0o7777) if os.path.isdir(slots) else "missing")

sys.exit(1 if FAIL else 0)
