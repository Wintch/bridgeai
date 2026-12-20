# Pages publisher: what a bot pushed to a site's git repo, published to Cloudflare Pages without the bot ever holding a token

A person's bot edits its site with `gateway web` (a deploy key for ONE repo; every change is a commit). Something on a machine that owns the
Cloudflare token has to turn a new commit into a deploy. This is that something: a systemd user timer that runs `publish-from-gitea.sh <site>`
every 30 s.

```
bot ──push (deploy key, one repo)──▶ Gitea ◀──fetch── publish@<site>.timer ──▶ check-new-assets.py ──▶ deploy-site.sh (wrangler, token on this machine)
  ▲                                    │                                                                       │
  └──── reads branch publish-status ◀──┴──────────── writes status.json (published | blocked | failed) ◀───────┘
```

What it does, in this order, for each site folder `~/sites/<site>` (a clone with a remote called `gitea`, branch `main`):

1. `git fetch`. Nothing new: stop.
2. A clone with uncommitted work, or commits that are not on Gitea, is never touched (somebody is editing here): one line in the log, nothing merged.
3. Otherwise a fast-forward only. A refused merge publishes nothing.
4. **Gate (`check-new-assets.py`)**: a commit that INTRODUCES a reference (`src`, `srcset`, `poster`, `data-full`, `data-src`, or the `href` of a local
   file with an asset extension) to a file the site does not have is blocked, compared with the last published commit. References that were already
   missing at the last published commit never block. This keeps a half-made change (a gallery tile added before its images exist) off the site.
5. **No symlink out of the site (`check-links.py`)**, just before the deploy. The bot can commit a symlink, and an uploader that follows links
   publishes what it points at: `x -> ~/.cloudflare.env` would put the token on a public address. A link is refused when it is absolute (even to a
   file of the site), or when following it, link by link and through linked folders, leaves the site tree, enters `.git` (the clone's own files),
   ends at the whole tree (which holds `.git`), never ends, or leads to a folder that holds it (directly or through other links: a walk
   of the tree would go round for ever). Other links that stay inside keep working. Both the COMMIT and the clone's folder (which a deploy
   script may upload, and which may hold links no commit has) are judged. The commit is **blocked** and the status names the links (not their targets, which
   the log has). The fix is a commit with a real file; after removing a link that was only in the clone's folder, also delete
   `~/deploy-tmp/.blocked-<site>`. A check that cannot run publishes nothing. Only new publishes are judged: after installing this, look once at
   what each site already has (`~/sitios-tools/check-links.py ~/sites/<site> HEAD`, and `--folder ~/sites/<site>`), and renew the token if a link
   led to it.
6. The deploy (`~/sitios-tools/deploy-site.sh <site>`, which you write: see "The production deploy script" below). It is "published" ONLY if the
   output says `Deployment complete` and reports no refusal or credential error: a pipe can hide wrangler's exit code, and the absence of an error
   is not proof. A failure is retried after `RETRY_AFTER` s (600), the same sha never in a loop.
   The bot commits to the clone, so nothing run there may load code from it: the status JSON is made with `python3 -I`, and a clone
   with `node_modules`, `.npmrc` or a file or package at its top named like a Python standard-library module (`json.py`) is **blocked** and says so.
   The deploy script covers the rest (any other tool that reads the current folder): it starts `npx` in an empty folder of its own and passes the
   tree by its full path, as `deploy-preview.sh` does.
7. The sha of the last good publish is kept in `~/deploy-tmp/.published-<site>`; a published sha never repeats.

**Status for the bot.** After a decision the publisher force-pushes ONE commit to the branch `publish-status` of the same repo; its only file is
`status.json`: `{"sha", "state": "published"|"blocked"|"failed", "ts", "missing": [...], "note"}`. The site never serves that branch. `gateway web publicar` and
`verificar` read it while they wait: a `blocked` or `failed` word for the commit they pushed ends the wait at once with the reason (a wait cannot make a blocked
commit go live); no word, or a word about another commit, leaves the old behaviour (wait, then "does not show yet"). `STATUS_REF=""` turns the status off.

## The production deploy script (`deploy-site.sh`, you write it)

This repository ships the preview deploy (`deploy-preview.sh`) but not the production one, which depends on your Cloudflare account and on
how your sites are built. `publish-from-gitea.sh` needs `~/sitios-tools/deploy-site.sh` to do this:

- take one argument, the site name, and deploy `~/sites/<site>` to the **production** branch of the Cloudflare Pages project;
- read the token from `~/.cloudflare.env` (`CF_API_TOKEN`, `CF_ACCOUNT_ID`; mode 600), and never print it;
- print wrangler's output. The publisher reads the text, not the exit code: success is a line with `Deployment complete` and none of `ABORTA`,
  `FALLO`, `no es repo git`, `Forbidden`, `Unauthorized` or `Invalid API Token`;
- optionally print `CACHÉ MAL` when your own check of the public address fails: the commit still counts as published, with a warning in its status;
- never start `npx` or `npm` in the clone.

