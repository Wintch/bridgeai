# Review score and thresholds (idea, not built)

Status: **idea, to be tried in shadow mode.** Nothing here decides anything today. The receiver (`README.md`) posts a comment and a status and
writes a row per review; this page says how those rows could turn into a score, what a score may and may not do, and how to find out whether
the whole concept is useful before it is allowed to block anything. Priority for now: advance in testing mode and collect evidence.

## Scope: websites only, for now

This reviewer is built **only for web code** (static sites, HTML, CSS, JavaScript, images, site configuration): its checks, its skills and its
criteria are those of a website. Other kinds of code need other criteria and other tools (a reviewer of C code, with decompilers and binary
analysis, is a different bot with a different skill set), so each kind gets its own set of steps, weights and thresholds, chosen by the
repository, never shared by default. The step interface stays the same, so a second kind of reviewer is a new set of steps, not a new receiver.
Nothing here should be read as a general-purpose code score.

## The idea

Every check adds points: the scripted checks add some, each independent model review adds more. A change that reaches a threshold may go to
production; a smaller minimum is needed to enter the integration branch (`dev`). The person who asked for the change still says yes; the score
only decides whether the bot may carry that yes out.

## What exists already (checked 2026-12-11)

| Where | What it gives | Score or threshold? |
|---|---|---|
| `aibridge/WEB_REVIEW_LAYERS.md` (design) | Layers: author, deterministic gate, specialist reviewers that only comment, human approval. Tiers (block, discuss, advisory). Reviewer rules come from the base branch, never from the change. A "dropped findings" count and a stated list of what was not checked | No. A gate is pass or fail |
| `aibridge/MULTI_BOT_TASKS.md` | Accounts per bot, humans merge, no bot in approval lists | No |
| `aibridge/content_guard.py` | A prompt-injection score on inbound text | Only for inbound text, not for code review |
| An external rules module (private, not in this repository) | A preset of scripted steps (secrets, syntax, size, network rules) with findings `{step, severity high/medium/info, path, line, message}`, a list of "not verified", and the time of each step | No. Findings carry a severity, nothing sums them |
| This receiver | Trigger, queue, board, status, results store | No |

So the score is new. The pieces it needs (severity per finding, "not verified", time per step, one row per step) already exist or are
planned; only the sum and the thresholds are missing.

## Proposal: gates plus a score

A plain sum has a known flaw: many small passes can offset one serious failure. So two parts:

1. **Gates** (binary, nothing can offset them). Any of these blocks, whatever the score: a secret in the change, a file that does not parse,
   a forbidden file type, a change over the size cap, a model that says "block" with its reasons, a gate that could not run. A check that
   could not run is `unknown`: it never earns points and it is never read as a pass. `not applicable` (no HTML in the change, so the HTML checks
   do not apply) is a separate state, left out of both sides of the sum and recorded as such; too much unknown weight (a share set in the
   configuration) is "blocked", not "low score". Every step has a time limit, and a step that runs out counts as unknown, so nobody can switch a
   check off by feeding it a pathological file.
2. **Score** (0 to 100), only for what is left. Each check has a weight from the reviewer's own configuration. Per check: pass counts the full
   weight, warn half, fail zero, unknown zero **but its weight stays in the total**, so a missing check lowers the score instead of hiding.
   The score is earned weight divided by available weight, so adding a step does not inflate it.
   - Scripts: the main share, cheap and repeatable.
   - Models: each independent review gives a verdict (ok, concerns, block) in a strict schema (anything else is an error). Models together are
     capped at a fixed share (for example 40 of 100): ten cheap models must not buy a pass. When models disagree the result is "needs a person",
     not an average. A "block" that cites a path and line a script can confirm is a gate; an unconfirmed one is a warning. The model's own
     confidence is recorded but not used until it is shown to be calibrated.
   - A model saying "ok" is **weak evidence**: all models read the same text, so one injected sentence can work on all of them. Use different
     model families and prompts, add deterministic content-risk checks (new external domains, new scripts, new links, new trackers), and test
     each model with canary changes it must flag.

Thresholds, per target branch, in the same configuration:

| Target | Needs |
|---|---|
| `dev` (integration branch, preview only) | gates clean and the scripts' score at least `dev_min`. Models optional |
| production | gates clean, score at least `prod_min`, at least N models answered, none said "block", and the person's OK for that exact commit |

Promotion is a **compare and swap on the exact commit**: the decision is recomputed at the moment of promotion from current inputs (not read back
from a stored row), the review covers the whole difference against production (not only the last push, so many small passing pushes cannot add
up to a bad whole), and it is refused when the branch tip, the production tip or the configuration changed since the review, or when the
review is older than a short expiry.

## Shadow mode first (the actual goal now)

The score is computed and stored; nothing waits for it. Each row records the score, the verdict it **would** have given and, later, what the
person did. Approval alone is a weak label (a person who cannot read the diff approves what the board shows, and a subtle bad change is neither
rejected nor undone), so the experiment also needs:

