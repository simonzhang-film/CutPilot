<div align="center">
  <img src="assets/logo_macos.png" width="112" alt="CutPilot Pro 应用图标">
  <h1>CutPilot Pro</h1>
  <p><strong>为采访和纪录片制作的 Mac 本地 AI 转写、字幕校对与粗剪工作台</strong></p>
  <p>测试版 v2.2.5 · Build 227 · Apple Silicon · macOS 15+</p>
  <p><strong>简体中文</strong> · <a href="README_EN.md">English</a></p>
  <p>
    <a href="https://github.com/simonzhang-film/CutPilot/releases/latest"><img src="https://img.shields.io/badge/macOS_DMG-v2.2.5-0071E3?style=flat-square&logo=apple&logoColor=white" alt="macOS DMG v2.2.5"/></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/Source--Available-PolyForm_NC_1.0-E67E22?style=flat-square" alt="Source-Available PolyForm NC 1.0"/></a>
    <a href="https://ko-fi.com/simonzhangfilm"><img src="https://img.shields.io/badge/Ko--fi-Support-FF5E5B?style=flat-square&logo=ko-fi&logoColor=white" alt="Ko-fi"/></a>
    <a href="https://ifdian.net/a/simonzhangfilm"><img src="https://img.shields.io/badge/Sponsor-%E7%88%B1%E5%8F%91%E7%94%B5-946CE6?style=flat-square" alt="爱发电"/></a>
  </p>
  <p>
    <a href="#快速开始">快速开始</a> ·
    <a href="#本地模型">本地模型</a> ·
    <a href="#导出格式">导出格式</a> ·
    <a href="#授权协议">授权协议</a> ·
    <a href="ReleaseNotes.txt">更新说明</a> ·
    <a href="https://github.com/simonzhang-film/CutPilot/issues">反馈问题</a>
  </p>
</div>

**有网时先下载模型，断网后仍可转写。** 在本地模式下，采访录音和视频在 Mac 上处理，无需上传。转写完成后，可按台词找到原片位置、逐句校对，勾选要保留的回答，再把粗剪时间线交给剪辑软件。

## 目录

