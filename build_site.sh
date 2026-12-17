#!/usr/bin/env bash
# Builds a deployable copy of the web route finder.
#
#   bash build_site.sh
#       -> _site/, for https://route.davidchmura.me/ (the GitHub Actions deploy)
#
#   bash build_site.sh ../personal-website/nuroute ../ --unlisted
#       -> a folder inside the personal website, served at https://davidchmura.me/nuroute/.
#          --unlisted adds a noindex tag so search engines skip it; nothing on the site
#          links to it, so only people with the URL find it.
#
# Locally, the pages in site/ borrow their styles and scripts from the sibling
# personal-website folder and read the map from this folder. A built copy is flat,
# with those links pointing at SITE_URL instead.
set -euo pipefail
cd "$(dirname "$0")"

OUT="${1:-_site}"
SITE_URL="${2:-https://davidchmura.me/}"
UNLISTED="${3:-}"

# The output folder is wiped first, so refuse anything that isn't clearly ours.
if [ -e "$OUT" ] && [ ! -f "$OUT/Northeastern Map Area.json" ] && [ -n "$(ls -A "$OUT")" ]; then
  echo "error: $OUT exists and doesn't look like a route finder build; not deleting it" >&2
  exit 1
fi

rm -rf "$OUT"
mkdir -p "$OUT"

for page in site/*.html; do
  sed -e "s|\.\./\.\./personal-website/|$SITE_URL|g" \
      -e "s|\.\./Northeastern Map Area\.json|Northeastern Map Area.json|g" \
      -e "s|\.\./northeastern_map\.jpg|northeastern_map.jpg|g" \
      "$page" > "$OUT/$(basename "$page")"
  if [ "$UNLISTED" = "--unlisted" ]; then
    sed -i 's|<meta name="viewport"|<meta name="robots" content="noindex, nofollow">\n    &|' "$OUT/$(basename "$page")"
  fi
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
if [ "$UNLISTED" = "--unlisted" ]; then
  # also covers the map file and image, which can't carry a meta tag
  cat >> "$OUT/.htaccess" <<'EOF'
<IfModule mod_headers.c>
  Header set X-Robots-Tag "noindex, nofollow"
</IfModule>
EOF
fi

# Anything still pointing outside the build (other than SITE_URL) would 404 once deployed.
LEFTOVER='\.\./'
[ "$SITE_URL" = "../" ] && LEFTOVER='\.\./\.\./'   # one level up is the site itself there
if grep -n "$LEFTOVER" "$OUT"/*.html; then
  echo "error: the lines above still link outside $OUT/" >&2
  exit 1
fi
echo "Built $OUT/:"
ls -A "$OUT"
