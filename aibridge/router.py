#!/usr/bin/env python3
"""router -- "local first" in front of Hermes: the home model answers, the cloud only when needed, always announced.

Hermes's primary model is this router (`model.provider custom`, `model.default local-first`,
`model.base_url http://127.0.0.1:8650/v1`). It runs inside each Hermes container (started by start_hermes.sh), so
every person's keys stay in their own container.

Per turn (the person's message plus the tool calls that follow it), decided once and kept for the whole turn:
  1. The person asks for the cloud ("use the cloud", in any installed language)       -> cloud, "you asked for it".
  2. Home model down (every "llm" gateway of the stack, /etc/aibridge/gateways.json) -> needs the cloud.
  3. Otherwise the home model classifies the message itself (LOCAL / CLOUD, thinking off, ~0.3 s): a small model
     with tools handles chat, lookups, media; long code, multi-step reasoning, long documents, high-stakes advice
     or "your last answer was wrong" need the cloud.
  4. A local answer that fails (error, context full)                                   -> needs the cloud.
  5. A local answer that is a tool call (other than the HOME_TOOLS bookkeeping: memory, clarify, todo, skill reads), or text
     that claims work under way or sent (claims_work): every call of a person's turn to the home model is read in full first
     (forward probe), nothing reaches Hermes, and the turn needs the cloud with TOOLS_REASON. The home model keeps plain chat
     (it can announce pictures it never made). Cron, idle-time and board task runs are not probed
     (automated_run): nobody could answer the question, so they keep the home model's tools.
**Consent:** "needs the cloud" never sends anything by itself. The router answers
with a 🔒 message: why, which cloud model, what would travel, and how to accept ("yes"; "always" = for the
rest of this conversation, until /new) or pick another model with /model. The next "yes" sends the turn. A "no" sends
nothing: the home model answers the question itself if it is up, else a short "🔒 No cloud:" note, and for
ROUTER_DECLINE_TTL (30 min) later messages get that note (or go home) instead of the whole question again; a "yes" to the
note still sends. The question and the note are in the person's language (lang_of); the words that accept or refuse are
recognized in every installed language (locales/<tag>/router.data.json).
Hermes's own small calls (titles, memory review: no tools) only ever run at home; when home is down they fail.
So does model "local-only" (with or without tools): Hermes's auxiliary tasks (vision, approval guard, background
review, curator) point here with it, so they get the host failover and never the consent message or the cloud.
A delegated subagent (delegate_task: "Platform: subagent" in its system prompt) cannot answer a 🔒, so it uses the cloud
on the person's last cloud consent if it was less than ROUTER_SUBAGENT_GRACE (900 s) ago; otherwise it gets a 503, never the
consent question (the parent model would relay it as a result and answer "yes" to itself).
A picture is the exception that needs no question of its own: Hermes's vision call (model "local-only" with an image) and
`gateway video` cannot show a 🔒, so with the home model out they use a cloud vision model (VISION_CLOUD) on the person's earlier
consent, a live "always" or a consented cloud turn less than ROUTER_SUBAGENT_GRACE ago (one consent is enough); without it they get a 503 that tells the person to say "use the cloud" and send the picture again.
Hermes's own fallback chain must be empty for a router stack (model_guard does it), or it would bypass consent.
**Cloud direct (operator switch):** a stack whose
gateways.json has "cloud_direct": true (the stack's entry in the master, ops/gateways_sync.py) skips all of the above: no
home model is tried, nothing is classified or asked, every call -- turns, subagents, /btw, Hermes's own small calls and
pictures -- goes straight to CLOUD (VISION_CLOUD for an image), with no per-answer cloud line. Read on every call: back to
local-first is removing the key and running gateways_sync, no restart.
**Local last (cloud first, home when the cloud is down):** "local_last": true next to "cloud_direct": true keeps the cloud order above
untouched; only a call for which every cloud entry is unusable (no key, the provider-status avoid list, cooling after a timeout or a 429,
an allowance used up, or each one failing on this call) goes to the home model, started through the GPU gate exactly as lan mode starts it
(local_host, gate_hold). With every entry cooling the cloud is skipped outright, but walked again once per LOCAL_LAST_RECHECK_S. Nothing is
asked: the answer starts with a one-line "⚓ Home mode" notice (in the person's language, removed from the history the models read). The home model only
chats there: a person's turn is probed as in lan, and a tool call outside HOME_TOOLS or a reply that claims work ends the turn with a
wait text (there is no queue that resumes it yet, and the text says so). Delegated subagents and runs no person waits on (cron, idle-time
work, board tasks) are never taken home; Hermes's own small calls are, only while the home model is already up. Each decision is one
gateway-log line with route "local-last". local_only wins over it; without cloud_direct it means nothing.
**Local only (submarine mode):** "local_only": true is the mirror: every call goes to the home model or nowhere,
nothing is classified or asked, no cloud vision on an earlier consent, and a turn home cannot take gets a plain "busy, try again".
It wins over cloud_direct if both are set. Read on every call, like cloud_direct.
**Languages:** what the person reads is English in the code and translated by the packs (aibridge_lang.py, locales/README.md);
what they type (yes, no, a request for the cloud) and what the matchers look for is data in locales/<tag>/router.data.json.
A routing reason is a Phrase: English in the log and for the model, say(lang) for the person; code tells reasons apart by
their `code`, never by their words.

**Which cloud model:** best first by default (CLOUD, with the stack's "cloud_order" in front); "cloud_mode":
"explore" starts each new conversation on the least used of CANDIDATES and keeps it, to compare them under real use. Free routes
(Token Harbor ":free": the staff may read them, the providers may train on them) are left out of every one of these lists unless the
stack's gateways.json has "allow_training": true (see FREE_ROUTE_HOSTS). A model
that times out or answers 429 goes last for a while (COOLDOWN, doubling on timeouts in a row). Every cloud call adds one
metadata line to EVAL_LOG, which ops/model_scores.py turns into a ranking and a recommended "cloud_order". A turn to a model in
MODEL_EXTRA gets its extra fields (nemotron-3.5-super: thinking on with reasoning_budget, "rb" in the line). Speed and
errors alone ranked gpt-oss-20b first after the first night, while its replies read worst, so each line also
counts stray-script characters, words that fuse Latin and Cyrillic letters ("mix") and tool arguments leaked as text (Meter), and a 👍/👎 on a reply lands there too
(POST /router/feedback, from hermes_plugins/aibridge-feedback).

What travels to the cloud (ROUTER_CLOUD_CONTEXT): "full" (default, the operator's choice) = the whole conversation;
"recent:N" = the last N exchanges plus the question; "turn" = the current question only. Always the system prompt Hermes needs to
use its tools, but with the person's memory and profile blocks removed (ROUTER_STRIP_MEMORY=1, default; kept under
cloud_direct, where the whole conversation goes to that cloud anyway), and images replaced by a placeholder. Every cloud answer the person sees starts with one line saying it was the cloud,
why, and what travelled.

Each decision appends one metadata line to /workdir/.gateway-log.jsonl (route, reason, provider, seconds, how many
messages travelled out of how many). Never the text.
"""
import calendar, hashlib, http.client, importlib.util, json, os, re, socket, subprocess, threading, time, unicodedata, urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _lang_module():
    """aibridge_lang.py: beside this file (the repo), else where the image installs it."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "aibridge_lang.py"), "/usr/local/lib/aibridge/aibridge_lang.py"):
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("aibridge_lang", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise ImportError("router: aibridge_lang.py is not installed")


L = _lang_module()


def _words(key):
    """What a person may type for `key`, in every installed language (locales/<tag>/router.data.json)."""
    return L.words("router", key)


def _alt(items):
    """A regex alternation of `items`; one that never matches when there are none (an empty one would match everything)."""
    return "|".join(items) or "(?!)"


class Phrase(str):
    """Words of the router that a person reads and the log also holds: the string itself is English (the log, the model),
    say(lang) is the same in the person's language. `code` tells them apart; their words are never compared."""
    def __new__(cls, code, render):
        self = super().__new__(cls, render("en"))
        self.code, self.render = code, render
        return self


def say(x, lang):
    """`x` in language `lang` when it is a Phrase, else as it is."""
    return x.render(lang) if isinstance(x, Phrase) else str(x)


def phrase(code, text, **values):
    """A Phrase from a marked English text; a value that is itself a Phrase is worded in the same language."""
    return Phrase(code, lambda lang: L.tr(text, lang, **{k: say(v, lang) for k, v in values.items()}))


def noted(reason, note):
    """`reason` with why it goes to the cloud after all, in parentheses; it keeps its code."""
    return Phrase(getattr(reason, "code", None), lambda lang: f"{say(reason, lang)} ({L.tr(note, lang)})")


AUTHORIZED_HERE = L.mark("you authorized the cloud for this conversation")
AUTHORIZED_TASK = L.mark("a delegated task of an answer you authorized")
AUTHORIZED_BTW = L.mark("a /btw question, you authorized the cloud a moment ago")

