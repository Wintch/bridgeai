# Open calls and submissions (magazines, contests, residencies, galleries, freelance briefs)

A wrong recommendation here costs the person a submission fee or an afternoon of preparing work they cannot send: a call open
only to residents of another country, an aggregator page with no way to submit, a call that asks for something the person has
ruled out. Reading the call's own page catches each of these.

## Before you recommend a call: read its own page and fill this in

Open the call's page in this turn (`browse-page <url> --max 6000`; a portal that blocks you: say which and what you tried). Then,
for each call, from that page only:

| Field | What counts |
|---|---|
| **Who may enter** (country / residency / citizenship / age / membership) | the words on the page; compare with where the person lives (`config/profile.yml`, `modes/_profile.md`) |
| **Fee** | the amount and currency, or "free"; "not stated" when the page says nothing |
| **AI policy** | allowed / not allowed / not stated (quote the line when it is a rule) |
| **Deadline** | the date and its time zone; compare with today's date: a past deadline drops the call |
| **Direct submission link** | the organiser's own form, email or portal where the work is SENT, checked with `gateway links` |
| **Fits the person's rules** | their exclusions (e.g. no unpaid work, no fee, a medium they do not do) against what the call asks for |

## Never recommend a call when

- the person cannot enter (residency, citizenship, age): drop it; at most one line "dropped N: residency" in the summary;
- the deadline has passed or is not visible after reading the page (then: "deadline not visible", in the "could not check" part);
- there is no direct submission link: an aggregator, a list of calls, a news post or a newsletter is a LEAD. Follow it to the
  organiser's page and check that page; if you cannot reach it, the call goes to "could not check", never to the list;
- the call asks for something the person excluded: do not show it at all, count it as dropped;
- you did not read the page in this turn: say "from search results, not opened yet" and do not call it a recommendation.

## How to show them

One row per call: name, organiser, **who may enter**, fee, AI policy, deadline (with "N days left"), the checked submission link,
and why it fits the person in a few words. Unknown fields say "not stated" (never guess). Keep the person's agreed format
(columns, language, how many per message) when they have one.

When they say they submitted, write it to their submissions file (e.g. `data/portfolio-submissions.md`) with a tool, read the
line back, then confirm (the tracker rules of the core skill apply).
