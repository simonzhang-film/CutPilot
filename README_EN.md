<div align="center">
  <img src="assets/logo_macos.png" width="112" alt="CutPilot Pro App Icon">
  <h1>CutPilot Pro</h1>
  <p><strong>Local AI transcription, subtitle proofreading, and rough-cut workbench for interviews &amp; documentaries on Mac</strong></p>
  <p>v2.2.5 · Build 227 · Apple Silicon · macOS 15+</p>
  <p><a href="README.md">简体中文</a> · <strong>English</strong></p>
  <p>
    <a href="https://github.com/simonzhang-film/CutPilot/releases/latest"><img src="https://img.shields.io/badge/macOS_DMG-v2.2.5-0071E3?style=flat-square&logo=apple&logoColor=white" alt="macOS DMG v2.2.5"/></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/Source--Available-PolyForm_NC_1.0-E67E22?style=flat-square" alt="Source-Available PolyForm NC 1.0"/></a>
    <a href="https://ko-fi.com/simonzhangfilm"><img src="https://img.shields.io/badge/Ko--fi-Support-FF5E5B?style=flat-square&logo=ko-fi&logoColor=white" alt="Ko-fi"/></a>
    <a href="https://ifdian.net/a/simonzhangfilm"><img src="https://img.shields.io/badge/Sponsor-Afdian-946CE6?style=flat-square" alt="Afdian"/></a>
  </p>
  <p>
    <a href="#quick-start">Quick Start</a> ·
    <a href="#local-models">Local Models</a> ·
    <a href="#export-formats">Export Formats</a> ·
    <a href="#licensing">Licensing</a> ·
    <a href="ReleaseNotes.txt">Release Notes</a> ·
    <a href="https://github.com/simonzhang-film/CutPilot/issues">Issues</a>
  </p>
</div>

**Download models while online, transcribe completely offline.** In local mode, interview audio and video stay on your Mac and are never uploaded. Jump directly to source moments by dialogue, proofread line by line, mark soundbites to keep, and send a rough-cut timeline straight to your NLE.

## Contents

