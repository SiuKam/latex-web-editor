#!/bin/bash
# Compile a .tex file with pdflatex (three passes) in a separate build folder.
# The source folder is not touched; figures are reached through a symlink.
# Usage: bash build_pdf.sh [file.tex] [build_dir]
#   defaults: example/manuscript.tex, <tex folder>/build
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
TEX="${1:-$HERE/example/manuscript.tex}"
[ -f "$TEX" ] || { echo "no such file: $TEX"; exit 1; }
SRC="$(cd "$(dirname "$TEX")" && pwd)"
NAME="$(basename "$TEX" .tex)"
OUT="${2:-$SRC/build}"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
cp "$SRC/$NAME.tex" "$OUT/" || exit 1
for d in "$SRC"/*/; do
  d="${d%/}"; b="$(basename "$d")"
  [ "$d" = "$OUT" ] || [ "$b" = backups ] || [ -e "$OUT/$b" ] || ln -s "$d" "$OUT/$b"
done
cd "$OUT" || exit 1
for i in 1 2 3; do
  pdflatex -interaction=nonstopmode -halt-on-error "$NAME.tex" > "run$i.log" 2>&1 || {
    echo "pdflatex failed, see $OUT/$NAME.log"; grep -n -A4 '^!' "$NAME.log" | head -30; exit 1; }
done
grep -E "Overfull \\\\hbox \([0-9]{2,}|undefined" "$NAME.log" | sort | uniq -c
echo "PDF: $OUT/$NAME.pdf"
