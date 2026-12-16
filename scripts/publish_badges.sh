#!/usr/bin/env bash
# Publie (commit + push) les badges SVG modifiés, de façon sûre.
#
# Usage : scripts/publish_badges.sh "Message de commit" docs/a.svg [docs/b.svg ...]
#
# - ne committe que les fichiers indiqués, et seulement s'ils ont changé ;
# - si la branche distante a avancé entre-temps (autre exécution), récupère
#   ses commits (rebase) puis réessaie : jusqu'à 4 tentatives ;
# - n'utilise jamais de push forcé ;
# - en cas d'échec définitif : code retour 1 et annotation d'erreur.

set -euo pipefail

message="$1"
shift

git config user.name "github-actions[bot]"
git config user.email "github-actions[bot]@users.noreply.github.com"

git add -- "$@"

if git diff --cached --quiet; then
  echo "No badge change: nothing to commit."
  echo "- Publication : aucun changement, rien à publier" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
  exit 0
fi

echo "Files changed:"
git diff --cached --name-only
git commit -q -m "$message"

branch="${GITHUB_REF_NAME:-main}"
for attempt in 1 2 3 4; do
  if git push origin "HEAD:${branch}"; then
    sha="$(git rev-parse HEAD)"
    echo "Push OK (attempt ${attempt}): ${sha}"
    echo "- Publication : commit \`${sha:0:7}\` poussé sur \`${branch}\` (tentative ${attempt})" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
    exit 0
  fi
  echo "::warning title=Publication::Push refusé (tentative ${attempt}/4), la branche distante a probablement avancé : rebase puis nouvel essai."
  sleep $((attempt * 5))
  if ! git pull --rebase -q origin "$branch"; then
    git rebase --abort || true
    echo "::error title=Publication::Conflit Git lors du rebase : badges non publiés."
    exit 1
  fi
done

echo "::error title=Publication::Push impossible après 4 tentatives : badges non publiés."
echo "- Publication : ÉCHEC du push" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
exit 1