- [适用场景](#适用场景)
- [快速开始](#快速开始)
- [本地模型](#本地模型)
- [导出格式](#导出格式)
- [界面与更新](#界面与更新)
- [开发与测试](#开发与测试)
- [授权协议](#授权协议)
- [创作者与致谢](#创作者与致谢)

## 适用场景

| 场景 | 可以怎么用 |
| --- | --- |
| 外拍现场或网络不稳 | 出发前下载模型，现场离线转写采访录音或视频。 |
| 未公开访谈或内部采访 | 选择本地模型，音视频无需上传。使用云端引擎时，音频会发送给所选服务商。 |
| 长访谈或纪录片粗剪 | 按关键词找回答，跳回原片试听，标记保留段落后导出时间线。 |
| 字幕交付 | 检查时码、断行和安全区，调整底边距、描边和阴影，再导出字幕或带字幕的视频。 |

## 快速开始

**环境要求**　搭载 Apple Silicon 芯片的 Mac，运行 macOS 15 或更高版本。测试安装包内置 Python 3.11、FFmpeg 和 FFprobe，模型权重在应用内单独下载。

1. 从 [最新版下载页](https://github.com/simonzhang-film/CutPilot/releases/latest) 获取 DMG 后，将 **CutPilot.app** 拷贝到「应用程序」。当前包使用临时签名，尚未完成 Apple 公证；如 macOS 15+ 提示「无法验证开发者」或「已损坏」，请在「系统设置 → 隐私与安全性」底部点击「仍要打开」，或在终端执行以下命令移除隔离属性后重新启动：
   ```sh
   xattr -dr com.apple.quarantine /Applications/CutPilot.app
   ```
2. 在首次启动向导中选择素材场景、语言和处理偏好，下载安装推荐的本地模型。也可稍后在「模型管理中心」配置。
3. 导入原片并执行转写。多音轨素材可指定一条音轨，试听、转写、对齐和视频导出都会使用它。
4. 搜索台词、回听原片，修正字幕并标记保留段落。在导出区选择所需文件。

## 本地模型

| 模型 | 用途 | 选用建议 |
| --- | --- | --- |
| [Qwen3-ASR-0.6B](https://huggingface.co/Qwen/Qwen3-ASR-0.6B) | 语音转写 | 优先考虑速度或内存余量时选用。 |
| [Qwen3-ASR-1.7B](https://huggingface.co/Qwen/Qwen3-ASR-1.7B) | 语音转写 | 方言、中英混合或偏重精度时可优先尝试。 |
| [Qwen3-ForcedAligner-0.6B](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B) | 字幕时间校准 | 可选。用原声校准已有字幕的入点和出点，确认预览后应用。 |

模型管理中心提供 Hugging Face 和 ModelScope 的官方 Qwen 下载源。已安装模型可离线使用。模型选择和降级策略会考虑本机内存与内存压力。

## 导出格式

| 格式 | 适合 |
| --- | --- |
| **FCPXML** | 导出所选片段的粗剪时间线，在剪辑软件中继续编辑。 |
| **SRT / VTT** | 交付独立字幕文件，可选原片时间或粗剪时间线。 |
| **带字幕的 MP4** | 保留完整原片，只烧录标记为保留的字幕。支持跟随原片、1920 × 1080 横屏、1080 × 1920 竖屏。 |
| **TXT / DOCX** | 整理纯台词或交付带时码的场记文档。 |

## 界面与更新

- 在「工作台设置 → 界面语言」选择跟随系统、简体中文、繁體中文或 English。设置独立保存在 `~/.cutpilot/interface.json`，字幕内容和识别语言保留原值。第三方报错和系统对话框可能沿用原语言。
- 在 Mac 顶部菜单选择「CutPilot Pro → 检查更新」，可前往 [GitHub Releases](https://github.com/simonzhang-film/CutPilot/releases) 查看公开正式版。默认在启动时每 24 小时最多查询一次，按 **⌘,** 可调整偏好。下载安装需要手动操作。
- **Build 225 用户**请从上方下载页手动安装一次。该版本内置的更新地址指向仓库改名前的路径。Build 226 已使用新地址。
- [版本说明](ReleaseNotes.txt)记录了本版的模型修复、字幕预览和多音轨试听改进。

## 开发与测试

在已安装 CutPilot 测试版的 Mac 上，从仓库根目录运行以下命令。它们复用应用包内的 Python 和媒体工具。单独运行 Streamlit 时，原生菜单和内存压力监测需要 Swift 启动器。

```sh
resources="/Applications/CutPilot.app/Contents/Resources"
export PATH="$resources/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1

"$resources/runtime/bin/python3" -m streamlit run app_latest.py \
  --server.address 127.0.0.1 --server.enableCORS true --server.enableXsrfProtection true
```

另开终端并设置同样的环境变量，运行回归测试。测试使用合成素材，原声对齐使用模拟引擎。

```sh
"$resources/runtime/bin/python3" -m unittest discover -v -p 'test_cutpilot_*.py'
work="$(mktemp -d)"
swiftc -target arm64-apple-macosx15.0 -module-cache-path "$work/cache" \
  CutPilot.swift UpdateCenter.swift UpdateFeed.swift -o "$work/CutPilot"
"$work/CutPilot" --test-worker-exit "$work/worker.log"
```

<details>
<summary>打包与源码结构</summary>

| 路径 | 用途 |
| --- | --- |
| [`CutPilot.swift`](CutPilot.swift)、[`UpdateCenter.swift`](UpdateCenter.swift)、[`UpdateFeed.swift`](UpdateFeed.swift) | Swift/AppKit 启动器、关于窗口和更新检查。编译产物放在 `Contents/MacOS/CutPilot`。 |
| [`Info.plist`](Info.plist) | 版本号、应用标识和系统要求。打包时放在 `Contents`。 |
| [`app_latest.py`](app_latest.py)、`cutpilot_*.py`、[`assets/`](assets/) | Streamlit 工作台、模型与导出模块、语言表和字幕编辑器。 |
| [`cutpilot_model_manifest.json`](cutpilot_model_manifest.json) | 本地模型的下载版本和文件校验信息。 |

运行 [`./build-test-app.sh`](build-test-app.sh) 可复制已安装测试版的运行环境，构建独立、临时签名的测试 App。运行时和媒体工具放在 `Contents/Resources/runtime/bin/python3`、`Contents/Resources/bin/ffmpeg`（支持 libass 和 libx264）和 `Contents/Resources/bin/ffprobe`。工作台文件、模型清单、[更新说明](ReleaseNotes.txt)及 assets 内的语言表、图标和字幕编辑器也放在 Resources 下。应用图标复制为 `Contents/Resources/AppIcon.icns`。

[`app.py`](app.py) 会转到当前工作台。旧版桌面和 PyInstaller 脚本对应 1.x 打包流程。

</details>

## 授权协议

本仓库源码公开，采用 [PolyForm Noncommercial 1.0.0](LICENSE)（**Source-Available** 非商业协议，非 OSI 开源协议）：个人学习与非商业用途免费；商业制作部署、团队商用或商业二次分发需另行获取授权，请通过 [FilmGear Media](https://www.filmgearmedia.com/)、[X (@Simon_zhang3)](https://x.com/Simon_zhang3) 或 [GitHub Issues](https://github.com/simonzhang-film/CutPilot/issues) 联系。

## 创作者与致谢

**[Simon Zhang](https://github.com/simonzhang-film)** · 创作者与主要开发者

| 项目 | 用途 |
| --- | --- |
| [OpenAI Codex](https://openai.com/codex/) · [Google Antigravity](https://antigravity.google/) | AI 辅助开发 |
| [Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR) · Qwen3-ForcedAligner | 本地语音转写与字幕时间对齐 |
| [PyTorch](https://pytorch.org/) | 本地模型推理 |
| [FFmpeg](https://ffmpeg.org/) | 音视频处理与字幕烧录 |
| [Swift](https://www.swift.org/) · [Streamlit](https://streamlit.io/) | 原生窗口与剪辑工作台 |

在「CutPilot Pro → 关于 CutPilot Pro → 致谢」也可查看开发信息。

<details>
<summary>提交署名</summary>

Git 保留实际提交者身份，以 `AI-Assisted-by` 记录辅助工具。Codex 参与的提交同时添加关联 GitHub 账号 `@codex` 的联合署名。

新克隆可在仓库根目录运行以下命令启用钩子。已配置其他 hooks 路径时请沿用自己的配置。

```sh
test ! -e .git/hooks/commit-msg && cp scripts/commit-msg .git/hooks/commit-msg
```

钩子依据 Codex 或 Claude Code 的会话标志识别工具。使用 Antigravity 时可在该会话执行 `export CUTPILOT_AI_TOOL=antigravity`，纯人工提交可用 `CUTPILOT_AI_TOOL=none git commit`。通过 API 创建提交时，在提交正文末尾记录实际使用的工具。Codex 参与时添加 `Co-authored-by: Codex <267193182+codex@users.noreply.github.com>`。采用 squash 合并时，将这条署名保留在最终提交说明中。

</details>
