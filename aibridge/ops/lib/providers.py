"""One place for the model providers bridgeai uses: base URLs, key variables, how to test a key, and the order in
which models are preferred. Used by ops/model_guard.py, ops/key_check.py and ops/bench_models.py (before this module,
each had its own copy, and they had drifted). keys_server.py runs inside the Hermes image and keeps its own table.
"""
import json
import urllib.request

# provider -> label, OpenAI-compatible base URL, env vars holding a key (first = canonical), what breaks without it
PROVIDERS = {
    "nvidia": {"label": "NVIDIA NIM", "base": "https://integrate.api.nvidia.com/v1", "env": ["NVIDIA_API_KEY"],
               "effect": "el modelo principal no responde"},
    "gemini": {"label": "Google Gemini", "base": "https://generativelanguage.googleapis.com/v1beta/openai",
               "env": ["GEMINI_API_KEY", "GOOGLE_API_KEY"], "effect": "falla el respaldo Gemini"},
    "huggingface": {"label": "Hugging Face", "base": "https://router.huggingface.co/v1", "env": ["HF_TOKEN"],
                    "effect": "falla el respaldo Hugging Face"},
    "openrouter": {"label": "OpenRouter", "base": "https://openrouter.ai/api/v1", "env": ["OPENROUTER_API_KEY"],
                   "effect": "falla el respaldo OpenRouter"},
    # one OpenAI-compatible API with a free allowance (rolling 7-day windows, size not published; 60 requests/min
    # and 1,800/hour per account, 429 with Retry-After beyond that). Free models must be switched on in its dashboard, and
    # while they are on, prompts and answers may be kept and read by its staff and used by the serving provider for
    # training; paid routes are not stored. So the key goes only where the person agreed.
    "tokenharbor": {"label": "Token Harbor", "base": "https://tokenharbor.ai/v1", "env": ["TOKENHARBOR_API_KEY"],
                    "effect": "falla el respaldo Token Harbor"},
    "groq": {"label": "Groq (voz a texto)", "base": "https://api.groq.com/openai/v1", "env": ["GROQ_API_KEY"],
             "effect": "no se entienden las notas de voz"},
}

# What each provider does with the prompts it receives: the operator's privacy classes (HERMES_ARCHITECTURE.md item 95).
#   A = states that it does not train on them (Cloudflare Workers AI while AI Gateway logging stays off; a PAID Gemini key)
#   B = states nothing either way. Accepted for private data by the operator for now.
#   C = trains or logs. Never carries a person's conversation: benchmarks with synthetic prompts only, or a stack whose person
#       agreed (the main stack and Token Harbor).
# Privacy cannot be told from the content, so it is decided per provider and per stack, never per message. A provider added to
# PROVIDERS without a class fails ops/provider_privacy_selftest.py: the decision has to be made, not defaulted.
# gemini is C because a free AI Studio key trains outside the EEA/UK/CH (Argentina is not exempt); a paid key would be A.
PRIVACY = {"nvidia": "B", "groq": "B", "huggingface": "B", "gemini": "C", "openrouter": "C", "tokenharbor": "C",
           "cloudflare": "A"}

# openrouter stays C here: the keys page, /model menu and Hermes's own OpenRouter rows send no preference. The router's cloud
# chain (router.py OPENROUTER_PROVIDER) sends data_collection "deny" + zdr on every request, to zero-data-retention endpoints only.

# env var -> provider
ENV_VARS = {v: p for p, d in PROVIDERS.items() for v in d["env"]}

# Model preference for every Hermes instance, best first: the first healthy entry is the primary, the rest are the
# fallback chain in this order. (provider, model, shares a free daily cap that probing would spend)
CATALOG = [
    # nemotron-3-super-120b-a12b answers 404 "Function not found for account" (still in NVIDIA's public list);
    # its successor answered 200 with a tool in 0.8 s, 78 tok/s, no invented tools.
    ("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", False),
    # Second NIM model: model-level fallback for people whose only provider is NVIDIA. Before Gemini because Gemini spends paid
    # tokens. It was openai/gpt-oss-20b until 2026-12-03 (410 Gone since 2026-11-20, gone from NVIDIA's public model list);
    # nemotron-3.5-lightning is small, in that list, and in MENU below (answers with a tool defined).
    ("nvidia", "nvidia/nemotron-3.5-lightning-30b-a3b", False),
    ("gemini", "gemini-3.5-flash-lite", False),
    ("huggingface", "openai/gpt-oss-20b", False),
    ("openrouter", "google/gemma-4-31b-it:free", True),
    ("openrouter", "qwen/qwen3.8-27b:free", True),
    ("openrouter", "nvidia/nemotron-3.5-super-vl:free", True),
]


