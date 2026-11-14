#!/usr/bin/env bash
# Download the two PUBLIC pretrained networks the models are built on, from their original sources, at the pinned
# versions recorded in configs/models/weights.yaml and configs/models/external_assets.yaml. Every file is checked
# against its pinned SHA-256; a file that differs is deleted and the script fails.
#
#   scripts/download_pretrained.sh
#
#   models/pretrained/wide_resnet50_2.tv_in1k/model.safetensors   (276 MB) Hugging Face timm/wide_resnet50_2.tv_in1k,
#        revision 343c5fa5..., licence BSD-3-Clause (torchvision ImageNet weights) - backbone of the cloud PatchCore model
#   models/pretrained/efficientad_teacher/efficientad_pretrained_weights/pretrained_teacher_small.pth  (10.8 MB) from the
#        anomalib GitHub release "efficientad_pretrained_weights" (40 MB zip; Apache-2.0 repository) - edge EfficientAD-S teacher
#
# The TRAINED checkpoints (models/checkpoints/) are NOT public: see docs/MODEL_SETUP.md.
set -euo pipefail
cd "$(dirname "$0")/.."
command -v curl >/dev/null || { echo "curl is required (sudo apt install curl)" >&2; exit 1; }
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3

fetch() {  # url dest sha256
  local url=$1 dest=$2 sha=$3
  if [ -f "$dest" ] && [ "$(sha256sum "$dest" | cut -d' ' -f1)" = "$sha" ]; then echo "already present: $dest"; return; fi
  mkdir -p "$(dirname "$dest")"
  echo "downloading $url"
  curl -fL --retry 3 -o "$dest.part" "$url"
  if [ "$(sha256sum "$dest.part" | cut -d' ' -f1)" != "$sha" ]; then rm -f "$dest.part"; echo "SHA-256 mismatch for $url" >&2; exit 1; fi
  mv "$dest.part" "$dest"
}

fetch "https://huggingface.co/timm/wide_resnet50_2.tv_in1k/resolve/343c5fa59ca8a131e0cdf42144a641b36a0387c2/model.safetensors" \
      models/pretrained/wide_resnet50_2.tv_in1k/model.safetensors \
      df6fb6c4824769769de18e14088475fd6ee94236849aa4e5d8022ba9d9a9a16c

TEACHER=models/pretrained/efficientad_teacher/efficientad_pretrained_weights/pretrained_teacher_small.pth
TEACHER_SHA=a16ded54719674435576aee641152616a640dfc6dc2b83115dab6e226610ae7d
if [ -f "$TEACHER" ] && [ "$(sha256sum "$TEACHER" | cut -d' ' -f1)" = "$TEACHER_SHA" ]; then
  echo "already present: $TEACHER"
else
  ZIP=models/pretrained/efficientad_teacher/efficientad_pretrained_weights.zip
  fetch "https://github.com/open-edge-platform/anomalib/releases/download/efficientad_pretrained_weights/efficientad_pretrained_weights.zip" \
        "$ZIP" c09aeaa2b33f244b3261a5efdaeae8f8284a949470a4c5a526c61275fe62684a
  "$PY" - "$ZIP" "$TEACHER" <<'EOF'
import sys, zipfile, pathlib
z, out = zipfile.ZipFile(sys.argv[1]), pathlib.Path(sys.argv[2])
name = next(n for n in z.namelist() if n.endswith("pretrained_teacher_small.pth"))
out.parent.mkdir(parents=True, exist_ok=True)
out.write_bytes(z.read(name))
EOF
  rm -f "$ZIP"
  [ "$(sha256sum "$TEACHER" | cut -d' ' -f1)" = "$TEACHER_SHA" ] || { rm -f "$TEACHER"; echo "teacher SHA-256 mismatch" >&2; exit 1; }
fi
echo "OK: pretrained networks present and verified."
