# CutPilot Pro 2.2.1 · Build 222

CutPilot Pro 是一款为采访、纪录片和长访谈设计的 macOS 字幕与粗剪工具。这个测试版本面向 Apple Silicon 和 macOS 15 及以上系统。

- **本地转写**　首次使用时按硬件和素材需求选择 Qwen3-ASR 0.6B 或 1.7B。下载并启用模型后可以离线转写。使用云端引擎时，音频会发送至所选服务商。
- **逐句校对**　在视频旁搜索台词、重听单句、修改文字和标记保留状态。多音轨项目的试听、转写、对齐和视频导出使用同一条音轨。
- **字幕排版**　预览断行、底边距、描边、阴影和安全区。可选用 Qwen3-ForcedAligner 对照原声，确认后应用时间码。
- **导出**　支持 FCPXML、场记文档、SRT、VTT 和烧录字幕的 MP4。MP4 保留完整原片，只显示保留的字幕。选择「跟随原片」可保留原片尺寸。横屏和竖屏预设分别为 1920 × 1080 和 1080 × 1920。

## 在已安装 Build 222 的 Mac 上运行源码

以下命令从仓库根目录执行，复用测试版应用中的 Python 3.11 和 FFmpeg。应用与模型权重单独提供。单独启动 Streamlit 时，桌面菜单和原生内存压力监测由 Swift 启动器提供。

```sh
resources="/Applications/CutPilot.app/Contents/Resources"
export PATH="$resources/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1
"$resources/runtime/bin/python3" -m streamlit run app_latest.py \
  --server.address 127.0.0.1 --server.enableCORS true --server.enableXsrfProtection true
```

## 回归测试

在同一终端运行。测试使用合成素材，原声对齐测试使用模拟引擎。

```sh
"$resources/runtime/bin/python3" -m unittest discover -v -p 'test_cutpilot_*.py'
work="$(mktemp -d)"
swiftc -target arm64-apple-macosx15.0 -module-cache-path "$work/cache" CutPilot.swift -o "$work/CutPilot"
"$work/CutPilot" --test-worker-exit "$work/worker.log"
```

## Source layout

CutPilot Pro runs on Apple silicon with macOS 15 or later. Build 222 uses a Swift/AppKit launcher and a local Streamlit workspace. The commands above use the runtime from an installed test build.

- `CutPilot.swift` builds the executable at `Contents/MacOS/CutPilot`. Use `Info.plist` in `Contents`.
- Place `app_latest.py`, `cutpilot_*.py`, `cutpilot_model_manifest.json`, `assets/logo.png` and `assets/transcript/` under `Contents/Resources`, preserving relative paths. Copy `assets/AppIcon.icns` to `Contents/Resources/AppIcon.icns`.
- The launcher expects `runtime/bin/python3`, `bin/ffmpeg` with libass and libx264, and `bin/ffprobe` under Resources. Model weights are installed separately through Model Manager.
- `app.py` forwards to the current workspace. The older Python desktop and PyInstaller scripts describe the 1.x packaging process.
