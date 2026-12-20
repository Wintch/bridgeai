# Feature map: how each feature is validated after a deploy

Purpose: say which features a deploy touched and how to check each one in production. For the operator and for whoever adds a feature.
The data is `ops/features.json` (file globs -> feature -> checks or guide); this page explains how it is used.

## 1. After a deploy

`ops/change_kind.py features PREV REV [--json]` lists the features whose files changed between two revisions, who validates each one, the
script checks to read and the bot's guide. The match is by file, so a change to `gateway.py` lists every feature that lives there.
Over-testing is safe.

| Step | Tool | Run by |
|---|---|---|
| Which commits reach the bots | `ops/change_kind.py`; the pipeline ships no image when none does (hosts-only deploy) | the pipeline |
| Host checks: stacks, waker, units, disk, guest, wake service, registry, GPU host | `ops/after_batch.py` (NEW / STILL / FIXED) | the close at the end of a deploy, or by hand |
| Canary: the new image on one stack first, for changes that need real history | `ops/pipeline.sh canary TAR STACK`, `canary-undo` ([PIPELINE.md](PIPELINE.md)) | by hand |
| A task for a validating bot: the changed features' guides, plus tests of its own | the task board ([TAREAS_SETUP.md](TAREAS_SETUP.md)) | by hand |
| A test subject | the guest (`ops/provision_guest.sh`) or a test desktop (`place.py`) | by hand |
| Judge and act: tell people about a known problem, roll back, or fix | `ops/feature_status.py`, the `prev-*` rollback tags | the operator |

Not automated: the pipeline does not open the validating bot's task, and a deploy does not wait for a canary's verdict.

What needs validating:
- a hosts-only deploy: the script checks of the host features it touched;
- a deploy that reaches the bots: the script checks, plus the guides of the touched features;
- docs or tests only: nothing.

## 1b. Test machines

A validating bot works on a **test subject**, never on a person's stack. `ops/test_profiles.json` describes test machines as profiles (a
stack, a desktop, or a container that only runs scripts): which features each covers, its settings, resource caps, network and reset
steps. `ops/test_profiles.py list|show|validate|for-deploy PREV REV` reads them; `for-deploy` picks the profiles that cover what a
deploy touched.

Rules the profiles follow:
- **What ships is what is tested:** the subject runs the image being deployed.
- **Synthetic data only:** a made-up person (name, language, job profile, documents, chat history). Never a person's data, not even as a
  template.
- **The judge is not the subject:** one bot judges another bot's output against the feature's guide, PASS or FAIL per point with the
  evidence (outputs, tool sequence, times).
- **Models are not under test here:** the validating bot checks behaviour and outputs; it does not choose, rate or compare models.
- **The bot never touches the host:** it has no Docker socket. Building, resetting and removing a test machine are done outside it.

The repository has the profiles and their tooling, not a builder for them: the synthetic-person generator, a resettable test bench and the
judge skill are not included.

## 2. Features

"Script" validation uses the check names of `ops/after_batch.py` listed in `features.json`; "bot" means a guide that a validating bot
follows. "Needs" says what is missing before the feature can be validated; an empty cell means nothing more is needed.

| Feature (`id`) | Who | Validation after a deploy | Needs |
|---|---|---|---|
| Stacks on the new image (`deploy-recreate`) | script | every stack on latest or with its update pending; recreated ones back asleep | |
| Always-on stacks (`always-update`) | script | pending updates applied when idle; a suspended stack back asleep | |
| Known problems told on use (`known-problems`) | bot + host | set a short entry with `feature_status.py`, use the feature, expect the notice in the stack's language, clear it | |
| Several desktops per person (`desktops`) | bot | list them; a bare "open" asks which; a label acts on that one | a test desktop for the bot on the GPU host |
| Desktop machines (`places`) | script | open and close through the gate (`after_batch.py --wake --place NAME`); images' requirements fit the host | |
| Reply language (`reply-language`) | bot | the answer follows a clear message's language; a short "ok" keeps the stack's; the language setting wins | a test subject with a router |
| Update note after a restart (`update-note`) | bot + host | the first message after it names what was cut, in one line; the second does not | a test subject with a router |
| Promises backed by a watcher (`avisos`) | bot | create, list and remove a notice; a refusal says why | |
| /model menu (`model-menu`) | script | its unit ran without failure | |
| Job search (`job-search`) | bot | a batch of offers is evaluated in one go; the night summary opens warmly | sample job data in the test subject |
| Site publishing (`site-publish`) | bot | a change stays in the preview; production publishes once; a raw push is refused | a test site repo and Pages project |
| Media verbs (`media`) | bot | one small job per verb on the GPU host, time within its usual range | the bot allowed on the GPU gate, in a night window |
| Keys page (`keys-page`) | script | each stack's keys page answers | |
| Telemetry (`telemetry`) | script | the diagnostics items got a value | |
| Telegram behaviour (`telegram`) | none | | a test Telegram account |
| Prompt-level behaviour (`prompt`) | bot | traps and small tasks on an empty bot, judged | a set of such tasks (not included) |

## 3. Adding a feature

Add an entry to `ops/features.json`: `id`, `name`, `who` (`script`, `bot`, `bot+host` or `none`), `paths` (globs from the repository
root), `checks` (for script validation) or `guide` (for a bot), `effort` (`S`, `M` or `L`: how much work its validation takes to build),
`ready`, and `needs` when it is not ready. `ops/change_kind_selftest.py` checks the file. Update the table above in the same commit.
