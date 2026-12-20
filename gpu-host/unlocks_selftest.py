#!/usr/bin/env python3
"""Offline test of gpu-host/unlocks.py: the expectations read from run_services.sh and power_profiles.conf, the reads (a fake command
runner and fake files: no GPU, no Docker, no root) and the verdicts per machine. Run: python3 -I gpu-host/unlocks_selftest.py"""
import json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import unlocks as u  # noqa: E402

FAIL = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        FAIL.append(name)


def by(items):
    return {i["item"]: i for i in items}


# ------------------------------------------------------------------------------------------------------------ expectations
prof = "# c\n[RTX 3060 Ti]\nimggen = 130\nvidpost = 100 # measured\n\n[GTX 1070 Ti]\nllm = 100\n"
check("profile caps: the section that is part of the card's name", u.profile_caps(prof, "NVIDIA GeForce RTX 3060 Ti"), {"imggen": 130.0, "vidpost": 100.0})
check("profile caps: another card, its own section", u.profile_caps(prof, "NVIDIA GeForce GTX 1070 Ti"), {"llm": 100.0})
check("profile caps: an unknown card has none", u.profile_caps(prof, "Tesla"), {})
check("resolve: default", u.resolve("${LLM_CTX:-81920}", {}), "81920")
check("resolve: host.env wins", u.resolve("${LLM_CTX:-81920}", {"LLM_CTX": "65536"}), "65536")
check("resolve: ${VAR-x} keeps a value set empty", u.resolve("${A-x}", {"A": ""}), "")
check("resolve: ${VAR:+...} cannot be known", u.resolve("${T:+-e T=$T}", {}), None)
check("resolve: an array is dropped", u.resolve("${mm[@]}", {}), None)
check("resolve: an unset plain variable cannot be known", u.resolve("$SVC_UID", {}), None)

run_text = open(os.path.join(HERE, "run_services.sh"), encoding="utf-8").read()
exp = u.expected_services(run_text, {})
llm = exp["llm"]["cmd"]
check("llm: the flags run_services.sh gives it", (llm.get("-fa"), llm.get("-c"), llm.get("-np"), llm.get("-kvu"), llm.get("--no-cache-idle-slots")),
      ("on", "81920", "2", True, True))
check("llm: per-host values (model, alias) are not compared", any(k in llm for k in ("-m", "--alias", "--mmproj")), False)
check("vidgen: pinned memory off, Triton cache in its own exec tmpfs of 512m",
      (exp["vidgen"]["env"].get("COMFY_ARGS"), exp["vidgen"]["env"].get("TRITON_CACHE_DIR"), "exec" in exp["vidgen"]["tmpfs"]["/triton"],
       "size=512m" in exp["vidgen"]["tmpfs"]["/triton"]), ("--disable-pinned-memory", "/triton", True, True))
check("imggen: Triton tmpfs exec 128m; the service uid is not part of the expectation",
      ("size=128m" in exp["imggen"]["tmpfs"]["/triton"], any(o.startswith("uid=") for o in exp["imggen"]["tmpfs"]["/triton"])), (True, False))
e2 = u.expected_services(run_text, {"LLM_CTX": "65536", "VIDGEN_COMFY_ARGS": ""})
check("host.env changes the expectation (LLM_CTX, VIDGEN_COMFY_ARGS set empty)", (e2["llm"]["cmd"]["-c"], e2["vidgen"]["env"]["COMFY_ARGS"]), ("65536", ""))
check("no token name is ever an expectation", any(k.endswith("TOKEN") for s in exp.values() for k in s["env"]), False)

# ------------------------------------------------------------------------------------------------------------------ reads
SECRET = "sk-very-secret-value-123"
SD = tempfile.mkdtemp(prefix="unlocks-test-")