- [Use Cases](#use-cases)
- [Quick Start](#quick-start)
- [Local Models](#local-models)
- [Export Formats](#export-formats)
- [Interface & Updates](#interface--updates)
- [Development & Testing](#development--testing)
- [Licensing](#licensing)
- [Creator & Credits](#creator--credits)

## Use Cases

| Scenario | How CutPilot Helps |
| :--- | :--- |
| On-location shoots / unstable internet | Download models before departure and transcribe interview footage offline on set. |
| Embargoed or confidential interviews | Use local models so raw media never leaves your Mac. Cloud engines send audio to the selected provider. |
| Long-form interviews & documentary rough cuts | Search soundbites by keyword, audition source audio in context, select keeper segments, and export an edit timeline. |
| Subtitle delivery | Review timecodes, line breaks, and safe margins; customize bottom margin, outline, and shadow before exporting subtitles or burned-in video. |

## Quick Start

**Requirements:** Apple Silicon Mac running **macOS 15 or later**. The DMG bundles Python 3.11, FFmpeg, and FFprobe; AI model weights are downloaded separately inside the app.

1. Download the DMG from the [Latest Release](https://github.com/simonzhang-film/CutPilot/releases/latest) and copy **CutPilot.app** to **Applications**. This build uses ad-hoc signing and is not yet Apple-notarized. If macOS 15+ blocks the first launch ("unverified developer" or "damaged"), open **System Settings → Privacy & Security → Open Anyway**, or run the command below in Terminal:
   ```sh
   xattr -dr com.apple.quarantine /Applications/CutPilot.app
   ```
2. Complete the first-launch wizard to pick your footage scenario, language, and processing preferences, then download the recommended local models (you can also manage them anytime in **Model Center**).
3. Import source clips and run transcription. For multi-track recordings, select the desired audio track—playback, transcription, alignment, and export all follow that track.
4. Search dialogue, audition clips, fix subtitles, mark keeper segments, and choose your export outputs.

## Local Models

| Model | Purpose | When to Choose |
| :--- | :--- | :--- |
| [Qwen3-ASR-0.6B](https://huggingface.co/Qwen/Qwen3-ASR-0.6B) | Speech transcription | Faster turnaround or tighter RAM headroom. |
| [Qwen3-ASR-1.7B](https://huggingface.co/Qwen/Qwen3-ASR-1.7B) | Speech transcription | Higher accuracy on dialects or mixed Chinese/English speech. |
| [Qwen3-ForcedAligner-0.6B](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B) | Subtitle timecode alignment | Optional. Re-aligns existing subtitle in/out points against source audio with preview confirmation. |

Model Center downloads official Qwen weights from Hugging Face or ModelScope. Installed models work offline, with automatic model sizing and fallback based on local memory and memory pressure.

## Export Formats

| Format | Best For |
| :--- | :--- |
| **FCPXML** | Exporting selected keeper segments as a rough-cut timeline for Final Cut Pro / DaVinci Resolve / NLE finishing. |
| **SRT / VTT** | Delivering standalone subtitles using either source timecode or rough-cut timeline timing. |
| **Subtitled MP4** | Keeping the full source clip while burning in selected subtitles (native aspect ratio, 1920×1080 landscape, or 1080×1920 vertical). |
| **TXT / DOCX** | Producing clean transcripts or timecoded paper-edit logs. |

## Interface & Updates

- Choose **Follow System**, **简体中文**, **繁體中文**, or **English** under **Workbench Settings → Interface Language**. The preference is stored in `~/.cutpilot/interface.json` without changing subtitle text or recognition language. System alerts and third-party error messages may stay in their native language.
- Select **CutPilot Pro → Check for Updates** in the macOS menu bar to view public releases on [GitHub Releases](https://github.com/simonzhang-film/CutPilot/releases). Update checks run at most once every 24 hours on launch (configurable via **⌘,**); downloads and installation remain manual.
- **Build 225 users:** Please install once manually from the latest release link above—Build 225 pointed to the repository URL prior to the GitHub username rename. Build 226+ uses the current URL.
- See [ReleaseNotes.txt](ReleaseNotes.txt) for version-by-version details.

## Development & Testing

On a Mac with CutPilot installed, run the commands below from the repository root to reuse the bundled Python runtime and media tools. Running Streamlit standalone omits the native menu bar and memory-pressure monitor provided by the Swift launcher.

```sh
resources="/Applications/CutPilot.app/Contents/Resources"
export PATH="$resources/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1

"$resources/runtime/bin/python3" -m streamlit run app_latest.py \
  --server.address 127.0.0.1 --server.enableCORS true --server.enableXsrfProtection true
```

In another terminal with the same environment variables, run the regression tests (uses synthetic media and a mocked aligner):

```sh
"$resources/runtime/bin/python3" -m unittest discover -v -p 'test_cutpilot_*.py'
work="$(mktemp -d)"
swiftc -target arm64-apple-macosx15.0 -module-cache-path "$work/cache" \
  CutPilot.swift UpdateCenter.swift UpdateFeed.swift -o "$work/CutPilot"
"$work/CutPilot" --test-worker-exit "$work/worker.log"
```

<details>
<summary>Packaging & Source Layout</summary>

| Path | Role |
| :--- | :--- |
| [`CutPilot.swift`](CutPilot.swift), [`UpdateCenter.swift`](UpdateCenter.swift), [`UpdateFeed.swift`](UpdateFeed.swift) | Swift/AppKit launcher, About window, and update checker (`Contents/MacOS/CutPilot`). |
| [`Info.plist`](Info.plist) | Version metadata, bundle ID, and macOS requirements. |
| [`app_latest.py`](app_latest.py), `cutpilot_*.py`, [`assets/`](assets/) | Streamlit workbench, model/export modules, locale tables, icons, and subtitle editor. |
| [`cutpilot_model_manifest.json`](cutpilot_model_manifest.json) | Local model download versions and file checksums. |

Run [`./build-test-app.sh`](build-test-app.sh) to build a standalone ad-hoc-signed app bundle reusing an installed runtime (`Contents/Resources/runtime/bin/python3`, `ffmpeg` with libass/libx264, and `ffprobe`). [`app.py`](app.py) forwards to the active workbench.

</details>

## Licensing

Source code is published under the [PolyForm Noncommercial License 1.0.0](LICENSE) (**source-available**, not an OSI-approved open source license). Personal and noncommercial use is free; commercial production deployment, studio use, or commercial redistribution requires a separate license—contact via [FilmGear Media](https://www.filmgearmedia.com/), [X (@Simon_zhang3)](https://x.com/Simon_zhang3), or [GitHub Issues](https://github.com/simonzhang-film/CutPilot/issues).

## Creator & Credits

**[Simon Zhang](https://github.com/simonzhang-film)** · Creator & Lead Developer

| Project | Role |
| :--- | :--- |
| [OpenAI Codex](https://openai.com/codex/) · [Google Antigravity](https://antigravity.google/) | AI-assisted development |
| [Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR) · Qwen3-ForcedAligner | Local speech transcription & forced alignment |
| [PyTorch](https://pytorch.org/) | Local model inference |
| [FFmpeg](https://ffmpeg.org/) | Audio/video processing & subtitle burn-in |
| [Swift](https://www.swift.org/) · [Streamlit](https://streamlit.io/) | Native macOS wrapper & editing workbench |

See **CutPilot Pro → About CutPilot Pro → Credits** inside the app as well.
