#!/usr/bin/env bash
# Forced command for resolve-host's MCP-only SSH key. On the GPU host it is the `command=` of that key in the authorized_keys of the
# dedicated account resolve-mcp (no sudo, no docker, written by resolve_mcp/setup_resolve_mcp_user.sh):
#   restrict,command="/srv/example/resolve-mcp/gpu-host/mcp_dispatch.sh" <key>
# Picks which stdio MCP server to run from the command the client sent ($SSH_ORIGINAL_COMMAND), and runs nothing else.
#   effectcraft     EffectCraft's headless MCP server, confined to ~/input (read) and ~/output (read and write): it
#                   refuses any path outside them and refuses scripts.
#   davinci-native  the vendor DaVinci Resolve MCP server (ResolveMCP: run_script, get_image, describe_grade, ...). This
#                   script only execs the wrapper; the wrapper's native-nogui backend starts the server behind
#                   resolve_mcp/mcp_filter.py, which hides and refuses run_script_unsafe.
#   anything else   the community DaVinci Resolve MCP server (davinci-resolve-mcp), so the existing
#                   mcp_servers.davinci-resolve entry (which sends the wrapper's path) keeps working unchanged.
# Both Resolve entries share one Resolve session in a private Xvfb. Since the GPU gate, Resolve is a gate task: the
# session is LAZY and LEASED (resolve_mcp/resolve_session.py). Connecting and listing tools starts nothing; the first
# Resolve tool call asks the gate (a refusal is answered as a JSON-RPC error), starts Xvfb and Resolve (-nogui), and
# when the gate asks to close it after idle (or to make room) the last user quits Resolve. The next call starts it again.
# The wrapper is the vendored resolve_mcp/resolve_mcp_wrapper.sh (nogui and native-nogui backends only). To get the old
# eager launcher back, with the GUI backends too, point RESOLVE_MCP_WRAPPER at the resolve-linux wrapper:
#   RESOLVE_MCP_WRAPPER=<path to the resolve-linux checkout>/pipelines/mcp-benchmark/resolve_mcp_wrapper.sh
# The old wrapper takes RESOLVE_MCP_BACKEND / RESOLVE_MCP_NATIVE_BACKEND (xvfb / native-xvfb: Resolve with its GUI);
# the vendored one only knows nogui / native-nogui. Why -nogui: on a virtual display's software GL, opening the Color page
# aborts a GUI Resolve; -nogui has no pages, so nothing can open it.
#
# Layout (resolve_mcp/README.md), every path overridable from the environment:
#   /srv/example/resolve-mcp/gpu-host/            this script + resolve_mcp/ (resolve_mcp/deploy_resolve_mcp.sh code)
#   /srv/example/resolve-mcp/davinci-resolve-mcp/ the community server and its venv (RESOLVE_MCP_COMMUNITY_REPO)
#   /srv/example/resolve-mcp/gate.env             GATE_TOKEN/GATE_PORT/GATE_PORT_RESOLVE[/GATE_URL] for the lease (GATE_HOST_ENV)
#   /usr/bin/effectcraft-cli                       EffectCraft (EFFECTCRAFT_CLI)
# All of it is readable, not writable, by the account: it writes only under its own $HOME (input/, output/, Resolve's per-user
# files, the community server's logs). The default wrapper is found next to this file when it runs in place, else under
# GPU_HOST_DIR (default /srv/example/resolve-mcp/gpu-host).
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
base="${RESOLVE_MCP_BASE:-/srv/example/resolve-mcp}"
gpu_host="${GPU_HOST_DIR:-$base/gpu-host}"
[[ -z "${GPU_HOST_DIR:-}" && -x "$here/resolve_mcp/resolve_mcp_wrapper.sh" ]] && gpu_host="$here"
wrapper="${RESOLVE_MCP_WRAPPER:-$gpu_host/resolve_mcp/resolve_mcp_wrapper.sh}"
# the gate settings of the service account; when it is not readable (an admin running this from a checkout, the bench) the
# session falls back to the checkout's host.env (resolve_session.py)
[[ -z "${GATE_HOST_ENV:-}" && -r "$base/gate.env" ]] && export GATE_HOST_ENV="$base/gate.env"
export RESOLVE_MCP_BASE="$base"
case "${SSH_ORIGINAL_COMMAND:-}" in
  effectcraft)
    mkdir -p "$HOME/input" "$HOME/output"
    exec "${EFFECTCRAFT_CLI:-/usr/bin/effectcraft-cli}" mcp \
      --automation-read-root "$HOME/input" --automation-write-root "$HOME/output" ;;
  davinci-native)
    exec "$wrapper" "${RESOLVE_MCP_NATIVE_BACKEND:-native-nogui}" ;;
  *)
    exec "$wrapper" "${RESOLVE_MCP_BACKEND:-nogui}" ;;
esac