def fake_world(running="", vid_cmd=None, tmpfs_exec=True, ledger=None, sc=None, dw=None, persistence="Enabled", limit="200.00", dkms_ok=True,
               benched=None):
    files = {"/proc/cmdline": "BOOT_IMAGE=/vmlinuz ro quiet gpu_unlock.targets=all", "/sys/module/gpu_unlock/parameters/targets": "all\n",
             "/proc/sys/kernel/osrelease": "6.12.74+deb13-amd64\n", f"{u.CPU}/amd_pstate/status": "active\n",
             f"{u.CPU}/cpu0/cpufreq/energy_performance_preference": "performance\n", f"{u.CPU}/cpu0/cpufreq/scaling_governor": "powersave\n",
             f"{u.CPU}/cpufreq/boost": "1\n"}
    if sc is not None:
        files[os.path.join(SD, "selfcheck.json")] = json.dumps(sc)
    if dw is not None:
        files[os.path.join(SD, "driver_watch.json")] = json.dumps(dw)
    if benched is not None:
        files[os.path.join(SD, "bench", u.COMFY_BENCHED)] = json.dumps({"comfy": benched, "at": 1})
    calls = []

    def cmd(argv, timeout=15):
        calls.append(list(argv))
        if argv[0] == "nvidia-smi":
            return 0, f"NVIDIA GeForce RTX 3060 Ti, {persistence}, {limit}, 595.71.05\n"
        if argv[:2] == ["docker", "ps"]:
            return 0, running
        if argv[:2] == ["systemctl", "is-enabled"]:
            return 1, "disabled\n"
        if argv[:2] == ["dkms", "status"]:
            return 0, ("gpu-unlock/2.0.0, 6.12.74+deb13-amd64, x86_64: installed\n" if dkms_ok else "gpu-unlock/2.0.0, 6.1.0-old, x86_64: installed\n")
        if argv[:2] == ["docker", "inspect"]:
            svc = argv[2]
            env = ["PATH=/usr/bin", f"IMAGE_TOKEN={SECRET}", f"VIDEO_TOKEN={SECRET}", "TRITON_CACHE_DIR=/triton"]
            if svc == "vidgen":
                env.append("COMFY_ARGS=--disable-pinned-memory")
            tm = {"/work": "rw,size=3g,uid=2900,gid=2900",
                  "/triton": ("rw,exec,nosuid,size=128m" if svc == "imggen" else "rw,exec,size=512m") + ",uid=2900" if tmpfs_exec else "rw,size=512m"}
            c = vid_cmd if (svc == "llm" and vid_cmd is not None) else (["-m", "/m/x.gguf", "-ngl", "99", "-fa", "on", "-c", "81920", "-np", "2", "-kvu",
                                                                        "--no-cache-idle-slots", "--jinja"] if svc == "llm" else None)
            return 0, f"{json.dumps(c)}\t{json.dumps(env)}\t{json.dumps(tm if svc != 'llm' else None)}\tsha256:0123456789abcdef\n"
        if argv[0] == "git":
            return 0, "abc123def456\n"
        return 127, ""

    def tail(path):
        return "\n".join(json.dumps(r) for r in (ledger or [])) if path.endswith("usage.jsonl") else None
    return cmd, files.get, tail, calls


NOW = 2_000_000_000
BENV = {"BENCH_GATE_HOME": os.path.join(SD, "bench")}
cmd, rd, tail, calls = fake_world(sc={"ratio": 1.1}, dw={"unlock_mismatch": False}, benched="abc123def456",
                                  ledger=[{"service": "imggen", "start": NOW - 500, "end": NOW - 400, "limit_w": 130, "stacks": {}},
                                          {"service": "vidpost", "start": NOW - 300, "end": NOW - 200, "limit_w": 100}])
f = u.gather_gpu_host(cmd, rd, tail, env=BENV, state_dir=SD, now=NOW)
check("gather: no token from a container's environment is kept", SECRET in json.dumps(f), False)
check("gather: only read-only commands (nothing started, stopped or written)",
      all(c[0] in ("nvidia-smi", "dkms", "git") or c[:2] in (["docker", "ps"], ["docker", "inspect"], ["systemctl", "is-enabled"]) for c in calls), True)
items = by(u.judge_gpu_host(f, None, exp, u.profile_caps("[RTX 3060 Ti]\nimggen = 130\nvidpost = 100\n", f["gpu"]["name"])))
check("all in place: every judged item ok, the undecided ones record",
      {k: v["state"] for k, v in items.items()},
      {"unlock_param": "ok", "unlock_dkms": "ok", "unlock_effect": "ok", "persistence": "ok", "rest_cap": "record", "profile_cap": "ok",
       "driver_compat": "ok", "cpu_driver": "ok", "epp": "ok", "governor": "record", "boost": "ok", "llm_flags": "ok", "imggen_flags": "ok",
       "vidgen_flags": "ok", "comfy_version": "ok", "ram": "unknown"})
check("rest cap at rest: read, and the power unit's state said", ("200" in items["rest_cap"]["detail"], "disabled" in items["rest_cap"]["detail"]), (True, True))

