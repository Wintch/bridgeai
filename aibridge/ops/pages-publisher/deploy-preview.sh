#!/usr/bin/env bash
# deploy-preview.sh <site> [branch=dev] — deploy ONE branch of a site's git repo as a Cloudflare Pages PREVIEW (never production).
# git archive of gitea/<branch> -> wrangler@3 pages deploy --branch=<branch>. Pages gives every branch other than the project's production branch
# its own address (https://<branch>.<project>.pages.dev) and a hash address per deploy, free, and marks previews noindex. Aborts when a file in
# the branch is over 25 MiB (Pages refuses the whole deploy), or when it has a symlink that is absolute or leads out of the site tree
# (check-links.py, installed beside this script: wrangler would follow it, and the preview address is public). The token stays on this machine (~/.cloudflare.env), as in deploy-site.sh.
# Project = the site's name. Prints wrangler's own output: "Deployment complete! Take a peek over at https://<hash>.<project>.pages.dev" is
# what publish-preview.sh takes as proof (and the source of the branch address).
set -uo pipefail
site="${1:?usage: deploy-preview.sh <site> [branch]}"; branch="${2:-dev}"; REMOTE="${REMOTE:-gitea}"
[[ "$site" =~ ^[a-z0-9][a-z0-9-]{0,40}$ && "$branch" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,60}$ ]] || { echo "bad site or branch name" >&2; exit 2; }
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; LINKS="${LINKS:-$here/check-links.py}"
source ~/.cloudflare.env
export CLOUDFLARE_API_TOKEN="$CF_API_TOKEN" CLOUDFLARE_ACCOUNT_ID="$CF_ACCOUNT_ID"
d="$HOME/sites/$site"; [ -d "$d/.git" ] || { echo "no es repo git: $d"; exit 1; }
# one commit, resolved once: what is checked is what is unpacked, even if the branch moves meanwhile
sha=$(git -C "$d" rev-parse --verify -q "$REMOTE/$branch^{commit}") || { echo "ABORTA: no hay $REMOTE/$branch"; exit 1; }
big=$(git -C "$d" archive "$sha" | tar -tvf - 2>/dev/null | awk '$3>26214400{print $3, $6}')
if [ -n "$big" ]; then echo "ABORTA: archivos >25MiB en $branch:"; echo "$big"; exit 1; fi
# wrangler reads functions/ and its own config from the folder it starts in, which is an empty one here (see below): say so
for f in functions wrangler.toml wrangler.json wrangler.jsonc; do
  [ -e "$d/$f" ] && { echo "ABORTA: the site has $f, which this preview does not deploy (the operator decides)"; exit 1; }
done
# before anything is unpacked, the commit; after, the folder that is uploaded
refuse_links() { echo "ABORTA: symlinks that are absolute, lead out of the site tree or loop (or the check could not run):"; printf '%s\n' "$1"; }
links=$(python3 -I -B "$LINKS" "$d" "$sha" 2>&1) || { refuse_links "$links"; exit 1; }
tree="$HOME/deploy-tmp/$site.preview.tree"; rm -rf "$tree" && mkdir -p "$tree"
git -C "$d" archive "$sha" | tar -x -C "$tree" || { echo "archive FALLO"; exit 1; }
links=$(python3 -I -B "$LINKS" --folder "$tree" 2>&1) || { refuse_links "$links"; rm -rf "$tree"; exit 1; }
echo "-- preview ($(find "$tree" -type f | wc -l) archivos) de la rama $branch -> proyecto $site --"
# npx takes a node_modules/wrangler, and npm a .npmrc, from the current folder: never start it in the clone the bot commits to (nor
# in the branch's tree). An empty folder of our own; the tree goes by its full path.
run="$(mktemp -d "$HOME/deploy-tmp/npx.XXXXXX")" || { echo "mktemp FALLO"; exit 1; }
(cd "$run" && npx wrangler@3 pages deploy "$tree" --project-name="$site" --branch="$branch" 2>&1) | tail -8
rm -rf "$tree" "$run"
