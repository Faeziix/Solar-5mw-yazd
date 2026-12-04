#!/bin/sh
# Copy the plotted drawing set into the site and render sheet images.
# Run after cad/build.py:  bun run drawings
set -eu
cd "$(dirname "$0")/.."
OUT=../out
PUB=public
[ -f "$OUT/KAVIR-5MW-set.pdf" ] || { echo "no drawing set in $OUT: run cad/build.py first" >&2; exit 1; }
mkdir -p "$PUB/sheets/full" "$PUB/files"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for pdf in "$OUT"/KAVIR-5MW-[A-Z]-[0-9][0-9][0-9].pdf; do
  n=$(basename "$pdf" .pdf); n=${n#KAVIR-5MW-}
  pdftoppm -scale-to-x 4960 -scale-to-y -1 -png -singlefile "$pdf" "$tmp/$n"
  magick "$tmp/$n.png" -quality 84 "$PUB/sheets/full/$n.webp"
  magick "$tmp/$n.png" -resize 1600x -quality 82 "$PUB/sheets/$n.webp"
  cp "$pdf" "$PUB/files/KAVIR-5MW-$n.pdf"
  echo "sheet $n"
done
cp "$OUT/KAVIR-5MW-set.pdf" "$OUT/KAVIR-5MW.dwg" "$OUT/KAVIR-5MW.dxf" "$PUB/files/"
cp "$OUT"/KAVIR-5MW-*.csv "$PUB/files/"
du -sh "$PUB/sheets" "$PUB/files"