A minimal one for a static site, the same shape as `deploy-preview.sh` (it uploads the committed files of the clone's `HEAD`; adjust `--branch`
when the project's production branch is not `main`):

```bash
#!/usr/bin/env bash
set -uo pipefail
site="${1:?usage: deploy-site.sh <site>}"
source ~/.cloudflare.env
export CLOUDFLARE_API_TOKEN="$CF_API_TOKEN" CLOUDFLARE_ACCOUNT_ID="$CF_ACCOUNT_ID"
for f in functions wrangler.toml wrangler.json wrangler.jsonc; do   # read from the current folder, which is an empty one here
  [ -e "$HOME/sites/$site/$f" ] && { echo "ABORTA: the site has $f, which this script does not deploy"; exit 1; }
done
tree="$(mktemp -d "$HOME/deploy-tmp/tree.XXXXXX")" || { echo "mktemp FALLO"; exit 1; }
run="$(mktemp -d "$HOME/deploy-tmp/npx.XXXXXX")" || { echo "mktemp FALLO"; exit 1; }
trap 'rm -rf "$tree" "$run"' EXIT
git -C "$HOME/sites/$site" archive HEAD | tar -x -C "$tree" || { echo "archive FALLO"; exit 1; }
cd "$run" || { echo "cd FALLO"; exit 1; }   # not the clone: npx takes node_modules/wrangler and .npmrc from the current folder
npx wrangler@3 pages deploy "$tree" --project-name="$site" --branch=main 2>&1 | tail -8
```

## Install (as the user that owns the token and the clones; no sudo; the user needs `loginctl enable-linger`)

Needed on that machine: `git`, `python3`, Node.js with `npx`, a Cloudflare Pages project named like the site, and your `deploy-site.sh`
(mode 755) in `~/sitios-tools/`.

```
mkdir -p ~/sitios-tools ~/deploy-tmp ~/.config/systemd/user
install -m 755 publish-from-gitea.sh check-new-assets.py check-links.py ~/sitios-tools/
install -m 644 'publish@.service' 'publish@.timer' ~/.config/systemd/user/
git -C ~/sites/<site> rev-parse HEAD > ~/deploy-tmp/.published-<site>      # seed: what is live now counts as published
systemctl --user daemon-reload && systemctl --user enable --now publish@<site>.timer
```
The scripts in `~/sitios-tools` are copies: after an update, run the `install` lines again.
Undo: `systemctl --user disable --now publish@<site>.timer`. Log: `~/deploy-tmp/publish-<site>.log`. The bot's deploy key needs write access on the repo
(it pushes the commits), and the publisher's own key needs it too (it writes the status branch).

Test: `python3 -I ops/pages-publisher/pages_publisher_selftest.py` (throwaway repos, a stub deploy, no network).

## Preview (the dev branch) before production

Cloudflare Pages gives every branch other than the project's production branch a free preview address, `https://<branch>.<project-subdomain>.pages.dev` (plus a hash
address per deploy), and marks previews noindex. A site can use it so that nothing reaches the public site without the person's yes:

```
bot ──push dev──▶ Gitea ──▶ publish-preview.sh ──▶ deploy-preview.sh (wrangler --branch=dev) ──▶ https://dev.<project>.pages.dev   (the preview)
                                  └─ writes status.json on the branch preview-status (state, url, missing)
the person looks, says yes ──▶ `gateway web produccion --confirmado` ──▶ main fast-forwards to dev ──▶ publish-from-gitea.sh (gate, deploy) ──▶ the public site
```
- `gateway web` config for such a site: `"branch": "dev", "url": "<preview address>", "prod_branch": "main", "prod_url": "<public address>"`. `publicar` pushes to dev and waits for the
  preview; `produccion --confirmado` (it refuses without the flag, with a dirty folder, or when production has changes dev lacks) fast-forwards main and waits for the public site.
- `publish-preview.sh <site> [branch]` never touches the working clone (that is production's) and has no gate: a preview exists to LOOK at, so a broken reference is shown,
  not blocked; the references it introduces compared with production go in the status as `missing`, `gateway web` warns about them and production refuses until they exist.
  Same proof as production: only "Deployment complete" counts, and never with a refusal line of `deploy-preview.sh` (`ABORTA`, which quotes names
  the bot chose) in the same output; retry after `RETRY_AFTER` s. The symlink rule of step 5 applies to a preview too
  (its address is public): `publish-preview.sh` blocks the commit (state `blocked` in `preview-status`), and `deploy-preview.sh` checks the commit
  before unpacking it and the unpacked tree before uploading it, also when run by hand. `deploy-preview.sh` runs `npx` in an empty
  folder of its own (`~/deploy-tmp/npx.*`): in the clone, a committed `node_modules/wrangler` or `.npmrc` would be used instead.
- Install per site next to the production timer: `install -m 755 publish-preview.sh deploy-preview.sh check-links.py ~/sitios-tools/`, `install -m 644 'preview@.service' 'preview@.timer' ~/.config/systemd/user/`,
  create the `dev` branch (`git push gitea main:dev`), `systemctl --user enable --now preview@<site>.timer`. Undo: disable the timer.
- A preview address is public to anyone who has or guesses the link (Cloudflare Access can protect it from the dashboard if that matters); it is for showing a person a page, not for secrets.
- Test: `python3 -I ops/pages-publisher/pages_preview_selftest.py`.