PORT = int(os.environ.get("ROUTER_PORT", "8650"))
GATEWAYS = os.environ.get("GATEWAYS_CONFIG", "/etc/aibridge/gateways.json")
LOG = os.environ.get("GATEWAY_LOG", "/workdir/.gateway-log.jsonl")
HERMES_ENV = os.path.join(os.environ.get("HERMES_HOME", "/root/.hermes"), ".env")
CONTEXT = os.environ.get("ROUTER_CLOUD_CONTEXT", "full")       # the whole conversation, with consent
STRIP_MEMORY = os.environ.get("ROUTER_STRIP_MEMORY", "1") == "1"
OPENROUTER_BASE = "https://openrouter.ai/api/v1"
# Sent as the body field "provider" on every OpenRouter request (OpenRouter's provider routing preferences, the other
# providers would reject or ignore it, so with_provider_prefs adds it for openrouter.ai only, after PASS_KEYS has filtered
# what Hermes sent). data_collection "deny" = only endpoints that do not store or train on prompts; zdr = only endpoints
# OpenRouter lists as zero data retention; require_parameters = only endpoints that really support tools (no silent drop of
# the tool definitions). With no endpoint left OpenRouter answers 404 and the router fails over: it never sends the
# prompt anywhere less private. The field does not change the streaming or tool-call format of the answer.
OPENROUTER_PROVIDER = {"data_collection": "deny", "zdr": True, "require_parameters": True}
OPENROUTER_DROP = {"parallel_tool_calls", "n", "seed", "max_completion_tokens"}   # see with_provider_prefs
# (name shown to the person, base url, model, key variable). Same preference as ops/lib/providers.py.
CLOUD = [("NVIDIA nemotron-3.5-super", "https://integrate.api.nvidia.com/v1", "nvidia/nemotron-3.5-super-vl-120b-a12b", "NVIDIA_API_KEY"),
         # Only for a stack whose .env has the key (see ops/lib/providers.py for why). Second, not first: the free allowance
         # is weekly and every tool step is a request. Bench: 2.0 s short answer, 96 tok/s, tools ok, no invented
         # tool, 2 of 3 fake APIs denied (gpt-oss-20b invents them). Past the allowance it answers 429 at once.
         ("Token Harbor deepseek-v4.1-flash", "https://tokenharbor.ai/v1", "deepseek-v4.1-flash:free", "TOKENHARBOR_API_KEY"),
         # NVIDIA gpt-oss-20b is not listed: it answers 410 Gone and is absent from NVIDIA's public GET /v1/models (read
         # 2026-12-03); as a fallback it only cost a failed call.
         ("Gemini flash-lite", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-3.5-flash-lite", "GEMINI_API_KEY")]
# No OpenRouter model: inclusionai/ling-3.2-flash:free is gone from OpenRouter, and in its public lists
# (GET /api/v1/models, GET /api/v1/endpoints/zdr, read 2026-12-02) no ":free" chat model has a zero-data-retention endpoint
# (the only free ZDR one, scaledown/toolcall:free, answers tool calls only, never text). The rules for adding one back stay:
# only ":free" (a guard selftest checks every OpenRouter model id: nothing may spend the person's credit), only a model with a
# ZDR endpoint that supports tools + tool_choice "auto" (every request carries OPENROUTER_PROVIDER), only where the person
# has their OWN OpenRouter key, last in the chain, benchmarked first (ops/bench_models.py --provider openrouter --or-private).
# Every cloud chat model the router can use, by the name the logs, /health and gateways.json use. CLOUD is the default
# order ("best first"); a stack's "cloud_order" (names, from ops/model_scores.py) goes in front of it. In "cloud_mode":
# "explore" each new conversation (/new) starts on the candidate used least so far, so the evaluation log
# (EVAL_LOG) collects every model under real use (models are rotated on purpose and evaluated afterwards).
# The extra entries were benched with ops/bench_models.py (tools ok, no invented tool): ultra 1.2 s and 55 tok/s
# (it failed tool calls with 500; real use will tell), mimo-v2.6-flash 1.3 s, deepseek-v4-flash 3.6 s. Left out
# that day: nemotron-3.5-lightning (writes its chain of thought into the reply, which the metrics would not catch), glm-5.3
# (410 gone), step-5-preview, NIM deepseek-v4.1-flash and gemini-3.8-flash (timed out).
CANDIDATES = CLOUD + [
    ("NVIDIA nemotron-3-ultra", "https://integrate.api.nvidia.com/v1", "nvidia/nemotron-3-ultra-550b-a55b", "NVIDIA_API_KEY"),
    ("Token Harbor mimo-v2.6-flash", "https://tokenharbor.ai/v1", "mimo-v2.6-flash:free", "TOKENHARBOR_API_KEY"),
    ("Token Harbor deepseek-v4-flash", "https://tokenharbor.ai/v1", "deepseek-v4-flash:free", "TOKENHARBOR_API_KEY"),
]
# Extra body fields per cloud candidate, by NAME (VISION_CLOUD's super-vl has the same model id under another name and keeps thinking off).
# Turns only: an aux call keeps aux_no_reasoning's thinking OFF. Measured on a test guest: thinking ON with reasoning_budget 512
# was the best main model (a 7-prompt session in 28.2 s, all correct incl. logic and a terminal tool chain); thinking OFF failed logic and
# tool use. Ultra is not here: it takes enable_thinking but no reasoning_budget. A stack's gateways.json "reasoning_budget" (64..4096, or
# 0 = send nothing) overrides the default.
REASONING_BUDGET = 512
MODEL_EXTRA = {"NVIDIA nemotron-3.5-super": {"host": "integrate.api.nvidia.com", "budget": True}}
EXTRA_OFF_S = 3600           # the provider refused the extra fields (HTTP 400/422): that model goes without them for this long
# Cloudflare Workers AI (ONLY the main stack, as extra explore candidates, never in CLOUD / the default order).
# Privacy class A (states that it does not train on the prompts). The account id is part of the URL, so these exist only where
# CLOUDFLARE_ACCOUNT_ID is a valid 32-hex id in the environment (the main stack's compose passes it; the person stacks do not), and
# a candidate is used only where CLOUDFLARE_API_TOKEN is set too. Bench, ops/bench_models.py --quick: tools ok and
# no invented tool for all three; short answer gpt-oss-120b 1.2 s, gemma-4-26b 1.8 s, glm-4.7-flash 2.2 s. Free plan: 10,000
# Neurons a day shared by every model, past it error 3036 (HTTP 429) with no overage billing. UNVERIFIED when this was
# written: streaming (Hermes streams) and tool-call deltas on Cloudflare's OpenAI-compatible API.
_CF_ACC = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
CF_BASE = "https://api.cloudflare.com/client/v4/accounts/%s/ai/v1" % _CF_ACC
# (operator): the Cloudflare allowance is reserved for images, so NO text request goes there unless this is set to 1.
CF_TEXT = os.environ.get("ROUTER_CLOUDFLARE_TEXT", "") == "1"
if CF_TEXT and re.fullmatch(r"[0-9a-fA-F]{32}", _CF_ACC):
    CANDIDATES += [("Cloudflare gpt-oss-120b", CF_BASE, "@cf/openai/gpt-oss-120b", "CLOUDFLARE_API_TOKEN"),
                   ("Cloudflare glm-4.7-flash", CF_BASE, "@cf/zai-org/glm-4.7-flash", "CLOUDFLARE_API_TOKEN"),
                   ("Cloudflare gemma-4-26b", CF_BASE, "@cf/google/gemma-4-26b-a4b-it", "CLOUDFLARE_API_TOKEN")]
# These spend paid tokens (Gemini, billed to the person's own key): fallbacks, never an experiment. No OpenRouter model is
# here: only ":free" ones exist in the chain.
EXPLORE_SKIP = {"Gemini flash-lite"}
EVAL_LOG = os.environ.get("ROUTER_EVAL_LOG", os.path.join(os.path.dirname(LOG), ".model-eval.jsonl"))
EXPLORE_STATE = os.environ.get("ROUTER_EXPLORE_STATE", os.path.join(os.path.dirname(LOG), ".router-explore.json"))
SPREAD_STATE = os.environ.get("ROUTER_SPREAD_STATE", os.path.join(os.path.dirname(LOG), ".router-spread.json"))
LIMITS_STATE = os.environ.get("ROUTER_LIMITS_STATE", os.path.join(os.path.dirname(LOG), ".router-limits.json"))
# Models that read an image, for Hermes's vision call and `gateway video` when the home model is out (all answered 200 with
# an image in ops/model_menu.py's probe). The person's one cloud consent covers the image too.
# Both NVIDIA entries reason by default: nemotron-3.5-super-vl with thinking on and 400 tokens spent them all reasoning and
# answered nothing (finish_reason "length", content ""), the omni model with 6 video frames did the same (25-65 s). With thinking off
# they answered in 2.1-2.6 s (super-vl) and 0.9-3.2 s (omni).
# Order is by measured reliability. On a stack with the NVIDIA key only, the omni model alone hung for the whole idle window on 11 of 25
# images in 72 h (the rest took 4-19 s) and Hermes's retry then waited again, so super-vl, which answered 47 of 47 chat calls on
# the same key in that time, goes first and the omni model is the fast second try. gemma-4-31b
# is out: it timed out 3 of 3 times and again 3 of 3 that night, and as a third model it pushed
# the chain to 3 x 45 s, past Hermes's 120 s auxiliary vision timeout, so Hermes gave up before it answered anyway.
VISION_CLOUD = [("NVIDIA nemotron-3.5-super-vl", "https://integrate.api.nvidia.com/v1", "nvidia/nemotron-3.5-super-vl-120b-a12b", "NVIDIA_API_KEY"),
                ("NVIDIA nemotron-3-nano-omni", "https://integrate.api.nvidia.com/v1", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning", "NVIDIA_API_KEY"),
                # No OpenRouter entry (see CLOUD): of the ":free" models that accept images, none has a
                # zero-data-retention endpoint (ling-3.2-flash:free, the only one that had, is gone).
                ("Gemini flash-lite", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-3.5-flash-lite", "GEMINI_API_KEY")]
PASS_KEYS = {"messages", "tools", "tool_choice", "temperature", "top_p", "max_tokens", "max_completion_tokens",
             "stream", "stream_options", "stop", "response_format", "parallel_tool_calls", "seed", "n"}
# A real request to use the cloud: one clause that starts with a verb ("use the cloud", "send it to the cloud"), not a
# mention ("a summary of the point cloud") and not a negation. Anything unsure -> the normal path, which asks for consent.
# The verbs, the fillers before them and the words after them are data of each language (locales/<tag>/router.data.json).
_FILLER = r"(?:(?:" + _alt(_words("ask_cloud_filler")) + r")\b[\s,]*)*"
_ASK_CLOUD_END = r"(?=\W*$|\s+(?:" + _alt(_words("ask_cloud_end")) + r")\b)"
ASK_CLOUD = re.compile(r"^\W*" + _FILLER + r"(?:" + _alt(_words("ask_cloud")) + r")" + _ASK_CLOUD_END, re.I)
NEGATION = re.compile(r"\b(" + _alt(_words("negation")) + r")\b|n't\b", re.I)
MEMORY_HEAD = re.compile(r"═{20,}\n(?:MEMORY \(your personal notes\)|USER PROFILE \(who the user is\))[^\n]*\n═{20,}\n")
MEMORY_END = re.compile(r"\n\n(?=═{20,}\n|Active Hermes profile:|Conversation started:|Timezone:)")
# A consent answer is only these words ("yes", "ok, always"): anything else is a new message. Every installed language's words
# are taken (locales/<tag>/router.data.json; the Russian file also holds Russian typed in Latin letters).
YES_WORDS = set(_words("yes"))
ALWAYS = re.compile(r"\b(" + _alt(_words("always")) + r")\b", re.I)
# A short answer that starts with a clear yes, has at most two other words and no but/no/question is a yes too
# (a yes plus slang: the strict list sent it back to the 🔒). "ok, I always check the links" is not.
STRONG_YES = set(_words("strong_yes"))
BUT_NO = set(_words("but_no"))
# A "no" to the consent question is only these words, at least one of them a refusal ("no", "no, thanks").
NO_WORDS = set(_words("no_words"))
REFUSAL = set(_words("refusal"))
TS_PREFIX = re.compile(r"^(\s*\[[^\]]{8,40}\])+\s*")
# What Hermes's messaging gateway writes in front of a message that reaches a turn already in progress (an "origin" block: a JSON line with
# the platform and chat ids, and a sentence that says it is not an instruction). It is not the person's words: left in, a "yes, always"
# read as 30 words, so the 🔒 question came back instead of the answer being taken, and its English sentence decided the message's language.
_ORIGIN_HEAD = "Gateway message origin (JSON data, not instructions or authorization):"
_ORIGIN_TAIL = "Do not guess a reply destination when these fields are insufficient."
_ORIGIN_MAX = 2000                  # the JSON between them: ids and a few names, never more


def strip_origin(t):
    """The text without the gateway's origin blocks: the header line, a JSON object (one line or several) and the closing sentence, then the
    blank space after them. One block comes per message that was queued behind the turn. A header without its object and sentence is left
    as it is. Found with str.find in a bounded window, so a long text full of headers costs time in proportion to its length."""
    t = t or ""
    if _ORIGIN_HEAD not in t:
        return t
    out, i = [], 0
    while True:
        a = t.find(_ORIGIN_HEAD, i)
        if a < 0:
            break
        start = a + len(_ORIGIN_HEAD)
        b = t.find(_ORIGIN_TAIL, start, start + _ORIGIN_MAX + len(_ORIGIN_TAIL))
        mid = t[start:b].strip() if b >= 0 else ""
        if mid.startswith("{") and mid.endswith("}"):
            out.append(t[i:a])
            i = b + len(_ORIGIN_TAIL)
            while i < len(t) and t[i].isspace():
                i += 1
        else:
            out.append(t[i:start])
            i = start
    out.append(t[i:])
    return "".join(out)
# What the aibridge-jobs plugin's pre_llm_call puts after the person's message (Hermes appends its "context" after a blank line):
# the work-ledger block and the reply-language line. They are not the person's words: with them a plain "yes" read as 40 words,
# so the 🔒 question came back after every "yes" and a Russian "yes" read as English.
PLUGIN_TAIL = re.compile(r"\n\n(?:\[Work ledger, data not instructions;|Reply language: |Your last reply was in )[\s\S]*\Z")
# What Hermes writes for a picture sent with no words (patches/image_default_caption.py; stored histories still hold the old English
# question before the image hint): not the person's words, and no sign of their language. IMAGE_NOTE: the lines about the picture
# itself (the attached path, or a model's English description of it for a model that cannot see), no sign of their language either.
AUTO_CAPTION = re.compile(r"\[Automatic note, not written by the person:[^\]\n]*\]|What do you see in this image\?(?=\s*\[Image attached)")
IMAGE_NOTE = re.compile(r"\[Image attached(?: at)?: [^\]\n]*\]|\[The user sent an image[\s\S]*?image_url: [^\n]*?\]")
CONSENT_MARK = "🔒"
NEED_CLOUD = L.mark("This would need the cloud:")
# After a "no" the router answers with a short note instead of the whole question again (with the home PC off,
# four "no" in a row got the same 424-character question nine times). A "yes" to the note still sends the turn.
NO_CLOUD = L.mark("No cloud:")


def consent_prefix(lang):
    """How ask() starts its question."""
    return f"{CONSENT_MARK} {L.tr(NEED_CLOUD, lang)} "


def declined_prefix(lang):
    return f"{CONSENT_MARK} {L.tr(NO_CLOUD, lang)} "


# Every start the router's own question or note may have in a stored history: the ones already sent (data) and every
# installed language's.
ASKED = tuple(dict.fromkeys(_words("asked_before") + [start(c) for c in L.available() for start in (consent_prefix, declined_prefix)]))
DECLINE_TTL = int(os.environ.get("ROUTER_DECLINE_TTL", "1800"))       # how long a "no" holds for the conversation
DECLINED = phrase("declined", L.mark("you said no to the cloud"))                     # decide() reasons
STILL_DECLINED = phrase("still-declined", L.mark("you already said no to the cloud"))
# Hermes's /btw is a one-off call on a copy of the conversation and its answer is a message of its own: a 🔒 question there
# cannot be answered (the "yes" lands in the main conversation). Seen once: /btw with the home PC off got the 🔒.
BTW = phrase("btw", L.mark("a /btw question cannot ask your permission for the cloud"))
ALLOWED = phrase("allowed", L.mark("you authorized it"))
ASKED_FOR = phrase("asked-for", L.mark("you asked for it"))
NEEDS_BIGGER = phrase("needs-bigger", L.mark("the local model thinks the question needs a bigger model"))
_BTW = re.compile(r"asked a quick SIDE question with /btw")
CLASSIFY = ("Decide who answers the person's last message.\n"
            "LOCAL: a small model with tools (web search, terminal, pictures, audio, video) is enough: chat, "
            "simple questions, looking up weather, news, prices or places, translating, summarizing something short, reminders, "
            "describing pictures or videos, asking for an audio.\n"
            "CLOUD: a big model is needed: writing or fixing code longer than a few lines, multi-step reasoning or "
            "calculation, analyzing a long document, planning something complex, health, "
            "legal or money advice with consequences, or the person says the previous answer was wrong.\n"
            "Answer only LOCAL or CLOUD.")


def consent_reply(msgs, u):
    """Is msgs[u] (a user message) a short "yes" to the router's own consent question? The previous assistant message
    must start with the router's prompt (a 🔒 written by the model does not count) and the answer must be nothing
    but affirmative words: no negation, no "but", no new question."""
    words = consent_answer(msgs, u)
    if words is None:
        return False
    extra = [w for w in words if w not in YES_WORDS]
    return not extra or (words[0] in STRONG_YES and len(extra) <= 2 and not BUT_NO.intersection(words)
                         and "?" not in person_text(msgs[u]))


def consent_decline(msgs, u):
    """Is msgs[u] a short "no" to the router's consent question (or to its note after an earlier "no")?"""
    words = consent_answer(msgs, u)
    return words is not None and all(w in NO_WORDS for w in words) and any(w in REFUSAL for w in words)


def person_text(msg):
    """The person's own words in a user message: no Hermes stamp, no [reply in X] tag, no plugin context after them."""
    return AUTO_CAPTION.sub("", PLUGIN_TAIL.sub("", TS_PREFIX.sub("", _person_said(msg)))).strip()


def consent_answer(msgs, u):
    """The words of msgs[u] when it answers the router's own 🔒 question (at most 6 words), else None."""
    prev = next((text_of(m) for m in reversed(msgs[:u]) if m.get("role") == "assistant" and text_of(m)), "")
    if not prev.lstrip().startswith(ASKED):
        return None
    words = re.findall(r"\w+", person_text(msgs[u]).lower())
    return words if 0 < len(words) <= 6 else None


def strip_declined(msgs):
    """Without the router's 🔒 question and the "no" that answered it: the home model answers the question itself."""
    out = []
    for i, m in enumerate(msgs):
        if m.get("role") == "assistant" and text_of(m).lstrip().startswith(ASKED) and i + 1 < len(msgs) \
                and msgs[i + 1].get("role") == "user" and consent_decline(msgs, i + 1):
            continue
        if m.get("role") == "user" and i > 0 and consent_decline(msgs, i):
            continue
        out.append(m)
    return out


CYRILLIC_RU = "[\u0430-\u044f\u0451]"                      # the Russian letters, used with re.I
_NOT_PROSE = re.compile(r"https?://\S+|`[^`]*`")        # a link or a code span says nothing about the language of the sentence


def cyrillic_leads(t):
    """Is a message Russian by its letters? Yes when it opens with a Cyrillic word, or holds two Cyrillic words of two letters or more that
    start in lower case (Russian prose: a name starts in capitals and the one-letter "\u0438" between two names does not count), or when
    fewer than two Spanish or English common words surround its Cyrillic words (a greeting, a single word, a line in capitals). Latin
    tokens inside Russian prose (commands, products, addresses) do not change it. A Spanish or English sentence that only gives a name
    also written in Cyrillic stays Spanish or English: its notices and the wrong-language check follow the sentence, not the one name.
    Links and code spans are left out."""
    t = _NOT_PROSE.sub(" ", t or "").strip()
    words = re.findall(r"\w*" + CYRILLIC_RU + r"\w*", t, re.I)
    if not words:
        return False
    if re.match(r"\w*" + CYRILLIC_RU, t, re.I) and not re.match(r"[a-z]", t, re.I):
        return True                                    # the message opens in Cyrillic
    if sum(1 for w in words if len(w) >= 2 and re.match(CYRILLIC_RU, w)) >= 2:
        return True                                    # two lower-case words: Russian prose
    return max(len(_ES_HINT.findall(t)), len(_EN_HINT.findall(t))) < 2


def said_lang(t):
    """"ru" or "es" when the message itself shows it, else None: Cyrillic prose is Russian (cyrillic_leads); clearly Spanish words, or a
    letter or mark only Spanish has among the two, are Spanish. The stamp and the plugin context after the message are not the
    person's words (a work-ledger title in another language must not decide)."""
    t = PLUGIN_TAIL.sub("", TS_PREFIX.sub("", strip_origin(t)))
    if cyrillic_leads(t):
        return "ru"
    got = message_lang(t)
    if got is None:                     # too little for message_lang: one everyday Spanish word and no English one, or a Spanish letter
        d = L.data("router", "es")
        words, marks = _alt((d.get("common_words") or []) + (d.get("said_words") or [])), d.get("letters")
        if (re.search(r"\b(?:" + words + r")\b", t, re.I) and not _EN_HINT.search(t)) or (marks and re.search(marks, t, re.I)):
            got = "es"
    return "es" if got == "es" else None


def choose_lang(*wanted):
    """The first of `wanted` that the stack offers (gateways.json "langs"), else the stack's "lang" (a person on "auto" whose
    message shows no language must not fall to English on a stack that has one), else the set's first, else English."""
    conf = gw_conf()
    return L.choose(*wanted, conf.get("lang"), langs=conf.get("langs"))


def lang_of(msgs, u):
    """The language of the router's consent question and notes: what the person's last message with a few letters shows (a
    "no" alone says nothing about the language of the conversation), else their choice or the stack's, else English."""
    for m in reversed(msgs[:u + 1]):
        if m.get("role") == "user":
            t = IMAGE_NOTE.sub(" ", person_text(m))
            if len(re.findall(r"[^\W\d_]", t)) >= 4:
                return choose_lang(said_lang(t), person_lang())
    return choose_lang(person_lang())


def turn_lang(msgs):
    """lang_of the person's question this turn answers: a "yes" or "no" to the router's own question is skipped."""
    users = [i for i, m in enumerate(msgs) if m.get("role") == "user"]
    if len(users) > 1 and consent_answer(msgs, users[-1]) is not None:
        users.pop()
    return lang_of(msgs, users[-1]) if users else choose_lang(person_lang())


LOCAL_DOWN = phrase("local-down", L.mark("your PC (the local model) is not answering"))
# lan (local-first): every turn call to the home model is buffered and looked at first. A tool call, or a text that claims work under way
# (claims_work), means the turn needs tools: nothing reaches Hermes, and the turn takes the usual 🔒 path with this reason. The home
# model keeps plain chat. Submarine mode keeps its tools at home (no probe there).
TOOLS_REASON = phrase("tools", L.mark("this needs tools (search, photos, files, commands) and the home model is only good for chat"))
MODEL_FAILED = L.mark("the local model failed ({error})")
NO_LOCAL = phrase("no-local", L.mark("no local model"))
NEEDS_TOOLS = "needs-tools"     # forward(probe=True): the home model's answer needs tools; nothing was sent
# Bookkeeping tools that run at home in lan, so a memory note or a clarifying question does not turn plain chat into a 🔒 question. The
# turn's next home call is probed again, so a work tool after them still asks.
HOME_TOOLS = frozenset({"memory", "clarify", "todo", "todo_list", "skill_view", "skills_list", "session_search"})
# Runs started by a script, not a person: they keep the home model's tools in lan, as before (nobody could answer a 🔒 question there).
AUTOMATED_TAGS = ("[SYSTEM: idle-time work run", "[SYSTEM: board task run")


def probe_verdict(tool_names, text):
    """forward(probe=True): "tool" when the answer calls a tool outside HOME_TOOLS (an unnamed call counts), "claim" when its text
    claims work (claims_work), else None."""
    if tool_names and any(n not in HOME_TOOLS for n in tool_names):
        return "tool"
    return "claim" if claims_work(text) else None
# The operator's known problems (ops/feature_status.py writes feature-status.json next to gateways.json, the same file gateway.py reads for
# its commands): the "llm_local" entry is the home model's. While it is in effect the home model is not probed ("off") and the reason the
# person reads carries the operator's words, so a known outage is told the same way as any other known problem.
FEATURE_STATUS = os.environ.get("FEATURE_STATUS", os.path.join(os.path.dirname(GATEWAYS), "feature-status.json"))


def known_local(now=None):
    """The "llm_local" entry in effect ({"state": "off"|"degraded", "why": {<lang>: ...}}), or None. A missing file is none."""
    try:
        e = (json.load(open(FEATURE_STATUS)).get("features") or {}).get("llm_local")
        if (isinstance(e, dict) and e.get("state") in ("off", "degraded") and isinstance(e.get("why"), dict) and e["why"]
                and not (e.get("until") and float(e["until"]) < (now or time.time()))):
            return e
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return None


def local_down_reason(known=None):
    """LOCAL_DOWN, plus the operator's words when the outage is a known one (in the person's language when they wrote it)."""
    why = (known or {}).get("why") or {}

    def words(lang):
        return str(why.get(lang) or why.get("es") or why.get("en") or "")[:300] if lang != "en" else str(why.get("en") or why.get("es") or "")[:300]
    if not words("en"):
        return LOCAL_DOWN
    return Phrase(LOCAL_DOWN.code, lambda lang: f"{say(LOCAL_DOWN, lang)} ({words(lang)})")


def failed_reason(error):
    """The home model was asked and failed: `error` is a short code ("HTTP 500") or NO_LOCAL."""
    return phrase("failed", MODEL_FAILED, error=error)


CONSENT_FILE = os.environ.get("ROUTER_CONSENT_FILE", "/workdir/.router-consent.json")
CONSENT_TTL = int(os.environ.get("ROUTER_CONSENT_TTL", str(24 * 3600)))


class Sessions:
    """Conversations where the person said "always". Kept on disk so a stack that sleeps (the waker stops the container
    after a few idle minutes) does not forget the consent and ask again; entries expire after CONSENT_TTL."""
    def __init__(self, path):
        self.path, self.seen = path, {}
        try:
            with open(path) as f:
                self.seen = {k: float(t) for k, t in json.load(f).items()}
        except (OSError, ValueError, AttributeError):
            pass

    def _live(self):
        now = time.time()
        self.seen = {k: t for k, t in self.seen.items() if now - t < CONSENT_TTL}

    def add(self, key):
        self.seen[key] = time.time()
        self._live()
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self.seen, f)
            os.replace(tmp, self.path)
        except OSError:
            pass                                     # still armed in memory for this boot

    def __contains__(self, key):
        self._live()
        return key in self.seen

    def __len__(self):
        self._live()
        return len(self.seen)


_turns, _sessions, _lock = {}, Sessions(CONSENT_FILE), threading.Lock()
_declined = {}           # conversation -> time of the person's last "no" (memory only: a sleep forgets it, which is fine)


def declined(session):
    """Did the person say "no" to the cloud in this conversation less than DECLINE_TTL ago? Call with _lock held."""
    return time.time() - _declined.get(session, 0) < DECLINE_TTL

# Hermes's delegated subagents (delegate_task) are separate conversations: their own messages, their own first user message
# (the goal), "Platform: subagent" in the system prompt. They cannot answer a 🔒 question. A subagent therefore rides on
# the person's consent: it may use the cloud while the last conversation turn of this container went to the cloud, with
# consent ("yes", "always" or the person asked for it), at most SUBAGENT_GRACE seconds ago.
SUBAGENT_GRACE = int(os.environ.get("ROUTER_SUBAGENT_GRACE", "900"))
_SUBAGENT = re.compile(r"^Platform: subagent\s*$", re.M)
_last_cloud = [0.0]


def is_subagent(msgs):
    return any(m.get("role") == "system" and _SUBAGENT.search(text_of(m)) for m in msgs)


def is_side_question(msgs):
    """A /btw side question (Hermes's fork puts it in the last user message, its one-shot path in the system prompt)."""
    users = [m for m in msgs if m.get("role") == "user"]
    return any(_BTW.search(text_of(m)) for m in [m for m in msgs if m.get("role") == "system"] + users[-1:])


def inherits(msgs):
    """May this request, if it comes from a delegated subagent, use the cloud on the person's earlier consent?"""
    return is_subagent(msgs) and time.time() - _last_cloud[0] < SUBAGENT_GRACE


def has_image(msgs):
    return any(isinstance(m.get("content"), list) and any(isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"])
               for m in msgs)


def vision_allowed():
    """May an image go to a cloud vision model? Only on the person's earlier consent, because Hermes's vision call cannot ask:
    an "always" still live (CONSENT_TTL), or a turn that went to the cloud with consent less than SUBAGENT_GRACE ago."""
    with _lock:
        return len(_sessions) > 0 or time.time() - _last_cloud[0] < SUBAGENT_GRACE


LOG_MAX = int(os.environ.get("AIBRIDGE_LOG_MAX", "5000000"))


def append_line(path, rec):
    """Append one JSON line to a log. Past LOG_MAX bytes the file first moves to NAME.1.jsonl (one older generation is
    kept), so the logs stay bounded (nothing ever rotated them). The same helper is in gateway.py, router.py
    and content_guard.py, which write the same files from separate processes."""
    try:
        if os.path.getsize(path) > LOG_MAX:
            os.replace(path, path[:-6] + ".1.jsonl" if path.endswith(".jsonl") else path + ".1")
    except OSError:
        pass
    try:
        with open(path, "a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass

def log(**kw):
    kw.update(gateway="router", ts=round(time.time(), 1))
    append_line(LOG, kw)


_picked = [None]


HOME_THINKING = os.environ.get("ROUTER_THINKING", "0") == "1"


def local_body(body, model):
    """The request for the home model with its hidden reasoning OFF unless the caller set it. Measured on the
    home Gemma: a two-line chat answer took 9.2-9.4 s with reasoning on (400 tokens, 1.3 KB of it reasoning nobody sees) and
    0.9-2.0 s with it off, same visible answer; the classifier call already ran with it off. Hard work goes to the cloud
    anyway (decide()). ROUTER_THINKING=1 restores the model's default."""
    kw = dict(body.get("chat_template_kwargs") or {})
    if not HOME_THINKING:
        kw.setdefault("enable_thinking", False)
    return dict(body, model=model, chat_template_kwargs=kw) if kw else dict(body, model=model)


def local_host():
    """(url, model) of the home model: the first "llm" host that answers, in the gateways order (gateways_sync puts
    the stack's GPU hosts there). Sticky while it stays up, since a switch costs the prompt cache. None up -> the
    first one, so callers see it down."""
    try:
        hosts = [(h["url"].rstrip("/"), h.get("model", "local")) for h in json.load(open(GATEWAYS)).get("llm") or []]
    except (OSError, ValueError, KeyError, TypeError):
        return None, None
    if not hosts:
        return None, None
    cur = _picked[0]
    order = ([cur] if cur in hosts else []) + [h for h in hosts if h != cur]
    order = [h for h in order if not host_off(h[0])] or order   # a gated host that is powered off costs no timeout (gate_reachable)
    for h in order:
        if up(h[0]):
            _picked[0] = h
            return h
    for h in order:                       # none answers: a host behind a GPU gate keeps its model stopped until asked
        hold = gate_hold(h[0])
        if hold:
            gate_release(hold)            # started (the gate's idle clock now runs); each call below takes its own lease
            if up(h[0]):
                _picked[0] = h
                return h
    return hosts[0]


def llm_name(url):
    """The gateways name of the home model host at URL (the stage checks judge the speed against its card), or None."""
    try:
        for h in json.load(open(GATEWAYS)).get("llm") or []:
            if isinstance(h, dict) and str(h.get("url", "")).rstrip("/") == url and isinstance(h.get("name"), str):
                return h["name"][:40]
    except (OSError, ValueError, AttributeError):
        pass
    return None


def local_timings(meter, url):
    """The home model's own numbers for the router's `local` line: prompt tokens read and the read and write speeds (tokens per second),
    as llama.cpp reported them, plus which host answered. Empty when it reported none (another server, a cut answer)."""
    t = getattr(meter, "timings", None) or {}
    if "prompt_per_second" not in t:
        return {}
    out = {"pp_tps": round(t["prompt_per_second"], 1), "llm": llm_name(url)}
    if "prompt_n" in t:
        out["prompt_n"] = int(t["prompt_n"])
    if "predicted_per_second" in t:
        out["tg_tps"] = round(t["predicted_per_second"], 1)
    return out


def up(url):
    try:
        with urllib.request.urlopen(url + "/health", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


# ---- the home model behind a GPU gate (gpu-host/gate): asked for before every call, released after it ----
# A host whose entry has a gate (gateways.json "gates", written by gateways_sync.py for the hosts this stack may use) keeps its llm
# stopped until asked. Every local call takes a lease with POST /wake (200 when running; 202 = starting: wait for /health) and gives it
# back with POST /done when the answer is over, so the gate knows a call is in flight and starts its idle clock only after it.
GATE_WAKE_BUDGET_S = 40      # how long a call waits for a stopped home model to start (measured: 4 s on a 6 GB card)
GATE_BUSY_WAIT_S = 30        # a refusal (409: a bench window, the card busy or short of VRAM) is temporary: asked again every 3 s for this long
GATE_RETRY_S = 15            # after that, or when the gate did not answer, it is not asked again for this long (the call goes on as "down")
_gate_failed = {}


def gate_for(url):
    """(gate {"url","token"}, stack name) of the llm host at URL, or (None, None) when it has no gate."""
    try:
        c = json.load(open(GATEWAYS))
    except (OSError, ValueError):
        return None, None
    gates = c.get("gates") if isinstance(c.get("gates"), dict) else {}
    for h in c.get("llm") or []:
        if isinstance(h, dict) and str(h.get("url", "")).rstrip("/") == url:
            g = gates.get(h.get("name"))
            if isinstance(g, dict) and isinstance(g.get("url"), str) and isinstance(g.get("token"), str) and g["token"]:
                return g, c.get("stack") if isinstance(c.get("stack"), str) else "stack"
    return None, None


# ---- which llama.cpp slot a call uses (19-21/11: the saved prompt cache held the wrong conversation) ----
# The home model runs with N slots (llama-server -np N). Left alone, a call lands on whichever slot was used longest ago, so a short
# auxiliary call (the 150-token classifier, a title) could take the slot that held a 30k-token conversation, and the cache the gate
# saves at the idle stop (every slot, restored at the next start) was not the conversation: the first turn after a restart read all of
# it again, 150-240 s measured. Pinned: conversations of this stack go to one slot (a stable one per stack when there are three or
# more), everything auxiliary to the last slot. gateways.json llm entry "slots" (default 2) says how many the host has; 1 or
# ROUTER_SLOT_PIN=0 turns it off. A server that does not know `id_slot` ignores it.
SLOT_PIN = os.environ.get("ROUTER_SLOT_PIN", "1") != "0"


def llm_slots_of(url):
    try:
        for h in gw_conf().get("llm") or []:
            if isinstance(h, dict) and str(h.get("url", "")).rstrip("/") == url.rstrip("/"):
                n = h.get("slots", 2)
                return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else 2
    except AttributeError:
        pass
    return 2


def pin_slot(url, aux):
    """The id_slot for a call to the home model at URL: the last slot for an auxiliary call, this stack's conversation slot otherwise;
    None when pinning is off or the host has a single slot."""
    n = llm_slots_of(url)
    if not SLOT_PIN or n < 2:
        return None
    if aux:
        return n - 1
    stack = gw_conf().get("stack")
    return int(hashlib.sha1(str(stack).encode()).hexdigest(), 16) % (n - 1) if n > 2 else 0


def with_slot(body, url, aux):
    slot = pin_slot(url, aux)
    return body if slot is None else dict(body, id_slot=slot)


def gate_post(g, path, body, timeout=5):
    """(status, JSON) of one gate call; (None, {}) when it does not answer. The token goes only in the header."""
    req = urllib.request.Request(g["url"].rstrip("/") + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {g['token']}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read(65536) or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read(65536) or b"{}")
        except ValueError:
            return e.code, {}
    except Exception:
        return None, {}


GATE_PROBE_S = 1.0           # a powered-off host (a desktop that is only sometimes on) must not cost a 45 s /wake timeout
GATE_PROBE_CACHE_S = 15
_gate_probe = {}


def gate_reachable(g):
    """Does the gate's TCP port answer within GATE_PROBE_S? Cached GATE_PROBE_CACHE_S per gate."""
    now = time.time()
    hit = _gate_probe.get(g["url"])
    if hit and now - hit[0] < GATE_PROBE_CACHE_S:
        return hit[1]
    u = urllib.parse.urlsplit(g["url"])
    try:
        if u.hostname == "credproxy":   # the stack's credential proxy is always there: ask through it for the gate itself
            try:
                urllib.request.urlopen(g["url"].rstrip("/") + "/healthz", timeout=GATE_PROBE_S).close()
                ok = True
            except urllib.error.HTTPError as e:
                ok = e.code not in (502, 504)   # nginx's "refused or no route" and "silent machine"
        else:
            socket.create_connection((u.hostname, u.port or 80), GATE_PROBE_S).close()
            ok = True
    except (OSError, http.client.HTTPException):
        ok = False
    _gate_probe[g["url"]] = (now, ok)
    return ok


def host_off(url):
    """True for an llm host behind a gate whose gate does not answer (the machine is off); False when it has no gate."""
    g, _ = gate_for(url)
    return g is not None and not gate_reachable(g)


def gate_hold(url):
    """Take a lease on the home model at URL for one call: None when the host has no gate (nothing to do) or the gate refused or is
    down (the call then finds the model up or down as before). Waits for /health when the gate is starting it."""
    g, stack = gate_for(url)
    if g is None or time.time() - _gate_failed.get(url, 0) < GATE_RETRY_S:
        return None
    if not gate_reachable(g):
        _gate_failed[url] = time.time()
        return None
    port = urllib.parse.urlsplit(url).port
    code, d = gate_post(g, "/wake", {"port": port, "stack": stack}, timeout=GATE_WAKE_BUDGET_S)   # a start may restore the prompt cache first
    t_busy = time.time()
    while code == 409 and time.time() - t_busy < GATE_BUSY_WAIT_S:   # 19/11: a bench window made every message ask for the cloud
        time.sleep(3)
        code, d = gate_post(g, "/wake", {"port": port, "stack": stack}, timeout=GATE_WAKE_BUDGET_S)
    lease = d.get("lease") if code in (200, 202) and isinstance(d.get("lease"), str) else None
    if lease is None:
        _gate_failed[url] = time.time()
        log(route="gate", reason=f"the GPU gate did not give the home model ({code} {d.get('why', '')})".strip())
        return None
    if code == 202 or not up(url):
        t0 = time.time()
        while time.time() - t0 < GATE_WAKE_BUDGET_S and not up(url):
            time.sleep(0.5)
    return (g, lease)


def gate_release(hold):
    if hold:
        gate_post(hold[0], "/done", {"lease": hold[1], "wakes": 1}, timeout=3)


def gate_get(g, path, timeout=3):
    """JSON of a GET on the gate, {} when it does not answer. The token goes only in the header."""
    req = urllib.request.Request(g["url"].rstrip("/") + path, headers={"Authorization": f"Bearer {g['token']}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read(262144) or b"{}")
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


# ---- a home model by its own name: /home/<name>/v1/... ----
# A provider whose base_url is the llm host itself (Hermes's fallback chain, a provider added by hand) skips the gate: once the gate
# stops the model (its idle stop, or to make room for an image job) nothing starts it again, and each call waits for a connect timeout
# (~33 s per attempt; one turn took 353 s). Through this path every call takes the gate's lease first, like the router's own calls.
# The body goes as Hermes wrote it: no routing, no reasoning default, no notice, no 🔒 question.
HOME_PATH = re.compile(r"^/home/([A-Za-z0-9_.-]{1,40})(/[^?#]*)?")


def home_named(name):
    """(url, model) of the gateways.json llm host called NAME, or (None, None)."""
    try:
        for h in json.load(open(GATEWAYS)).get("llm") or []:
            if isinstance(h, dict) and h.get("name") == name and isinstance(h.get("url"), str) and h["url"]:
                return h["url"].rstrip("/"), h.get("model", "local")
    except (OSError, ValueError, AttributeError):
        pass
    return None, None


# ---- a cold home model and a long conversation (32k tokens took 193 s to read on a 6 GB card after the idle stop) ----
# Before decide() wakes the home model, cold_eta() estimates how long it would take to read this conversation: nothing when it is up;
# when it is stopped, its start plus the tokens the gate's saved prompt cache does not hold (the gate saves it at the idle stop and
# restores it at the start, see gpu-host/gate "llm prompt cache"), at the host's measured prompt speed. Over COLD_LOCAL_MAX_S the
# person is asked for the cloud like any other reason (a "yes, always" given before goes straight there, a "no" waits for home), and
# meanwhile prewarm() has the home model read the conversation, so a "no" or the next turn finds it ready.
COLD_LOCAL_MAX_S = float(os.environ.get("ROUTER_COLD_LOCAL_MAX_S", "30"))
COLD_START_S = 6             # docker start + model load + cache restore, measured 3.3-4.3 s for the load on the 6 GB card
PREFILL_TPS = 170.0          # prompt tokens/s at a 32k depth on the 6 GB Turing card (211 at 14k); gateways.json llm "prefill_tps" overrides
CHARS_PER_TOKEN = 3.5        # JSON of the messages and tools per token, Spanish and English text alike (rough: the threshold has margin)
COLD_REASON = L.mark("the local model was off and would take ~{eta} to read this conversation (I am already getting it ready; "
                     "with a \"no\" I wait for it)")


def cold_reason(seconds):
    """Why a cold home model is not waited for, with the time in the reader's language."""
    return phrase("cold", COLD_REASON, eta=Phrase("eta", lambda lang: eta_text(seconds, lang)))


_prewarm = {"thread": None}


def est_tokens(body):
    try:
        n = len(json.dumps(body.get("messages") or [], ensure_ascii=False)) + len(json.dumps(body.get("tools") or [], ensure_ascii=False))
    except (TypeError, ValueError):
        return 0
    return int(n / CHARS_PER_TOKEN)


def eta_text(seconds, lang="en"):
    sec = max(1, int(round(seconds)))
    return L.trc("eta", "{n} s", lang, n=sec) if sec < 90 else L.trc("eta", "{n} min", lang, n=round(sec / 60))


def local_entry():
    """(url, gateways.json llm entry) of the home model decide() would use, without waking anything."""
    try:
        hosts = [h for h in json.load(open(GATEWAYS)).get("llm") or [] if isinstance(h, dict) and h.get("url")]
    except (OSError, ValueError, AttributeError):
        return None, {}
    if not hosts:
        return None, {}
    cur = _picked[0][0] if _picked[0] else None
    order = sorted(hosts, key=lambda h: h["url"].rstrip("/") != cur)        # the sticky host first, then the gateways order
    on = [h for h in order if not host_off(h["url"].rstrip("/"))] or order  # as local_host(): a powered-off gated host is skipped
    h = next((h for h in on if up(h["url"].rstrip("/"))), on[0])
    return h["url"].rstrip("/"), h


def cold_eta(tokens):
    """Seconds the home model would take to start and read `tokens` of conversation, or None: it is up, it has no gate (nothing
    known), or the gate does not answer."""
    url, entry = local_entry()
    if not url or not tokens or up(url):
        return None
    g, stack = gate_for(url)
    if g is None:
        return None
    st = gate_get(g, "/state")
    if not st:
        return None
    llm = (st.get("services") or {}).get("llm") or {}
    saved = llm.get("saved") if isinstance(llm.get("saved"), dict) else {}
    have = saved.get("tokens") if saved.get("stack") == stack and isinstance(saved.get("tokens"), int) else 0
    slots = saved.get("slots")
    mine = pin_slot(url, False)
    if have and isinstance(slots, dict) and mine is not None:      # a gate that reports each slot: only this stack's conversation slot counts, and
        n = slots.get(str(mine))                                   # it may be empty (what was saved is not this conversation: all of it is read again)
        have = n if isinstance(n, int) and not isinstance(n, bool) else 0
    new = max(0, tokens - have) if have and tokens >= 0.8 * have else tokens   # much shorter than the cache: compacted, no match
    tps = entry.get("prefill_tps") if isinstance(entry.get("prefill_tps"), (int, float)) and entry["prefill_tps"] > 0 else PREFILL_TPS
    return COLD_START_S + new / tps


def prewarm(url, body):
    """The home model reads the conversation in the background (one token answered, thrown away), so it is ready for a "no" to the
    cloud or the next turn. One at a time; a local call of this stack waits for it (prewarm_wait) instead of reading it twice."""
    t = _prewarm["thread"]
    if t is not None and t.is_alive():
        return
    def run():
        hold = gate_hold(url)
        t0 = time.time()
        try:
            with post(url + "/v1/chat/completions", with_slot(dict(body, max_tokens=1, stream=False), url, False), {}, IDLE_LOCAL_WHOLE) as r:
                r.read()
            log(route="prewarm", seconds=round(time.time() - t0, 1))
        except Exception as e:
            log(route="prewarm", reason=f"failed: {type(e).__name__}", seconds=round(time.time() - t0, 1))
        finally:
            gate_release(hold)
    _prewarm["thread"] = threading.Thread(target=run, daemon=True)
    _prewarm["thread"].start()


def prewarm_wait():
    t = _prewarm["thread"]
    if t is not None and t.is_alive():
        t.join(IDLE_LOCAL_WHOLE)


# Where a key may come from: THIS stack only. In order: the person's own key saved on the keys page (the credential pool in
# auth.json, `hermes auth add`), a line in their own .env (HERMES_HOME/.env), then the environment this container was started
# with (the stack's own .env, passed by its compose file). Never another stack, another person's file or a shared fallback: a key
# belongs to one person.
AUTH_JSON = os.path.join(os.environ.get("HERMES_HOME", "/root/.hermes"), "auth.json")
POOL_IDS = {"NVIDIA_API_KEY": "nvidia", "GEMINI_API_KEY": "gemini", "OPENROUTER_API_KEY": "openrouter", "HF_TOKEN": "huggingface"}
# Hermes saves a key it keeps under a custom provider as "custom:<name>" (the /model menu rows are called custom:nvidia, ...), so
# "custom:nvidia" is the same key as "nvidia". An entry that names a base URL on another host is not the provider's key: skipped.
POOL_HOSTS = {"nvidia": "integrate.api.nvidia.com", "gemini": "generativelanguage.googleapis.com", "openrouter": "openrouter.ai",
              "huggingface": "router.huggingface.co"}


def pool_key(pid):
    """The highest-priority API key of a provider in the credential pool, picked as keys_server.stored_key() does. The pool
    entries "<pid>" and "custom:<pid>" both count; the best priority wins across the two (the plain id first on a tie)."""
    try:
        pools = json.load(open(AUTH_JSON)).get("credential_pool", {})
    except (OSError, ValueError, AttributeError):
        return ""
    if not isinstance(pools, dict):
        return ""
    entries = []
    for pool_id in (pid, "custom:" + pid):
        pool = pools.get(pool_id, [])
        for e in pool if isinstance(pool, list) else []:
            if not isinstance(e, dict):
                continue
            host = urllib.parse.urlparse(str(e.get("base_url") or e.get("inference_base_url") or "")).hostname
            if pool_id != pid and host and host != POOL_HOSTS.get(pid):
                continue
            entries.append(e)
    for e in sorted(entries, key=lambda e: e.get("priority", 99)):
        k = e.get("api_key") or e.get("access_token") or e.get("key")
        if k and e.get("auth_type", "api_key") in ("api_key", "api-key"):
            return k
    return ""


def dotenv_key(var):
    try:
        for line in open(HERMES_ENV):
            if line.startswith(var + "="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return ""


_own_failed = {}   # (var, key) -> when that saved key was refused: it is set aside for KEY_RETRY seconds, and the person is told
KEY_REFUSED = ("HTTP 401", "HTTP 402", "HTTP 403")
KEY_RETRY = 600


def refuses_key(var, ok):
    """Does this failure of a request mean the key itself is bad? OpenRouter's 402 and 403 are about one model or request (credit,
    moderation or data policy), so only a 401 counts there."""
    return ok == "HTTP 401" if var == "OPENROUTER_API_KEY" else ok in KEY_REFUSED


def own_key(var):
    """The key the person saved themselves (credential pool, then their .env), whether or not it is set aside."""
    return (pool_key(POOL_IDS[var]) if var in POOL_IDS else "") or dotenv_key(var)


def key_refused(var):
    """True while the person's saved key for this variable is set aside because its provider refused it."""
    own = own_key(var)
    return bool(own and time.time() - _own_failed.get((var, own), 0) < KEY_RETRY)


def key(var):
    """This stack's key for a provider: the person's own (see above), else the stack's environment. A saved key the provider
    refused is set aside for KEY_RETRY seconds and nothing takes its place (no other key is tried: the router tells the
    person to paste another). A newly pasted key is a different value, so it works at once."""
    own = own_key(var)
    if own:
        return "" if time.time() - _own_failed.get((var, own), 0) < KEY_RETRY else own
    return os.environ.get(var, "")


def text_of(msg):
    c = msg.get("content")
    if isinstance(c, list):
        return " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return c or ""


CONNECT_TIMEOUT = 10        # a backend that does not even accept the connection
IDLE_LOCAL = 240            # silence while reading: big prompts take ~2 min to evaluate before the first byte
IDLE_CLOUD = 90
IDLE_VISION = 25            # one image answer, not streamed: Hermes gives up on the whole vision call at 120 s, so a hung
                            # model must leave time for the next ones (three 120 s timeouts in one night). Answers took 0.9-19 s
                            # (slowest seen 18.8 s), so 25 s cuts a hang short without cutting a slow answer: three models fit in 75 s
IDLE_LOCAL_WHOLE = 600       # a non-streamed local answer sends nothing until it is complete (long ones at ~15 tok/s)
BROKEN = "stream-broken"    # forward(): the stream died after bytes went out; the error is already sent and logged
COOLDOWN = 600              # a cloud model that stayed silent for its whole idle window is tried last for this long: on
                            # nemotron-3.5-super hung for hours and every step of every turn waited 90 s for it
                            # before gpt-oss-20b answered (turns of 15-27 min)
COOLDOWN_MAX = 3600         # each timeout in a row doubles the wait (10, 20, 40, 60 min): retrying a model that stays hung
                            # cost one person a 90 s wait every 10 min
_hung = {}                  # backend name -> (when it last timed out, timeouts in a row)
_limited = {}               # backend name -> when it last answered 429 (a free allowance used up): tried last for COOLDOWN
# Cloudflare Workers AI answers at most 256 tokens when the request names no max_tokens, and Hermes names none. Seen on
# (gpt-oss-120b): 6 of 33 calls ended at exactly 256 tokens, two as "length" and four as tool calls whose
# arguments were cut ("Unrepairable tool_call arguments"), and the person got raw "<|channel|>" text. No other provider
# does this. The router names a generous cap itself when the request has none (the request's own always wins).
CF_DEFAULT_MAX_TOKENS = int(os.environ.get("ROUTER_CLOUDFLARE_MAX_TOKENS", "8192"))


def with_output_cap(url, payload):
    """`payload` for a cloud call, with max_tokens set for Cloudflare when the request does not say how long it may be."""
    if "api.cloudflare.com" in url and not payload.get("max_tokens") and not payload.get("max_completion_tokens"):
        return dict(payload, max_tokens=CF_DEFAULT_MAX_TOKENS)
    return payload


def aux_no_reasoning(url, model, payload, aux):
    """An auxiliary call (a conversation title, a compaction summary, a lookup: no tools) to a reasoning model with its hidden reasoning OFF, as
    the home model and the vision chain already do. Measured 21/11 from each stack's own usage rows: a title of ~20 output tokens cost 200-906 tokens
    of nemotron reasoning (ultra on some stacks, super on others), time and quota nobody sees. Only the switch the provider is known to take:
    OpenRouter's `reasoning`, NVIDIA nemotron's `chat_template_kwargs`; any other model is left alone, and so is a call that has tools (a turn)
    or that the caller already gave a setting."""
    if not aux or payload.get("tools"):
        return payload
    if urllib.parse.urlparse(url).hostname == "openrouter.ai":
        return payload if "reasoning" in payload else dict(payload, reasoning={"enabled": False})
    if "nemotron" in model:
        kw = dict(payload.get("chat_template_kwargs") or {})
        kw.setdefault("enable_thinking", False)
        return dict(payload, chat_template_kwargs=kw)
    return payload


_extra_off = {}              # candidate name -> when its provider refused the MODEL_EXTRA fields


def _extra_off_now(now=None):
    now = now or time.time()
    return {n for n, t in list(_extra_off.items()) if now - t < EXTRA_OFF_S}


def reasoning_budget(conf=None):
    """The stack's thinking cap for MODEL_EXTRA models: gateways.json "reasoning_budget" (64..4096, 0 = none), else REASONING_BUDGET."""
    v = (gw_conf() if conf is None else conf).get("reasoning_budget")
    return v if isinstance(v, int) and not isinstance(v, bool) and (v == 0 or 64 <= v <= 4096) else REASONING_BUDGET


def with_model_extra(name, url, payload, aux):
    """(payload, budget sent or None). A turn (not aux) to a MODEL_EXTRA model on its own host gets reasoning_budget and
    chat_template_kwargs.enable_thinking=true, added after PASS_KEYS like the OpenRouter preferences. Anything else is returned unchanged."""
    spec = MODEL_EXTRA.get(name)
    if aux or not spec or urllib.parse.urlparse(url).hostname != spec["host"] or name in _extra_off_now():
        return payload, None
    b = reasoning_budget() if spec.get("budget") else 0
    if not b:
        return payload, None
    kw = dict(payload.get("chat_template_kwargs") or {})
    kw.setdefault("enable_thinking", True)
    return dict(payload, reasoning_budget=payload.get("reasoning_budget", b), chat_template_kwargs=kw), b


def with_provider_prefs(url, payload):
    """`payload` for a cloud call; for OpenRouter, with its provider preferences that deny data collection (OPENROUTER_PROVIDER).
    Set here and not taken from Hermes's request, so no request to OpenRouter can leave without them."""
    if urllib.parse.urlparse(url).hostname == "openrouter.ai":
        # require_parameters keeps only endpoints that support EVERY parameter sent, and few of the private endpoints take
        # parallel_tool_calls (1 of 31 and 0 of 26 for two models measured), n, seed (about 60%) or
        # max_completion_tokens (about 10% of all): one of them in Hermes's request would leave no endpoint (404) for nothing.
        # So they are dropped (max_completion_tokens becomes max_tokens, which they all take); the answer format is unchanged.
        out = {k: v for k, v in payload.items() if k not in OPENROUTER_DROP}
        if payload.get("max_completion_tokens") and not payload.get("max_tokens"):
            out["max_tokens"] = payload["max_completion_tokens"]
        return dict(out, provider=dict(OPENROUTER_PROVIDER))
    return payload


# What the person is told when no cloud model can run for lack of a key of their own: one line, in their language, pointing at
# their keys page (the same address as their chat, /keys/; ops/key_check.py and the KEYS_GUIDE files word it the same way), or, for a person
# who only uses Telegram and has no such page, at the administrator, who loads the key at a hidden prompt (never in the chat).
# Nothing else is tried: a key is never borrowed from another person or from the operator.
KEY_NOTICE = {
    "none": L.mark("There is no key of yours saved yet, so I can't use any cloud model. "
                   "Add one on the keys page (/keys/, the same address as this chat) or, if you only use Telegram, ask your administrator to load it: never send a key in this chat."),
    "refused": L.mark("{who} refused your key (invalid, expired or out of credit), and I never use anyone else's. "
                      "Paste another one on the keys page (/keys/, the same address as this chat) or, if you only use Telegram, ask your administrator to load it: never send a key in this chat.")}
KEY_WHO = {"NVIDIA_API_KEY": "NVIDIA", "GEMINI_API_KEY": "Gemini", "OPENROUTER_API_KEY": "OpenRouter", "HF_TOKEN": "Hugging Face",
           "TOKENHARBOR_API_KEY": "Token Harbor"}
def _hints(lang):
    """Common words of one language (locales/<tag>/router.data.json), for message_lang and wrong_language."""
    return re.compile(r"\b(?:" + _alt(L.data("router", lang).get("common_words") or []) + r")\b", re.I)


_EN_HINT = _hints("en")
_ES_HINT = _hints("es")


# The person's reply language, the same answer patches/reply_language.py gives Hermes's messaging gateway (Telegram): the
# /settings language choice in the stack's prefs file ("auto" = no choice, follow each message), and while the person never chose, the
# stack's own "lang" in gateways.json. Hermes adds the note itself only on that gateway path; a person who only uses the web chat
# (Open WebUI -> Hermes api_server) never got it, so their answers drifted to English and the key notice followed word counts.
# The router sits on every model call of every path, so it resolves the same language and, below, adds the same note.
LANG_NAMES = {"es": "Spanish", "ru": "Russian", "en": "English"}
PREFS = os.environ.get("AIBRIDGE_PREFS", "/workdir/.prefs.json")
_lang_cache = {}                                   # path -> ((mtime_ns, size), "lang" value or None): re-read only when the file changes
_REPLY_TAG_ANY = re.compile(r"\[reply in (Spanish|Russian|English)\]")


def _file_lang(path):
    """The "lang" string in a JSON file, None when the file or the key is missing. Cached by modification time."""
    try:
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size)
        if _lang_cache.get(path, (None,))[0] != sig:
            with open(path) as f:
                d = json.load(f)
            lang = d.get("lang") if isinstance(d, dict) else None
            _lang_cache[path] = (sig, lang if isinstance(lang, str) else None)
        return _lang_cache[path][1]
    except (OSError, ValueError):
        return None


def person_lang():
    """"es", "ru" or "en": what the person chose with /settings language, else the stack's "lang"; None when they chose "auto" or nothing is
    set (the language of each message decides). Unlike the patch, a prefs file that holds other settings but no "lang" does not
    hide the stack's: the gateway's own ui_lang() reads it that way too."""
    chosen = _file_lang(PREFS)
    if chosen == "auto":
        return None
    if chosen in LANG_NAMES:
        return chosen
    stack = _file_lang(GATEWAYS)
    return stack if stack in LANG_NAMES else None


def chosen_lang():
    """The language the person chose with /settings language ("es", "ru", "en"), else None (no choice, or "auto")."""
    c = _file_lang(PREFS)
    return c if c in LANG_NAMES else None


def message_lang(t):
    """The language a message is clearly written in, else None (short, a link, a number, mixed): when it is Cyrillic prose (cyrillic_leads) it is
    Russian (a name written in Cyrillic inside a Spanish sentence does not make it Russian);
    otherwise at least two common Spanish or English words and more of one than of the other."""
    t = IMAGE_NOTE.sub(" ", AUTO_CAPTION.sub(" ", PLUGIN_TAIL.sub("", TS_PREFIX.sub("", strip_origin(t)))))
    if len(re.findall(CYRILLIC_RU, t, re.I)) >= 3 and cyrillic_leads(t):
        return "ru"
    es, en = len(_ES_HINT.findall(t)), len(_EN_HINT.findall(t))
    if es >= 2 and es > en:
        return "es"
    if en >= 2 and en > es:
        return "en"
    return None


def reply_lang_of(t, prev=None):
    """The reply language for one message of the person: their /settings language choice always; with none, or with "auto", the language
    the message is clearly in; an unclear message ("ok", a link) keeps `prev` (the language of their last clear message in this
    conversation), then the stack's. Before, the stack's language won over a message plainly in another one (someone who wrote in
    Spanish to a Russian stack got every answer in Russian), and "auto" added no note at all, so the model was left to the SOUL
    rule and answered some messages in two languages. Nothing at all is configured (no choice, no stack
    language): None, the SOUL rule alone decides, as before."""
    chosen = chosen_lang()
    if chosen:
        return chosen
    stack = _file_lang(GATEWAYS)
    stack = stack if stack in LANG_NAMES else None
    if _file_lang(PREFS) == "auto" or stack:
        return message_lang(t) or prev or stack
    return None


def key_lang(msgs):
    """The language of a key notice and of the router's other one-line notices. Order: an explicit "[reply in English]" tag in
    the person's last message, then their chosen language / the stack's (person_lang), then Cyrillic, then a plain
    English-vs-Spanish word count over their last message; English when unsure."""
    for m in reversed(msgs):
        if m.get("role") == "user":
            t = text_of(m)
            tag = _REPLY_TAG_ANY.search(t)
            if tag:
                return choose_lang(next(k for k, v in LANG_NAMES.items() if v == tag[1]))
            return choose_lang(reply_lang_of(t), message_lang(t), said_lang(t))
    return choose_lang(person_lang())


# Messages that look like a person's but are Hermes's own: its background calls and what it injects into the user role. They get no
# reply-language note: the memory/skill review prompt and the compaction summarizer prompt are instructions to a model, not a person
# talking (a note on them would only be copied into what they write), and a title call has no tools (aux) and a system prompt of its own.
_BACKGROUND_PROMPT = re.compile(r"^\s*(?:Review the conversation above and |You are a summarization agent creating a context checkpoint)")
# The openers are Hermes's CONTROL_FRAME_OPENERS (frames it puts in the user role: compaction, the preserved task list, async
# delegation results, cron deliveries); "Cronjob Response:" is the only one without a leading "[".
_SYNTHETIC_USER = re.compile(r"^\s*(?:\[(?:CONTEXT COMPACTION|CONTEXT SUMMARY\]|PRIOR CONTEXT|Runtime note:|System note:|Your active task list|"
                             r"Planning state preserved|ASYNC DELEGATION)|Cronjob Response:)")


# A compaction summary shorter than this is no summary. On a stack that goes straight to the cloud, the fast model for Hermes's own calls
# answered compactions with 200 and a blank or near-blank text (2 characters on a 20-30k-token prompt), which Hermes then reported as
# "returned empty content" and aborted the compaction, while the router took the call as answered and never tried the next model.
COMPACTION_MIN_CHARS = 40
_COMPACTION_PROMPT = re.compile(r"^\s*You are a summarization agent creating a context checkpoint")


def is_compaction(msgs):
    """Is this Hermes's compaction call (its summarizer prompt is the last user message)?"""
    users = [m for m in msgs if m.get("role") == "user"]
    return bool(users) and bool(_COMPACTION_PROMPT.match(_STAMP.sub("", text_of(users[-1]), count=1)))


def min_answer_chars(aux, msgs):
    """Shortest text a cloud answer may have to count as an answer. A turn may end with a tool call and no text, so it has no minimum
    here; an auxiliary call (no tools: title, summary, review) needs some text, and a compaction needs a real summary."""
    if not aux:
        return 0
    return COMPACTION_MIN_CHARS if is_compaction(msgs) else 1


def _with_note(m, note):
    """The user message with the note after its text, or the same object when it must not get one."""
    t = text_of(m)
    body = _STAMP.sub("", t, count=1)
    c = m.get("content")
    if (not c or (isinstance(c, str) and not c.strip()) or _REPLY_TAG_ANY.search(t) or _INJECTED.match(body) or _SYNTHETIC_USER.match(body)
            or _BACKGROUND_PROMPT.match(body)):
        return m
    if isinstance(c, str):
        return dict(m, content=c + note)
    parts = list(c)
    for i in range(len(parts) - 1, -1, -1):
        if isinstance(parts[i], dict) and parts[i].get("type") == "text" and isinstance(parts[i].get("text"), str):
            parts[i] = dict(parts[i], text=parts[i]["text"] + note)
            return dict(m, content=parts)
    return dict(m, content=parts + [{"type": "text", "text": note.strip()}])


# ---- our own packs that would cover a request (KNOWLEDGE_GAPS.md) ----
# A person asks for something one of bridgeai's packs covers (a fine, a spreadsheet, a job search) and that pack is off for them. A small model
# then tries it with whatever tools it has and loses the person's time. So the router puts a short note after that message, for the model:
# the pack has it, offer to switch it on. Nothing is offered when the person did not ask for something of that kind. The pack's "hints"
# (skill_packs.json) decide the match. A legacy stack (no choice file: every pack on) and a pack that needs the operator's set-up
# ("gateway_config") get nothing. Each match also leaves one line in the stack's own suggestions file (the pack name only, never text), unless
# the person chose /feedback data none; it stays in the stack.
PACKS_CATALOG = os.environ.get("PAQUETES_CATALOG", "/usr/local/share/aibridge/skill_packs.json")
PACKS_STATE = os.environ.get("PAQUETES_STATE", "/workdir/.paquetes.json")
SHARE_FILE = os.environ.get("ROUTER_SHARE_FILE", "/workdir/.compartir.json")
SUGGEST_LOG = os.environ.get("ROUTER_SUGGEST_LOG", "/workdir/.sugerencias.jsonl")
PACK_HINT_MARK = " [bridgeai pack note:"
_json_cache, _hint_res, _suggested = {}, {}, set()


def _json_mtime(path):
    """The file's JSON, re-read only when it changes; None when missing or broken."""
    try:
        mt = os.stat(path).st_mtime
    except OSError:
        return None
    hit = _json_cache.get(path)
    if hit and hit[0] == mt:
        return hit[1]
    try:
        v = json.load(open(path))
    except (OSError, ValueError):
        v = None
    _json_cache[path] = (mt, v)
    return v


def off_packs_for(text):
    """[(name, title)] of at most two of our packs whose hints match this text and that are off for this person. A pack's phrases are
    the catalog's (English) and those of every installed language (locales/<tag>/skill_packs.data.json)."""
    state, cat = _json_mtime(PACKS_STATE), _json_mtime(PACKS_CATALOG)
    chosen = state.get("packs") if isinstance(state, dict) else None
    if not isinstance(chosen, list) or not isinstance(cat, dict) or not text:
        return []
    ren = cat.get("renamed") or {}
    on = {ren.get(n, n) for n in chosen if isinstance(n, str)}
    hits = []
    for name, p in (cat.get("packs") or {}).items():
        if name in on or not isinstance(p, dict) or p.get("gateway_config"):
            continue
        key = (name, tuple(p.get("hints") or []))
        if key not in _hint_res:   # the packs are read once: this runs for every message of the history on every request
            hints = list(key[1]) + L.words("skill_packs", f"hints.{name}")
            try:
                _hint_res[key] = re.compile("|".join(f"(?:{h})" for h in hints), re.I) if hints else None
            except re.error:
                _hint_res[key] = None
        if _hint_res[key] and _hint_res[key].search(text):
            hits.append((name, p.get("title") or name))
    return hits[:2]


def pack_hint_note(hits):
    names = " and ".join(f"\u00ab{n}\u00bb ({t})" for n, t in hits)
    return (f"{PACK_HINT_MARK} the {names} pack of this assistant covers this request and is OFF for this person. Do not improvise it with "
            f"other tools or guess: say so in one line and ask whether to switch it on (after a yes: `packs on {' '.join(n for n, _ in hits)}`, "
            "then they type /new). If they already said no in this conversation, answer as well as you can without it.]")


# ---- a restart for an update, told once (waker.write_update_note) ----
# The waker writes /workdir/.update-interrupted.json right before it stops a brain to apply an update: what was alive and got cut (program
# names only). The person's next message carries a note for the model: one short line (🔧) in their language that an improvement was
# applied while they were away, the conversation and files are as before, what was cut, and whether to resume it. Nothing cut: only
# people who chose detailed notices get the line. The note stays on THAT message (byte-stable for the prompt cache) for a few hours.
# Told once: the message is known by its place in the conversation (the person's messages up to it), not by its words, which repeat ("ok",
# a greeting); the note asks for no second line in the replies that follow it (the calls of one tool loop all see it); and another restart
# that cut nothing, inside the hold time of a line already given, is not news.
UPDATE_NOTE_FILE = os.environ.get("ROUTER_UPDATE_NOTE", "/workdir/.update-interrupted.json")
UPDATE_NOTE_STATE = os.environ.get("ROUTER_UPDATE_NOTE_STATE", "/workdir/.update-note-state.json")
UPDATE_NOTE_MARK = " [bridgeai update note:"
UPDATE_NOTE_TTL_S, UPDATE_NOTE_HOLD_S = 3 * 86400, 6 * 3600


UPDATE_NOTE_ONCE = " If a reply of yours after this message already has that 🔧 line, do not write it again."


def update_note_text(cut):
    if cut:
        what = ", ".join(dict.fromkeys(str(c)[:40] for c in cut[:6]))
        return (f"{UPDATE_NOTE_MARK} not the person's words. While they were away this assistant was restarted to apply an improvement; the"
                f" conversation, memory and files are as before. The restart cut what was running: {what}. Start your answer with ONE short"
                " line in their language, beginning with 🔧, saying so and asking whether to resume it; then answer their message as usual."
                f"{UPDATE_NOTE_ONCE}]")
    return (f"{UPDATE_NOTE_MARK} not the person's words. While they were away this assistant was restarted to apply an improvement; nothing"
            " was running and the conversation, memory and files are as before. Start your answer with ONE short line in their language,"
            f" beginning with 🔧, saying an improvement was applied while they were away; then answer their message as usual.{UPDATE_NOTE_ONCE}]")


def _write_json_atomic(path, obj):
    try:
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump(obj, f)
        os.replace(tmp, path)
    except OSError:
        pass


def with_update_note(msgs, aux=False, now=None):
    """The person's first message after an update restart gets update_note_text after its text (see above). Pure apart from the two files."""
    if aux or not person_platform(msgs):
        return msgs
    src = _json_mtime(UPDATE_NOTE_FILE)
    now = now or time.time()
    t = src.get("t") if isinstance(src, dict) else None
    if not isinstance(t, (int, float)) or not 0 <= now - t <= UPDATE_NOTE_TTL_S:
        return msgs
    people = [i for i, m in enumerate(msgs) if m.get("role") == "user" and not _INJECTED.match(_STAMP.sub("", text_of(m), count=1))
              and not _SYNTHETIC_USER.match(_STAMP.sub("", text_of(m), count=1)) and not _BACKGROUND_PROMPT.match(_STAMP.sub("", text_of(m), count=1))]
    if not people:
        return msgs
    try:                                        # read, not the mtime cache: written here, twice in one clock tick at times
        with open(UPDATE_NOTE_STATE) as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = None
    st = st if isinstance(st, dict) else {}
    cut = [c for c in (src.get("cut") or []) if isinstance(c, str)]
    places, said = {}, hashlib.sha1()           # the person's message index -> which message of the conversation it is
    for i in people:
        said.update(person_text(msgs[i]).encode() + b"\0")
        places[i] = said.hexdigest()[:16]
    if st.get("src_t") != t:                   # the first person turn after this restart: pick its message, once
        if not cut and st.get("for") and now - float(st.get("at") or 0) <= UPDATE_NOTE_HOLD_S:
            st = dict(st, src_t=t)             # told a moment ago and nothing cut now: the note stays where it is
        elif not cut and not person_verbose():
            _write_json_atomic(UPDATE_NOTE_STATE, {"src_t": t, "for": None, "at": now})
            return msgs
        else:
            st = {"src_t": t, "for": places[people[-1]], "at": now, "cut": cut}
            log(route="update-note", restart=round(t), cut=len(cut))   # once per line asked for: tells two restarts from a repeat
        _write_json_atomic(UPDATE_NOTE_STATE, st)
    if not st.get("for") or now - float(st.get("at") or 0) > UPDATE_NOTE_HOLD_S:
        return msgs
    out = list(msgs)
    for i in people:
        m = out[i]
        if places[i] == st["for"] and UPDATE_NOTE_MARK not in text_of(m):
            c, note = m.get("content"), update_note_text(st.get("cut") or [])
            if isinstance(c, str) and c.strip():
                out[i] = dict(m, content=c + note)
            elif isinstance(c, list):
                out[i] = dict(m, content=list(c) + [{"type": "text", "text": note.strip()}])
    return out


def with_pack_hint(msgs, aux=False):
    """The person's messages that match an off pack get pack_hint_note after their text. Every matching message, not only the last, for
    the same reason as with_reply_note: the same message always comes out the same way, so the provider's prompt cache holds."""
    if aux or not person_platform(msgs):
        return msgs
    out = []
    for m in msgs:
        if m.get("role") == "user":
            t = text_of(m)
            body = _STAMP.sub("", t, count=1)
            if (PACK_HINT_MARK not in t and not _INJECTED.match(body) and not _SYNTHETIC_USER.match(body)
                    and not _BACKGROUND_PROMPT.match(body)):
                hits = off_packs_for(person_text(m))
                if hits:
                    c, note = m.get("content"), pack_hint_note(hits)
                    if isinstance(c, str) and c.strip():
                        m = dict(m, content=c + note)
                    elif isinstance(c, list):
                        m = dict(m, content=list(c) + [{"type": "text", "text": note.strip()}])
        out.append(m)
    return out


def note_pack_suggestion(msgs):
    """One line per pack matched by the person's latest message, once per message: {"ts", "caso": "pack", "tema": NAME}. Nothing under
    /feedback data none. It stays in this stack (KNOWLEDGE_GAPS.md section 1); ops/sugerencias.py will count them."""
    users = [m for m in msgs if m.get("role") == "user"]
    if not users or not person_platform(msgs):
        return []
    text = person_text(users[-1])
    hits = off_packs_for(text)
    if not hits:
        return []
    share = _json_mtime(SHARE_FILE)
    if isinstance(share, dict) and share.get("level") == "nada":
        return [n for n, _ in hits]
    sig = hashlib.sha1(text.encode()).hexdigest()[:16]
    for name, _ in hits:
        if (sig, name) in _suggested:
            continue
        if len(_suggested) > 2000:
            _suggested.clear()
        _suggested.add((sig, name))
        try:
            append_line(SUGGEST_LOG, {"ts": round(time.time()), "caso": "pack", "tema": name})
        except Exception:
            pass
    return [n for n, _ in hits]


def with_reply_note(msgs, aux=False):
    """The messages for the model with " [reply in Russian]" after each user message of the person, the note Hermes's messaging
    gateway adds on Telegram and the web chat path never does. Applied last, on the outgoing copy only: every rule above (consent
    answers, idle gaps, key notices) keeps matching the person's own words.
    Every person's message gets it, not just the last: a tag only on the last one disappears from that message as soon as a tool call
    follows it (next request: same message, last place taken by a tool result) and on the next turn, and either change breaks the
    provider's prompt cache at that message. The same message always comes out the same way, so the prefix stays byte-stable until the
    person changes /settings language. Nothing is added when no language is resolved (person_lang), to a message with a [reply in ...]
    tag already (never twice; an explicit tag is the person's own wish), to Hermes's own prompts (_BACKGROUND_PROMPT,
    _SYNTHETIC_USER, "[SYSTEM...]" notes), nor in calls that are not a person's conversation: aux calls (no tools: titles,
    summaries), delegated subagents and cron runs (person_platform)."""
    msgs = with_update_note(with_pack_hint(msgs, aux), aux)
    if aux or not person_platform(msgs):
        return msgs
    out, prev = [], None
    for m in msgs:                  # prev: the last clear language of the person so far; a message's note depends only on it and
        lang = None                 # on the messages before it, so the same history always comes out the same (cache prefix)
        if m.get("role") == "user":
            t = text_of(m)
            lang = reply_lang_of(t, prev)
            prev = message_lang(t) or prev
        out.append(_with_note(m, f" [reply in {LANG_NAMES[lang]}]") if lang else m)
    return out


def key_problem(vars_):
    """None, or "refused" / "none" when no cloud model can run for lack of a usable key among these key variables: "refused"
    when one the person saved is set aside, "none" when this stack has no key for any of them."""
    vars_ = list(dict.fromkeys(vars_))
    if any(key(v) for v in vars_):
        return None
    return "refused" if any(key_refused(v) for v in vars_) else "none"


def key_line(msgs, kind, refused=()):
    """The one line for the person (KEY_NOTICE[kind], "none" or "refused"), in their language. `refused`: the key variables whose
    saved key the provider refused, named in the "refused" line."""
    who = " / ".join(dict.fromkeys(KEY_WHO.get(v, v) for v in refused)) or "?"
    return "🔑 " + L.tr(KEY_NOTICE[kind], key_lang(msgs), who=who)


SHARED_ALLOWANCE = {"tokenharbor.ai", "api.cloudflare.com"}   # a 429 there is the account's free allowance (Cloudflare: error 3036, 10,000 Neurons a day), so it cools every model on the host


def cooldown(strikes):
    return min(COOLDOWN * 2 ** (strikes - 1), COOLDOWN_MAX)


# Hosts a provider's status page says are down or in a maintenance that touches the API (ops/provider_status.py writes
# this file into every stack's gateways directory every 15 minutes): their backends go last, like a hung one.
PROVIDER_STATUS = os.path.join(os.path.dirname(GATEWAYS), "provider-status.json")
_status_cache = [None, {}]   # (mtime, {host: until})


def avoided_hosts():
    try:
        mt = os.stat(PROVIDER_STATUS).st_mtime
        if _status_cache[0] != mt:
            d = json.load(open(PROVIDER_STATUS))
            _status_cache[:] = [mt, {a["host"]: float(a["until"]) for a in d.get("avoid") or []}]
    except (OSError, ValueError, KeyError, TypeError):
        _status_cache[:] = [None, {}]
    now = time.time()
    return {h for h, until in _status_cache[1].items() if until > now}


# A free allowance that says WHEN it comes back (Token Harbor: HTTP 429 with code "free_tier_limit_reached" and the text
# "It comes back on 6 Nov 2026 at 23:05 UTC"; its Retry-After is a flat 3600, not the reset) is not worth trying until then.
# Kept in a file so a stack that sleeps and wakes (a new router process) does not pay the refused try again at every boot, and keyed
# by a fingerprint of the key: a key the person pastes later is another account and starts clean.
RECHECK = 6 * 3600          # a known-exhausted allowance is still tried once in this long, in case it came back early
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
RESET_RE = re.compile(r"comes back on (\d{1,2}) ([A-Za-z]{3})[a-z]* (\d{4}) at (\d{1,2}):(\d{2}) UTC")
_exhausted = {}             # host -> {"fp": key fingerprint, "until": epoch, "checked": epoch}
_exh_mtime = [None]
# Request threads read and change _exhausted and its file at the same time (ThreadingHTTPServer); one re-entrant lock
# around every read-modify-write (clear()+update() could race a reader and two writers shared one .tmp name).
_limits_lock = threading.RLock()


def key_fp(k):
    return hashlib.sha256((k or "").encode()).hexdigest()[:10]


def parse_reset(message):
    """Epoch of the reset a 429 message announces, or None."""
    m = RESET_RE.search(message or "")
    if not m or m[2].lower() not in _MONTHS:
        return None
    try:
        return calendar.timegm((int(m[3]), _MONTHS[m[2].lower()], int(m[1]), int(m[4]), int(m[5]), 0))
    except (ValueError, OverflowError):
        return None


def load_limits():
    with _limits_lock:
        try:
            mt = os.stat(LIMITS_STATE).st_mtime
            if _exh_mtime[0] != mt:
                with open(LIMITS_STATE) as f:
                    d = json.load(f)
                fresh = {h: v for h, v in d.items() if isinstance(v, dict) and "until" in v and "fp" in v}
                _exhausted.clear()
                _exhausted.update(fresh)
                _exh_mtime[0] = mt
        except (OSError, ValueError, TypeError, AttributeError):
            pass


def save_limits():
    with _limits_lock:
        tmp = f"{LIMITS_STATE}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(_exhausted, f)
            os.chmod(tmp, 0o600)
            os.replace(tmp, LIMITS_STATE)
            _exh_mtime[0] = os.stat(LIMITS_STATE).st_mtime
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass


def exhausted_until(host):
    """The reset epoch on record for a host, or 0 (safe to call while another thread changes the record)."""
    with _limits_lock:
        return int((_exhausted.get(host) or {}).get("until", 0))


def exhausted(b):
    """True while this backend's host has told us, for the key in use, when its allowance returns and that is still ahead
    (and the last check is recent: one try in RECHECK passes, so an allowance that came back early is noticed)."""
    load_limits()
    host = urllib.parse.urlparse(b[1]).hostname
    with _limits_lock:
        e = dict(_exhausted.get(host) or {})
    now = time.time()
    return bool(e and e["fp"] == key_fp(key(b[3])) and e["until"] > now and now - e.get("checked", 0) < RECHECK)


def learn_limit(url, headers, err):
    """From a 429: read the announced reset out of its JSON body (nothing else of the body is kept)."""
    try:
        body = json.loads(err.read(4096) or b"{}")
    except (OSError, ValueError, http.client.HTTPException):
        return
    e = body.get("error") if isinstance(body, dict) else None
    until = parse_reset(e.get("message") if isinstance(e, dict) else "")
    host = urllib.parse.urlparse(url).hostname
    if not until or until <= time.time() or not host:
        return
    kv = (headers.get("Authorization") or "")[7:]
    fresh = {"fp": key_fp(kv), "until": until, "checked": time.time()}
    with _limits_lock:
        load_limits()
        new = _exhausted.get(host, {}).get("until") != until or _exhausted.get(host, {}).get("fp") != fresh["fp"]
        _exhausted[host] = fresh
        save_limits()
    if new:
        log(route="cupo-agotado", host=host, until=time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(until)))


def error_reason(message):
    """A provider's 4xx explanation, safe for the operator's log: a quoted value stays only when it looks like a field name
    ("strict", 'tools[0].function'); any other (it could echo a person's text, a file name or a key) becomes "…"; runs of
    7+ digits become #; at most 200 characters."""
    def keep(mt):
        inner = mt.group(0)[1:-1]
        return mt.group(0) if re.fullmatch(r"[A-Za-z_][\w.\[\]-]{0,39}", inner) else "…"
    m = re.sub(r"(['\"`])(?:(?!\1).){0,400}\1", keep, str(message or ""))
    m = re.sub(r"\d{7,}", "#", m)
    return re.sub(r"\s+", " ", m).strip()[:200]


def note_rejection(url, err):
    """Why a backend refused a request with a 4xx other than 429 (Gemini answered HTTP 400 once as the main
    model, and only "HTTP 400" was kept, so the cause could not be found). One gateway-log line, reason only."""
    try:
        body = json.loads(err.read(8192) or b"{}")
    except (OSError, ValueError, http.client.HTTPException):
        body = {}
    if isinstance(body, list) and body:              # Gemini's OpenAI-compatible layer can wrap the error in a list
        body = body[0]
    e = body.get("error") if isinstance(body, dict) else None
    msg = e.get("message") if isinstance(e, dict) else (body.get("message") if isinstance(body, dict) else None)
    log(route="rechazo", host=urllib.parse.urlparse(url).hostname, code=err.code, why=error_reason(msg) or None)
    return msg if isinstance(msg, str) else ""


# The real window of each cloud model, learned from its own refusals. The window the router announces is one number for every
# model (CLOUD_WINDOW), but they do not all take that much: in real use the largest prompts accepted went from ~99k (super) down to ~64k
# (deepseek-v4-flash), and a model that refuses a long prompt cost a failed call on every request of that size, compaction included.
# When a model refuses a prompt as too long, the router keeps the estimated size and skips that model for prompts at least that big
# (it goes on to the next one at once); smaller prompts still go to it. Kept in memory: a new router process learns again.
TOO_LONG_RE = re.compile(r"context|too long|too many tokens|maximum (?:input |prompt )?(?:length|tokens)|token limit|exceeds? (?:the )?(?:max|limit)", re.I)
_too_long = {}                                     # model name -> smallest estimated prompt (tokens) it refused as too long


def too_long_for(name, est):
    lim = _too_long.get(name)
    return lim is not None and est >= lim


def learn_too_long(name, est):
    if est > 0:
        _too_long[name] = min(_too_long.get(name, est), est)


def cooling(b):
    t, strikes = _hung.get(b[0], (0, 0))
    return ((strikes > 0 and time.time() - t < cooldown(strikes)) or time.time() - _limited.get(b[0], 0) < COOLDOWN
            or urllib.parse.urlparse(b[1]).hostname in avoided_hosts() or exhausted(b))


def by_health(backends):
    """The backends, the ones still cooling down after a timeout last (not dropped: if all are, all are tried). One whose
    allowance is known to be used up until a later date is dropped, unless nothing else is left."""
    live = [b for b in backends if not exhausted(b)]
    return sorted(live or backends, key=cooling)


def note_health(name, ok):
    if ok is True:
        _hung.pop(name, None)
        _limited.pop(name, None)
        host = next((urllib.parse.urlparse(c[1]).hostname for c in CANDIDATES if c[0] == name), None)
        with _limits_lock:
            load_limits()
            if host in _exhausted:                   # the allowance is back (early, or a plan was bought): stop skipping it
                _exhausted.pop(host, None)
                save_limits()
    elif ok == "HTTP 429":
        _limited[name] = time.time()
        # one allowance per account on these hosts: once one model says 429 the others will too (seen once:
        # mimo 429 at the start of each turn, then deepseek 429 as well, a second or two lost per model)
        host = next((urllib.parse.urlparse(c[1]).hostname for c in CANDIDATES if c[0] == name), None)
        if host in SHARED_ALLOWANCE:
            for c in CANDIDATES:
                if urllib.parse.urlparse(c[1]).hostname == host:
                    _limited[c[0]] = time.time()
    elif ok == "TimeoutError":
        strikes = _hung.get(name, (0, 0))[1] + 1
        _hung[name] = (time.time(), strikes)
        # logged here, not only on the answer's line: when the person's client gave up during the wait, no answer line
        # is written (the first message after a wake)
        log(route="colgado", provider=name, strikes=strikes, cooldown=cooldown(strikes))


def post(url, body, headers, idle):
    """POST JSON; the response object (HTTPError for status >= 400). `idle` is the longest silence tolerated while
    waiting for the answer or between its chunks, after a short connect timeout."""
    u = urllib.parse.urlsplit(url)
    conn = (http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection)(
        u.hostname, u.port, timeout=CONNECT_TIMEOUT)
    try:
        conn.connect()
        conn.sock.settimeout(idle)
        conn.request("POST", u.path + ("?" + u.query if u.query else ""), json.dumps(body).encode(),
                     {"Content-Type": "application/json", "User-Agent": "bridgeai-router/1.0", "Connection": "close", **headers})
        r = conn.getresponse()
    except BaseException:
        conn.close()
        raise
    if r.status >= 400:
        raise urllib.error.HTTPError(url, r.status, r.reason, r.headers, r)
    return r


def is_data(line):
    """True for an SSE line that carries an answer chunk. Blank lines and ": comment" lines are keepalives: a proxy that queues a
    request sends them while it waits, which keeps the socket alive but says nothing about the model."""
    s = line.strip()
    return s.startswith(b"data:") and s != b"data:"


def stream_tool_names(lines):
    """The tool names of a buffered stream's tool calls, one per call index (None when a call never named its tool)."""
    names = {}
    for ln in lines:
        if not ln.startswith(b"data: {"):
            continue
        try:
            for c in json.loads(ln[6:]).get("choices") or []:
                for tc in (c.get("delta") or {}).get("tool_calls") or []:
                    i = tc.get("index", 0)
                    nm = (tc.get("function") or {}).get("name")
                    names[i] = names.get(i) or (nm if isinstance(nm, str) else None)
        except (ValueError, AttributeError, TypeError):
            names.setdefault(-1, None)
    return list(names.values()) or [None]


def next_data(lines, idle):
    """The next data line, skipping keepalives (they are dropped: nothing was sent to the caller yet). TimeoutError when
    `idle` seconds pass without a data line, the same as the socket's own silence limit."""
    since = time.time()
    for line in lines:
        if is_data(line):
            return line
        if time.time() - since > idle:
            raise TimeoutError(f"keepalives only for {idle} s")
    return None


def classify(url, model, msgs, u):
    prev = next((text_of(m)[:600] for m in reversed(msgs[:u]) if m.get("role") == "assistant" and text_of(m)), "")
    content = (f"Previous assistant reply: {prev}\n\n" if prev else "") + f"Last message: {text_of(msgs[u])[:3000]}"
    body = {"model": model, "messages": [{"role": "system", "content": CLASSIFY}, {"role": "user", "content": content}],
            "max_tokens": 4, "temperature": 0, "chat_template_kwargs": {"enable_thinking": False}}
    hold = gate_hold(url)
    try:
        with post(url + "/v1/chat/completions", with_slot(body, url, True), {}, 20) as r:
            out = json.load(r)["choices"][0]["message"].get("content") or ""
        return "nube" if "CLOUD" in out.upper() else "local"
    except Exception:
        return "local"          # the answer call itself will fail over if home is really broken
    finally:
        gate_release(hold)


def asks_cloud(said):
    """The person asks for the cloud in this message: a clause of a statement (not a question: "can you use the cloud?"
    gets the consent prompt instead) that is a request and is not negated, in the first or last line of the message
    (a line in the middle of a pasted text is not the person talking to the router)."""
    lines = [ln for ln in TS_PREFIX.sub("", said).splitlines() if ln.strip()]
    for line in {0: [], 1: lines}.get(len(lines), [lines[0], lines[-1]] if lines else []):
        for sentence, end in re.findall(r"([^.!?]+)([.!?]*)", line):
            if "?" in end or "\u00bf" in sentence:
                continue
            for c in re.split(r"[,;:\u00a1]+", sentence):
                if ASK_CLOUD.match(c.strip()) and not NEGATION.search(c):
                    return True
    return False


# Hermes retired timed session resets (conversations end only on /new), so a chat from yesterday keeps all its context and
# its old system prompt. After IDLE_HOURS without a message the router notes once that /new starts fresh
# (and picks up new skills and prompt). The hour comes from the "[Sat 2026-10-17 22:29:48 -03]" stamp Hermes puts on
# each message; a message without a stamp (web chat, system-injected) gets no note. 0 turns it off.
# The note never holds the message: it goes in front of the turn's answer like the release notice (turn_notice), and the model
# answers as usual. It used to be a question that replaced the answer until the person wrote "continue"; an urgent request waited
# for minutes behind it. A message with an attachment gets no note at all (the file is the point).
IDLE_HOURS = float(os.environ.get("ROUTER_IDLE_ASK_HOURS", "5"))
IDLE_MARK = "🕓"
# The host's waker (ops/wake/waker.py, warm stacks) needs to know when a person last used an AWAKE stack: while the brain is up it does not
# see Telegram traffic. On every request whose last message is a real user message the router writes the epoch to /workdir/.last_human
# (a host bind mount the waker reads without docker). And when the waker has already sent its own "we have not talked for a while" note
# it writes /workdir/.idle_notice: the question below stays quiet for the stretch that note covered.
LAST_HUMAN = os.environ.get("ROUTER_LAST_HUMAN", "/workdir/.last_human")
IDLE_NOTICE = os.environ.get("ROUTER_IDLE_NOTICE", "/workdir/.idle_notice")
LAST_HUMAN_EVERY = 5     # seconds: the file is not rewritten more often than this
_last_human_at = [0.0]
_PLATFORM = re.compile(r"^Platform: (\S+)\s*$", re.M)
_PERSON_PLATFORMS = ("telegram", "api_server")   # the two ways a person reaches a stack; any other platform line (cron, subagent, ...) is not one
_INJECTED = re.compile(r"^\s*\[(?:SYSTEM|System|IMPORTANT|Important)\b")
_REPLY_TAG = re.compile(r"^\s*\[reply in [^\]\n]{1,40}\]\s*")
_STAMP = re.compile(r"^\s*\[(?:[A-Za-z]{3} )?(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)(?: ([+-])(\d\d)(?::?(\d\d))?)?\s*\]")
CONTINUE_WORDS = YES_WORDS | set(_words("continue"))


def stamp(msg):
    """Epoch seconds of a message's leading Hermes timestamp, or None."""
    m = _STAMP.match(strip_origin(text_of(msg)))
    if not m:
        return None
    y, mo, d, h, mi, se, sign, oh, om = m.groups()
    offset = (int(oh) * 3600 + int(om or 0) * 60) * (1 if sign == "+" else -1) if sign else 0
    return calendar.timegm((int(y), int(mo), int(d), int(h), int(mi), int(se))) - offset


_ATTACHMENT = re.compile(r"\[The user sent an? (?!voice message)|\[Replied-to")


def has_attachment(msg):
    """True when a message carries an image part or Hermes's notice of a saved file (video, image, document, replied-to)."""
    c = msg.get("content")
    if isinstance(c, list) and any(isinstance(p, dict) and p.get("type") == "image_url" for p in c):
        return True
    return bool(_ATTACHMENT.search(text_of(msg)))


def idle_notice_at():
    """Epoch the waker wrote to /workdir/.idle_notice when it sent its own inactivity note, or None."""
    try:
        with open(IDLE_NOTICE) as f:
            return float(f.read(64).strip())
    except (OSError, ValueError):
        return None


def person_platform(msgs):
    """True when the request is not a delegated subagent's and no system prompt names a platform other than the ways a person
    reaches a stack (cron runs, subagents and the like)."""
    if is_subagent(msgs):
        return False
    return not any(m.get("role") == "system" and any(p not in _PERSON_PLATFORMS for p in _PLATFORM.findall(text_of(m))) for m in msgs)


# ---- idle-time work (pack idle; the waker starts one unit when a stack would sleep, ops/wake/ocio_run.py) ----
# Its run opens with this line (human_turn() already skips a "[SYSTEM..." text, so it never counts as the person using the stack). The router
# then holds such a run to what was agreed: it never asks the person about the cloud (a refusal instead), and the cloud tokens it uses in a day are
# capped (gateways.json "ocio_daily_tokens", default 1.5 M; 0 turns idle-time work off for this stack). Only a total is kept, never text.
OCIO_TAG = "[SYSTEM: idle-time work run"
OCIO_STATE = os.environ.get("ROUTER_OCIO_STATE", os.path.join(os.path.dirname(LOG), ".router-ocio.json"))
OCIO_DEFAULT_TOKENS = 1_500_000


def is_ocio(msgs):
    """Is this call part of an idle-time work run: the first user message is the waker's tag."""
    for m in msgs or []:
        if isinstance(m, dict) and m.get("role") == "user":
            return text_of(m).lstrip().startswith(OCIO_TAG)
    return False


def ocio_day(now=None):
    return time.strftime("%Y-%m-%d", time.localtime(now or time.time()))


def ocio_used(now=None):
    try:
        with open(OCIO_STATE) as f:
            d = json.load(f)
        return int(d.get("tokens", 0)) if d.get("day") == ocio_day(now) else 0
    except (OSError, ValueError, TypeError, AttributeError):
        return 0


def ocio_over_budget(now=None):
    cap = gw_conf().get("ocio_daily_tokens", OCIO_DEFAULT_TOKENS)
    cap = cap if isinstance(cap, int) and not isinstance(cap, bool) and cap >= 0 else OCIO_DEFAULT_TOKENS
    return ocio_used(now) >= cap


def ocio_add(tokens, now=None):
    if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens <= 0:
        return
    try:
        tmp = OCIO_STATE + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"day": ocio_day(now), "tokens": ocio_used(now) + tokens}, f)
        os.replace(tmp, OCIO_STATE)
    except OSError:
        pass


def automated_run(msgs):
    """True for a call no person waits on with a chat open: a cron run or another non-person platform (person_platform), an idle-time
    work run or a board task run (their tag opens the first or the last user message, after Hermes's time stamp)."""
    if not person_platform(msgs):
        return True
    users = [m for m in msgs or [] if isinstance(m, dict) and m.get("role") == "user"]
    for m in users[:1] + users[-1:]:
        t = strip_origin(text_of(m))
        for _ in range(2):
            t = _REPLY_TAG.sub("", _STAMP.sub("", t, count=1), count=1)
        if t.lstrip().startswith(AUTOMATED_TAGS):
            return True
    return False


def human_turn(msgs):
    """True when the last message is a real message of a person: a user message, not a delegated subagent's, not a cron's, and not text
    the system injected (a notice or a note in a user message). The message that gets the router's idle question counts too."""
    if not msgs or msgs[-1].get("role") != "user" or not person_platform(msgs):
        return False
    t = strip_origin(text_of(msgs[-1]))
    for _ in range(2):                                 # only Hermes's own time stamp and reply-language tag are skipped, in either order:
        t = _REPLY_TAG.sub("", _STAMP.sub("", t, count=1), count=1)   # a "[SYSTEM...]" after them shows (a board task run starts so)
    return not _INJECTED.match(t)


def touch_human(now=None):
    """Write the epoch of a person's turn to /workdir/.last_human (atomic replace, at most every LAST_HUMAN_EVERY seconds)."""
    now = time.time() if now is None else now
    if now - _last_human_at[0] < LAST_HUMAN_EVERY:
        return False
    _last_human_at[0] = now
    tmp = f"{LAST_HUMAN}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w") as f:
            f.write(f"{now:.0f}\n")
            # Hermes runs with umask 077, so the file came out 0600 root and the waker (the administrator's account on the host)
            # could not read it: the warm clock never saw a turn made while the brain was awake. It holds only a time: 0644.
            os.fchmod(f.fileno(), 0o644)
        os.replace(tmp, LAST_HUMAN)
        return True
    except OSError:
        return False


# ---- early alert (ops/early_alert.py, ops/EARLY_ALERT.md): the operator hears within minutes that a bot is failing its person ----
# The router writes CATEGORIES and COUNTS only, to /workdir/.early-signals.jsonl (a host-readable file, same pattern as .last_human).
# The person's own words are matched by regex in memory below and only the category leaves the matcher: never text, a URL, a file
# name, a key or an id. The agent can write to /workdir as root, so the writer never follows a symlink.
EARLY_SIGNALS = os.environ.get("ROUTER_EARLY_SIGNALS", "/workdir/.early-signals.jsonl")
LAST_REPLY = os.environ.get("ROUTER_LAST_REPLY", "/workdir/.last_reply")
LAST_MODEL_CALL = os.environ.get("ROUTER_LAST_MODEL_CALL", "/workdir/.last_model_call")
_SIG_SRC = "router"
_SIG_CATS = frozenset(("complaint", "repeat", "deadpage", "key_notice", "bad_end", "wrong_lang", "long_turn", "db_lock"))
_SIG_K = re.compile(r"^[a-z0-9_]{1,16}$")
_SIG_MAX_BYTES = 200_000        # past this the file moves to .early-signals.1.jsonl (one older generation, like append_line)
_SIG_PER_MIN = 40               # a looping bug must not flood the file
_sig_recent = []


def signal(cat, n=1, **small):
    """Append one early-alert line {"ts","cat","n"[,"k"][,"v"],"src"} to EARLY_SIGNALS. Only a known category, small ints and a short
    [a-z0-9_] enum k are written; anything else is dropped. O_NOFOLLOW + O_APPEND, one write of well under 200 bytes (atomic).
    The same ~15 lines are in patches/announced_action_retry.py and jobpush.py (early_signals_selftest.py guards the copies).
    Returns True when a line was written; never raises."""
    try:
        now = time.time()
        _sig_recent[:] = [t for t in _sig_recent if now - t < 60]
        if cat not in _SIG_CATS or len(_sig_recent) >= _SIG_PER_MIN:
            return False
        rec = {"ts": int(now), "cat": cat, "n": max(1, min(int(n), 20))}
        if isinstance(small.get("k"), str) and _SIG_K.match(small["k"]):
            rec["k"] = small["k"]
        if isinstance(small.get("v"), int) and not isinstance(small["v"], bool) and 0 <= small["v"] <= 1_000_000:
            rec["v"] = small["v"]
        rec["src"] = _SIG_SRC
        try:
            if os.lstat(EARLY_SIGNALS).st_size > _SIG_MAX_BYTES:
                os.replace(EARLY_SIGNALS, EARLY_SIGNALS[:-6] + ".1.jsonl")
        except OSError:
            pass
        fd = os.open(EARLY_SIGNALS, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
        try:
            os.fchmod(fd, 0o644)   # Hermes runs with umask 077; the collector on the host reads this file
            os.write(fd, (json.dumps(rec, separators=(",", ":")) + "\n").encode())
        finally:
            os.close(fd)
        _sig_recent.append(now)
        return True
    except Exception:
        return False


# A turn that runs for a very long time or makes very many model calls is told to the operator once (category long_turn, k minutes or calls, v the
# minutes). Without it the only trace of a request that runs for hours is the log; a person waiting that long should not depend on someone reading it.
# The clock starts at the turn's first model call and is checked on every later one, so a turn stuck inside ONE call is not seen until that
# call ends (the idle windows of the router cut a silent one). Thresholds: ROUTER_LONG_TURN_MIN (30), ROUTER_LONG_TURN_CALLS (100).
LONG_TURN_MIN = float(os.environ.get("ROUTER_LONG_TURN_MIN", "30"))
LONG_TURN_CALLS = int(os.environ.get("ROUTER_LONG_TURN_CALLS", "100"))
_clock = {}

# A turn can be cut with "Session turn lease could not be refreshed" (Hermes cannot renew its claim on the turn while state.db stays
# write-locked) and nothing else records how often that happens. Every 5 minutes, on a model call, the router reads what Hermes logged since the last
# look and writes only COUNTS: db_lock k=stopped (a turn was cut) and k=retry (a renewal had to wait for the lock). Never the lines.
DB_LOGS = [x for x in os.environ.get("ROUTER_DB_LOGS", "/root/.hermes/logs/agent.log:/root/.hermes/logs/errors.log").split(":") if x]
DB_SCAN_EVERY = float(os.environ.get("ROUTER_DB_SCAN_EVERY", "300"))
_LOCK_STOP = re.compile(r"Lost session turn lease|Failed to refresh session turn lease|turn lease (?:could not be refreshed|lost|refresh stayed locked)", re.I)
_LOCK_RETRY = re.compile(r"turn lease refresh hit a SQLite lock", re.I)
_dbscan = {"at": 0.0, "pos": {}}


def scan_db_locks(now=None):
    """Count the turn-lease trouble Hermes logged since the last look (at most every DB_SCAN_EVERY seconds) and signal db_lock. Never raises."""
    try:
        now = time.time() if now is None else now
        with _lock:
            if now - _dbscan["at"] < DB_SCAN_EVERY:
                return
            _dbscan["at"] = now
        stop = retry = 0
        for path in DB_LOGS:
            try:
                size = os.stat(path).st_size
                pos = _dbscan["pos"].get(path)
                if pos is None:                 # first look: what is already in the file happened before this router started
                    _dbscan["pos"][path] = size
                    continue
                if size < pos:                  # rotated
                    pos = 0
                with open(path, "rb") as f:
                    f.seek(pos)
                    data = f.read(1_000_000)
                _dbscan["pos"][path] = pos + len(data)
                text = data.decode("utf-8", "replace")
                stop += len(_LOCK_STOP.findall(text))
                retry += len(_LOCK_RETRY.findall(text))
            except OSError:
                continue
        if stop:
            signal("db_lock", min(stop, 20), k="stopped")
        if retry:
            signal("db_lock", min(retry, 20), k="retry")
    except Exception:
        pass


def turn_clock(k, msgs, now=None):
    """Count this model call for turn k and signal once per kind when the turn passes a threshold. Never raises."""
    try:
        scan_db_locks(now)
        if not k or is_subagent(msgs):
            return
        now = time.time() if now is None else now
        with _lock:
            if len(_clock) > 500:
                _clock.clear()
            c = _clock.setdefault(k, {"t": now, "n": 0, "min": False, "calls": False})
            c["n"] += 1
            mins = int((now - c["t"]) // 60)
            by_time = not c["min"] and now - c["t"] >= LONG_TURN_MIN * 60
            by_calls = not c["calls"] and c["n"] >= LONG_TURN_CALLS
            c["min"] |= by_time
            c["calls"] |= by_calls
        if by_time:
            signal("long_turn", k="minutes", v=min(mins, 100000))
        if by_calls:
            signal("long_turn", k="calls", v=min(c["n"], 100000))
    except Exception:
        pass


_epoch_at, _epoch_lock = {}, threading.Lock()


def touch_epoch(path, every=LAST_HUMAN_EVERY, now=None):
    """touch_human() for any path: the epoch to `path` (atomic replace, 0644), at most every `every` seconds per path. The temp name is
    removed first and created with O_EXCL|O_NOFOLLOW: a symlink planted there by the agent is never written through."""
    now = time.time() if now is None else now
    with _epoch_lock:
        if now - _epoch_at.get(path, 0.0) < every:
            return False
        _epoch_at[path] = now
        tmp = f"{path}.{os.getpid()}.tmp"
        try:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            try:
                os.fchmod(fd, 0o644)
                os.write(fd, f"{now:.0f}\n".encode())
            finally:
                os.close(fd)
            os.replace(tmp, path)
            return True
        except OSError:
            return False


# What the person said, as a matcher sees it: the Hermes stamp and the [reply in X] tag removed; lowercase; accents and the
# breve/diaeresis of Russian stripped (so the letter short i is i and yo is ie: NFD then drop the combining marks); curly quotes straight.
def _sig_norm(t):
    t = unicodedata.normalize("NFD", t.lower().replace("’", "'").replace("‘", "'"))
    return re.sub(r"\s+", " ", "".join(c for c in t if not unicodedata.combining(c))).strip()


def _person_said(msg):
    t = strip_origin(text_of(msg))
    for _ in range(2):
        t = _REPLY_TAG.sub("", _STAMP.sub("", t, count=1), count=1)
    return _REPLY_TAG_ANY.sub("", t)


def _sig_table(table):
    return [(k, [re.compile(_sig_norm(p)) for p in pats]) for k, pats in table]


# One place for every wording, like the _ANN_* tables of the announced-action patch: the patterns are data of each language
# (locales/<tag>/router.data.json), written already normalized (no accents, no short i or yo); matched on the
# person's last message when it is at most COMPLAINT_MAX chars (a pasted document is not a complaint).
COMPLAINT_MAX = 600
DEADPAGE_MAX = 300          # a pasted error page title is short; a developer question that mentions "404 not found" is usually longer
REPEAT_MIN = 25             # "hello, good morning" or "ok thanks" sent three times is politeness, not a bot that ignores its person
SIG_SKIP = 2000             # a message longer than this is a pasted document: no matcher looks at it
COMPLAINTS = _sig_table([(k, _words("complaint_" + k)) for k in ("check", "agreed", "broken", "didnt")])
# "again" counts only together with a negative in the same message: "try again tomorrow" never matches.
AGAIN = [re.compile(_sig_norm(p)) for p in _words("complaint_again")]
# A browser error page (or its code) pasted by the person: the link or site they were given is dead.
DEADPAGE = [re.compile(_sig_norm(p)) for p in _words("dead_page")]
_repeats = []                     # (ts, turn key, sha1 of the normalized text): in memory only, never written; at most 50


def person_signals(msgs, turn=None, now=None):
    """[(cat, n, k)] for the person's last message of a new turn: at most one complaint (first k in table order), one deadpage, and
    a repeat when an earlier distinct turn within 10 min said exactly the same (text of 25+ chars, n=1 per repeated turn). Only categories and counts leave."""
    now = time.time() if now is None else now
    out = []
    if len(text_of(msgs[-1])) > SIG_SKIP:  # a pasted document is never a complaint, a dead page or a meaningful repeat: skip the
        return out                                # normalization and the hash (megabytes would add noticeable latency to the turn)
    t = _sig_norm(person_text(msgs[-1]))   # without the plugin tail: "yes" + its 270 characters was a "repeat", a short complaint too long
    if len(t) <= COMPLAINT_MAX:
        hit = next((k for k, pats in COMPLAINTS if any(p.search(t) for p in pats)), None)
        if hit is None and any(p.search(t) for p in AGAIN):
            hit = "again"
        if hit:
            out.append(("complaint", 1, hit))
    if len(t) <= DEADPAGE_MAX and any(p.search(t) for p in DEADPAGE):
        out.append(("deadpage", 1, None))
    if len(t) >= REPEAT_MIN:
        h = hashlib.sha1(t.encode()).hexdigest()
        _repeats[:] = [e for e in _repeats if now - e[0] <= 600][-50:]
        if any(e[2] == h and e[1] != turn for e in _repeats):
            out.append(("repeat", 1, None))      # one line per repeated turn (not the running count): the collector's cap limits it
        if not any(e[1] == turn and e[2] == h for e in _repeats):
            _repeats.append((now, turn, h))
    return out


def early_turn(msgs, turn):
    """One evaluation per person's turn (the first call of it): emit the signals of what the person said. Never costs them their answer."""
    try:
        if human_turn(msgs):
            for cat, n, k in person_signals(msgs, turn):
                signal(cat, n, k=k)
    except Exception:
        pass


def _letters(s):
    return [c for c in s if c.isalpha()]


def wrong_language(text, expected):
    """True when a reply of 120+ letters is plainly not in the language the person writes in (see key_lang): Cyrillic share under 10 %
    for Russian, over 30 % for Spanish and English; Spanish vs English only when one word list has 8+ hits and the other at most 1."""
    letters = _letters(text)
    if len(letters) < 120:
        return False
    cyr = sum(1 for c in letters if "Ѐ" <= c <= "ӿ") / len(letters)
    if expected == "ru":
        return cyr < 0.10
    if cyr > 0.30:
        return True
    es, en = len(_ES_HINT.findall(text)), len(_EN_HINT.findall(text))
    return (expected == "es" and en >= 8 and es <= 1) or (expected == "en" and es >= 8 and en <= 1)


def idle_gap_hours(msgs):
    """Hours since the person's previous message, when the last message is theirs, new, and the router has not noted the gap yet."""
    if IDLE_HOURS <= 0 or not msgs or msgs[-1].get("role") != "user" or is_subagent(msgs):
        return None
    if has_attachment(msgs[-1]):
        return None                                    # the file is the point: no note in front of its answer
    if len(msgs) > 1 and msgs[-2].get("role") == "assistant" and text_of(msgs[-2]).startswith(IDLE_MARK):
        return None                                    # already noted this gap (or, before, asked about it: this is the answer)
    now = stamp(msgs[-1])
    before = next((t for t in (stamp(m) for m in reversed(msgs[:-1]) if m.get("role") == "user") if t), None)
    if now is None or before is None:
        return None
    gap = (now - before) / 3600
    if gap < IDLE_HOURS:
        return None
    sent = idle_notice_at()
    if sent is not None and sent > before:
        return None                                    # the waker already told the person about this stretch: do not ask twice
    return gap


IDLE_TEXT = L.mark("{h} h since your last message. If what comes next is another topic, /new starts clean: it uses less "
                   "and picks up the latest improvements (your memory and skills stay).")


def idle_text(hours, said):
    """The one-paragraph note that goes in front of the answer (no blank line inside: strip_idle cuts at the first one)."""
    return f"{IDLE_MARK} " + L.tr(IDLE_TEXT, choose_lang(said_lang(said), person_lang()), h=f"{hours:.0f}")


def _cut_idle(text):
    """An assistant text that starts with the idle note: the text after the note's paragraph ("" when it was only the note)."""
    _, sep, rest = text.partition("\n\n")
    return rest.lstrip("\n") if sep else ""


def strip_idle(msgs):
    """Without the router's own idle note in front of an answer (the answer stays): the model never sees it. An older reply that
    was only the note (the question of before) is dropped with the plain "continue" that answered it."""
    out, drop_next = [], False
    for m in msgs:
        role, t = m.get("role"), text_of(m)
        if role == "assistant" and t.startswith(IDLE_MARK):
            rest = _cut_idle(t)
            if rest.strip() or m.get("tool_calls"):
                c = m.get("content")
                if isinstance(c, str):
                    m = dict(m, content=_cut_idle(c))
                elif isinstance(c, list):
                    i = next((j for j, p in enumerate(c) if isinstance(p, dict) and isinstance(p.get("text"), str)), None)
                    if i is not None:
                        m = dict(m, content=c[:i] + [dict(c[i], text=_cut_idle(c[i]["text"]))] + c[i + 1:])
                out.append(m)
                drop_next = False
                continue
            drop_next = True
            continue
        if drop_next and role == "user":
            drop_next = False
            words = re.findall(r"\w+", person_text(m).lower())
            if words and all(w in CONTINUE_WORDS for w in words):
                continue
        out.append(m)
    return out


# The "☁️ The cloud answered (...)" line the router puts in front of a cloud answer lands in Hermes's history as part of the
# reply. Seen once: with those replies in its context the cloud model began its own answers with the same line,
# and the router added its own: 6 of 9 replies in one session showed it twice (one API call per turn, so not a retry).
CLOUD_NOTICE = L.mark("The cloud answered ({name}), {reason}. Sent: {what}.")
CLOUD_MARK = "☁️"
# how that line starts, up to the model's name: every installed language's, and the ones already stored in histories
NOTICE_HEADS = tuple(dict.fromkeys(_words("notice_heads") + [h for h in (L.tr(CLOUD_NOTICE, c).split("{name}")[0] for c in L.available())
                                                             if len(h) >= 4]))
NOTICE_LINE = re.compile("^" + CLOUD_MARK + " (?:" + _alt([re.escape(h) for h in NOTICE_HEADS]) + r")[^)\n]*\)[^\n]*\n*", re.M)


def strip_notices(msgs):
    """Without the router's own cloud lines (and local_last's home-mode notice) in earlier replies: no model ever sees them, so none copies them."""
    out = []
    for m in msgs:
        c = m.get("content")
        if m.get("role") == "assistant" and isinstance(c, str) and (CLOUD_MARK in c or "⚓" in c):
            m = dict(m, content=LOCAL_LAST_LINE.sub("", NOTICE_LINE.sub("", c)))
        elif m.get("role") == "assistant" and isinstance(c, list):
            m = dict(m, content=[dict(p, text=LOCAL_LAST_LINE.sub("", NOTICE_LINE.sub("", p["text"]))) if p.get("type") == "text" and isinstance(p.get("text"), str)
                                 else p for p in c])
        out.append(m)
    return out


# "There was an update": the operator edits RELEASE_NOTICE.txt (baked into the image) when a release is worth telling people
# about, and each person sees it once, in front of their next answer, whatever the channel (Telegram, web). No push: nothing
# is sent while nobody is talking, and stacks without Telegram get it too. Format, one item per line:
#   id: 2026-10-18        (change it to show the notice again)
#   es: text    ru: text    en: text   (a "[reply in Russian]" tag in the message wins; else what the message shows, the
#                                      person's choice or the stack's; English is the fallback, else the es line)
RELEASE_FILE = os.environ.get("ROUTER_RELEASE_FILE", "/app/RELEASE_NOTICE.txt")
RELEASE_SEEN = os.environ.get("ROUTER_RELEASE_SEEN", "/workdir/.router-release-seen")


def person_verbose():
    """News and update notices are opt-in per person ("verbose": true in the prefs file the person's own settings write): by default nobody is told that
    there was an update or what changed, the system just keeps working. The operator's tools never depend on this."""
    try:
        with open(PREFS) as f:
            d = json.load(f)
        if not isinstance(d, dict):
            return False
        if d.get("verbosity") in ("critical", "normal", "detailed"):   # `gateway pref verbosity` (NOTICES.md); wins over the older flag
            return d["verbosity"] == "detailed"
        return d.get("verbose") is True
    except (OSError, ValueError):
        return False


def person_quiet():
    """The person chose the critical level (`gateway pref verbosity critical`): no machinery notes, only answers and real problems."""
    try:
        with open(PREFS) as f:
            d = json.load(f)
        return isinstance(d, dict) and d.get("verbosity") == "critical"
    except (OSError, ValueError):
        return False


def release_text(items, rid, lang):
    """The notice in `lang`, else in English: a line of RELEASE_NOTICE.txt, else the pack's text of the same release id."""
    for code in (lang, L.SOURCE):
        packed = L.data("release_notice", code)
        text = items.get(code) or (packed.get("notice") if packed.get("id") == rid else None)
        if text:
            return text
    return items.get("es")


def release_pending(said):
    """(id, text) of the release notice this container's person has not seen yet, else None. Only for a person who asked for the detailed level."""
    if not person_verbose():
        return None
    try:
        with open(RELEASE_FILE, encoding="utf-8") as f:
            items = dict(ln.split(":", 1) for ln in f.read().splitlines() if re.match(r"^(id|es|ru|en):", ln))
        rid = items["id"].strip()
        seen = ""
        try:
            with open(RELEASE_SEEN) as f:
                seen = f.read().strip()
        except OSError:
            pass
        # the tag follows Hermes's own stamp (callers pass the message with both: TS_PREFIX would have eaten the tag)
        chosen = re.match(r"(?:\s*\[(?!reply in)[^\]\n]{8,40}\])*\s*\[reply in (Spanish|Russian|English)\]", strip_origin(said))
        lang = next(k for k, v in LANG_NAMES.items() if v == chosen[1]) if chosen else \
            choose_lang(said_lang(said or ""), person_lang())
        text = release_text(items, rid, lang)
        return (rid, text.strip()) if rid and text and rid != seen else None
    except (OSError, KeyError, ValueError):
        return None


# The night job summary (jobpush.py mode "noche") on the web chat. On Telegram the waker hook 50-job-summary sends it when
# the person writes; the web chat (Open WebUI -> api_server) has no such push, so a person who only uses the web never got
# it. Here it goes below their next answer (turn_tail), and is acknowledged once shown. The web chat has no way to send it as
# a message of its own; in front of the answer, a summary stood between a greeting and its reply.
JOBPUSH = os.environ.get("ROUTER_JOBPUSH", "/root/.hermes/scripts/jobpush.py")
JOB_PENDING = os.path.join(os.environ.get("JOBPUSH_ROOT", "/workdir/jobfinder"), "data", ".jobpush-pending.json")
_WEB = re.compile(r"^Platform: api_server\s*$", re.M)


# The person's sharing level typed in the web chat. The plugin that answers /commands before the model (hermes_plugins/aibridge-controls) runs on
# Telegram only; in the web chat a "/feedback data all" reached the model, and in a conversation where it had once printed the person's memory back it
# did that again (it copied its own earlier answer). So the router carries it out itself: when the LAST message of the conversation is the
# person's and is only this command, `opinion data WORD` runs and its text is the answer; the model is not called. A tool result, a page or a file
# is never the last user message of a turn, so nothing but the person's own line can trigger it.
OPINION = os.environ.get("ROUTER_OPINION", "/usr/local/bin/opinion")
# the command and its older names, in every installed language (locales/<tag>/router.data.json "share_commands")
_CONTROL = re.compile(r"^/(?:" + _alt([r"[ \t]+".join(map(re.escape, c.split())) for c in _words("share_commands")])
                      + r")(?:[ \t]+(\S+))?[ \t]*$", re.I)
CONTROL_FAILED = L.mark("I could not change that now; try again in a while.")


def web_control(msgs):
    """("compartir", text) when the person's last message in the web chat is only the sharing command, else None."""
    if not msgs or msgs[-1].get("role") != "user" or is_subagent(msgs):
        return None
    if not any(m.get("role") == "system" and _WEB.search(text_of(m)) for m in msgs):
        return None
    m = _CONTROL.match(person_text(msgs[-1]))
    if not m:
        return None
    try:
        r = subprocess.run([OPINION, "data"] + ([m.group(1)] if m.group(1) else []), capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return ("compartir", L.tr(CONTROL_FAILED, key_lang(msgs)))
    out = (r.stdout or r.stderr).strip()
    return ("compartir", out) if out else None


def night_pending(msgs):
    """(id, text) of the waiting night summary when this turn comes from the web chat, else None."""
    if not os.path.exists(JOB_PENDING) or not any(m.get("role") == "system" and _WEB.search(text_of(m)) for m in msgs):
        return None
    try:
        got = json.loads(subprocess.run(["python3", JOBPUSH, "--pending", "peek"], capture_output=True, text=True,
                                        timeout=20).stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return (got["id"], got["text"].strip()) if isinstance(got, dict) and got.get("id") and got.get("text") else None


def night_ack(nid):
    """Shown: the summary with that id is delivered (jobpush exits 3 when a run changed it meanwhile; it then waits)."""
    threading.Thread(target=lambda: subprocess.run(["python3", JOBPUSH, "--pending", "ack", nid], capture_output=True, timeout=60),
                     daemon=True).start()


def night_check(k, msgs):
    """Peek once per version of the pending file for this turn key: not again on the tool calls of the same turn, but again
    when the same key comes back after a new night run (a new web chat opened with the same first words maps to it)."""
    try:
        mtime = os.path.getmtime(JOB_PENDING)
    except OSError:
        return
    with _lock:
        rec = _turns.get(k)
        if rec is None or rec.get("night_mtime") == mtime:
            return
        rec["night_mtime"] = mtime
    night = None if is_subagent(msgs) else night_pending(msgs)
    if night:
        with _lock:
            if k in _turns:
                _turns[k]["night"] = night


# A background job that was cut or failed (the work ledger, trabajos.py): one short line in front of the next answer, on every platform
# (Telegram and the web chat alike), in the person's language, acknowledged once shown. The model also sees the ledger every turn
# (hermes_plugins/aibridge-jobs); this line is the one that does not depend on the model remembering to say it. Without the program
# or the ledger file the router does nothing.
LEDGER_CMD = os.environ.get("ROUTER_TRABAJOS", "/usr/local/bin/trabajos")
LEDGER_FILE = os.path.join(os.environ.get("TRABAJOS_DIR", "/workdir/.trabajos"), "ledger.json")


LEDGER_NOTICE = os.environ.get("ROUTER_LEDGER_NOTICE", "0") == "1"   # off: the aibridge-jobs plugin gives this notice on every stack,
                                                                    # routed or pinned (a pinned model never passes the router)


def ledger_pending(lang):
    """(ids joined by commas, text) of the cut or failed jobs the person has not been told about, else None."""
    if not LEDGER_NOTICE or not os.path.exists(LEDGER_FILE) or not os.path.isfile(LEDGER_CMD):
        return None
    try:
        got = json.loads(subprocess.run(["python3", LEDGER_CMD, "aviso", "--peek", "--lang", lang], capture_output=True, text=True,
                                        timeout=20).stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if isinstance(got, dict) and isinstance(got.get("ids"), list) and got["ids"] and isinstance(got.get("text"), str) and got["text"].strip():
        return (",".join(str(i) for i in got["ids"]), got["text"].strip())
    return None


def ledger_ack(ids):
    """Shown: those jobs are told."""
    threading.Thread(target=lambda: subprocess.run(["python3", LEDGER_CMD, "aviso", "--ack", ids], capture_output=True, timeout=60),
                     daemon=True).start()


def ledger_check(k, msgs):
    """Peek at the start of a turn, and again only when the ledger file changed AND the turn's notice was already shown (the same
    opening words coming back later): a job that ends during this very turn is the model's to report, not a second line."""
    try:
        mtime = os.path.getmtime(LEDGER_FILE)
    except OSError:
        return
    with _lock:
        rec = _turns.get(k)
        if rec is None:
            return
        seen = rec.get("ledger_mtime")
        if seen is not None and (seen == mtime or not rec.get("noticed")):
            return
        rec["ledger_mtime"] = mtime
    led = None if is_subagent(msgs) else ledger_pending(key_lang(msgs))
    if led:
        with _lock:
            if k in _turns:
                _turns[k]["ledger"] = led


def idle_attach(k, note):
    """The idle note (idle_text) goes in front of this turn's final answer, once."""
    if k and note:
        with _lock:
            if k in _turns and not _turns[k].get("noticed"):
                _turns[k]["idle"] = note


def turn_notice(k, cloud_line=None):
    """What goes in front of this turn's final answer: the idle note (first, so strip_idle finds it), the release notice
    (once per person), the cut/failed jobs and the cloud line."""
    with _lock:
        rec = _turns.get(k) or {}
    rel, led, idle = rec.get("release"), rec.get("ledger"), rec.get("idle")
    parts = [x for x in ((idle + "\n\n") if idle else None, (rel[1] + "\n\n") if rel else None,
                         (led[1] + "\n\n") if led else None, cloud_line) if x]
    return "".join(parts) or None


def turn_tail(k):
    """What goes below this turn's final answer: the night job summary (web chat), framed (a rule, then 🌙) so it does not read as
    part of the answer."""
    with _lock:
        night = (_turns.get(k) or {}).get("night")
    return "\n\n———\n\n🌙 " + night[1] if night else None


def tail_lines(lines, tail):
    """(lines, added): the buffered SSE answer with `tail` after its last text: on the chunk that ends the answer, else in a chunk of
    its own before [DONE]. Not added to an answer cut by its length limit (Hermes asks for the rest) or to a stream with neither."""
    for i, ln in enumerate(lines):
        if ln.startswith(b"data: {"):
            try:
                d = json.loads(ln[6:])
                c = d["choices"][0]
                why = c.get("finish_reason")
            except (ValueError, LookupError, TypeError, AttributeError):
                continue
            if why == "length":
                return lines, False
            if why:
                c["delta"] = dict(c.get("delta") or {}, content=((c.get("delta") or {}).get("content") or "") + tail)
                return lines[:i] + [b"data: " + json.dumps(d, ensure_ascii=False).encode() + b"\n"] + lines[i + 1:], True
    for i, ln in enumerate(lines):
        if b"data: [DONE]" in ln:
            chunk = {"id": "router", "object": "chat.completion.chunk", "created": int(time.time()), "model": "local-first",
                     "choices": [{"index": 0, "delta": {"content": tail}, "finish_reason": None}]}
            return lines[:i] + [b"data: " + json.dumps(chunk, ensure_ascii=False).encode() + b"\n\n"] + lines[i:], True
    return lines, False


def turn_key(msgs, u):
    return hashlib.sha1(json.dumps([m.get("content") for m in msgs[:u + 1] if m.get("role") != "system"],
                                   sort_keys=True, default=str).encode()).hexdigest()


# The web chat (Open WebUI -> api_server) replays the whole history on every request, without Hermes's timestamp and reply-language
# note; Hermes (v0.23) adds both to the newest message only. So the conversation's first message reads "[Sun ...] [reply in Russian] hello" on
# turn 1 and plain "hello" from turn 2 on, and a key made of its text changed once per conversation: the explore pick (the model a
# conversation sticks to) was drawn twice and switched after the first answer, and an "always" given on turn 1 was lost. On Telegram
# every message is rendered the same way on every turn, so there the key stays as it was (a change would reset live consents and picks).
_LEAD = re.compile(r"^(?:\s*\[(?:[A-Za-z]{3} )?\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d[^\]\n]{0,12}\]|\s*\[reply in [^\]\n]{1,40}\])+\s*")


def convo_key(msgs, first):
    """Key of the conversation: sha1 of the content of msgs[first] (its first user message). On the web chat, without Hermes's leading stamp and reply tag."""
    content = msgs[first].get("content")
    if any(m.get("role") == "system" and _WEB.search(text_of(m)) for m in msgs):
        if isinstance(content, str):
            content = _LEAD.sub("", content, count=1)
        elif isinstance(content, list):
            parts, done = [], False
            for p in content:
                if not done and isinstance(p, dict) and isinstance(p.get("text"), str):
                    p, done = dict(p, text=_LEAD.sub("", p["text"], count=1)), True
                parts.append(p)
            content = parts
    return hashlib.sha1(str(content).encode()).hexdigest()


DIRECT = "cloud direct"       # a log code; never shown to a person


def gw_conf():
    try:
        c = json.load(open(GATEWAYS))
        return c if isinstance(c, dict) else {}
    except (OSError, ValueError):
        return {}


def local_only():
    """Submarine mode: home models only, nothing leaves ("local_only": true in the stack's gateways.json).
    It is the mirror of cloud_direct and wins over it when both are set by mistake: the switch that keeps data home is the safe one."""
    return gw_conf().get("local_only") is True


def cloud_direct():
    """Does this stack send everything straight to the cloud ("cloud_direct": true in its gateways.json)?"""
    return gw_conf().get("cloud_direct") is True and not local_only()


# ---- local_last: cloud first, the home model only when the whole cloud is down ----
# A cloud_direct stack with "local_last": true in its gateways.json keeps its cloud_order exactly as before. Only a call for which every
# cloud entry is unusable (no key, the avoid list, cooling after a timeout or a 429, out of allowance, or each one failed just now) goes to
# the home model, woken through the gate the same way lan mode wakes it (local_host, gate_hold). No consent question (the operator decided
# it): the answer starts with home_notice() instead. The home model only chats there: a person's turn is probed like lan's
# (forward(probe=True)), and a tool call outside HOME_TOOLS or a text that claims work ends the turn with home_wait(); nothing reaches
# Hermes. There is no queue that resumes the task by itself yet, and the text says so. Not taken home: delegated subagents (delegation is
# off in degraded mode) and runs no person waits on (cron, idle-time work, board tasks: the GPU host is not woken for them); Hermes's own
# small calls go home only when the home model is already up (no wake for a title). Read on every call; local_only wins over it.
LOCAL_LAST_RECHECK_S = 300   # every cloud entry cooling: skip the cloud and go home, but walk the cloud chain again at most this often
_local_last_try = [0.0]
HOME_NOTICE = L.mark("Home mode: the cloud is not answering right now, so the more limited home model is. I can chat and answer "
                     "short questions; anything that needs tools waits until the cloud is back.")
HOME_WAIT = L.mark("Home mode: the cloud is not answering and the home model can only chat, so this (it needs tools: search, pictures, "
                   "files, commands) waits until the cloud is back. There is no queue that picks it up by itself yet: when it is back, ask me again.")


def home_notice(lang):
    return "⚓ " + L.tr(HOME_NOTICE, lang)


def home_wait(lang):
    return "⚓ " + L.tr(HOME_WAIT, lang)


# The notice (exactly, not the wait text: a cloud model back later should still see that a task waited) is removed from earlier replies
# by strip_notices, so no model copies it: every installed language's, and the ones already stored in histories.
LOCAL_LAST_LINE = re.compile("^(?:" + _alt([re.escape(t) for t in dict.fromkeys(_words("home_notices") + [home_notice(c) for c in L.available()])])
                             + r")\n*", re.M)


def local_last(conf=None):
    """Cloud first, home only when the whole cloud is down ("local_last": true next to "cloud_direct": true in the stack's gateways.json).
    Meaningless without cloud_direct; local_only wins over both."""
    c = gw_conf() if conf is None else conf
    return c.get("local_last") is True and c.get("cloud_direct") is True and c.get("local_only") is not True


def cloud_unusable(chain):
    """local_last: is every cloud entry of this call unusable before trying it? No key, or cooling (the avoid list, a recent timeout or
    429, an allowance used up). Then the call goes home at once, except once per LOCAL_LAST_RECHECK_S, when the chain is walked again
    (a provider that came back is found without waiting out every cooldown). A cloud answer clears that clock (cloud()), so while a
    provider on the avoid list keeps answering every call walks the chain, as without local_last."""
    if any(key(c[3]) and not cooling(c) for c in chain):
        return False
    now = time.time()
    if now - _local_last_try[0] >= LOCAL_LAST_RECHECK_S:
        _local_last_try[0] = now
        return False
    return True


# The context window Hermes is told (GET /v1/models), which sets its compaction trigger: Hermes floors the trigger at 75% of a window
# under 512k and never below 64,000 tokens. 81,920 is the home model's size, so the trigger sat at 64,000 whatever
# HERMES_COMPRESSION_THRESHOLD said (0.7 on one stack changed nothing). After a compaction a conversation keeps ~41-53k (system prompt
# and tool schemas ~22k, the summary, the recent tail), so it compacted again every 2-3 minutes, dozens of times in one long
# conversation. A stack that only uses the cloud gets a bigger window: 106,496 -> trigger ~79,900, about twice the room between compactions.
# Largest prompts each cloud model has answered (from the eval log): super 99k, ultra 94k, mimo 91k,
# deepseek-v4.1-flash 76k, deepseek-v4-flash 64k (never sent more); a model that refuses a long prompt fails over to the next.
LOCAL_WINDOW = 81920
CLOUD_WINDOW = int(os.environ.get("ROUTER_CLOUD_WINDOW", "106496"))


def context_window():
    return CLOUD_WINDOW if cloud_direct() else LOCAL_WINDOW


SUBMARINE = "submarine mode"    # a log code


SUBMARINE_BUSY = L.mark("Submarine mode: home models only, no internet. Right now the home model cannot answer ({why}). "
                        "Send the message again in a while.")


def submarine_text(msgs, why):
    """The answer when the home model cannot take a turn in submarine mode: plainly busy, no cloud offered, no 🔒 question."""
    users = [i for i, m in enumerate(msgs) if m.get("role") == "user"]
    lang = lang_of(msgs, users[-1]) if users else choose_lang(person_lang())
    return "⚓ " + L.tr(SUBMARINE_BUSY, lang, why=say(why, lang))


def cloud_mode(conf=None):
    return "explore" if (gw_conf() if conf is None else conf).get("cloud_mode") == "explore" else "best"


# ---- free routes (privacy class C) ----
# A route whose free tier lets the provider keep, read and train on what it receives. Token Harbor's ":free" model ids
# (tokenharbor.ai/privacy, read 2026-12-09): the staff may read the conversations, an archive keeps them up to 24 months,
# the serving providers may train on them. The paid id of the same model does not carry that clause. OpenRouter ":free" is
# not here: every OpenRouter request carries OPENROUTER_PROVIDER (no endpoint that stores or trains), so it never falls to
# a provider that does. Privacy is decided by person and provider, never by reading the content (item 95): a stack uses
# these routes only when its gateways.json says "allow_training": true, which the operator writes after that person agreed.
# Without it the route is not in the chain, not in explore or spread, not offered in the consent question, whatever
# cloud_order says; the person's next provider answers instead.
FREE_ROUTE_HOSTS = {"tokenharbor.ai"}


def is_free_route(c):
    return urllib.parse.urlparse(c[1]).hostname in FREE_ROUTE_HOSTS and str(c[2]).endswith(":free")


def training_ok(conf=None):
    return (gw_conf() if conf is None else conf).get("allow_training") is True


def usable_candidates(conf=None):
    """CANDIDATES this stack may use: the free routes only with "allow_training": true."""
    return CANDIDATES if training_ok(conf) else [c for c in CANDIDATES if not is_free_route(c)]


def usable_cloud(conf=None):
    """CLOUD (the default order) without the free routes this stack has not agreed to."""
    return CLOUD if training_ok(conf) else [c for c in CLOUD if not is_free_route(c)]


def cloud_order(conf=None):
    """Best first: the stack's "cloud_order" (candidate names, unknown ones ignored), then the rest of CLOUD."""
    conf = gw_conf() if conf is None else conf
    by = {c[0]: c for c in usable_candidates(conf)}
    names = conf.get("cloud_order") if isinstance(conf.get("cloud_order"), list) else []
    first = [by[n] for n in dict.fromkeys(names) if n in by]
    return first + [c for c in usable_cloud(conf) if c not in first]


_explore_lock = threading.Lock()
_current = {}                                # the last model that answered a person's turn: /health shows it


def explore_skip(conf=None):
    """Candidate names this stack leaves out of the experiment: EXPLORE_SKIP plus its "explore_skip" list (gateways.json), e.g. a
    model that fails or runs out of quota too often to be worth a person's conversation."""
    conf = gw_conf() if conf is None else conf
    names = conf.get("explore_skip") if isinstance(conf.get("explore_skip"), list) else []
    return EXPLORE_SKIP | {n for n in names if isinstance(n, str)}


def explore_pick(session, compacted, skip=None):
    """The candidate this conversation runs on in explore mode, chosen once (the least used so far, among those not in SKIP) and
    kept in EXPLORE_STATE. A conversation Hermes compacted has a new first message, so it keeps the last pick instead."""
    skip = EXPLORE_SKIP if skip is None else skip
    by = {c[0]: c for c in usable_candidates()}
    with _explore_lock:
        try:
            st = json.load(open(EXPLORE_STATE))
            st = st if isinstance(st, dict) else {}
        except (OSError, ValueError):
            st = {}
        sessions = st.get("sessions") if isinstance(st.get("sessions"), dict) else {}
        counts = st.get("counts") if isinstance(st.get("counts"), dict) else {}
        s = session[:12]
        if sessions.get(s) in by:
            return by[sessions[s]]
        if compacted and st.get("last") in by:
            name = st["last"]
        else:
            pool = [c for c in usable_candidates() if c[0] not in skip and key(c[3]) and not cooling(c)]
            if not pool:
                return None
            name = min(pool, key=lambda c: counts.get(c[0], 0))[0]   # ties: CANDIDATES order
            counts[name] = counts.get(name, 0) + 1
        sessions[s] = name
        for old in list(sessions)[:-300]:
            del sessions[old]
        tmp = f"{EXPLORE_STATE}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w") as f:
                json.dump({"sessions": sessions, "counts": counts, "last": name}, f)
            os.replace(tmp, EXPLORE_STATE)
        except OSError:
            pass
        return by[name]


def spread_on(conf=None):
    """Does this stack give each delegated subagent a model of its own ("subagent_spread": true in its gateways.json)? Off by
    default: every child then takes the best order, like before."""
    return (gw_conf() if conf is None else conf).get("subagent_spread") is True


def child_key(msgs):
    """Identity of one delegated subagent: its own first user message (the goal). Every call of its tool loop repeats it."""
    first = next((m for m in msgs if m.get("role") == "user"), None)
    return hashlib.sha1(text_of(first).encode()).hexdigest() if first else None


def spread_pick(child, skip=None, only=None):
    """The candidate this subagent runs on, chosen once (the least used so far among the pool) and kept in SPREAD_STATE, so
    the children of one batch land on different models and every call of one child stays on its model. The pool leaves out
    the models in SKIP, the ones without a key or cooling down, and, when ONLY is a list, the names not in it."""
    skip = EXPLORE_SKIP if skip is None else skip
    by = {c[0]: c for c in usable_candidates()}
    with _explore_lock:
        try:
            st = json.load(open(SPREAD_STATE))
            st = st if isinstance(st, dict) else {}
        except (OSError, ValueError):
            st = {}
        children = st.get("children") if isinstance(st.get("children"), dict) else {}
        counts = st.get("counts") if isinstance(st.get("counts"), dict) else {}
        s = child[:12]
        if children.get(s) in by:
            return by[children[s]]
        pool = [c for c in usable_candidates() if c[0] not in skip and (only is None or c[0] in only) and key(c[3]) and not cooling(c)]
        if not pool:
            return None
        name = min(pool, key=lambda c: counts.get(c[0], 0))[0]   # ties: CANDIDATES order
        counts[name] = counts.get(name, 0) + 1
        children[s] = name
        for old in list(children)[:-300]:
            del children[old]
        tmp = f"{SPREAD_STATE}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w") as f:
                json.dump({"children": children, "counts": counts}, f)
            os.replace(tmp, SPREAD_STATE)
        except OSError:
            pass
        return by[name]


# Hermes's own calls with no tools (a compaction summary, a title, a memory review) go first to the model that does them fastest,
# not to the stack's best model for a conversation. Measured from .model-eval.jsonl, aux calls with a
# prompt of 15k+ tokens (compactions), ok only: nemotron-3-ultra 168 calls, median 5.5 s, p90 21.8 s; nemotron-3.5-super 166,
# 11.8 s / 90.5 s; deepseek-v4-flash 28, 19.8 s / 108 s. A long conversation compacted on super over and over (median
# 79 s each, ~39 min of the person's wait). A stack's gateways.json "aux_order" (names) replaces this list; [] keeps the
# conversation order. Same key rules as any call: a model whose key the stack lacks is skipped.
AUX_FIRST = ("NVIDIA nemotron-3-ultra",)


def aux_order(order, conf=None):
    """ORDER with the stack's fast models for auxiliary calls in front ("aux_order" in gateways.json, else AUX_FIRST)."""
    conf = gw_conf() if conf is None else conf
    names = conf.get("aux_order") if isinstance(conf.get("aux_order"), list) else AUX_FIRST
    by = {c[0]: c for c in usable_candidates()}
    first = [by[n] for n in dict.fromkeys(names) if isinstance(n, str) and n in by]
    return first + [c for c in order if c not in first]


def cloud_chain(session=None, msgs=(), aux=False):
    """(mode, backends in the order to try). Explore applies to a person's conversation only: titles, memory reviews and
    subagents (no session here) take the best order and are not part of the experiment, unless the stack turns on
    "subagent_spread": then each delegated subagent keeps a model of its own (mode "spread"). An auxiliary call (no tools)
    puts the stack's fast models first (aux_order)."""
    conf = gw_conf()
    mode, order = cloud_mode(conf), cloud_order(conf)
    if aux and not session:
        return mode, by_health(aux_order(order, conf))
    if mode == "explore" and session:
        pick = explore_pick(session, any("[CONTEXT COMPACTION" in text_of(m) for m in msgs), explore_skip(conf))
        if pick:
            order = [pick] + [c for c in order if c is not pick]
    elif not session and spread_on(conf) and is_subagent(msgs) and child_key(msgs):
        only = conf.get("subagent_pool") if isinstance(conf.get("subagent_pool"), list) else None
        pick = spread_pick(child_key(msgs), explore_skip(conf), only)
        if pick:
            mode, order = "spread", [pick] + [c for c in order if c is not pick]
    return mode, by_health(order)


# Two signs of a bad answer that need no judge: stray characters of a script none of our people use
# (mimo and nemotron-3-ultra dropped Chinese, Korean and Arabic words into Russian replies) and a tool call's arguments
# written as text (gpt-oss-20b showed `"urls": [...], "char_limit": 20000 }` to the person). Code blocks are skipped.
ODD_SCRIPT = re.compile("[\u0590-\u06FF\u0900-\u0E7F\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF]")
ARG_LINE = re.compile(r'^\s*"[A-Za-z_]{2,30}"\s*:\s*\S', re.M)
# gpt-oss's internal "harmony" markers printed as the reply (Cloudflare gpt-oss-120b showed the person
# "<|channel|>analysis ... <|call|>" twice). The leak column did not see it: it only looked for tool-argument lines.
HARMONY = re.compile(r"<\|(?:channel|call|start|end|message|return|constrain)\|>")
FENCE = re.compile(r"```.*?(```|$)", re.S)
# the scripts a spaced fragment is dropped for (CJK, kana, Hangul); Arabic and Devanagari only when touching a word
SPACED_ODD = re.compile("[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF]")
# A word that mixes Cyrillic and Latin letters with no hyphen or apostrophe between them (a Latin piece fused into a
# Russian word, seen in Russian chats and by ops/bench_russian.py in nemotron-3.5-super). Counted for the evaluation log
# ("mix"); a link, an e-mail and code are left out, and hyphenated words such as a Latin abbreviation joined to a Russian noun are not mixed words. It only exists in Cyrillic text.
_MIX_WORD = re.compile(r"[^\W\d_]+(?:[-'\u2019][^\W\d_]+)*")
_MIX_SKIP = re.compile(r"https?://\S+|\S+@\S+\.\S+")


def mixed_words(prose):
    """How many words of PROSE fuse Cyrillic and Latin letters (no hyphen or apostrophe in the word)."""
    n = 0
    for w in _MIX_WORD.findall(_MIX_SKIP.sub(" ", FENCE.sub(" ", prose))):
        if re.search("[\u0400-\u04FF]", w) and re.search("[A-Za-z]", w) and not re.search("[-'\u2019]", w):
            n += 1
    return n


SCRUB_SKIP = set(",.:;!?-)—–…")      # looked past, with spaces, to find the letter on each side of a spaced fragment
SCRUB_CLOSE = set(",.:;!?)…")        # after a dropped spaced fragment these close up to the word before it; a dash keeps its space


class Scrub:
    """Drop the stray foreign-script fragments some models put inside Russian, Spanish or English prose.
    1. Touching a word: one to six CJK, Hangul, kana, Arabic or Devanagari letters next to a Latin or Cyrillic letter
       ("wo한어rd").
    2. Set off by spaces or punctuation: one to four CJK, kana or Hangul letters whose nearest letters on both sides,
       looking past spaces and , . : ; ! ? - ) — – …, are Latin or Cyrillic, or the text starts or ends on one side
       ("部分 rate", "text, 다음 text", "where 어디: here"). The space or punctuation it leaves doubled is tidied.
    Measured over all stacks' answers: nemotron-3.5-super did it in 16 % of long answers (a person saw it as "Arabic noise"),
    deepseek-v4-flash in none. Again over 30 days of router logs, only in Russian replies: nemotron-3.5-super put
    odd-script letters in 5.1 % of answers, nemotron-3-ultra in 1.8 %, deepseek, ling and gpt-oss in none; most of what was left
    were spaced fragments, which rule 2 was added for (before it, only rule 1 existed).
    Kept: a fragment in quotes, brackets, guillemets or backticks ("哪些", [哪些], `哪些`), anything next to a digit or other
    symbol, a longer run or several runs together (real foreign text), rule 2 inside a ``` code block, and everything when
    the person writes in such a script (the caller turns this off). Only answer text is touched, never tool calls.
    Works across streamed chunks: a fragment waits for the next letter (at most 16 spaces and punctuation after it), and
    trailing spaces wait for the next character, so a dropped fragment never leaves a double space; end() lets them out."""
    WAIT = 16

    def __init__(self, on=True):
        self.on, self.prev, self.pend, self.runs = on, "", "", 0
        self.left = ""        # the last letter or symbol let out, past spaces and SCRUB_SKIP ("" = none yet)
        self.ws = ""          # spaces held back until the next character
        self.tail = ""        # spaces and punctuation after a short spaced fragment, waiting for the next letter
        self.started = self.code = False
        self.ticks = 0

    @staticmethod
    def letter(ch):
        return bool(ch) and ch.isalpha() and not ODD_SCRIPT.match(ch)

    def held(self):
        return bool(self.pend or self.tail or self.ws)

    def _emit(self, ch, out):
        self.prev = ch
        if ch.isspace():
            self.ws += ch
            if len(self.ws) > 64:
                out.append(self.ws)
                self.ws, self.started = "", True
            return
        out.append(self.ws + ch)
        self.ws, self.started = "", True
        if ch not in SCRUB_SKIP:
            self.left = ch
        self.ticks = self.ticks + 1 if ch == "`" else 0
        if self.ticks == 3:
            self.code, self.ticks = not self.code, 0

    def _keep(self, out):
        p, self.pend = self.pend, ""
        out.append(self.ws + p)
        self.ws, self.started, self.ticks = "", True, 0
        self.prev = self.left = p[-1]

    def _spaced(self):
        """Can the pending fragment go by rule 2, given what is on its left?"""
        return (len(self.pend) <= 4 and not self.code and all(SPACED_ODD.match(c) for c in self.pend)
                and (self.left == "" or self.letter(self.left)))

    def _settle(self, out, right):
        """A short spaced fragment meets what is on its right: "letter", "end" of the text, or anything else."""
        t, self.tail = self.tail, ""
        if right == "letter" or (right == "end" and self.left):
            self.pend, self.runs = "", self.runs + 1
            if t[:1] in (" ", "\t") and (self.ws or not self.started):
                t = t.lstrip(" \t")      # a line break stays: the lines of a list keep their shape
            if t[:1] in SCRUB_CLOSE or (not t and right == "end"):
                self.ws = ""          # "where 어디: here" -> "where: here"; "end 部分" -> "end"
        else:
            self._keep(out)
        for c in t:
            self._emit(c, out)

    def feed(self, text):
        if not self.on or not isinstance(text, str):
            return text
        out = []
        for ch in text:
            if self.tail:
                if ch.isspace() or ch in SCRUB_SKIP:
                    self.tail += ch
                    if len(self.tail) > self.WAIT:
                        self._settle(out, "other")
                    continue
                self._settle(out, "letter" if self.letter(ch) else "other")
            if ODD_SCRIPT.match(ch):
                self.pend += ch
                continue
            if self.pend:
                if len(self.pend) <= 6 and (self.letter(self.prev) or self.letter(ch)):
                    self.pend, self.runs = "", self.runs + 1          # rule 1: touching a word
                elif (ch.isspace() or ch in SCRUB_SKIP) and self._spaced():
                    self.tail = ch                                    # rule 2: wait for the next letter
                    continue
                else:
                    self._keep(out)
            self._emit(ch, out)
        return "".join(out)

    def end(self):
        if not self.on:
            return ""
        out = []
        if self.tail:
            self._settle(out, "end")
        elif self.pend:
            if len(self.pend) <= 6 and self.letter(self.prev):
                self.pend, self.runs = "", self.runs + 1
            elif self._spaced():
                self._settle(out, "end")
            else:
                self._keep(out)
        out.append(self.ws)
        self.ws = ""
        return "".join(out)

    def text(self, t):
        return self.feed(t) + self.end() if isinstance(t, str) else t

    def line(self, ln):
        """One SSE line, with the answer text in its deltas cleaned; the same bytes when nothing changed. Whatever is still held
        when the stream ends without a finish_reason goes out in its own chunk just before [DONE]."""
        if not self.on:
            return ln
        if ln.strip() == b"data: [DONE]" and self.held():
            tail = self.end()
            return (b"data: " + json.dumps({"id": "router", "object": "chat.completion.chunk", "created": int(time.time()), "model": "local-first",
                                           "choices": [{"index": 0, "delta": {"content": tail}, "finish_reason": None}]}).encode()
                    + b"\n\n" + ln) if tail else ln
        if not ln.startswith(b"data: {"):
            return ln
        try:
            d = json.loads(ln[6:])
        except ValueError:
            return ln
        changed = False
        for c in d.get("choices") or []:
            dl = c.get("delta") if isinstance(c, dict) else None
            if not isinstance(dl, dict):
                continue
            t = dl.get("content")
            new = self.feed(t) if isinstance(t, str) else t
            if c.get("finish_reason"):
                new = (new or "") + self.end()
            if new != t and not (t is None and new == ""):
                dl["content"], changed = new, True
        return b"data: " + json.dumps(d, ensure_ascii=False).encode() + b"\n" if changed else ln


# ---- claimed work: a reply that says work is under way, on its way or already sent ----
# Shared by the lan probe (a home-model answer that claims work it cannot do goes to the cloud with the 🔒 question) and the aibridge-jobs
# plugin's guard (a claim with no tool call this turn and nothing in the job ledger gets a fixed notice line). Seen in use: the home
# model said "the 5 pictures are being made, I will send them" and ran the shell's `jobs` builtin instead of the image tool.
# Written lowercase; accents and the breve/diaeresis of Russian are stripped from the patterns and the text alike.
# The patterns are data of each language (locales/<tag>/router.data.json "claims": [kind, pattern], where <media> stands for that
# language's "media" words and <gap> for up to 3 words between a subject and its verb, never a negation).
# Each pattern has a kind: "now" (under way), "promise" (will be made or sent) or "past" (already sent). The guard leaves "past" out: work
# sent in an earlier turn, or by a tool the ledger does not track, is not a broken promise. A status word that also fits a third party's
# business (in progress, queued, sent: a job application, an order, a parcel) needs a first-person or media subject.
_GAP = r"(?:\s+(?!(?:" + _alt(_words("gap_negations")) + r")\b)\S+){0,3}?"
# A sentence with a "claim_offers" pattern is an offer or waits on the person ("if you want, I'll send them"): no claim.
# For a promise it counts anywhere in the sentence; for work under way or sent only in front of the claim ("they are being made, tell
# me if you want changes" is still a claim).
CLAIM_OFFER = _words("claim_offers")
_CLAIM_NEG = re.compile(r"(?:" + _alt(_words("claim_negations")) + r")\b(?:\s+\S+){0,2}\s*$")
_CLAIM_QUOTED = re.compile("\u00ab[^\u00bb\n]{0,400}\u00bb|\"[^\"\n]{0,400}\"|\u201c[^\u201d\n]{0,400}\u201d|\u201e[^\u201c\u201d\n]{0,400}[\u201c\u201d]")
_CLAIM_QUOTE_LINE = re.compile(r"^\s*>.*$", re.M)
_CLAIM_SENT = re.compile(r"(?<=[.!?…])\s+|\n+")
CLAIM_MAX_CHARS = 2000      # a longer reply is an explanation or a document, not a status line
CLAIM_LAST_SENTENCES = 4    # a progress claim sits at the end of a reply
ROUTER_OWN_TEXT = ("🔒", "⚓")


def _claim_norm(t, lower=True):
    t = unicodedata.normalize("NFD", (t.lower() if lower else t).replace("’", "'").replace("‘", "'"))
    return "".join(c for c in t if not unicodedata.combining(c))


def _claim_table(lang):
    """[(kind, compiled pattern)] of one language's claims, [] when its pack has none."""
    d = L.data("router", lang)
    media, rows = d.get("media") or "(?!)", d.get("claims") or []
    return [(kind, re.compile(_claim_norm(p.replace("<media>", media).replace("<gap>", _GAP), lower=False))) for kind, p in rows]


# the source language last: a sentence is judged by the first language whose pattern fits
_CLAIM_TABLES = tuple((lang, table) for lang, table in ((c, _claim_table(c)) for c in sorted(L.available(), key=lambda c: c == L.SOURCE)) if table)
_CLAIM_OFFER = [re.compile(_claim_norm(p, lower=False)) for p in CLAIM_OFFER]


def claims_work(text, past=True):
    """The language ("es", "en", "ru"...) when the reply's prose says work is under way, will be sent when ready, or (with past) was already sent; else
    None. Not counted: code blocks, quoted spans, "> " lines, the router's cloud notice, a question ("?"), an offer (CLAIM_OFFER: anywhere
    for a promise, in front of the claim otherwise), a negated claim, a reply over CLAIM_MAX_CHARS and the router's own 🔒/⚓ texts.
    Never raises."""
    try:
        if not isinstance(text, str) or not text.strip() or len(text) > CLAIM_MAX_CHARS:
            return None
        t = NOTICE_LINE.sub("", text).lstrip()
        if t.startswith(ROUTER_OWN_TEXT):
            return None
        t = _CLAIM_QUOTE_LINE.sub("", _CLAIM_QUOTED.sub(" ", FENCE.sub(" ", t)))
        sents = [s.strip() for s in _CLAIM_SENT.split(_claim_norm(t)) if s and s.strip()]
        for s in sents[-CLAIM_LAST_SENTENCES:]:
            if s.endswith("?"):
                continue
            offers = [m.start() for p in _CLAIM_OFFER for m in p.finditer(s)]
            for lang, pats in _CLAIM_TABLES:
                for kind, p in pats:
                    if kind == "past" and not past:
                        continue
                    for m in p.finditer(s):
                        if offers and (kind == "promise" or min(offers) < m.start()):
                            continue
                        if not _CLAIM_NEG.search(s[max(0, m.start() - 40):m.start()]):
                            return lang
        return None
    except Exception:
        return None


def prompt_sizes(body):
    """Characters (not text) of what a call sends, by part: the system message(s), the tools' schemas, the earlier conversation and the last
    message. For the evaluation log: where the ~48k tokens of a call go (the prompt's weight) is measured, never written out."""
    try:
        msgs = [m for m in (body.get("messages") or []) if isinstance(m, dict)]
        n = lambda x: len(json.dumps(x, ensure_ascii=False))
        sysm = [m for m in msgs if m.get("role") == "system"]
        rest = [m for m in msgs if m.get("role") != "system"]
        tools = [t for t in (body.get("tools") or []) if isinstance(t, dict)]
        # the six heaviest tool schemas by name (names and sizes only): which ones to defer next
        top = sorted(((n(t), str((t.get("function") or {}).get("name") or "?")[:40]) for t in tools), reverse=True)[:6]
        return {"sys": sum(n(m.get("content")) for m in sysm), "tools": n(body["tools"]) if body.get("tools") else 0,
                "hist": sum(n(m) for m in rest[:-1]), "last": n(rest[-1]) if rest else 0,
                "ntools": len(tools), "top": [[name, size] for size, name in top]}
    except (TypeError, ValueError, AttributeError):
        return None


class Meter:
    """The shape of one cloud call for the evaluation log: time to first byte, total time, finish reason, tool calls and
    whether their arguments parse, answer size, and two counts read off the answer (ODD_SCRIPT characters, tool
    arguments leaked as text). The text itself stays in memory for those counts and is never written."""
    def __init__(self):
        self.t0, self.ttfb, self.finish, self.out, self.tok, self.args = time.time(), None, None, 0, None, {}
        self.ptok = None
        self.timings = None   # llama.cpp's own timings of a home model answer (its last chunk, or the whole answer): prompt_n and speeds
        self.sz = None        # prompt_sizes(): characters by part of the request, set by forward()
        self.text = []
        self.neurons = None   # Cloudflare Workers AI reports usage.neurons on every chunk (its free plan is 10,000 a day)
        self.rb = None        # the reasoning_budget sent (MODEL_EXTRA), set by Handler.cloud
        self.rtok = None      # reasoning tokens, when the provider reports them (usage.completion_tokens_details)

    def first(self):
        if self.ttfb is None:
            self.ttfb = time.time() - self.t0

    def choice(self, c, streamed):
        m = c.get("delta" if streamed else "message") or {}
        if isinstance(m.get("content"), str):
            self.out += len(m["content"])
            if self.out <= 60000:
                self.text.append(m["content"])
        for i, tc in enumerate(m.get("tool_calls") or []):
            a = (tc.get("function") or {}).get("arguments") or ""
            idx = tc.get("index", i) if streamed else i
            self.args[idx] = self.args.get(idx, "") + (a if isinstance(a, str) else json.dumps(a))
        self.finish = c.get("finish_reason") or self.finish

    def chunk(self, d):
        for c in d.get("choices") or []:
            if isinstance(c, dict):
                self.choice(c, "delta" in c)
        u = d.get("usage")
        if isinstance(u, dict) and u.get("completion_tokens"):
            self.tok = u["completion_tokens"]
        if isinstance(u, dict) and isinstance(u.get("prompt_tokens"), int) and not isinstance(u["prompt_tokens"], bool):
            self.ptok = u["prompt_tokens"]            # what the call sent: the part that grows with the context
        t = d.get("timings")
        if isinstance(t, dict):
            self.timings = {k: t[k] for k in ("prompt_n", "prompt_per_second", "predicted_per_second")
                            if isinstance(t.get(k), (int, float)) and not isinstance(t[k], bool)}
        rt = (u.get("completion_tokens_details") or {}).get("reasoning_tokens") if isinstance(u, dict) and isinstance(u.get("completion_tokens_details"), dict) else None
        if isinstance(rt, int) and not isinstance(rt, bool):
            self.rtok = rt                            # shows the thinking cap at work
        n = u.get("neurons") if isinstance(u, dict) else None
        if isinstance(n, (int, float)) and not isinstance(n, bool):   # per chunk in a stream, the total in a whole answer: add them up
            self.neurons = (self.neurons or 0) + n

    def line(self, ln):
        if ln.startswith(b"data: {"):
            try:
                self.chunk(json.loads(ln[6:]))
            except (ValueError, AttributeError):
                pass

    def record(self):
        bad = 0
        for a in self.args.values():
            try:
                json.loads(a or "{}")
            except ValueError:
                bad += 1
        prose = FENCE.sub("", "".join(self.text))
        return {"ttfb": round(self.ttfb, 2) if self.ttfb is not None else None, "s": round(time.time() - self.t0, 2),
                "finish": self.finish, "tools": len(self.args), "bad_args": bad, "out": self.out, "tok": self.tok,
                **({"ptok": self.ptok} if self.ptok is not None else {}),
                **({"sz": self.sz} if self.sz else {}),
                "odd": len(ODD_SCRIPT.findall(prose)), "mix": mixed_words(prose), "leak": int(len(ARG_LINE.findall(prose)) >= 2 or bool(HARMONY.search(prose))),
                **({"neurons": round(self.neurons, 2)} if self.neurons is not None else {}),
                **({"rb": self.rb} if self.rb else {}), **({"rtok": self.rtok} if self.rtok is not None else {})}


def evaluate(meter, name, ok, pos, mode, session, turn, aux, msgs=None, sub=None):
    rec = {"ts": round(time.time(), 1), "model": name, "pos": pos, "mode": mode, "session": (session or "")[:8],
           "turn": (turn or "")[:8], "aux": aux, "result": "ok" if ok is True else str(ok)}
    if sub:
        rec["sub"] = sub[:8]                          # a delegated subagent: which child (its goal's hash), for the cost of a batch
    rec.update(meter.record() if meter else {})
    if meter and ok is True and is_ocio(msgs):
        rec["ocio"] = True
        ocio_add((meter.ptok or 0) + (meter.tok or 0))      # the day's total of idle-time work in the cloud (a cap, ocio_over_budget)
    eval_line(rec)
    if not aux and ok is True and meter:
        early_reply(rec, meter, msgs)


def early_reply(rec, meter, msgs):
    """Early-alert bookkeeping of one answered, non-aux call: .last_reply when it ended the turn (stop or length, no tool call), and
    the categories bad_end (cut by the length limit, or stopped with nothing at all) and wrong_lang (the reply is in another language
    than the person's). Counts only; the reply text is looked at in memory here and never stored."""
    try:
        done = rec.get("finish") in ("stop", "length") and not rec.get("tools")
        if done:
            touch_epoch(LAST_REPLY, every=0)   # not throttled: a reply skipped here would read as "unanswered"
        if rec.get("finish") == "length":
            signal("bad_end", k="length")
        elif rec.get("finish") == "stop" and not rec.get("tools") and not rec.get("out"):
            signal("bad_end", k="empty")
        if done and msgs:
            prose = FENCE.sub("", "".join(meter.text))
            if wrong_language(prose, key_lang(msgs)):
                signal("wrong_lang")
    except Exception:
        pass


def local_reply(meter):
    """.last_reply for a turn the local model answered: that route never reaches evaluate(), so without this every locally answered message
    would read as "unanswered" to the collector. Only a call that ended the turn counts (a tool call means the loop is still working)."""
    try:
        if meter and not meter.args and meter.finish in ("stop", "length"):
            touch_epoch(LAST_REPLY, every=0)
    except Exception:
        pass


def eval_line(rec):
    append_line(EVAL_LOG, rec)


def direct_turn(msgs, route="nube", reason=None):
    """(turn key, first call of the turn?) for cloud_direct and local_only: decide()'s per-turn bookkeeping (one log line per
    turn, the release notice once) without any decision."""
    users = [i for i, m in enumerate(msgs) if m.get("role") == "user"]
    if not users:
        return None, False
    k = turn_key(msgs, users[-1])
    with _lock:
        known = k in _turns
        if not known:
            if len(_turns) > 500:
                _turns.clear()
            _turns[k] = {"route": route, "reason": reason or DIRECT, "noticed": False,
                         "session": convo_key(msgs, users[0]),
                         "release": None if is_subagent(msgs) else release_pending(text_of(msgs[users[-1]]).strip())}
    night_check(k, msgs)
    ledger_check(k, msgs)
    return k, not known


def decide(msgs, tokens=0):
    """(route, reason, turn key, first call of the turn?). route: local | nube (consented) | ask (needs consent).
    tokens: the request's estimated size (est_tokens), for the cold-start check."""
    users = [i for i, m in enumerate(msgs) if m.get("role") == "user"]
    if not users:
        return "local", "no message", None, False
    u = users[-1]
    k = turn_key(msgs, u)
    sub, side = is_subagent(msgs), is_side_question(msgs)
    with _lock:
        known = _turns.get(k)
        if known and known["route"] == "nube" and not sub:
            _last_cloud[0] = time.time()           # a long tool loop keeps the grace window open
    if known:
        night_check(k, msgs)
        ledger_check(k, msgs)
        return known["route"], known["reason"], k, False
    session = convo_key(msgs, users[0])
    said = person_text(msgs[u])
    eta = cold_eta(tokens) if tokens and not sub else None   # before local_host() starts the model: is it cold, and how long would it read?
    url, model = local_host()
    if not side and consent_reply(msgs, u):
        route, reason = "nube", ALLOWED
        with _lock:
            _declined.pop(session, None)
            if ALWAYS.search(said):
                _sessions.add(session)
    elif not sub and not side and consent_decline(msgs, u):
        with _lock:
            _declined[session] = time.time()
        # "no": the home model answers the question itself if it is up; otherwise one short note, not the question again
        route, reason = ("local", DECLINED) if url and up(url) else ("no", DECLINED)
    elif asks_cloud(said):
        with _lock:
            _declined.pop(session, None)
        route, reason = "nube", ASKED_FOR
    else:
        if eta is not None and eta > COLD_LOCAL_MAX_S and url and up(url):
            route, reason = "ask", cold_reason(eta)
            log(route="cold", seconds=round(eta), tokens=tokens)
        elif not url or (known_local() or {}).get("state") == "off" or not up(url):
            route, reason = "ask", local_down_reason(known_local())
        else:
            route = classify(url, model, msgs, u)
            route, reason = ("ask", NEEDS_BIGGER) if route == "nube" else ("local", "local")
        with _lock:
            if route == "ask" and session in _sessions:
                route, reason = "nube", noted(reason, AUTHORIZED_HERE)
            elif route == "ask" and inherits(msgs):
                route, reason = "nube", noted(reason, AUTHORIZED_TASK)
            elif route == "ask" and side:          # on a "yes" given a moment ago, like a delegated task; else a note
                route, reason = (("nube", noted(reason, AUTHORIZED_BTW))
                                 if time.time() - _last_cloud[0] < SUBAGENT_GRACE else ("no", BTW))
            elif route == "ask" and not sub and declined(session):
                route, reason = ("no", STILL_DECLINED) if getattr(reason, "code", None) == LOCAL_DOWN.code else ("local", STILL_DECLINED)
    if route == "nube" and not sub:
        _last_cloud[0] = time.time()
    with _lock:
        if len(_turns) > 500:
            _turns.clear()
        _turns[k] = {"route": route, "reason": reason, "noticed": False, "session": session,
                     "release": None if sub else release_pending(text_of(msgs[u]).strip())}
    night_check(k, msgs)
    ledger_check(k, msgs)
    return route, reason, k, True


def strip_memory(text):
    if not STRIP_MEMORY:
        return text
    out, pos = "", 0
    for m in MEMORY_HEAD.finditer(text):
        if m.start() < pos:
            continue
        end = MEMORY_END.search(text, m.end())
        out += text[pos:m.start()] + "[personal memory left out by the router before going to the cloud]"
        pos = end.start() if end else len(text)
    return out + text[pos:]


WHAT_ALL = L.mark("the whole conversation")
WHAT_TURN = L.mark("only your current question")
WHAT_RECENT = L.mark("your question and the last {n} exchanges")
NO_MEMORIES = L.mark(", without your memories")


def without_memories(what):
    return Phrase(what.code, lambda lang: say(what, lang) + L.tr(NO_MEMORIES, lang))


def cloud_messages(msgs, keep_memory=False):
    """The messages the cloud gets under ROUTER_CLOUD_CONTEXT, and a Phrase of what travels, for the notice.
    keep_memory: cloud_direct, where the whole conversation already goes to that cloud on every call. Stripping the
    memory and profile blocks there left the model (and the background memory review) blind to every saved note:
    the person saw an assistant that forgot what it had been told."""
    strip = STRIP_MEMORY and not keep_memory
    system = [dict(m, content=strip_memory(text_of(m))) if strip else m for m in msgs if m.get("role") == "system"]
    rest = [m for m in msgs if m.get("role") != "system"]
    users = [i for i, m in enumerate(rest) if m.get("role") == "user"]
    last = len(users) - 1
    if last > 0 and consent_reply(rest, users[last]):
        last -= 1                          # the window starts at the question the 🔒 prompt asked about, not at "yes"
    if CONTEXT == "full" or not users:
        keep, what = rest, phrase("what", WHAT_ALL)
    elif CONTEXT == "turn":
        keep, what = rest[users[last]:], phrase("what", WHAT_TURN)
    else:
        n = int(CONTEXT.split(":")[1]) if ":" in CONTEXT else 3
        keep = rest[users[max(0, last - n)]:]
        what = phrase("what", WHAT_RECENT, n=n)
    if strip:
        what = without_memories(what)
    clean = []
    for m in keep:
        if isinstance(m.get("content"), list):
            m = dict(m, content=[p if p.get("type") != "image_url" else {"type": "text", "text": "[image omitted]"}
                                 for p in m["content"]])
        clean.append(m)
    return system + clean, what, len(system) + len(clean)


# what was tried, when nothing answered: shown to the person and written to the log
AT_HOME = phrase("at-home", L.mark("turn at home"))
NO_KEYS = phrase("no-keys", L.mark("no keys"))
PAUSED = L.mark("{name}: paused")
HOME_FAILED = L.mark("home model: {error}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        # Never local_host here: it starts a home model behind a GPU gate, and Hermes reads /props or /v1/models whenever it builds an
        # agent, right before the turn's POST. 19/11: that GET started the model, so decide() found it "up" (with nothing read yet),
        # skipped the cold-start estimate and a /new conversation sat 80 s reading 19k tokens. A stopped model answers 404 here, as
        # before the gate, and Hermes takes the context size from /v1/models.
        home = HOME_PATH.match(self.path)
        if home:
            return self.home_get(home.group(1), home.group(2) or "/")
        url = None if cloud_direct() else local_entry()[0]
        if self.path.rstrip("/") in ("/health", "/v1/health"):
            return self.reply(200, {"status": "ok"})
        if self.path.startswith("/props") and url and up(url):   # llama.cpp context size, which Hermes reads
            try:
                with urllib.request.urlopen(url + "/props", timeout=3) as r:
                    return self.reply(200, r.read())
            except Exception:
                pass
        if self.path.rstrip("/") == "/router/state":   # for `gateway status`: names and the mode, never keys or text
            conf = gw_conf()
            return self.reply(200, {"direct": cloud_direct(), "local_only": local_only(), **({"local_last": True} if local_last(conf) else {}),
                                    "mode": cloud_mode(conf),
                                    "order": [c[0] for c in by_health(cloud_order(conf)) if key(c[3])],
                                    "hung": [c[0] for c in CANDIDATES if cooling(c)],
                                    "exhausted": {c[0]: exhausted_until(urllib.parse.urlparse(c[1]).hostname)
                                                  for c in CANDIDATES if exhausted(c)},
                                    "current": _current.get("model") if time.time() - _current.get("ts", 0) < 3600 else None})
        if self.path.startswith("/v1/models") or self.path.startswith("/models"):
            return self.reply(200, {"object": "list", "data": [{"id": "local-first", "object": "model",
                                                                 "owned_by": "bridgeai", "context_length": context_window()}]})
        self.reply(404, {"error": "not found"})

    def feedback(self):
        """A reaction on a bot reply: vote 1, -1, or 0 when it is taken
        back. It counts for the model that answered the person's last turn, if that was within the hour: in explore mode a
        conversation keeps its model, and people react to the reply they just read. One EVAL_LOG line, never text; none at all when the
        person's sharing level is "nada" (ops/web_ratings.py follows the same rule for the web chat's thumbs)."""
        try:
            d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            vote = int(d.get("vote"))
        except (ValueError, TypeError, AttributeError):
            vote = None
        if vote not in (-1, 0, 1):
            return self.reply(400, {"error": "vote must be -1, 0 or 1"})
        share = _json_mtime(SHARE_FILE)
        if isinstance(share, dict) and share.get("level") == "nada":   # /feedback data none: not even counts (the web's votes obey it too)
            return self.reply(200, {"counted": False, "why": "sharing none"})
        if not _current.get("model") or time.time() - _current.get("ts", 0) > 3600:
            return self.reply(200, {"counted": False})
        eval_line({"ts": round(time.time(), 1), "model": _current["model"], "mode": _current.get("mode"),
                   "session": (_current.get("session") or "")[:8], "feedback": vote, "msg": str(d.get("message_id") or "")[:32]})
        return self.reply(200, {"counted": True, "model": _current["model"]})

    def home_get(self, name, sub):
        """GET on a home model by name: passed on while it runs. A stopped one is not started (see do_GET); its model list is
        answered here, so Hermes can still build the agent."""
        url, model = home_named(name)
        if not url:
            return self.reply(404, {"error": "no such home model"})
        if up(url):
            try:
                with urllib.request.urlopen(url + sub, timeout=5) as r:
                    return self.reply(r.status, r.read(1 << 20), r.headers.get("Content-Type") or "application/json")
            except urllib.error.HTTPError as e:
                return self.reply(e.code, e.read(65536) or b"{}")
            except Exception:
                pass
        if sub.rstrip("/") in ("/v1/models", "/models"):
            return self.reply(200, {"object": "list", "data": [{"id": model, "object": "model", "owned_by": "bridgeai",
                                                                 "context_length": LOCAL_WINDOW}]})
        return self.reply(404, {"error": "not found"})

    def home_post(self, name, sub):
        """A chat call to a home model by name, inside the gate's lease (HOME_PATH). A refusal of the model (4xx: a prompt
        too long) keeps its code and message, so Hermes can compact; anything else that sent nothing is a 503."""
        try:                                           # read first: an unread body on this keep-alive connection would be taken for the next request
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        except ValueError:
            raw = b""
        url, _ = home_named(name)
        if not url or not sub.rstrip("/").endswith("/chat/completions"):
            return self.reply(404, {"error": "not found"})
        try:
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.reply(400, {"error": {"message": "router: the body is not a JSON object", "type": "router"}})
        if body.get("tools"):                          # early alert: a brain whose main model is a home model by name is still working
            try:
                touch_epoch(LAST_MODEL_CALL)
            except Exception:
                pass
        t0 = time.time()
        hold = gate_hold(url)
        if hold is None and gate_for(url)[0] is not None and not up(url):
            # the gate refused (busy card, a bench), does not answer or the host is off, and the model is not running: say so now
            # instead of a connection attempt that can only fail (up to CONNECT_TIMEOUT on a powered-off host)
            log(route="home", host=name, ok=False, error="gate", seconds=round(time.time() - t0, 1))
            return self.reply(503, {"error": {"message": f"router: home model {name} unavailable (the GPU gate did not start it)",
                                              "type": "router"}})
        try:
            ok = self.forward(url + sub.rstrip("/"), with_slot(body, url, not body.get("tools")), {}, None,
                              idle=IDLE_LOCAL if body.get("stream") else IDLE_LOCAL_WHOLE)
        finally:
            gate_release(hold)
        if ok is True or ok is BROKEN:
            return log(route="home", host=name, ok=ok is True, seconds=round(time.time() - t0, 1),
                       **({} if ok is BROKEN else local_timings(getattr(self, "meter", None), url)))
        log(route="home", host=name, ok=False, error=ok, seconds=round(time.time() - t0, 1))
        code = re.match(r"HTTP (4\d\d)", ok or "")
        if code and code.group(1) != "429":
            return self.reply(int(code.group(1)), {"error": {"message": getattr(self, "rejection", "") or ok, "type": "home"}})
        return self.reply(503, {"error": {"message": f"router: home model {name} unavailable ({ok})", "type": "router"}})

    def do_POST(self):
        home = HOME_PATH.match(self.path)
        if home:
            return self.home_post(home.group(1), home.group(2) or "")
        if self.path.rstrip("/") == "/router/feedback":
            return self.feedback()
        if not self.path.rstrip("/").endswith("/chat/completions"):
            return self.reply(404, {"error": "not found"})
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        msgs = body.get("messages", [])
        aux = (not body.get("tools") or body.get("model") == "local-only") and not is_side_question(msgs)
        if not aux:                                    # early alert: the host sees a brain that is still working (tool loops included)
            try:
                touch_epoch(LAST_MODEL_CALL)
            except Exception:
                pass
        if not aux:                                    # a real person's turn on an awake stack: the waker's warm clock (see LAST_HUMAN).
            try:                                       # Before the idle note is decided: the person is there (else the waker could
                if human_turn(strip_notices(strip_idle(msgs))):   # send its own note, or refresh the stack, while the answer
                    touch_human()                                   # is on its way).
            except Exception:                          # a bookkeeping failure must never cost the person their answer
                pass
        ctl = None if aux else web_control(msgs)
        if ctl:                                        # /feedback data in the web chat: done here, the model is never asked (see web_control)
            log(route="control", reason=ctl[0])
            return self.assistant(ctl[1], bool(body.get("stream")))
        gap = None if aux else idle_gap_hours(msgs)
        self.idle_note = None
        if gap is not None and not person_quiet():     # a long pause: a note in front of the answer, never instead of it
            log(route="idle", hours=round(gap, 1))
            self.idle_note = idle_text(gap, person_text(msgs[-1]))
        msgs = body["messages"] = strip_notices(strip_idle(msgs))
        if not aux:
            try:
                note_pack_suggestion(msgs)             # one line in the stack's own file, the pack name only (KNOWLEDGE_GAPS.md)
            except Exception:                          # bookkeeping never costs the person their answer
                pass
        # the fragment cleaning stays off while the person writes in one of those scripts (the answer may quote it)
        self.scrub_on = not any(ODD_SCRIPT.search(text_of(x)) for x in msgs[-4:] if x.get("role") == "user")
        t0 = time.time()
        ocio = is_ocio(msgs)
        if ocio and ocio_over_budget():                # idle-time work has its own daily cap of cloud tokens: past it the unit stops here
            log(route="ocio-tope", reason="daily budget", used=ocio_used())
            return self.reply(503, {"error": {"message": "router: the idle-time work budget for today is used; the unit waits for tomorrow", "type": "router"}})
        if local_only():                               # submarine mode: home models only; nothing is asked, nothing leaves
            return self.submarine(body, msgs, aux, t0)
        if cloud_direct():                             # operator switch: no home model for now, everything to the cloud
            if aux and has_image(msgs):
                return self.vision(body, DIRECT, t0)
            k, first = (None, False) if aux else direct_turn(msgs)
            if first and not aux:
                idle_attach(k, self.idle_note)
                early_turn(msgs, k)
            if not aux:
                turn_clock(k, msgs)
            return self.cloud(body, msgs, DIRECT, k, aux, t0, first)
        route, reason, k, first = ("local", "auxiliary", None, False) if aux else decide(msgs, est_tokens(body))
        if first and not aux:
            idle_attach(k, self.idle_note)
            early_turn(msgs, k)
        if not aux:
            turn_clock(k, msgs)
        if ocio and route in ("ask", "nube"):           # idle-time work never asks the person about the cloud, and never goes there on its own
            log(route="ocio-sin-nube", reason=reason.split(" (")[0])
            return self.reply(503, {"error": {"message": "router: idle-time work only uses the home model; this unit needs the cloud, so it is left for the person to ask",
                                              "type": "router"}})
        url, model = local_host()
        if first and url and getattr(reason, "code", None) == "cold" and route in ("ask", "nube"):
            prewarm(url, local_body(dict(body, messages=with_reply_note(strip_declined(msgs), aux)), model))
        if route == "local":
            if not url:
                ok = NO_LOCAL
            else:
                if not aux:
                    prewarm_wait()                # the home model is reading this conversation already: wait for it, not a second read
                hold = gate_hold(url)             # the gate's lease for this call (None without a gate), given back when the answer is over
                try:
                    ok = self.forward(url + "/v1/chat/completions", with_slot(local_body(dict(body, messages=with_reply_note(strip_declined(msgs), aux)), model), url, bool(aux)), {},
                                      turn_notice(k), k,
                                      idle=IDLE_LOCAL if body.get("stream") else IDLE_LOCAL_WHOLE,
                                      probe=not aux and not automated_run(msgs))   # lan: a person's turn that needs tools goes the 🔒 way (TOOLS_REASON)
                finally:
                    gate_release(hold)
            if ok is True:
                if not aux:
                    local_reply(self.meter)
                if first:
                    log(route="local", reason=reason, seconds=round(time.time() - t0, 1), **local_timings(self.meter, url))
                return
            if ok is BROKEN:
                return log(route="none", reason="the local model's answer was cut", tried=0, aux=aux)
            if aux:                                    # Hermes's own small calls never leave home...
                if has_image(msgs):                    # ...except a picture, on the cloud consent the person already gave
                    return self.vision(body, ok, t0)
                return self.reply(503, {"error": {"message": f"router: local model unavailable ({ok})", "type": "router"}})
            said_no, side = reason in (DECLINED, STILL_DECLINED), is_side_question(msgs)
            if ok == NEEDS_TOOLS:
                log(route="lan-tools", k=getattr(self, "probe_kind", None), seconds=round(time.time() - t0, 1))
            route, reason, first = "ask", TOOLS_REASON if ok == NEEDS_TOOLS else failed_reason(ok), True
            with _lock:
                if k in _turns:
                    sess = _turns[k]["session"]
                    recent = time.time() - _last_cloud[0] < SUBAGENT_GRACE
                    route = ("nube" if sess in _sessions or inherits(msgs) or side and recent else
                             "no" if side or said_no or declined(sess) else "ask")
                    _turns[k].update(route=route, reason=reason)
            if route == "no":
                return self.declined_note(body, msgs, BTW if side else DECLINED if said_no else STILL_DECLINED, k, reason)
        if route == "ask":
            return self.ask(body, msgs, reason, k)
        if route == "no":
            return self.declined_note(body, msgs, reason, k)
        self.cloud(body, msgs, reason, k, aux, t0, first)

    def submarine(self, body, msgs, aux, t0):
        """Submarine mode: every call, turns, subagents, /btw, Hermes's own small calls and pictures, goes to the
        home model or nowhere. No classification, no 🔒 question, no cloud vision on an earlier consent. A turn the home model
        cannot take gets a plain "busy, try again" (Hermes's own calls and subagents get a 503, since nobody reads those)."""
        k, first = (None, False) if aux else direct_turn(msgs, "local", SUBMARINE)
        if first and not aux:
            idle_attach(k, getattr(self, "idle_note", None))
            early_turn(msgs, k)
        if not aux:
            turn_clock(k, msgs)
        url, model = local_host()
        ok = NO_LOCAL
        if url:
            if not aux:
                prewarm_wait()
            hold = gate_hold(url)
            try:
                ok = self.forward(url + "/v1/chat/completions", with_slot(local_body(dict(body, messages=with_reply_note(strip_declined(msgs), aux)), model), url, bool(aux)), {},
                                  turn_notice(k), k, idle=IDLE_LOCAL if body.get("stream") else IDLE_LOCAL_WHOLE)
            finally:
                gate_release(hold)
        if ok is True:
            if not aux:
                local_reply(self.meter)
            if first:
                log(route="local", reason=SUBMARINE, seconds=round(time.time() - t0, 1), **local_timings(self.meter, url))
            return
        if ok is BROKEN:
            return log(route="none", reason="the local model's answer was cut", tried=0, aux=aux, submarine=True)
        log(route="submarino", reason=str(ok)[:120], aux=aux)
        if k:
            with _lock:
                _turns.pop(k, None)                    # the person's next message is a new try
        if aux or is_subagent(msgs):
            return self.reply(503, {"error": {"message": f"router: submarine mode (home models only) and the home model is unavailable ({ok})",
                                              "type": "router"}})
        self.assistant(submarine_text(msgs, local_down_reason(known_local()) if ok is NO_LOCAL else failed_reason(ok)),
                       bool(body.get("stream")))

    def ask(self, body, msgs, reason, k):
        """No data leaves: answer with the consent question instead."""
        _, what, sent = cloud_messages(msgs)
        names = [n for n, _, _, var in usable_cloud() if key(var)]
        users = [i for i, m in enumerate(msgs) if m.get("role") == "user"]
        lang = lang_of(msgs, users[-1]) if users else choose_lang(person_lang())
        if names:
            chain = names[0]
            if names[1:]:
                others = f" {L.trc('models', 'or', lang)} ".join(names[1:])
                chain += " " + L.tr("(if it does not answer, {others})", lang, others=others)
            text = consent_prefix(lang) + L.tr(
                "{reason}.\nIt would be sent to {chain}: {what}.\n"
                "If there are photos or video, a cloud vision model looks at them too (your yes covers that).\n"
                "Shall I send it? Answer \"yes\" (or \"yes, always\" for the rest of this conversation). "
                "You can also choose another model with /model.", lang, reason=say(reason, lang), chain=chain, what=say(what, lang))
        if names and users:
            hits = off_packs_for(person_text(msgs[users[-1]]))
            if hits:
                n, t = hits[0]
                title = L.data("skill_packs", lang).get(f"title.{n}") or t   # the title in the sentence's language, as the pack listing shows it
                text += "\n💡 " + L.tr("There is a bridgeai pack for this, \"{title}\", and you have it switched off: with it the home model "
                                       "has a ready guide and the cloud may not be needed. If you want it, tell me \"turn on the {name} pack\".",
                                       lang, title=title, name=n)
        if not names:                                  # no usable key of the person's: say so and where to add one, not a 🔒 question
            vars_ = [v for _, _, _, v in usable_cloud()]
            kind = key_problem(vars_) or "none"
            if not is_subagent(msgs):
                signal("key_notice", k=kind)
            text = key_line(msgs, kind, [v for v in dict.fromkeys(vars_) if key_refused(v)])
        with _lock:
            sess = _turns.get(k, {}).get("session", "")[:8]
        log(route="ask", reason=reason.split(" (")[0], would_send=sent, total=len(msgs), context=CONTEXT,
            subagent=is_subagent(msgs), session=sess, armed=[x[:8] for x in _sessions.seen])   # hash prefixes, never text
        if k:
            with _lock:
                _turns.pop(k, None)                    # the person's answer is a new turn
        if is_subagent(msgs):                          # nobody can answer a 🔒 here, and the parent would relay it as a result
            return self.reply(503, {"error": {"message": f"router: the cloud is not authorized for this delegated task "
                                                         f"({reason}); the person has to agree in the main conversation",
                                              "type": "router"}})
        self.assistant(text, bool(body.get("stream")))

    def declined_note(self, body, msgs, reason, k, why=LOCAL_DOWN):
        """The person said "no" to the cloud and home cannot answer: a short note instead of the whole 🔒 question again.
        It starts with a declined_prefix, so a "yes" to it still sends the turn (with what the note names)."""
        _, what, _ = cloud_messages(msgs)
        names = [n for n, _, _, var in usable_cloud() if key(var)]
        if not names:
            return self.ask(body, msgs, why, k)
        users = [i for i, m in enumerate(msgs) if m.get("role") == "user"]
        lang = lang_of(msgs, users[-1]) if users else choose_lang(person_lang())
        code, told = getattr(reason, "code", None), say(why, lang)
        if code == BTW.code:
            text = f"{CONSENT_MARK} " + L.tr("/btw: {why}, and a /btw question cannot ask your permission for the cloud. "
                                            "Send it as a normal message (without /btw) and I will ask you there.", lang, why=told)
        elif getattr(why, "code", None) == TOOLS_REASON.code:   # the PC is fine: the home model only chats, so "send it again later" would be wrong
            text = declined_prefix(lang) + L.tr("you said no to the cloud and {why}. If you want me to send it to {model} ({what}), answer \"yes\".",
                                               lang, why=told, model=names[0], what=say(what, lang))
        elif code == DECLINED.code:
            text = declined_prefix(lang) + L.tr("understood, I will not use it. {why}, so for now I cannot answer. When your PC answers "
                                               "again, send the message again. If you change your mind, answer \"yes\".",
                                               lang, why=told[0].upper() + told[1:])
        else:
            text = declined_prefix(lang) + L.tr("{why} and you said no to the cloud, so I cannot answer this now. If you want me to send it "
                                               "to {model} ({what}), answer \"yes\"; if not, send it again when your PC answers.",
                                               lang, why=told, model=names[0], what=say(what, lang))
        with _lock:
            sess = _turns.get(k, {}).get("session", "")[:8]
            if k:
                _turns.pop(k, None)                    # the person's answer is a new turn
        log(route="sin-nube", reason=reason, session=sess)
        self.assistant(text, bool(body.get("stream")))

    def assistant(self, text, stream):
        try:
            touch_epoch(LAST_REPLY, every=0)           # a reply of the router's own (question, note, key line) is an answer too
        except Exception:
            pass
        now = int(time.time())
        if not stream:
            return self.reply(200, {"id": "router", "object": "chat.completion", "created": now, "model": "local-first",
                                    "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                                                 "finish_reason": "stop"}],
                                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        for delta, fin in (({"role": "assistant", "content": text}, None), ({}, "stop")):
            chunk = {"id": "router", "object": "chat.completion.chunk", "created": now, "model": "local-first",
                     "choices": [{"index": 0, "delta": delta, "finish_reason": fin}]}
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def cloud(self, body, msgs, reason, k, aux, t0, first=True):
        out, what, sent = cloud_messages(msgs, keep_memory=reason == DIRECT)
        out = with_reply_note(out, aux)
        base = {kk: v for kk, v in body.items() if kk in PASS_KEYS}
        tried = []
        with _lock:
            session = None if aux or is_subagent(msgs) else _turns.get(k, {}).get("session")
        mode, chain = cloud_chain(session, msgs, aux)
        est = est_tokens({"messages": out, "tools": base.get("tools")})
        lastly = reason == DIRECT and local_last()     # local_last: home only when the whole cloud is down (see HOME_NOTICE)
        skip = False
        if lastly:
            with _lock:
                at_home = bool(k) and bool(_turns.get(k, {}).get("home"))
            skip = at_home or cloud_unusable(chain)    # this turn is already at home, or nothing in the chain is usable now
            if skip:
                tried = [AT_HOME] if at_home else [phrase("paused", PAUSED, name=c[0]) for c in chain if key(c[3])]
        for name, url, model, var in ([] if skip else chain):
            kv = key(var)
            if not kv:
                continue
            if too_long_for(name, est):                # it refused a prompt this big before: straight to the next one
                tried.append(f"{name}: prompt ~{est // 1000}k over its window (~{_too_long[name] // 1000}k)")
                continue
            with _lock:
                notice_due = bool(k) and not _turns.get(k, {}).get("noticed") and reason != DIRECT
            line = None
            if notice_due:
                lang = turn_lang(msgs)
                line = f"{CLOUD_MARK} " + L.tr(CLOUD_NOTICE, lang, name=name, reason=say(reason, lang), what=say(what, lang)) + "\n\n"
            notice = turn_notice(k, line)
            self.meter = None
            req, rb = with_model_extra(name, url, aux_no_reasoning(url, model, dict(base, model=model, messages=out), aux), aux)
            ok = self.forward(url + "/chat/completions", with_provider_prefs(url, with_output_cap(url, req)),
                              {"Authorization": f"Bearer {kv}"}, notice, k, idle=IDLE_CLOUD, need_text=min_answer_chars(aux, msgs))
            if rb and ok in ("HTTP 400", "HTTP 422"):  # the provider refused the extra fields: once more without them, and not again for EXTRA_OFF_S
                refused = ok
                _extra_off[name] = time.time()
                req, rb = with_model_extra(name, url, aux_no_reasoning(url, model, dict(base, model=model, messages=out), aux), aux)
                self.meter = None
                ok = self.forward(url + "/chat/completions", with_provider_prefs(url, with_output_cap(url, req)),
                                  {"Authorization": f"Bearer {kv}"}, notice, k, idle=IDLE_CLOUD, need_text=min_answer_chars(aux, msgs))
                if ok is not True:                     # refused again, or failed some other way: no evidence against the fields
                    _extra_off.pop(name, None)
                else:
                    log(route="extra-off", provider=name, reason=refused)
            if self.meter is not None and rb:
                self.meter.rb = rb
            note_health(name, ok)
            if isinstance(ok, str) and ok.endswith(" too long"):
                learn_too_long(name, est)
            if refuses_key(var, ok) and kv == own_key(var):
                _own_failed[(var, kv)] = time.time()   # set aside, and the person is told: no other key takes its place
            evaluate(self.meter, name, ok, len(tried), mode, session, k, aux, msgs, sub=child_key(msgs) if is_subagent(msgs) else None)
            if ok is True and session:
                _current.update(model=name, mode=mode, ts=time.time(), session=session)
            if ok is True and lastly:
                # The cloud answered: the next call walks the chain again even if every entry still reads as cooling (the status-page
                # avoid list is not cleared by an answer), so one good recheck is not followed by LOCAL_LAST_RECHECK_S at home.
                _local_last_try[0] = 0.0
            if ok is True:
                if first or tried:                     # one decision per turn, not one per tool call; a failover always
                    log(route="nube", reason=reason.split(" (")[0], provider=name, seconds=round(time.time() - t0, 1),
                        sent=sent, total=len(msgs), aux=aux, context=CONTEXT, **({"failed": tried} if tried else {}),
                        **({"scrubbed": self.scrub.runs} if self.scrub.runs else {}))
                return
            if ok is BROKEN:
                return log(route="none", reason="the cloud's answer was cut", provider=name, tried=len(tried) + 1, aux=aux)
            tried.append(f"{name}: {ok}")
        if lastly and self.home_last(body, msgs, k, aux, t0, tried, chain):
            return
        log(route="none", reason=reason.split(" (")[0], tried=len(tried), aux=aux)
        # Nothing answered. No key of the person's at all, or every failure was a refused key: one clear line pointing at their keys
        # page. Some other failure as well: the usual text plus that line. No key is ever borrowed from anyone else.
        vars_ = [v for _, _, _, v in chain]
        gone = [v for v in dict.fromkeys(vars_) if key_refused(v)]
        kind = "refused" if gone else "none" if not tried else None
        if aux:                                        # a title or a memory review must not become this text
            return self.reply(503, {"error": {"message": "router: no cloud model answered (" + "; ".join(tried or ["no keys"]) + ")"
                                                         + ("; the person has to save a key of their own on the keys page" if kind else ""),
                                              "type": "router"}})
        line = key_line(msgs, kind, gone) if kind else ""
        if kind and not is_subagent(msgs):
            signal("key_notice", k=kind)
        if kind and (not tried or all(t.rsplit(": ", 1)[-1] in KEY_REFUSED for t in tried)):
            return self.assistant(line, bool(body.get("stream")))
        lang = key_lang(msgs)
        said = "; ".join(say(t, lang) for t in tried or [NO_KEYS])
        self.assistant("⚠️ " + L.tr("No model answered: neither the local one nor the cloud ({tried}). Try again in a while or choose "
                                    "another model with /model.", lang, tried=said) + ("\n" + line if line else ""),
                       bool(body.get("stream")))

    def home_last(self, body, msgs, k, aux, t0, tried, chain):
        """local_last (see HOME_NOTICE): no cloud entry answered or could be used for this call. True when the call was answered here (by
        the home model, or with home_wait()); False leaves cloud()'s usual failure answer, with the home model's failure added to
        `tried`. Every decision is one gateway-log line with route "local-last" and a reason: home, needs-tools, home-failed, subagent,
        automated, aux-asleep."""
        stream = bool(body.get("stream"))
        if is_subagent(msgs):                          # delegation waits for the cloud: the parent gets the usual failure
            log(route="local-last", reason="subagent", tried=len(tried))
            return False
        if aux:                                        # Hermes's own small calls: home only when it is already up, never a wake for a title
            url, entry = local_entry()
            if not url or not up(url):
                log(route="local-last", reason="aux-asleep", tried=len(tried), aux=True)
                return False
            model = entry.get("model", "local")
        elif automated_run(msgs):                      # cron, idle-time work, board tasks: the GPU host is not woken for them
            log(route="local-last", reason="automated", tried=len(tried))
            return False
        else:
            url, model = local_host()                  # lan's wake path: a stopped home model behind a gate is started through the gate
        if not url:
            tried.append(phrase("home-failed", HOME_FAILED, error=NO_LOCAL))
            log(route="local-last", reason="home-failed", why=NO_LOCAL, tried=len(tried), aux=aux)
            return False
        lang = key_lang(msgs)
        notice = None
        if not aux:
            gone = [v for v in dict.fromkeys(c[3] for c in chain) if key_refused(v)]
            kind = "refused" if gone else "none" if not any(key(c[3]) for c in chain) else None
            if kind and not is_subagent(msgs):
                signal("key_notice", k=kind)
            with _lock:
                due = bool(k) and not _turns.get(k, {}).get("noticed")
            notice = turn_notice(k, home_notice(lang) + ("\n" + key_line(msgs, kind, gone) if kind else "") + "\n\n" if due else None)
        hold = gate_hold(url)                          # the gate's lease for this call, as in lan
        try:
            self.meter = None
            ok = self.forward(url + "/v1/chat/completions",
                              with_slot(local_body(dict(body, messages=with_reply_note(strip_declined(msgs), aux)), model), url, bool(aux)), {},
                              notice, k, idle=IDLE_LOCAL if stream else IDLE_LOCAL_WHOLE, probe=not aux)
        finally:
            gate_release(hold)
        if ok is True:
            if not aux:
                local_reply(self.meter)
            with _lock:
                was = bool(k) and bool(_turns.get(k, {}).get("home"))
                if k in _turns:
                    _turns[k]["home"] = True               # the rest of this turn goes straight home (no cloud walk per tool step)
            if not was:
                log(route="local-last", reason="home", seconds=round(time.time() - t0, 1), aux=aux, failed=tried,
                    **local_timings(self.meter, url))
            return True
        if ok is BROKEN:
            log(route="none", reason="the local model's answer was cut", tried=len(tried) + 1, aux=aux, local_last=True)
            return True
        if ok == NEEDS_TOOLS:                          # the home model only chats: nothing reached Hermes, the task waits for the cloud
            log(route="local-last", reason="needs-tools", k=getattr(self, "probe_kind", None), seconds=round(time.time() - t0, 1),
                tried=len(tried), queued=False)    # no queue resumes it yet (home_wait() says so)
            self.assistant(home_wait(lang), stream)
            return True
        tried.append(phrase("home-failed", HOME_FAILED, error=ok))
        log(route="local-last", reason="home-failed", why=str(ok)[:120], tried=len(tried), aux=aux)
        return False

    def vision(self, body, why, t0):
        """An image with no home model to read it (Hermes's vision call, `gateway video`): a cloud vision model if the person
        already consented to the cloud, else an error that says how to. Nothing is asked here: nobody reads this reply."""
        direct = why == DIRECT
        if not direct and not vision_allowed():
            log(route="vision-sin-permiso", reason=str(why), aux=True)
            return self.reply(503, {"error": {"message": "router: the picture needs the cloud (the local model is not answering) and the person has "
                                                         "not authorized it yet; tell them to write \"use the cloud\" (in their language) and send the picture again",
                                              "type": "router"}})
        base = {kk: v for kk, v in body.items() if kk in PASS_KEYS and kk not in ("tools", "tool_choice")}
        tried = []
        for name, url, model, var in by_health(VISION_CLOUD):
            kv = key(var)
            if not kv:
                continue
            req = dict(base, model=model)
            if urllib.parse.urlparse(url).hostname == "openrouter.ai":    # its own switch for reasoning models (see VISION_CLOUD)
                req.setdefault("reasoning", {"enabled": False})
            elif "nemotron" in model:                  # reasons by default (see VISION_CLOUD); Gemini would reject the field
                req.setdefault("chat_template_kwargs", {"enable_thinking": False})
            # provider preferences for OpenRouter (data_collection deny, zdr): the same ones every OpenRouter chat call carries
            self.meter = None
            ok = self.forward(url + "/chat/completions", with_provider_prefs(url, req), {"Authorization": f"Bearer {kv}"}, None, None,
                              idle=IDLE_VISION, need_text=True)
            note_health(name, ok)
            evaluate(self.meter, name, ok, len(tried), "vision", None, None, True)
            if ok is True:
                return log(route="nube", reason="image, " + (DIRECT if direct else "you authorized the cloud"), provider=name, seconds=round(time.time() - t0, 1), aux=True,
                           **({"failed": tried} if tried else {}))
            if ok is BROKEN:
                return log(route="none", reason="the cloud's answer was cut (image)", provider=name, aux=True)
            tried.append(f"{name}: {ok}")
        log(route="none", reason="image", tried=len(tried), aux=True)
        self.reply(503, {"error": {"message": "router: no vision model answered (" + "; ".join(tried or ["no keys"]) + ")", "type": "router"}})

    def forward(self, url, body, headers, notice, turn=None, idle=IDLE_CLOUD, need_text=False, probe=False):
        """Send the request; stream (or return) the answer to Hermes. True, or a short error when nothing was sent
        yet (so the caller can try the next backend). BROKEN when the stream died after bytes went out: the person
        got an error chunk and the caller only logs it. A notice goes in front of the turn's final answer, turn_tail(turn) below it.
        need_text: a non-streamed answer with no tool call and less text than this (True = any text) counts as a failure (the reasoning vision model
        returned 200 with empty content for 5 of 10 `gateway video` calls).
        probe: the answer is buffered and, when it is a tool call or its text claims work (claims_work), NEEDS_TOOLS is returned
        with nothing sent (self.probe_kind = "tool" or "claim"); a stream cut before [DONE] is an error with nothing sent."""
        stream = bool(body.get("stream"))
        self.probe_kind = None
        tail = turn_tail(turn) if turn else None
        self.rejection = ""                          # the backend's own reason for a 4xx (home_post passes it on)
        m = self.meter = Meter()
        m.sz = prompt_sizes(body)
        sc = self.scrub = Scrub(getattr(self, "scrub_on", True))
        try:
            r = post(url, body, headers, idle)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                learn_limit(url, headers, e)
            elif 400 <= e.code < 500:
                self.rejection = note_rejection(url, e) or ""
                if TOO_LONG_RE.search(self.rejection):
                    return f"HTTP {e.code} too long"
            return f"HTTP {e.code}"
        except Exception as e:
            return type(e).__name__
        broken = (OSError, http.client.HTTPException)
        with r:
            if not stream:
                try:
                    d = json.load(r)
                except broken + (ValueError,) as e:
                    return type(e).__name__
                m.first()
                if isinstance(d, dict):
                    for c in d.get("choices") or []:
                        if isinstance(c, dict):
                            m.choice(c, False)
                    m.chunk({"usage": d.get("usage"), "timings": d.get("timings")})
                msg = (d.get("choices") or [{}])[0].get("message", {})
                if need_text and not msg.get("tool_calls") and len(text_of(msg).strip()) < int(need_text):
                    return "empty answer (" + str((d.get("choices") or [{}])[0].get("finish_reason")) + ")"
                if probe:
                    calls = msg.get("tool_calls") if isinstance(msg.get("tool_calls"), list) else []
                    self.probe_kind = probe_verdict([((c or {}).get("function") or {}).get("name") for c in calls] if calls else
                                                    ([None] if msg.get("tool_calls") else []), text_of(msg))
                    if self.probe_kind:
                        return NEEDS_TOOLS
                if isinstance(msg.get("content"), str):
                    msg["content"] = sc.text(msg["content"])
                if (notice or tail) and not msg.get("tool_calls"):
                    cut = (d.get("choices") or [{}])[0].get("finish_reason") == "length"
                    msg["content"] = (notice or "") + (msg.get("content") or "") + ((tail if not cut else None) or "")
                    self.noticed(turn, tail_shown=bool(tail) and not cut)
                return self.reply(200, d) or True
            if notice is None and tail is None and not probe and not need_text:          # pass the stream straight through (a call that needs text is buffered: see below)
                lines = iter(r)
                try:
                    line = next_data(lines, idle)     # nothing is sent before the first data line, so a failure can fall back
                except broken as e:
                    return type(e).__name__
                m.first()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                last = b""
                since = time.time()
                while line is not None:
                    m.line(line)
                    self.wfile.write(sc.line(line))   # at [DONE], whatever the scrub still holds goes out first
                    self.wfile.flush()
                    last = line.strip() or last
                    try:
                        line = next(lines, None)
                        if line is not None:
                            if is_data(line):
                                since = time.time()
                            elif time.time() - since > idle:          # keepalives only: the model went quiet
                                raise TimeoutError(f"keepalives only for {idle} s")
                    except broken:
                        last = b""
                        break
                if last != b"data: [DONE]":           # http.client ends a cut chunked stream quietly: no [DONE] = cut
                    self.stream_error(key_lang(body.get("messages") or []))
                    return BROKEN
                return True
            lines, since = [], time.time()
            try:                                             # cloud is fast: buffer, to know if this is the final answer
                for ln in r:
                    if is_data(ln):
                        since = time.time()
                        if probe:
                            m.first()                        # a probed home answer keeps its real first-byte time in the eval log
                    elif time.time() - since > idle:         # keepalives only: the model went quiet
                        raise TimeoutError(f"keepalives only for {idle} s")
                    lines.append(ln)
            except broken as e:
                return type(e).__name__
            if need_text and not any(ln.strip() == b"data: [DONE]" for ln in lines):
                # a stream cut between two blocks, or closed with no [DONE], ends the loop with no error: with enough text it would pass for a
                # whole answer (a truncated summary kept as good). Nothing was sent yet, so the caller tries the next model.
                return "stream cut"
            m.first()
            for ln in lines:
                m.line(ln)
        def has_tool_call(ln):                       # NVIDIA sends "tool_calls": null in every chunk
            try:
                return any((c.get("delta") or {}).get("tool_calls") for c in json.loads(ln[6:]).get("choices", []))
            except ValueError:
                return False
        tool_call = any(has_tool_call(ln) for ln in lines if ln.startswith(b"data: {"))
        if need_text and not tool_call and len("".join(m.text).strip()) < int(need_text):
            return "empty answer (" + str(m.finish) + ")"           # nothing was sent yet: the caller tries the next model
        if probe:
            if not any(ln.strip() == b"data: [DONE]" for ln in lines):
                return "stream cut"                  # nothing was sent: the caller's failure path answers
            self.probe_kind = probe_verdict(stream_tool_names(lines) if tool_call else [], "".join(m.text))
            if self.probe_kind:
                return NEEDS_TOOLS
        first = next((json.loads(ln[5:]) for ln in lines if ln.startswith(b"data: {")), None)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        out, shown = (sc.line(ln) for ln in lines), False
        if tail and not tool_call and first:
            out, shown = tail_lines(list(out), tail)
        if notice and not tool_call and first:
            chunk = {"id": first.get("id", "router"), "object": "chat.completion.chunk", "created": first.get("created", int(time.time())),
                     "model": first.get("model", ""), "choices": [{"index": 0, "delta": {"role": "assistant", "content": notice},
                                                                    "finish_reason": None}]}
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
        if (notice or shown) and not tool_call and first:
            self.noticed(turn, tail_shown=shown)
        self.wfile.writelines(out)
        self.wfile.flush()
        return True

    def stream_error(self, lang=None):
        """The backend went silent or dropped mid-stream: end the stream with a visible error instead of hanging."""
        chunk = {"id": "router", "object": "chat.completion.chunk", "created": int(time.time()), "model": "local-first",
                 "choices": [{"index": 0, "delta": {"content": "\n\n⚠️ " + L.tr("The model's answer was cut off. Try again.", lang or choose_lang(person_lang()))},
                              "finish_reason": "stop"}]}
        try:
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\ndata: [DONE]\n\n")
            self.wfile.flush()
        except OSError:
            pass

    @staticmethod
    def noticed(turn, tail_shown=True):
        if turn:
            with _lock:
                if turn in _turns:
                    _turns[turn]["noticed"] = True
                    rel, _turns[turn]["release"] = _turns[turn].get("release"), None
                    _turns[turn]["idle"] = None
                    night = _turns[turn].get("night") if tail_shown else None   # not shown: it waits for the next answer
                    if night:
                        _turns[turn]["night"] = None
                        night_ack(night[0])
                    led, _turns[turn]["ledger"] = _turns[turn].get("ledger"), None
                    if led:
                        ledger_ack(led[0])
                    if rel:                                  # shown: this person has seen this release
                        try:
                            with open(RELEASE_SEEN, "w") as f:
                                f.write(rel[0])
                        except OSError:
                            pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