cmd, rd, tail, _ = fake_world(running="imggen\nsomething\n", vid_cmd=["-ngl", "99", "-fa", "on", "-c", "81920", "-np", "2"], tmpfs_exec=False,
                              persistence="Disabled", sc={"ratio": 0.52, "unlocks": {"facts": {"comfy": "abc123def456"}}}, benched="000000000000",
                              dw={"unlock_mismatch": True},
                              ledger=[{"service": "imggen", "start": NOW - 500, "end": NOW - 400, "limit_w": 200},
                                      {"service": "imggen", "start": NOW - 100, "end": NOW - 10, "limit_w": 130},
                                      {"service": "vidpost", "start": NOW - 50, "end": NOW - 5, "limit_w": 130},
                                      {"service": "imggen", "start": NOW - 900, "end": NOW - 800, "limit_w": 100, "bench": "b1"}], dkms_ok=False)
f = u.gather_gpu_host(cmd, rd, tail, env=BENV, state_dir=SD, now=NOW)
items = by(u.judge_gpu_host(f, {"epp": "balance_performance", "rest_cap_w": 200}, exp, {"imggen": 130.0, "vidpost": 100.0}))
check("drift: persistence, ratio, DKMS for another kernel, driver excluded, EPP", [items[k]["state"] for k in
      ("persistence", "unlock_effect", "unlock_dkms", "driver_compat", "epp")], ["drift"] * 5)
check("drift: llm without -kvu / --no-cache-idle-slots, named", (items["llm_flags"]["state"], "-kvu" in items["llm_flags"]["detail"]), ("drift", True))
check("drift: vidgen's Triton tmpfs without exec, named", (items["vidgen_flags"]["state"], "exec" in items["vidgen_flags"]["detail"]), ("drift", True))
check("drift: ComfyUI differs from the commit bench_gate measured, even when the last selfcheck already saw it (re-run bench_gate)",
      (items["comfy_version"]["state"], "bench_gate" in items["comfy_version"]["detail"]), ("drift", True))
f2 = u.gather_gpu_host(*fake_world()[:3], env=BENV, state_dir=SD, now=NOW)
check("ComfyUI with no bench_gate run recorded: record (never drift)", by(u.judge_gpu_host(f2, None, exp, {}))["comfy_version"]["state"], "record")
check("no service expectation (after_batch without GPU_REPO): the flags are unknown, never drift",
      {k: v["state"] for k, v in by(u.judge_gpu_host(f2, None, None, {})).items() if k.endswith("_flags")},
      {"llm_flags": "unknown", "imggen_flags": "unknown", "vidgen_flags": "unknown"})
bh = os.path.join(SD, "bench-home")
u.confirm_comfy(bh, "fedcba987654", NOW)
check("confirm_comfy writes the measured commit where gather reads it", json.load(open(os.path.join(bh, u.COMFY_BENCHED)))["comfy"], "fedcba987654")
check("profile cap: a run at 200 W against 130 is drift; overlapping runs take the higher cap; a bench run is not judged",
      (items["profile_cap"]["state"], items["profile_cap"]["detail"].startswith("1 of 3")), ("drift", True))
check("rest cap: services running, not read", items["rest_cap"]["state"], "record")

cmd, rd, tail, _ = fake_world()
f = u.gather_gpu_host(lambda a, timeout=15: (127, ""), lambda p: None, lambda p: None, env={}, state_dir=SD, now=NOW)
items = by(u.judge_gpu_host(f, None, exp, {}))
check("nothing readable: unknown everywhere, never drift", sorted({v["state"] for v in items.values()}), ["unknown"])

# ---------------------------------------------------------------------------------------------------------------- the PC
pc = {"unit_found": True, "exec": "/opt/llama/llama-server -m /m/x.gguf -ngl 99 -fa on -ub 1024 -b 2048 -c 81920 -np 2 -kvu --no-cache-idle-slots",
      "llm_active": True, "gpu": {"name": "NVIDIA GeForce GTX 1070 Ti", "limit_w": 100.0, "driver": "550.163.01", "persistence": "Disabled",
                                  "pcie_gen": "3", "pcie_width": "16"},
      "cap_holders": 1, "cpu": {"governor": "schedutil", "boost": "1"}, "hw": {"dimms": 2, "configured_mts": 3200}}
caps = u.profile_caps(prof, pc["gpu"]["name"])
check("PC without the operator's local values: driver, PCIe and memory are recorded, never drift (no hardware in the defaults)",
      {k: v["state"] for k, v in by(u.judge_pc(pc, None, caps)).items() if k in ("driver", "pcie", "ram")},
      {"driver": "record", "pcie": "record", "ram": "record"})
