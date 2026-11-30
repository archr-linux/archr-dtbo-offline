#!/usr/bin/env bash
# Builds the ready-made offline generator for the machine it runs on, then
# checks it: the engine inside is the one in SRC (sha256), the engine's
# command line gives the same overlay as `python archr_dtbo.py`, and the
# step-by-step questions, fed through stdin, give that same overlay too.
#
#   build-binary.sh SRC SMOKE_DTB_GZ OUT_FILE
#
# SRC is the unpacked archr-dtbo-offline/ folder of the zip, so the
# executable carries exactly what the zip carries. Runs on the GitHub
# runners (Windows through Git Bash) and locally; needs Python with
# PyInstaller installed.
set -euo pipefail

PY="${PYTHON:-python}"
command -v "$PY" >/dev/null 2>&1 || PY=python3
abspath() { case "$1" in /*) echo "$1" ;; *) echo "$PWD/$1" ;; esac; }
SRC="$(abspath "$1")"
SMOKE_GZ="$(abspath "$2")"
OUT="$(abspath "$3")"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cp -r "$SRC" "$WORK/src"

exe=archr-overlay
strip=""
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) exe=archr-overlay.exe ;;
  # The runner's Python carries debug symbols: 20 MB unstripped, 8 stripped.
  Linux) strip=--strip ;;
esac

(
  cd "$WORK/src"
  # The engine goes in twice: compiled, as the module the front end
  # imports, and as a plain file, so --version can hash the exact source.
  "$PY" -m PyInstaller --noconfirm --clean --onefile --console \
    --name archr-overlay $strip \
    --hidden-import archr_dtbo --hidden-import fdt \
    --add-data "archr_dtbo.py:." \
    --add-data "archr-bases:archr-bases" \
    --distpath "$WORK/dist" --workpath "$WORK/build" \
    archr_dtbo_tui.py
)
BIN="$WORK/dist/$exe"

cd "$WORK"
"$PY" -c "import gzip,shutil,sys; shutil.copyfileobj(gzip.open(sys.argv[1]), open('smoke.dtb','wb'))" "$SMOKE_GZ"

echo "== version"
"$BIN" --version | tee version.txt
want="$("$PY" -c "import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" "$SRC/archr_dtbo.py")"
grep -q "engine-sha256 $want" version.txt || { echo "engine inside is not $SRC/archr_dtbo.py" >&2; exit 1; }

echo "== reference: python archr_dtbo.py"
"$PY" "$WORK/src/archr_dtbo.py" smoke.dtb SDORIG-NAm -o ref.dtbo 2>/dev/null

echo "== executable, engine command line"
"$BIN" smoke.dtb SDORIG-NAm -o cli.dtbo 2>/dev/null
cmp ref.dtbo cli.dtbo

echo "== executable, questions through stdin"
# English, the file, R36S Soysauce, standard options, recommended choices.
printf '1\nsmoke.dtb\n3\n\n\n' | ARCHR_TUI_NO_OPEN=1 "$BIN" --no-pause --out-dir tui-out > tui.txt
cmp ref.dtbo tui-out/mipi-panel.dtbo
grep -q "Done! The file was created here" tui.txt

mkdir -p "$(dirname "$OUT")"
cp "$BIN" "$OUT"
echo "ok: $OUT ($(wc -c < "$OUT") bytes)"