# Candidates for the /model menu (Telegram picker and dashboard), shown in this order. ops/model_menu.py probes each
# one the way Hermes calls it (one tool defined; an image too for vision=True) and lists only what answers 200, so a
# model that needs credit the person does not have never shows up. (provider, model, vision, slow) -- slow = probe at
# most every 6 h: OpenRouter :free shares one 50 requests/day cap per key, Gemini free tier has tiny daily quotas.
# Hugging Face and paid OpenRouter models are left out: no credit on any key (402). Dropped after the
# first probe: NIM gpt-oss-120b and minimax-m3 (410 gone), llama-3.2-11b/90b-vision (400 as soon as a
# tool is defined, so useless as Hermes's model), gemini-2.5-flash and OpenRouter qwen3.8-27b:free (404).
# nemotron-3-super-120b-a12b (404 "Function not found for account", while NVIDIA's public list still shows it) and
# kimi-k3 dropped; nemotron-3.5-super-vl-120b-a12b (reads images too) and step-5-preview added.
# Probed and benched, left out: meta/muse-glimmer-30b (22 s for a short answer), poolside/laguna-xs-2.1 (503 once a tool is
# defined), glm-5.3-flash (53-63 s). deepseek-v4.1-flash timed out at 90 s that day and stays in case it recovers.
MENU = [
    ("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", True, False),
    ("nvidia", "nvidia/nemotron-3-ultra-550b-a55b", False, False),
    ("nvidia", "nvidia/nemotron-3.5-lightning-30b-a3b", False, False),
    ("nvidia", "z-ai/glm-5.3", False, False),
    ("nvidia", "stepfun-ai/step-5-preview", False, False),
    ("nvidia", "deepseek-ai/deepseek-v4.1-flash", False, False),
    ("nvidia", "google/gemma-4-31b-it", True, False),
    ("nvidia", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning", True, False),
    ("gemini", "gemini-3.8-flash", True, True),
    ("gemini", "gemini-3.5-flash-lite", True, True),
    ("openrouter", "google/gemma-4-31b-it:free", True, True),
    ("openrouter", "nvidia/nemotron-3.5-super-vl:free", True, True),
    # ":free" = only the weekly allowance, never billed (GET /v1/models; the same IDs without it are paid routes)
    ("tokenharbor", "deepseek-v4.1-flash:free", False, True),
    ("tokenharbor", "mimo-v2.6-flash:free", False, True),
]


def base(provider):
    return PROVIDERS[provider]["base"]


def env_var(provider):
    return PROVIDERS[provider]["env"][0]


def key_check_request(provider, key):
    """A cheap request that FAILS with 401/403 (Gemini: 400 API_KEY_INVALID) when the key is bad. NVIDIA's /models is
    public (answers 200 to any key), so NVIDIA gets a 1-token chat on a small model instead (not gpt-oss-20b: 410 Gone, so every
    good key read "unknown" from 2026-11-20 to 2026-12-03)."""
    hdr = {"Authorization": f"Bearer {key}", "User-Agent": "bridgeai-key-check"}
    if provider == "nvidia":
        body = json.dumps({"model": "nvidia/nemotron-3.5-lightning-30b-a3b", "messages": [{"role": "user", "content": "ok"}],
                           "max_tokens": 1}).encode()
        return urllib.request.Request(base("nvidia") + "/chat/completions", data=body,
                                      headers={**hdr, "Content-Type": "application/json"})
    url = {"huggingface": "https://huggingface.co/api/whoami-v2",
           "openrouter": "https://openrouter.ai/api/v1/auth/key"}.get(provider, base(provider) + "/models")
    return urllib.request.Request(url, headers=hdr)