- **A success criterion and a stopping rule written before it starts**: a minimum number of reviewed changes and of negative outcomes (for
  example at least 30), a recall target on seeded defects, a ceiling on needless blocks. Without enough negatives the thresholds stay
  undecided and production stays human-only.
- **A seeded set of known-bad and known-good changes** (a secret, a broken file, an injected script, spam links, prompt-injection text, an
  all-unknown case), replayed against every version of the reviewer. This measures what organic data cannot.
- **A change-request id** linking every commit of one intent, and a typed outcome: rejected before publishing (with a reason class), published,
  undone after N days, superseded. A rejection about taste is not a defect.
- **The raw result of every check and model**, the configuration version, the version of the rules, the prompts and the model ids, so scores can
  be recomputed offline when the weights change (a new threshold must not rewrite old verdicts). Rows are append-only.
- **Cost and time**: tokens and money per model, wall time and queue wait per step, size of the change, and a scripts-only counterfactual on the
  same sample ("would the models have changed the outcome?").
- **A disposition per finding** (confirmed by a script, confirmed by a person, dismissed) at least on a sample, to measure noise per check and
  the findings only one model found.
- **Rounds per change request**: a score that rises over rounds with no change in outcome is a sign of tuning for the number.

Questions the data must answer before any enforcement:

- Does a high score predict that the person approves and that nobody has to undo it? Where is the line that separates the two?
- Which check gives noise (findings people dismiss) and which never fires? A step that only adds noise leaves the preset.
- How many models are worth running: does the second one find anything the first did not? Per-model unique findings, time and cost per review.
- Does a review change the outcome at all, compared with the scripts alone?
- Time to feedback: how long between the push and the board being complete.

Thresholds are chosen from this data, not guessed: start with a value that would have let through what people approved and stopped what they
rejected, then tighten.

## Rules that keep it honest

- **Assume the author learns everything it can see.** The board shows each check's result and one verdict (ready, needs work, blocked); weights
  and thresholds stay in the reviewer's store and configuration. That is not enough on its own, because every push is a free try and a few
  tries recover the ordering of the checks. So also: some checks the board does not show, a limit on review rounds per change request and a
  cool-down, a count of tries kept in the row, and less trust for a change that needed many. The numbers in this page are examples, not the
  values in use.
- **The rules live with the reviewer, never in the reviewed branch.** A change cannot weaken its own review.
- **Text from the change is data.** Models get no tools and no network, one fresh container each, and their words are cleaned before they reach a
  comment. A model's output never changes weights or thresholds.
- **"No findings" is not "safe".** Every review states what it did not check.
- **The bot never pushes to production on its own.** Production is a protected branch with three separate identities: the **author** (writes
  branches, no access to production), the **reviewer** (comments and sets statuses, cannot advance anything) and a **promoter**, a different
  process with its own token, the only account on the push or merge list. Who can bypass branch protection (administrators, owners) is written
  down. The receiver's token is therefore not enough to publish.
- **The person's OK has its own channel.** The person talks only to the author bot, which could relay an OK nobody gave. The OK is recorded where
  the author cannot write (an approval from the person's own account, or a signed confirmation that shows that person the preview of one
  specific commit) and is bound to that commit.
- **The configuration and the store are integrity-checked.** The configuration is hashed and read-only for the receiver; its hash is in every row;
  rows are append-only; nothing that can write the store can also change the weights.
- **The preview is isolated** from production (another origin, no shared cookies, no internal network).
- **The promoter has a kill switch** and every promotion raises an alert, not only a log line.
- **Enforcement is a separate, deliberate step.** Today the receiver's client has no merge call; adding it needs its own tests and the operator's
  decision. Until then a failing score only shows on the board.

## Order of work

1. Board, one status per step, configurable steps with limits on how many run at once (the receiver).
2. An adapter that turns the external rules module's findings into steps of the board (severity high/medium/info to fail/warn/info; "not verified" to unknown).
3. Model reviews, one fresh container each, behind the same step interface.
4. The score and the "would have passed" column in the store, shadow only.
5. Compare with the people's decisions; choose `dev_min` and `prod_min`.
6. Only then, enforcement: the protected production branch and the merge call.

## Open questions

- Weights per check, and whether a site can have its own set.
- Which models, how many, and what each review costs; whose key pays (each person brings their own).
- What "minimum for `dev`" should include besides the gates.
- Where the rules module runs and how it reads a change (the pushed range read through the API, or a fetched copy).
- How a person's rejection and the reason class are recorded so they can be compared with the score.
- The model verdict rules in full (what counts as disagreement, how many model families are enough, how "needs a person" reaches a person).

## Review of this page

Two independent critiques (one on gaming and security, one on whether the shadow plan can prove usefulness) found the gaps now written above:
the unprotected channel of the person's OK, the single account as a point of compromise, no compare-and-swap on the commit, models as one
injectable vote, "not applicable" and the unknown share, secrecy of weights that does not hold under free retries, and approval as the only
label. The page is still an idea; these are conditions to meet before any enforcement, not work done.
