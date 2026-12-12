# Code review of pushed branches (Gitea webhook)

Scope: built for **website** repositories first (the checks and criteria are those of web code). Other kinds of code would get their own steps and
criteria later; see `SCORING.md`.

Status: **step 1.** The receiver, the queue, the sticky comment, the commit status and the results store work and are tested against a fake
Gitea. No check or model is enabled yet: the comment says "received". The checks (best-practice rules, then model reviews) come next and plug into
`default_reviewer` in `review_hook.py`. Nothing here is deployed by default. How the results could become a score and thresholds (an idea to try in
shadow mode, not built): `SCORING.md`. Experts per topic, required and optional steps, the fast path and the emergency preset: `PRESETS.md`.

## What it does

A push (or a pull request update) to a listed branch of a listed repository starts a review after a quiet time, so a burst of pushes is **one**
review of the latest commit. The result goes to three places:

1. a **sticky comment** on the open pull request of that branch: created by the first review, edited by the next ones (one comment per reviewer,
   never one per push; only a comment of the review account is ever edited);
2. a **commit status** (`code-review`: pending, success, failure or error), visible on the commit and on the pull request;
3. one **line in the results store** (JSON lines: repository, branch, commit, reviewer, status, seconds, findings per check, whether it was posted).
   This is the table for comparing reviewers and models later; it holds no review text.

With no open pull request there is no comment (Gitea has no comments on a bare commit): the status and the store line are still written. The
setting `"open_pr": {"dev": "main"}` lets the review open that pull request itself (branch `dev` into `main`, titled as automatic, saying it never
merges) when a push to `dev` finds none; it is looked for first, so there is never a second one, and when Gitea refuses (no difference between the
branches, for example right after production was advanced to `dev`) nothing is opened and the status is still set.

## Safety

- The signature (`X-Gitea-Signature`, HMAC-SHA256 of the raw body) is checked before anything is parsed; no secret, no listening.
- Only the events `push` and `pull_request` of the listed repositories and branches; a deleted branch and a pull request from a fork (or with no
  head repository) are ignored; the review goes to the pull request of **this** repository, never to a fork's branch of the same name.
  Replays are dropped for 24 h (a delivery refused because the queue is full is not remembered, so it can be redelivered). A commit that
  was already reviewed, or is being reviewed, is not queued again: Gitea sends a `push` and a `pull_request` event for one push.
- `"ignore_own": true` drops every event whose sender is the review account. It is off by default because the account that pushes may be the
  same one that reviews (a comment or a status does not start a webhook by itself); turn it on once the review account also pushes branches.
- The Gitea client has six calls (list pull requests, open a pull request, list and write comments, edit a comment, set a status) and checks
  method and path before sending. No merge, no approval, no push, no delete. It does not follow redirects and never prints the token.
- Whatever a check or a model writes is cleaned to one line and cut before it becomes part of the comment: links, images, HTML, @mentions,
  #references, bare addresses, quotes and headings are defused, so repository text cannot become a clickable link or a notification.
- A reviewer that raises or returns nothing usable becomes an `error` result; one broken review does not stop the service or the queue.
  The queue is in memory: a restart forgets queued reviews (the next push queues again).
- Limits: a body over 1 MB is refused (413); no cap on connections is built in, so the port must be open to Gitea's address only.
- The text of a repository (code, commit messages, README) is data. The reviewer never executes it and never gives it tools.
- Hold file: while work is queued or running the file `hold_file` exists, so the host's sleep script can keep the machine awake; it is removed
  when the queue is empty, at start and at exit (also on `systemctl stop`).

## Set up (operator steps)

1. A Gitea account for the reviews and a token for it. Scopes: the one that allows commenting on issues and pull requests, the one that allows
   setting commit statuses and, for `open_pr`, the one that allows opening pull requests. In Gitea 1.21 these need write access to the repository
   (the token scopes `write:issue` and `write:repository`), and a token with `write:repository` can also change code through the API, although this
   client never calls it. So give the account the least access that works (a team with code on read and issues and pull requests on write rather
   than a collaborator with write), keep its token only in the file of the config (mode 600), and do not put the account in any approval, merge or
   push list of a protected branch. When the account is separated from the one that writes the change, the review account never needs to push.
2. `ops/review/review_hook.json` from the example (mode 600), the token in its own file (mode 600), both outside git.
3. A webhook on the repository or the organisation: URL `http://<this host>:<port>/gitea`, content type JSON, the same secret, events **Push** and
   **Pull request**. Gitea only posts to the hosts of `[webhook] ALLOWED_HOST_LIST` in its `app.ini`: add this host, and open the port to Gitea's
   address only.
4. A user unit (`aibridge-review-hook.service`, enable with `systemctl --user`).
5. To keep the machine awake while a review runs, point `hold_file` at the file the sleep script of the host watches.

## Tests

`python3 -I ops/review/review_hook_selftest.py` (about 120 checks): the signature first, what is queued and what is ignored, the burst, the
sticky comment (created once, edited afterwards, never someone else's), the status, a Gitea that fails, a review overtaken by a newer push, the hold
file, the token in no log and no error, redirects, the allow list, the text of the comment and the config checks.