HW = {"driver": "550.163.01", "pcie_gen": 3, "pcie_width": 16, "ram_mts": 3200, "dimms": 2}
items = by(u.judge_pc(pc, HW, caps))
check("PC all in place", {k: v["state"] for k, v in items.items()},
      {"llm_flags": "ok", "llm_cap": "ok", "cap_holder": "ok", "driver": "ok", "persistence": "record", "governor": "ok", "boost": "ok", "pcie": "ok", "ram": "ok"})
bad = dict(pc, exec=pc["exec"].replace(" -ub 1024", ""), cap_holders=0, gpu=dict(pc["gpu"], limit_w=125.0, driver="560.1", pcie_gen="2"),
           hw={"dimms": 2, "configured_mts": 2133})
items = by(u.judge_pc(bad, HW, caps))
check("PC drift: -ub gone, cap 125 W while llm runs, no cap holder, PCIe gen2, DOCP lost (2133)",
      [items[k]["state"] for k in ("llm_flags", "llm_cap", "cap_holder", "pcie", "ram")], ["drift"] * 5)
check("PC: a new driver is noted, not a failure", items["driver"]["state"], "record")
items = by(u.judge_pc(dict(pc, llm_active=False, gpu=dict(pc["gpu"], limit_w=180.0)), HW, caps))
check("PC: the cap is judged only while the home model runs", items["llm_cap"]["state"], "record")

# ------------------------------------------------------------------------------------------------------- the stacks host
items = by(u.judge_docker_host({"zram_bytes": 3_700_000_000, "zram_swap": True, "cpu": {"governor": "schedutil"}, "hw": None}, {"zram_gb": 3.7}))
check("stacks host: zram about 3.7 GB and on; governor recorded; no hwfacts", (items["zram"]["state"], items["governor"]["state"], items["ram"]["state"]),
      ("ok", "record", "unknown"))
check("stacks host without an expected zram size: recorded while on", by(u.judge_docker_host({"zram_bytes": 3_700_000_000, "zram_swap": True, "cpu": {},
      "hw": None}, None))["zram"]["state"], "record")
check("stacks host: another size than expected is drift", by(u.judge_docker_host({"zram_bytes": 1_000_000_000, "zram_swap": True, "cpu": {},
      "hw": None}, {"zram_gb": 3.7}))["zram"]["state"], "drift")
items = by(u.judge_docker_host({"zram_bytes": 3_700_000_000, "zram_swap": False, "cpu": {}, "hw": None}, None))
check("stacks host: zram swap off is drift", items["zram"]["state"], "drift")
items = by(u.judge_docker_host({"zram_bytes": None, "zram_swap": None, "cpu": {}, "hw": None}, {"zram_gb": 3.7}))
check("stacks host: no zram device where one is expected is drift", items["zram"]["state"], "drift")
check("docker host reads: zram and /proc/swaps only", u.gather_docker_host(lambda a, timeout=15: (127, ""),
      {"/sys/block/zram0/disksize": "3700000000\n", "/proc/swaps": "Filename\n/dev/zram0 partition 3613280 0 100\n"}.get)["zram_swap"], True)

# ----------------------------------------------------------------------------------------------------------- lines, files
ls = u.lines([u.item("a", "ok", "fine"), u.item("b", "drift", "moved"), u.item("c", "unknown", "?"), u.item("d", "record", "x")])
check("lines: only drift fails; unknown and record say so", ls, ["UNLOCK a ok fine", "UNLOCK b fail drift: moved", "UNLOCK c ok unknown: ?", "UNLOCK d ok record: x"])
ex = json.load(open(os.path.join(HERE, "..", "aibridge", "ops", "unlocks.json.example"), encoding="utf-8"))
check("the shipped example equals DEFAULTS", {k: ex[k] for k in u.DEFAULTS}, u.DEFAULTS)
tmp = tempfile.mkdtemp(prefix="unlocks-stdin-")
r = subprocess.run([sys.executable, "-I", "-", "docker_host", "--expect-json", json.dumps({"expect": {"zram_gb": None}})],
                   input=open(os.path.join(HERE, "unlocks.py"), encoding="utf-8").read(), capture_output=True, text=True, cwd=tmp, timeout=30)
check("runs from stdin (as after_batch sends it): UNLOCK lines, exit 0",
      (r.returncode, bool(r.stdout.strip()) and all(l.startswith("UNLOCK ") for l in r.stdout.splitlines())), (0, True))

print("\nall ok" if not FAIL else f"\n{len(FAIL)} FAILED: {FAIL}")
sys.exit(1 if FAIL else 0)
