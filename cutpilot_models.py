"""Hardware detection and policy for the existing CutPilot model backends."""
from bisect import bisect_left
from contextlib import contextmanager
from dataclasses import dataclass
import gc
import os
import platform
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Protocol

GIB = 1024 ** 3
FAST = "qwen3_asr_06b"
PRECISE = "qwen3_asr_17b"
ALIGNER = "qwen3_aligner_06b"
MODELS = {
    PRECISE: "Qwen3-ASR-1.7B",
    FAST: "Qwen3-ASR-0.6B",
    ALIGNER: "Qwen3-ForcedAligner-0.6B",
}
SCENARIOS = ("字幕", "采访纪录片", "商业宣传", "长访谈")
LANGUAGES = ("普通话", "中文方言", "中英混合", "多语言")
PREFERENCES = ("速度", "均衡", "精度")


@dataclass(frozen=True)
class Hardware:
    architecture: str
    macos: str
    chip: str
    memory: int | None
    pressure: str
    disk: int | None

    @property
    def supported(self):
        major = self.macos.partition(".")[0]
        return self.architecture == "arm64" and major.isdigit() and int(major) >= 15


def system_value(*command):
    try:
        return subprocess.check_output(command, text=True, stderr=subprocess.DEVNULL, timeout=2).strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def memory_pressure():
    event_file = os.environ.get("CUTPILOT_MEMORY_PRESSURE")
    if event_file:
        try:
            return {"normal": "正常", "warning": "偏高", "critical": "严重"}[
                Path(event_file).read_text(encoding="utf-8")
            ]
        except (OSError, KeyError):
            pass
    level = system_value("/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level")
    return {"1": "正常", "2": "偏高", "4": "严重"}.get(level, "未知")


def detect_hardware(root):
    path = Path(root).expanduser().resolve()
    disk = None
    try:
        if path.parts[:2] == ("/", "Volumes") and (
            len(path.parts) < 3 or not Path(*path.parts[:3]).is_mount()
        ):
            raise OSError("模型磁盘未挂载")
        while not path.exists() and path != path.parent:
            path = path.parent
        disk = shutil.disk_usage(path).free
    except OSError:
        pass
    memory = system_value("/usr/sbin/sysctl", "-n", "hw.memsize")
    if not memory.isdigit():
        try:
            memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        except (OSError, ValueError):
            memory = 0
    return Hardware(platform.machine(), platform.mac_ver()[0],
                    system_value("/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"),
                    int(memory) or None, memory_pressure(), disk)


def recommend(hardware, scenario, language, preference):
    intensive = scenario in {"采访纪录片", "商业宣传"} or language in LANGUAGES[1:]
    memory = hardware.memory or 0
    if not hardware.supported or hardware.pressure in {"偏高", "严重"} or memory < 16 * GIB:
        return FAST, "优先选用较小的转写模型，降低本机资源占用。"
    if preference == "速度" or (scenario == "长访谈" and preference == "均衡" and memory < 24 * GIB):
        return FAST, "优先缩短等待时间。"
    if preference == "精度" or intensive:
        return PRECISE, "优先识别方言、混合语言或需要精校的台词，建议试听复核。"
    return FAST, "常规字幕优先使用较小的模型。"


def runtime_model(selected, pressure, lightweight_installed):
    if pressure == "严重":
        raise RuntimeError("系统内存压力严重。请关闭其他应用后重试。")
    if selected == PRECISE and pressure == "偏高":
        if lightweight_installed:
            return FAST
        raise RuntimeError("系统内存压力偏高。请释放内存，或先下载轻量模型。")
    return selected


def asr_language(language):
    return "Chinese" if language in (None, "普通话") else None


def compute_vad_chunks(total_dur, silence_intervals, min_chunk=10.0, target_chunk=15.0, max_chunk=22.0):
    """Prefer a nearby pause and keep each chunk within the source duration."""
    chunks = []
    midpoints = sorted((start + end) / 2 for start, end in silence_intervals)
    curr = 0.0
    while curr < total_dur:
        if total_dur - curr <= max_chunk:
            chunks.append((curr, total_dur))
            break
        target = curr + target_chunk
        index = bisect_left(midpoints, target)
        candidates = [point for point in midpoints[max(0, index - 1):index + 1]
                      if curr + min_chunk <= point <= curr + max_chunk]
        cut = min(candidates, key=lambda point: abs(point - target), default=target)
        chunks.append((curr, cut))
        curr = cut
    return chunks

class SpeechEngine(Protocol):
    def transcribe(self, audio: str, language: str | None = None) -> str: ...


class QwenSpeechEngine:
    def __init__(self, backend):
        self.backend = backend

    def transcribe(self, audio, language=None):
        import soundfile

        # FFmpeg prepares 16 kHz WAV. Passing samples avoids importing librosa's
        # JIT-backed file loader inside the read-only application bundle.
        wav = soundfile.read(audio, dtype="float32")
        responses = self.backend.transcribe(audio=wav, language=language)
        response = next(iter(responses), None) if isinstance(responses, list) else responses
        return (response if isinstance(response, str) else getattr(response, "text", "")).strip()


_engine_lock = threading.Lock()


def speech_stage(load, release):
    return engine_stage(lambda: QwenSpeechEngine(load()), release)


@contextmanager
def engine_stage(create_engine, release):
    with _engine_lock:
        engine = None
        try:
            engine = create_engine()
            yield engine
        finally:
            if engine is not None:
                engine.backend = None
            gc.collect()
            release()
