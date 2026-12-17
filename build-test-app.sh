#!/bin/bash
# Assemble an isolated local build, using the existing Apple Silicon runtime.
set -euo pipefail
cd "$(dirname "$0")"
base="${CUTPILOT_BASE_APP:-/Applications/CutPilot.app}"
resources="$base/Contents/Resources"
version=$(/usr/bin/plutil -extract CFBundleShortVersionString raw Info.plist)
build=$(/usr/bin/plutil -extract CFBundleVersion raw Info.plist)
out="${1:-../build-$build}"
app="$out/CutPilot.app"
if [[ -e "$app" || -L "$app" ]]; then
    echo "Output already exists. Choose a new output directory." >&2
    exit 1
fi
[[ -x "$resources/runtime/bin/python3" && -x "$resources/bin/ffmpeg" && -x "$resources/bin/ffprobe" ]]
/usr/bin/plutil -lint Info.plist
grep -Fq "CutPilot Pro v$version " app_latest.py
mkdir -p "$out"
swiftc -target arm64-apple-macosx15.0 -module-cache-path "$out/cache" \
    CutPilot.swift UpdateFeed.swift UpdateCenter.swift -o "$out/CutPilot"
"$out/CutPilot" --test-worker-exit "$out/worker.log"
swiftc -target arm64-apple-macosx15.0 -module-cache-path "$out/cache" \
    Tests/UpdateTests.swift UpdateFeed.swift UpdateCenter.swift -o "$out/UpdateTests"
"$out/UpdateTests"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources/assets/transcript"
target="$app/Contents/Resources"
cp Info.plist "$app/Contents/"
cp "$out/CutPilot" "$app/Contents/MacOS/"
cp "$resources/AppIcon.icns" "$target/"
for folder in runtime bin .streamlit; do
    /usr/bin/ditto "$resources/$folder" "$target/$folder"
done
cp assets/logo.png assets/en.json assets/zh-Hant.json assets/editor-strings.json "$target/assets/"
cp assets/transcript/{editor.css,editor.js,index.html} "$target/assets/transcript/"
cp ReleaseNotes.txt app_latest.py cutpilot_*.py cutpilot_model_manifest.json "$target/"
/usr/bin/codesign --force --sign - --timestamp=none "$app"
/usr/bin/codesign --verify --strict --verbose=2 "$app"
echo "Local test build $version ($build): $app"
