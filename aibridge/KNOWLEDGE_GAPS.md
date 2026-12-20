---
title: Knowledge gaps and suggested topics: offer to connect what is missing, and learn which packs to build next
scope: what the bot says when it lacks knowledge or a source for a request, the record it leaves, and how the operator reads them across stacks
when_to_use: adding a pack, an MCP server or an API source; changing the SOUL rule on packs; reading what people asked for that the fleet cannot do well
related: [skill_packs.py, skill_packs.json, SOUL_bridgeai.md (skill packs rule), gen_capabilities.py, opinion.py]
---
# Knowledge gaps and suggested topics

**The source is bridgeai's own packs**: the modules built here (vehicles, electricity, office, job search...). Connecting one means switching it
on for the person (`packs on NAME`, as copying a pack in). Nothing is pushed: a pack is offered only when the person asks for something of that kind
and does not have it, so that a small model does not try it with whatever tools it has and lose the person's time. It can also spare the cloud: with
the pack's guide, the home model may be enough.

## 1. What happens (router.py)

- **The match.** Each pack in `skill_packs.json` has `hints`, regular expressions in English; other languages add theirs in
  `locales/<tag>/skill_packs.data.json` (`hints.<pack>`), and those of every installed language are tried (phrases such as
  "traffic-camera fine", "road toll", "parking fine"). `off_packs_for(text)` returns at most two packs whose hints match the person's message and that are off for
  them.
  - Never on a legacy stack: with no choice file, every pack is on.
  - Never a pack that needs the operator's set-up (`gateway_config`: place, machines, team...).
- **The note for the model.** A message that matches gets a short note after it, on the outgoing copy only (Hermes's history
  never stores it): the pack covers this and is off; say so in one line and offer it; after a yes run `packs on NAME` and ask
  for /new; if they already said no, answer without it.
  - Every matching message keeps its note, so the prompt cache holds (as with the reply-language note).
  - It is not added to aux calls, subagents, cron runs or Hermes's own prompts.
- **The 🔒 question.** When the router asks for the cloud and an off pack matches, the question adds one line, in the
  question's language: "💡 There is a bridgeai pack for this, "{title}", and you have it switched off: with it the home model has a
  ready guide and the cloud may not be needed. If you want it, tell me "turn on the {name} pack"."
- **The record.** One line per matching message in the stack's own `/workdir/.sugerencias.jsonl`: `{ts, caso: "pack", tema: NAME}`.
  It holds the pack name only, never text. Nothing is written under `/feedback data none`. It stays in the stack: nothing is sent to the
  operator.
- The SOUL rule on packs (name it, ask, `packs on` after a yes, /new) is unchanged; the note makes the model apply it at the
  right moment.

## 2. Hints: keep them narrow

A false match costs one line of the person's time and some trust, so a hint must name the thing itself, not a word that also means something
else. Examples of what needed narrowing:
- "rust" (corrosion on a car) and a bare "virus" (also an illness) match too much on their own.
- "arca" (ARCA, the Argentine tax agency) needs a context, such as "ARCA web page" or "ARCA password".

When a pack is added, its hints go with it, and they are tried on everyday phrases in every installed language. `router_selftest.py` covers the
mechanics.

## 3. Not built yet

1. `ops/sugerencias.py` on the Docker host. It would go through every stack's `.sugerencias.jsonl` (checking `ops/sharing.py` first) and count per
   pack how often it was offered and on how many stacks, and tell from the person's pack choice whether the offer was then taken.
2. **Topics no pack covers.** The bot would answer as well as it can, say how sure it is, and ask whether to note the topic. That needs
   `gateway suggest` writing `{caso: "nada", tema: CATEGORY}` and a few words in the SOUL, which is near its 32000-character cap. The category is
   limited to the pack names plus "other", so no free text is ever stored. These notes would help decide which packs to build next.
