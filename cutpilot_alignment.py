"""Conservative, local alignment of existing subtitle text to its source audio."""
from dataclasses import dataclass
from pathlib import Path
import math
import subprocess
import tempfile
from unicodedata import category

from cutpilot_models import memory_pressure
from cutpilot_timecode import get_fps_spec, validate_realign_ranges

ALIGNMENT_LANGUAGES = {"普通话": "Chinese", "粤语": "Cantonese", "英语": "English"}
SAMPLE_RATE = 16000
MAX_WINDOW = 30.0
MAX_TEXT = 200
SEARCH_PADDING = .35
SPEECH_PADDING = .08
MAX_EDGE_SHIFT = 2.0
EPSILON = 1e-8


@dataclass
class AlignmentPreview:
    rows: list[dict]
    skipped: dict[int, str]


class QwenSubtitleAligner:
    def __init__(self, model_directory):
        import torch
        from qwen_asr import Qwen3ForcedAligner

        self.backend = Qwen3ForcedAligner.from_pretrained(
            str(model_directory), dtype=torch.float32, device_map="cpu",
            local_files_only=True, use_safetensors=True,
        )

    def align(self, samples, text, language):
        results = self.backend.align(audio=(samples, SAMPLE_RATE), text=text, language=language)
        return results[0].items if len(results) == 1 else ()


def check_alignment_pressure():
    if memory_pressure() in {"偏高", "严重"}:
        raise RuntimeError("当前内存压力较高，原声对齐已停止。释放内存后可重试。")


def spoken_text(text):
    return "".join(char for char in text if char == "'" or category(char)[0] in "LN")


def aligned_range(items, text, offset, audio_length, left, right, fps):
    if not items or "".join(spoken_text(item.text) for item in items) != spoken_text(text):
        return None
    previous = 0.0
    positive = 0
    for item in items:
        start, end = item.start_time, item.end_time
        if not (previous <= start <= end <= audio_length + EPSILON):
            return None
        positive += end > start
        previous = end

    first, last = items[0], items[-1]
    if first.start_time >= first.end_time or last.start_time >= last.end_time or 2 * positive < len(items):
        return None
    speech_start = offset + first.start_time
    speech_end = offset + last.end_time
    numerator, denominator, _ = get_fps_spec(fps)
    rate = numerator / denominator
    start_frame = max(math.ceil(left * rate - EPSILON), math.floor((speech_start - SPEECH_PADDING) * rate))
    end_frame = min(math.floor(right * rate + EPSILON), math.ceil((speech_end + SPEECH_PADDING) * rate))
    start = start_frame * denominator / numerator
    end = end_frame * denominator / numerator
    if not (left - EPSILON <= start < end <= right + EPSILON):
        return None
    if start > speech_start + EPSILON or end < speech_end - EPSILON:
        return None
    return max(start, left), min(end, right)


def align_subtitle_rows(audio, rows, duration, fps, engine, language, progress):
    """Return a preview without mutating any input row or editing decision."""
    import numpy as np

    validate_realign_ranges(rows, duration, fps)
    if audio.samplerate != SAMPLE_RATE or audio.channels != 1:
        raise ValueError("对齐音轨须为 16 kHz 单声道。")
    audio_end = min(duration, audio.frames / SAMPLE_RATE)
    result = AlignmentPreview([dict(row) for row in rows], {})
    ordered = sorted(enumerate(rows), key=lambda item: item[1]["开始(s)"])
    previous_end = 0.0
    for position, (index, row) in enumerate(ordered):
        check_alignment_pressure()
        start, end = row["开始(s)"], row["结束(s)"]
        next_start = ordered[position + 1][1]["开始(s)"] if position + 1 < len(ordered) else duration
        lower = max(start - SEARCH_PADDING, (previous_end + start) / 2)
        upper = min(end + SEARCH_PADDING, (end + next_start) / 2, audio_end)
        previous_end = max(previous_end, end)
        progress(position + 1, len(ordered))
        if not row["保留"]:
            continue
        text = row["台词内容"]
        spoken = spoken_text(text) if isinstance(text, str) else ""
        if not spoken or len(spoken) > MAX_TEXT:
            result.skipped[index] = "无可对齐台词或单句过长"
            continue
        if lower > start or next_start < end or upper <= lower or upper - lower > MAX_WINDOW:
            result.skipped[index] = "与相邻字幕重叠、超出音轨或单句过长"
            continue
        first = math.ceil(lower * SAMPLE_RATE - EPSILON)
        last = math.floor(upper * SAMPLE_RATE + EPSILON)
        if last - first < SAMPLE_RATE // 10:
            result.skipped[index] = "可对齐音轨过短"
            continue
        audio.seek(first)
        samples = audio.read(last - first, dtype="float32")
        if not len(samples) or not np.isfinite(samples).all() or np.max(np.abs(samples)) < .001:
            result.skipped[index] = "没有足够音量的音轨"
            continue
        offset = first / SAMPLE_RATE
        items = engine.align(samples, text, language)
        bounds = aligned_range(items, text, offset, len(samples) / SAMPLE_RATE,
                               offset, offset + len(samples) / SAMPLE_RATE, fps)
        if bounds is None or max(abs(bounds[0] - start), abs(bounds[1] - end)) > MAX_EDGE_SHIFT:
            result.skipped[index] = "模型未返回可靠的字幕边界"
            continue
        result.rows[index].update({"开始(s)": bounds[0], "结束(s)": bounds[1]})

    validate_realign_ranges(result.rows, duration, fps)
    kept = [row for row in result.rows if row["保留"]]
    if any(left["结束(s)"] > right["开始(s)"] + EPSILON for left, right in zip(kept, kept[1:])):
        raise ValueError("对齐后字幕重叠，请先修正当前时码。")
    return result


def align_source_subtitles(source, rows, duration, fps, engine, language, progress, audio_index=None):
    import soundfile

    validate_realign_ranges(rows, duration, fps)
    with tempfile.TemporaryDirectory(prefix="cutpilot-alignment-") as directory:
        wav = Path(directory) / "source.wav"
        process = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(source), *(["-map", f"0:{audio_index}"] if audio_index is not None else []), "-vn",
             "-af", "aresample=16000:async=1:first_pts=0", "-ac", "1", "-ar", str(SAMPLE_RATE),
             "-c:a", "pcm_s16le", "-rf64", "auto", str(wav)],
            capture_output=True, text=True,
        )
        if process.returncode:
            raise RuntimeError("无法从原片提取对齐音轨。请确认音轨可用且临时磁盘空间充足。")
        with soundfile.SoundFile(wav) as audio:
            return align_subtitle_rows(audio, rows, duration, fps, engine, language, progress)
