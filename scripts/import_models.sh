#!/usr/bin/env bash
# Install the model files from a model bundle (made with scripts/export_model_bundle.sh) into this folder.
#
#   scripts/import_models.sh BUNDLE_FOLDER [--hardlink]
#
# Every file listed in models/MODEL_FILES.sha256 is copied to the same relative path here, its SHA-256 is verified,
# and the trained checkpoints are made read-only (the model registry refuses writable checkpoint files).
# --hardlink  link instead of copy (saves disk space; only when the bundle is on the same file system and will be kept)
# Files that are already present and correct are left alone.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
MANIFEST="$HERE/models/MODEL_FILES.sha256"
[ $# -ge 1 ] && [ $# -le 2 ] || { echo "usage: scripts/import_models.sh BUNDLE_FOLDER [--hardlink]" >&2; exit 2; }
SRC="$(cd "$1" && pwd)"
MODE="${2:-copy}"
[ "$MODE" = copy ] || [ "$MODE" = --hardlink ] || { echo "unknown option $MODE" >&2; exit 2; }
n=0; skipped=0; missing=0
while read -r sha rel; do
  dst="$HERE/$rel"
  if [ -f "$dst" ] && [ "$(sha256sum "$dst" | cut -d' ' -f1)" = "$sha" ]; then
    skipped=$((skipped + 1))
  elif [ -f "$SRC/$rel" ]; then
    mkdir -p "$(dirname "$dst")"
    rm -f "$dst"
    if [ "$MODE" = --hardlink ]; then ln "$SRC/$rel" "$dst"; else cp "$SRC/$rel" "$dst"; fi
    n=$((n + 1))
  else
    echo "MISSING in bundle: $rel" >&2
    missing=$((missing + 1))
  fi
done < "$MANIFEST"
echo "installed $n files, $skipped already present, $missing missing; verifying SHA-256 ..."
(cd "$HERE" && sha256sum -c --quiet "$MANIFEST") || { echo "FAILED: some model files are missing or differ (see above)" >&2; exit 1; }
# registered (trained) checkpoints must be read-only (configs/models/model_registry.yaml rule)
grep ' models/checkpoints/' "$MANIFEST" | while read -r _ rel; do chmod a-w "$HERE/$rel"; done
echo "OK: all $(wc -l < "$MANIFEST") model files present and verified; checkpoints are read-only."
