#!/usr/bin/env python3
"""Many `hermes config set` / `hermes config get` calls in ONE Python process, for start_hermes.sh's boot config.

Why: each `hermes config set` is a fresh Python that imports Hermes and builds its whole command tree (~450 subcommands) before it
writes one key: ~0.5 s on a Ryzen 5 3600, ~1.4 s on the Athlon 3000G. The first boot on a new image ran ~60 of them (85 s of a
138 s boot, 2026-12-01). Here Hermes's own entry point (hermes_cli.main.main) runs once per call, in the order the script asks,
one call at a time, so each one reads the config.yaml the previous one wrote, as before. Only the command tree is built once
(it does not depend on the call); the environment is put back before each call, as a fresh process would see it.

Started by start_hermes.sh as `hermes --run-module aibridge_config_batch DIR`, so the interpreter, sys.path and HERMES_HOME are
the launcher's own (the Dockerfile copies this file into Hermes's tree under that name). DIR holds what the script made:
  req   FIFO, requests: MODE NUL N NUL ARG1 NUL ... ARGN NUL   (MODE quiet|out|all; MODE "quit" ends)
  resp  FIFO, one line per request: "rc N" or, after an error outside Hermes's own exits, "rc N bye" (the helper then quits and
        the script runs that call and the rest with the `hermes` command, as before)
  out   what the call printed, rewritten per call: nothing (quiet), stdout (out, like 2>/dev/null), stdout+stderr (all, like 2>&1)
Fds 1 and 2 are pointed at "out" or /dev/null for each call, so print, logging and child processes land where they would
in a separate `hermes` process. The script opened both FIFOs read-write before starting this, so no open here blocks.
"""
import os
import sys

MODES = ("quiet", "out", "all")


def _requests(fd):
    """Yield (mode, args) from the request FIFO until EOF or "quit"."""
    buf = b""
    tokens = []
    while True:
        while b"\0" not in buf:
            chunk = os.read(fd, 65536)
            if not chunk:
                return
            buf += chunk
        *parts, buf = buf.split(b"\0")
        tokens.extend(os.fsdecode(p) for p in parts)
        while len(tokens) >= 2:
            mode, n = tokens[0], tokens[1]
            if mode == "quit":
                return
            if not n.isdigit() or mode not in MODES:
                raise ValueError("bad request")
            n = int(n)
            if len(tokens) < 2 + n:
                break
            args = tokens[2:2 + n]
            del tokens[:2 + n]
            yield mode, args


def _exit_code(code):
    """What a Python process exits with for SystemExit(code); a non-int code is printed to stderr first, as Python does."""
    if code is None:
        return 0
    if isinstance(code, int):
        return code & 0xFF
    try:
        print(code, file=sys.stderr)
    except Exception:
        pass
    return 1


def serve(work_dir, main, argv0):
    """Run each request through main(); returns when the script says quit, closes the FIFO, or an unexpected error happened."""
    import traceback
    env0 = dict(os.environ)
    req = os.open(os.path.join(work_dir, "req"), os.O_RDONLY)
    resp = os.open(os.path.join(work_dir, "resp"), os.O_WRONLY)
    out_path = os.path.join(work_dir, "out")
    null = os.open(os.devnull, os.O_WRONLY)
    os.write(resp, b"ready\n")
    for mode, args in _requests(req):
        os.environ.clear()
        os.environ.update(env0)
        sys.argv = [argv0, *args]
        out = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        bye = False
        try:
            sys.stdout.flush()
            sys.stderr.flush()
            os.dup2(out if mode in ("out", "all") else null, 1)
            os.dup2(out if mode == "all" else null, 2)
            try:
                rc = _exit_code(main())
            except SystemExit as exc:
                rc = _exit_code(exc.code)
            except BaseException:   # what would end a `hermes` process with a traceback; this process may be left in a bad state
                traceback.print_exc()
                rc, bye = 1, True
        finally:
            for stream in (sys.stdout, sys.stderr):
                try:
                    stream.flush()
                except Exception:
                    pass
            os.dup2(null, 1)
            os.dup2(null, 2)
            os.close(out)
        os.write(resp, (f"rc {rc} bye\n" if bye else f"rc {rc}\n").encode())
        if bye:
            return


def _cached(build):
    """The command tree is the same for every call: build it once."""
    box = []

    def cached():
        if not box:
            box.append(build())
        return box[0]
    return cached


def run(work_dir):
    import threading
    import hermes_cli.main as hm
    if hasattr(hm, "_build_cli_parser"):
        hm._build_cli_parser = _cached(hm._build_cli_parser)
    try:
        # The launcher runs a `hermes` command with sys.argv[0] == "-c" (python3 -I -c ...).
        serve(work_dir, hm.main, "-c")
    finally:
        # A thread a call left behind must not keep this process alive after the script is done with it.
        t = threading.Timer(10, os._exit, args=(0,))
        t.daemon = True
        t.start()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isdir(sys.argv[1]):
        sys.exit("usage: hermes --run-module aibridge_config_batch DIR")
    run(sys.argv[1])
