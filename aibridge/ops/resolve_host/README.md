# DaVinci Resolve behind an MCP, on a GPU host

Purpose: for whoever runs the Resolve MCP on a GPU host; what is in this folder, how to test it and what goes wrong.

**What runs on the GPU host** lives in `gpu-host/resolve_mcp/` (`resolve_session.py`, `resolve_mcp_wrapper.sh`, `mcp_filter.py`), reached
through `gpu-host/mcp_dispatch.sh` and run by the `resolve-mcp` service account from a read-only copy. Setup, deploy and the end-to-end
test order: `gpu-host/resolve_mcp/README.md`. There Resolve is a GPU gate task: it starts on the first Resolve tool call under a gate
lease and closes when the gate asks and nothing is running. Offline test: `gpu-host/resolve_mcp/resolve_session_selftest.py`.

**What is in this folder:**

- `resolve_xvfb_stdio.py`: the earlier eager launcher, which starts Resolve when a client connects. It is not part of the chain above. It
  is for the external wrapper of the resolve-linux project (not in this repository), which the dispatcher uses when
  `RESOLVE_MCP_WRAPPER` points at it (see the comment in `gpu-host/mcp_dispatch.sh`).
- `mcp_filter.py`: identical to the deployed copy in `gpu-host/resolve_mcp/`.
- the `mcp_*.py` regression scripts below.

## Modes

Both launchers run Resolve bound to a private Xvfb (`:99`), in a session that the two Resolve servers (`davinci` = community,
`davinci-native` = vendor) share and count: the first client that needs Resolve starts it (the eager launcher on connect, the deployed
chain on the first tool call), the others reuse it, and the last one out quits Resolve and stops the Xvfb. The deployed chain also closes
it when the gate asks. A Resolve on any other display (a person's own session) is refused and never quit.

- **`-nogui`** (backends `nogui` and `native-nogui`): the default, and the only mode of the wrapper in `gpu-host/resolve_mcp/`.
  `davinci` runs `nogui`, `davinci-native` runs `native-nogui`. There are no pages, so anything that needs the Color page (grabbing a
  still, for example) is not available.
- **GUI** (backends `xvfb` and `native-xvfb`, only with the external wrapper; select them with `RESOLVE_MCP_BACKEND` /
  `RESOLVE_MCP_NATIVE_BACKEND`): Resolve with its GUI on the invisible display.

Why `-nogui` by default: under Xvfb's software GL, opening the Color page fails CUDA-OpenGL interop and Resolve aborts; every later call
returns `None`. Without pages nothing can trigger it.

`mcp_filter.py` sits between the vendor server and the client and hides `run_script_unsafe` (full filesystem, network and subprocess
access as the host's user: a shell behind an MCP-only key). The community server has no caller-supplied code action. Do not remove the
filter unless you accept that exposure.

## Regression tests

On the Resolve host, from this folder, with the path of the wrapper under test:

```
python3 -I mcp_probe.py <path>/resolve_mcp_wrapper.sh nogui          # starts, answers, lists its tools, leaves nothing behind
mkdir -p ~/Videos/zz_mcp                                             # render target: must exist under -nogui
RENDER_TEST_VIDEO=<a short mp4> python3 -I mcp_render_flow.py <path>/resolve_mcp_wrapper.sh nogui   # real render
```

From a stack container through the MCP key, with the clip and the render folder on the host (`RENDER_TEST_OUT` is the host's folder; it
must exist there):
`RENDER_TEST_VIDEO=<host path of a short mp4> RENDER_TEST_OUT=<host home>/Videos/zz_mcp python3 - ssh -o BatchMode=yes resolve-host-mcp davinci < mcp_render_flow.py`.

`mcp_both_test.py` (both servers at once, one leaves, the other still answers, nothing left) and `mcp_filter_test.py` (the filter hides
one vendor tool: `run_script_unsafe` unlisted and refused, `run_script` refuses `os`) run from a stack container, the path Hermes uses.
Also from a stack container, one at a time: `ssh <resolve-host-mcp-alias> davinci` (Resolve) and `ssh <resolve-host-mcp-alias>
effectcraft`, each answering `initialize` and `tools/list`. After each, `pgrep -f '^/opt/resolve/bin/resolve( |$)'` and
`pgrep -f '^Xvfb :99 '` must print nothing.

## Traps

- Resolve renames its main thread to "GUI Thread" once Qt is up, so `pgrep -x resolve` misses it.
- A Resolve left on a dead display makes every new launch exit at once (Qt single instance).
- Under `-nogui` a dialog cannot be shown, so the call that raised it never returns: a render `TargetDir` that does not exist or is
  outside a Media Storage volume ("Render Path Inaccessible"), or `SaveProject` on a project that was never saved. Create the folder
  first and keep render paths under `~/Videos`.
- In GUI mode, opening the Color page aborts Resolve (above). A modal such as "Your GPU memory is full" blocks every API call (they return
  `None` or `success: false`). Look at the display with `ffmpeg -f x11grab -video_size 1920x1080 -i :99 -frames:v 1 shot.png`.
- Never `pkill -f` a pattern that is also in your own ssh command line.
