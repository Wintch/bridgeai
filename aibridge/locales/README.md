# Language packs

One folder per language. English is the text written in the code, and it shows wherever a translation is missing.
`en/` holds that same text in files, so a translator has something to copy; the manuals and other long texts are files
inside each folder.

```
locales/<tag>/pack.json       the manifest
locales/<tag>/<area>.json     {"English source text": "translation"}; one area per module of the code
locales/<tag>/manual.md       the person's manual in that language
locales/<tag>/<x>.data.json   structured data of one language (not messages), read by the module that owns it
```

The loader is `aibridge_lang.py`; `lang_selftest.py` checks the packs. The loader reads them from `$AIBRIDGE_LOCALES_DIR`,
else `locales/` beside it, else `/usr/local/share/aibridge/locales`. The code the patches put into Hermes loads the loader
from `$AIBRIDGE_LANG_MODULE`, else `/usr/local/lib/aibridge/aibridge_lang.py` (both variables are for tests and unusual
layouts).

## Add a language

1. Create `locales/<tag>/`, where `<tag>` is a language tag: `de`, `it`, `pt-BR`, `zh-Hant`. A regional folder only
   needs what differs: everything else is read from the base language.
2. Copy the `*.json` files of `en/` there and translate the values. Keep the keys and every `{name}` placeholder exactly.
   A plural entry is a list with one form per plural form of the language's rule, in order.
3. Write `pack.json`:

   ```json
   {"code": "de", "name": "Deutsch", "english_name": "German", "plural": "one-other", "status": "partial"}
   ```

   - `plural`: `one-other` (English, Spanish, German...), `east-slavic` (Russian, Ukrainian) or `none` (no plural forms).
     A language with another rule needs that rule added to `PLURALS` in `aibridge_lang.py`.
   - `status`: `partial` while texts are missing (they show in English); `complete` once every message and long file is
     translated, which the selftest then enforces.
4. Run `python3 -I lang_selftest.py`.

A person can pick the language with `/settings language` only when the pack's `gateway.data.json` has `language_name`
(the name shown to people). The command lowercases what is typed, so a tag with a region or a script (`pt-BR`, `zh-Hant`)
cannot be picked that way today. The keys page offers only packs with `"status": "complete"`.

Rebuild the image and the new language is there for the system texts and the manual. These places still know only es, ru
and en:

- the `[reply in X]` note to the model and the reply-language guard (`patches/reply_language.py`, `LANG_NAMES` in
  `router.py`, `hermes_plugins/aibridge-jobs/replylang.py`): they read a person's choice of another language as no choice,
  so where the stack's `lang` is es, ru or en the model can be asked for that one instead;
- the language a sleep request carries (`dormir.py`);
- the always-on runner: a jobnight job's `lang` and the language stored with a background-task notice
  (`workers/worker.py`);
- voice: the stack's voice setting (`ops/stack_voice.sh`, `ops/provision_stack.sh --lang`), the voice proxy
  (`../stt/proxy.py`), the voice a text is read with (`text_lang` in `gateway.py`, `../tts/`) and the default of
  `AIBRIDGE_STT_LANGS`;
- movie listings (`gateway.py`), the electricity plan's drawings (their texts are still a table inside
  `electricidad_plan.py`), the hub's summaries (`hub/`), Alfred's translator (`alfred_voice.py`) and the operator's wording
  of a known problem (`ops/feature_status.py`).

Not translated yet:

- the installer (`install/`) speaks English only, and its `STACK_LANG` takes es, ru, en or auto;
- the notice a person gets when two restarts interrupted their request (`patches/admission_auto_resume.py`) is English only;
- some operator alerts and script messages are still in Spanish (`ops/lib/notify.py`, `ops/backup_watch.py`,
  `ops/sites_deploy.py`, `hub/hubcore.py`, `ops/telemetry.py`, `ops/pages-publisher/deploy-preview.sh`);
- `pt` has only a few messages, and `de`, `fr` and `it` have word lists but no messages.

## Choosing languages

- An installation chooses its set, in order; the first one is its default. For the bots it is `"langs"` in the operator's
  master `gateways.json` (top level, or per stack), which `ops/gateways_sync.py` writes into each stack's file. A program
  without that file takes `AIBRIDGE_LANGS`. With no set, every pack present is offered and the default is English.
- A person's own preference wins when it is in that set; a regional variant and its base language stand for each other.
- A text missing from the chosen language is shown in English.

## In code

```python
L.tr("Turn {n} is done", lang, n=3)
L.trc("task", "done", lang)                                  # the same word in two senses: the context tells them apart
L.trn("{n} file", "{n} files", count, lang)
TXT = {"missing": L.mark("I cannot find the manual.")}       # later: L.tr(TXT["missing"], lang)
N = {"file": L.markn("{n} file", "{n} files")}               # later: L.trn(*N["file"], count, lang)
lang = L.for_person(argument)                                # argument, the person's preference, the stack's, the set
```

What a person types or says (command words, "yes", phrases that start an action) is data, not messages: it lives in
`<area>.data.json` of each language, and `L.words("<area>", "yes")` gives the words of every installed language. The
English file has every key. `L.data("<area>", lang)` reads one language's file, for patterns and examples.

The language is passed by position. The text must be a literal (the selftest reads the code to know what needs
translating), and placeholders are `{name}` only: format numbers and dates before passing them. After adding or changing
a text, run `python3 -I lang_selftest.py --write-en` and translate the new key in the complete packs.

Texts that only the model reads (tool output inside a turn) are plain English and do not go through the packs: the model
answers in the person's language.

A program that runs outside the bot's image needs `aibridge_lang.py` and `locales/` added to what its installer copies.
