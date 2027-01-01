#!/bin/bash
# Builds "dist/Live Subtitles.app" and its zip. Needs an Apple silicon Mac with Xcode tools.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=cpython-3.12.16+20261215-aarch64-apple-darwin-install_only_stripped.tar.gz
PY_SHA=608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255
APP="dist/Live Subtitles.app"; C="$APP/Contents"; R="$C/Resources"
rm -rf dist; mkdir -p "$C/MacOS" "$R"
curl -fsSL -o dist/python.tar.gz "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/${PY/+/%2B}"
echo "$PY_SHA  dist/python.tar.gz" | shasum -a 256 -c -
tar -xzf dist/python.tar.gz -C dist; mv dist/python "$R/runtime"; rm dist/python.tar.gz
RT="$R/runtime"
"$RT/bin/python3.12" -m pip install -q --no-compile --disable-pip-version-check -r requirements.txt
for m in "small.en d1d751a5f8271d482d14ca55d9e2deeebbae577f" "base.en 3d3d5dee26484f91867d81cb899cfcf72b96be6c"; do
  set -- $m
  "$RT/bin/python3.12" -c "import sys; from huggingface_hub import snapshot_download as d; d('Systran/faster-whisper-'+sys.argv[1], revision=sys.argv[2], local_dir=sys.argv[3], allow_patterns=['config.json','model.bin','tokenizer.json','vocabulary.txt'])" "$1" "$2" "$R/models/$1"
  rm -rf "$R/models/$1/.cache"
done
# PyAV bundles GPL video encoders and isn't used (see app/live_subtitles.py)
"$RT/bin/python3.12" -m pip uninstall -q -y av pip
test -f "$RT/lib/python3.12/LICENSE.txt" || { echo "Python licence missing"; exit 1; }
find "$RT/bin" -mindepth 1 ! -name python3.12 -delete
rm -rf "$RT/include" "$RT/share"
mkdir "$R/app"; cp app/live_subtitles.py "$R/app/"; cp -R licenses "$R/"; cp LICENSE THIRD-PARTY-NOTICES.md "$R/"
find "$R" -name __pycache__ -type d -prune -exec rm -rf {} +
"$RT/bin/python3.12" -B -m compileall -q -j 0 -s "$PWD/$R" --invalidation-mode unchecked-hash "$PWD/$RT/lib" || true
cp mac/Info.plist "$C/"
clang -O2 -Wall -mmacosx-version-min=14.0 -arch arm64 mac/launcher.c -o "$C/MacOS/LiveSubtitles"
swiftc -O -target arm64-apple-macos14.0 mac/audio-capture.swift -o "$C/MacOS/audio-capture"
find "$R" -type f \( -name '*.so' -o -name '*.dylib' -o -path '*/bin/python3.12' \) -print0 | xargs -0 codesign --force -s - 2>/dev/null
codesign --force -s - "$C/MacOS/audio-capture"
codesign --force -s - "$APP"
codesign --verify --deep --strict "$APP" && echo "signature OK"
if find "$R" \( -iname '*x264*' -o -iname '*x265*' \) | grep .; then echo "unexpected GPL codec"; exit 1; fi
ditto -c -k --keepParent "$APP" dist/LiveSubtitles-macos.zip
du -sh "$APP" dist/LiveSubtitles-macos.zip
