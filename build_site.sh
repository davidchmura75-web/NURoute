#!/usr/bin/env bash
# Builds the deployable copy of the web route finder into _site/ (served at
# https://route.davidchmura.me/). Run from anywhere:  bash build_site.sh
#
# Locally, the pages in site/ borrow their styles and scripts from the sibling
# personal-website folder and read the map from this folder. The deployed copy is
# flat, and links to the live site's styles instead, so it keeps following them.
set -euo pipefail
cd "$(dirname "$0")"

SITE_URL="https://davidchmura.me/"
OUT="_site"

rm -rf "$OUT"
mkdir -p "$OUT"

for page in site/*.html; do
  sed -e "s|\.\./\.\./personal-website/|$SITE_URL|g" \
      -e "s|\.\./Northeastern Map Area\.json|Northeastern Map Area.json|g" \
      -e "s|\.\./northeastern_map\.jpg|northeastern_map.jpg|g" \
      "$page" > "$OUT/$(basename "$page")"
done

cp "Northeastern Map Area.json" northeastern_map.jpg "$OUT/"

# Same caching rule as the main site: browsers re-check pages on each visit, so a
# deploy shows up right away. The map file is included since it changes too.
cat > "$OUT/.htaccess" <<'EOF'
<IfModule mod_headers.c>
  <FilesMatch "\.(html|css|js|json)$">
    Header set Cache-Control "no-cache"
  </FilesMatch>
</IfModule>
EOF

# Anything still pointing outside the folder would 404 once deployed.
if grep -n '\.\./' "$OUT"/*.html; then
  echo "error: the lines above still link outside _site/" >&2
  exit 1
fi
echo "Built $OUT/:"
ls -A "$OUT"
