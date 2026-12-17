# CutPilot Pro 2.2.3 · Build 225

CutPilot Pro 是一款为采访、纪录片和长访谈设计的 macOS 字幕与粗剪工具。这个测试版本面向 Apple Silicon 和 macOS 15 及以上系统。

- **本地转写**　首次使用时按硬件和素材需求选择 Qwen3-ASR 0.6B 或 1.7B。下载并启用模型后可以离线转写。使用云端引擎时，音频会发送至所选服务商。
- **逐句校对**　在视频旁搜索台词、重听单句、修改文字和标记保留状态。多音轨项目的试听、转写、对齐和视频导出使用同一条音轨。
- **字幕排版**　预览断行、底边距、描边、阴影和安全区。可选用 Qwen3-ForcedAligner 对照原声，确认后应用时间码。
- **导出**　支持 FCPXML、场记文档、SRT、VTT 和烧录字幕的 MP4。MP4 保留完整原片，只显示保留的字幕。选择「跟随原片」可保留原片尺寸。横屏和竖屏预设分别为 1920 × 1080 和 1080 × 1920。

## 创作者与致谢 · Credits

**[Simon Zhang](https://github.com/zjc1991218-bot)** · 创作者与主要开发者 · Creator & Lead Developer

[![OpenAI Codex](https://img.shields.io/badge/OpenAI-Codex-20252B?style=flat-square)](https://openai.com/codex/)
[![Google Antigravity](https://img.shields.io/badge/Google-Antigravity-3367D6?style=flat-square)](https://antigravity.google/)
[![Swift](https://img.shields.io/badge/Swift-AppKit-F05138?style=flat-square)](https://www.swift.org/)
[![Python](https://img.shields.io/badge/Python-3.11-3776AB?style=flat-square)](https://www.python.org/)

| 项目 | 用途 |
|---|---|
| [OpenAI Codex](https://openai.com/codex/) · [Google Antigravity](https://antigravity.google/) | AI 辅助开发 |
| [Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR) · Qwen3-ForcedAligner | 语音转写与字幕时间对齐 |
| [PyTorch](https://pytorch.org/) | 本地模型推理 |
| [FFmpeg](https://ffmpeg.org/) | 音视频处理与字幕烧录 |
| Swift · [Streamlit](https://streamlit.io/) | 原生窗口与剪辑工作台 |

在 macOS 的「CutPilot Pro → 关于 CutPilot Pro → 致谢」中也可查看开发信息。

## 界面语言与更新

首次配置或在「工作台设置 → 界面语言 / Language」选择跟随系统、简体中文、繁體中文或 English。设置独立保存到 `~/.cutpilot/interface.json`，不转换字幕或修改模型偏好。原生菜单和更新窗口同步切换。第三方报错和系统对话框可能沿用原语言。

在 CutPilot Pro 菜单中检查更新，按 ⌘, 修改自动检查设置。默认在启动时每 24 小时最多查询一次 GitHub 的最新正式版。标签使用 v2.3.0 或 v2.3.0+231 格式。手动下载，不会自行安装。

运行 `./build-test-app.sh` 从本机已安装的测试版复制内置 Python、FFmpeg 等运行环境，构建独立临时签名测试包。模型需在新电脑上单独选择下载。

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
swiftc -target arm64-apple-macosx15.0 -module-cache-path "$work/cache" CutPilot.swift UpdateCenter.swift UpdateFeed.swift -o "$work/CutPilot"
"$work/CutPilot" --test-worker-exit "$work/worker.log"
```

## Source layout

CutPilot Pro runs on Apple silicon with macOS 15 or later. Build 225 uses a Swift/AppKit launcher and a local Streamlit workspace. The commands above use the runtime from an installed test build.

- `CutPilot.swift` builds the executable at `Contents/MacOS/CutPilot`. Use `Info.plist` in `Contents`.
- Place `app_latest.py`, `cutpilot_*.py`, `cutpilot_model_manifest.json`, the JSON catalogs in `assets/`, `ReleaseNotes.txt`, `assets/logo.png` and `assets/transcript/` under `Contents/Resources`, preserving relative paths. Copy `assets/AppIcon.icns` to `Contents/Resources/AppIcon.icns`.
- The launcher expects `runtime/bin/python3`, `bin/ffmpeg` with libass and libx264, and `bin/ffprobe` under Resources. Model weights are installed separately through Model Manager.
- `app.py` forwards to the current workspace. The older Python desktop and PyInstaller scripts describe the 1.x packaging process.

## 提交署名

Git 保留实际提交者身份。使用 AI 辅助时用 `AI-Assisted-by` 记录工具名。Codex 参与的提交同时添加关联 GitHub 账号 `@codex` 的 `Co-authored-by`。GitHub 根据默认分支上的提交计算 Contributors。

新克隆可在仓库根目录执行 `test ! -e .git/hooks/commit-msg && cp scripts/commit-msg .git/hooks/commit-msg` 启用本地署名。已配置其他 hooks 路径时请沿用自己的配置。钩子依据 Codex 或 Claude Code 的会话标志识别工具。使用 Antigravity 时可在该会话执行 `export CUTPILOT_AI_TOOL=antigravity`，纯人工提交可用 `CUTPILOT_AI_TOOL=none git commit`。通过 API 创建提交时，在提交正文末尾记录实际使用的工具。Codex 参与时也添加 `Co-authored-by: Codex <267193182+codex@users.noreply.github.com>`。采用 squash 合并时，将这条署名保留在最终提交说明中。
