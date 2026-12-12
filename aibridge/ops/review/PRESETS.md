# Review presets: experts per topic, required and optional steps, fast paths (idea, to be tried)

Status: **idea for the testing phase, websites only** (see `SCORING.md`, "Scope"). Nothing here is built except the receiver's queue, board data and
results store. The aim is to try presets on a real but unknown test site, measure how long each step takes, and learn which steps earn their time.

## The flow, in one line (as the operator described it)

person, then the **author bot**, then the `dev` site; the same push reaches the **review bot**. The person gets **visual feedback** from the `dev` preview;
the author bot gets the **review bot's feedback** to analyse its own work (as data, never as instructions); when the person says OK to the author bot,
production receives the same commit. Nobody in that chain needs to know code: the person judges what they see, the bots exchange structured results.

## Experts and the router (a mixture of experts, deterministic)

An **expert** is a named set of steps for one topic, with its own skills and criteria: for a website, for example security, performance, assets and
images, accessibility, SEO and head tags, legal and privacy text. Other kinds of code get their own experts later (a binary-analysis expert is a
different bot, not an option of this one).

A **preset** is the ordered list of experts and steps a change goes through. The **router** that picks them is plain code, not a model: it reads
what the change touches (paths and file types, the target branch, a label set by a person) and applies the preset the configuration names for that
case. Examples: only CSS changed, so performance and accessibility run and the legal expert does not; images were added, so the assets expert
runs; the change lists a new external script, so the security expert is mandatory. The preset comes from the reviewer's own configuration, never
from the reviewed branch.

## Required and optional steps

Every step in a preset is one of:

| Kind | Meaning |
|---|---|
| **required** | The change does not move on until it ends with a result that is not a failure. A step that could not run is `unknown` and also stops it |
| **optional** | Runs and reports, never holds anything back. If it has not finished when the required steps have, its result is posted when it arrives and marked `late` |

How strict a preset is depends on the **severity** of what is being published, which a person sets by choosing the preset, never the author bot:
a text fix needs few required steps, a new script or a new form needs more.

## Time: the review must not slow the deploy

- Publishing to the preview (`dev`) is **never held back by the review.** The review runs beside it; the preview exists to be looked at.
- Only required steps can delay production, and each step has its own time limit; one that runs out is `unknown`, and the preset says what that means.
- Each preset has a total budget for its required steps. Optional steps that miss it are `late`, not waited for.
- What is measured on every change (all of it goes into the results store): time from the push to the board being complete; wall time and queue wait
  per step; for models also tokens and money; time from the person's OK to production being live; and what each required step would have cost the
  deploy if it had been in the way. These numbers decide which steps stay, which become optional and which go.

## Fast path: promote a commit that was already approved on `dev`

When the person approves what they saw on the preview, production should receive **the same bytes**, not a new build:

1. The promoter checks that the commit to publish is exactly the one reviewed and approved on `dev` (same commit id, which fixes the whole tree; production's
   history is a fast-forward of it) and that nothing has been added since.
2. If so, **no review step runs again**: it is a script that advances the production branch and publishes, and then confirms in the next minutes that
   the public site shows that commit.
3. If anything differs (another commit, a changed tree, a different configuration hash), the fast path is refused and the normal preset applies.

The saving is real only because the approval is bound to the exact commit (see `SCORING.md`, rules that keep it honest).

## Emergency preset: a legal maintenance page

Sometimes a page must go up at once for a legal reason (a maintenance or takedown page), with little information and almost no checks. The action can
be right even when the usual evidence is missing, so the preset allows it, with a different set of guarantees instead of the usual checks:

- **Who:** only a named person, through a channel the author bot cannot write, may start it. The author bot cannot.
- **What:** only a static page from a fixed template (or a file set that matches it); nothing else may change.
- **Everything skipped is recorded as skipped.** The board and the store say `skipped by emergency preset`, never `pass`.
- **A loud record:** who, when, which commit, a reason (a short text, which may be completed afterwards), and an alert to the operator, not only a log line.
- **Debt:** the change stays flagged until the normal review has run on it afterwards; leaving the emergency preset is its own step.
- **Rollback:** returning to the previous production commit is one script, tested.

## What it takes to try this

1. The receiver on and connected to Gitea (see `README.md`), pointed at a test site that nobody knows.
2. A preset file for that site: its experts, which steps are required, their time limits, the budget.
3. The scripted experts, from the external rules module, through the adapter listed in `SCORING.md`.
4. The measurements above written to the store from the first run, even while the steps are few.
5. The promoter and the fast path, in shadow: they log what they would have done and publish nothing until it is turned on.

## Open questions

- Which experts exist for a website and who writes their criteria (each one needs the knowledge of its topic).
- The severity levels, and who may choose a preset (never the bot that wrote the change).
- How the emergency preset is started by a person (channel, confirmation) and how its debt is tracked.
- Whether optional steps may delay production a little when they are cheap.
