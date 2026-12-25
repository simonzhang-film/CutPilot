#!/bin/bash
# Run from a macOS 15+ Apple Silicon graphical login session.
set -euo pipefail
dmg=${1:?Pass a local CutPilot dmg}
scratch=$(mktemp -d)
mount="$scratch/mount"
app="$scratch/CutPilot.app"
pid=""
worker=""
cleanup() {
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
        /usr/bin/osascript -l JavaScript -e "ObjC.import('AppKit'); $.NSRunningApplication.runningApplicationWithProcessIdentifier($pid).terminate" >/dev/null || true
    fi
    hdiutil detach "$mount" >/dev/null 2>&1 || true
    rm -rf "$scratch"
}
trap cleanup EXIT
mkdir "$mount"
hdiutil verify "$dmg"
hdiutil attach -readonly -nobrowse -mountpoint "$mount" "$dmg"
ditto "$mount/CutPilot.app" "$app"
hdiutil detach "$mount"
codesign --verify --strict "$app"
"$app/Contents/MacOS/CutPilot" >"$scratch/launcher.log" 2>&1 &
pid=$!
for ((i=0; i<120; i++)); do
    kill -0 "$pid"
    worker=$(pgrep -P "$pid" -f 'streamlit run' | head -1 || true)
    if [[ -n "$worker" ]]; then
        port=$(ps -p "$worker" -o command= | sed -nE 's/.*--server.port ([0-9]+).*/\1/p')
        if [[ -n "$port" ]] && [[ "$(curl -fsS --max-time 1 "http://127.0.0.1:$port/_stcore/health" 2>/dev/null || true)" == "ok" ]]; then break; fi
    fi
    sleep .5
done
[[ -n "$worker" && -n "$port" ]]
curl -fsS "http://127.0.0.1:$port/_stcore/health" | grep -qx ok
r="$app/Contents/Resources"
export PATH="$r/bin:/usr/bin:/bin" PYTHONHOME="$r/runtime" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$r" HOME="$scratch"
ffmpeg -nostdin -v error -f lavfi -i color=black:s=320x180:d=2 -f lavfi -i sine=d=2 -c:v libx264 -c:a aac "$scratch/source.mp4"
"$r/runtime/bin/python3" - "$scratch" <<'PY'
from pathlib import Path
import sys, subprocess
from cutpilot_project import probe_media, title_layout
from cutpilot_burnin import VideoExport
folder = Path(sys.argv[1])
media = probe_media(folder / "source.mp4")
job = VideoExport(media, [{"保留": True, "开始(s)": 0., "结束(s)": 2., "台词内容": "安装测试"}],
                  title_layout(media, "跟随原片", 12, 8), folder)
job.thread.join(60)
assert job.result, job.error
frame = subprocess.check_output(["ffmpeg","-v","error","-ss","1","-i",str(job.result),"-frames:v","1",
                                 "-pix_fmt","gray","-f","rawvideo","-"])
assert len(frame) == 320*180 and max(frame) > 200
PY
/usr/bin/osascript -l JavaScript -e "ObjC.import('AppKit'); $.NSRunningApplication.runningApplicationWithProcessIdentifier($pid).terminate"
for ((i=0; i<100; i++)); do kill -0 "$pid" 2>/dev/null || break; sleep .2; done
! kill -0 "$pid" 2>/dev/null || exit 1
wait "$pid"
! kill -0 "$worker" 2>/dev/null || exit 1
echo "PASS DMG copy, launcher health, bundled subtitle export and worker shutdown"
