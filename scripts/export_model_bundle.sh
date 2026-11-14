#!/usr/bin/env bash
# Copy the model files this application needs OUT OF an existing installation (for example the original development
# workstation) into a "model bundle" folder that can be carried to another PC.
#
#   scripts/export_model_bundle.sh SOURCE_FOLDER BUNDLE_FOLDER
#
# SOURCE_FOLDER  a project folder that already has the models (it contains models/checkpoints/ and models/pretrained/)
# BUNDLE_FOLDER  a new or empty folder; the files are written there with the same relative paths
#
# The file list and SHA-256 values come from models/MODEL_FILES.sha256 (34 files, about 3.2 GB). The source is only
# read. Every copied file is verified. Nothing is downloaded.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
MANIFEST="$HERE/models/MODEL_FILES.sha256"
[ $# -eq 2 ] || { echo "usage: scripts/export_model_bundle.sh SOURCE_FOLDER BUNDLE_FOLDER" >&2; exit 2; }
SRC="$(cd "$1" && pwd)"
mkdir -p "$2"
DST="$(cd "$2" && pwd)"
[ "$SRC" != "$DST" ] || { echo "SOURCE_FOLDER and BUNDLE_FOLDER must differ" >&2; exit 2; }
n=0
while read -r sha rel; do
  [ -f "$SRC/$rel" ] || { echo "MISSING in source: $rel" >&2; exit 1; }
  mkdir -p "$DST/$(dirname "$rel")"
  cp --preserve=timestamps "$SRC/$rel" "$DST/$rel"
  n=$((n + 1))
done < "$MANIFEST"
cp "$MANIFEST" "$DST/MODEL_FILES.sha256"
echo "copied $n files; verifying SHA-256 ..."
(cd "$DST" && sha256sum -c --quiet MODEL_FILES.sha256)
echo "OK: model bundle written to $DST ($(du -sh "$DST" | cut -f1))"
echo "On the target PC: scripts/import_models.sh $DST"
