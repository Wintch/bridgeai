#!/usr/bin/env python3
"""Patch Hermes so the automatic background review does not write skills when it would run on a home model.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: home_model_review.py <path to run_agent.py>

Why (01/12, Gemma 4 E4B as a guest's main model on an 8 GB card): after each session the review ran on that model and rewrote the
`image-requests` skill twice, once with "Always respond in Rioplatense Spanish..." pasted into its title, once with a "Procedure" of
its own. A small model is fine for chat but not for editing the instructions every later turn reads.

The review runs on a home model when its runtime (auxiliary.background_review when it names another model, else the turn's own model)
has a base_url that is a gateways.json "llm" host, or the stack's router (127.0.0.1:ROUTER_PORT): the router only reaches the cloud
with the person's consent, which a review cannot give, and start_hermes.sh sends a local-first stack's review there as "local-only".
A "cloud_direct" stack's router sends every call to the cloud (router.py), so its review is a cloud review and stays as upstream.
Then, by AIBRIDGE_HOME_REVIEW:
  memory (default)  the skill part is dropped; a memory review still runs (saving a fact is short and was not seen to break)
  off               no automatic review at all
  on                as upstream
An explicit /refine is never touched. A cloud model's review is unchanged.

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build
loudly. Re-running on an already-patched file is a no-op.
"""
import sys

MARK = "# aibridge-patch: home_model_review"


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


HELPER = '''def _aibridge_home_review_mode(agent: Any, task_cfg: Optional[dict[str, Any]]) -> Optional[str]:  # aibridge-patch: home_model_review
    """"memory" or "off" when the automatic review would run on a home model (AIBRIDGE_HOME_REVIEW), else None."""
    from urllib.parse import urlsplit
    mode = (os.environ.get("AIBRIDGE_HOME_REVIEW") or "memory").strip().lower()
    if mode not in ("memory", "off"):
        return None
    task = task_cfg if isinstance(task_cfg, dict) else {}
    tp, tm = (str(task.get(k) or "").strip() for k in ("provider", "model"))
    routed = bool(tp and tp != "auto" and tm) and not (tp == (getattr(agent, "provider", "") or "") and tm == (getattr(agent, "model", "") or ""))
    url = str((task.get("base_url") if routed else getattr(agent, "base_url", "")) or "")
    if routed and not url:                               # a review block naming a provider without base_url: Hermes's own resolution
        try:
            from agent.background_review import _resolve_review_runtime
            url = str(_resolve_review_runtime(agent, task).get("base_url") or "")
        except Exception:
            url = ""
    try:
        with open(os.environ.get("GATEWAYS_CONFIG") or "/etc/aibridge/gateways.json") as f:
            conf = json.load(f)
        conf = conf if isinstance(conf, dict) else {}
    except (OSError, ValueError):
        conf = {}

    def where(u):
        try:
            s = urlsplit(u)
            return (s.hostname or "").lower(), s.port or (443 if s.scheme == "https" else 80)
        except ValueError:
            return "", 0
    host, port = where(url)
    if not host:
        return None
    try:
        router_port = int(os.environ.get("ROUTER_PORT") or 8650)
    except ValueError:
        router_port = 8650
    if host in ("127.0.0.1", "localhost", "::1") and port == router_port:
        # the router: home, unless the stack is "cloud_direct" (router.py sends every call, this review too, to the cloud) and not
        # "local_only" (which wins over it there too); its /home/<name>/v1 is always a home model
        direct = conf.get("cloud_direct") is True and conf.get("local_only") is not True
        return None if direct and not urlsplit(url).path.startswith("/home/") else mode
    hosts = conf.get("llm") if isinstance(conf.get("llm"), list) else []
    if any(isinstance(h, dict) and where(str(h.get("url") or "")) == (host, port) for h in hosts):
        return mode
    return None


'''

ANCHOR_HELPER = "def _review_should_defer(agent: Any, task_cfg: Optional[dict[str, Any]]) -> bool:\n"

OLD_GATE = """            enabled, task_cfg = load_background_review_settings()
            if not enabled:
                return
"""
NEW_GATE = OLD_GATE + """            _home = _aibridge_home_review_mode(self, task_cfg)  # aibridge-patch: home_model_review
            if _home == "off" or (_home == "memory" and not review_memory):
                logger.info("background review skipped: it would run on a home model (AIBRIDGE_HOME_REVIEW=%s)", _home)
                return
            if _home == "memory" and review_skills:
                logger.info("background review: skills left out, it would run on a home model")
                review_skills = False
"""


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: home_model_review.py <run_agent.py>")
    path = sys.argv[1]
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        print("home_model_review: already patched")
        return
    src = replace_once(src, ANCHOR_HELPER, HELPER + ANCHOR_HELPER, "module helper before _review_should_defer")
    src = replace_once(src, OLD_GATE, NEW_GATE, "automatic review gate in _spawn_background_review")
    open(path, "w", encoding="utf-8").write(src)
    print("home_model_review: patched")


if __name__ == "__main__":
    main()
