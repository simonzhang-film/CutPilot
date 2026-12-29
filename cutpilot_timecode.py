"""Frame timecode display, validation, and safe limits for subtitle editing."""
from fractions import Fraction
from html import escape
import math
import re


def get_fps_spec(fps):
    if math.isclose(fps, 23.976, abs_tol=.001):
        return 24000, 1001, 24
    if math.isclose(fps, 29.97, abs_tol=.001):
        return 30000, 1001, 30
    rate = Fraction(str(fps)).limit_denominator(1001)
    return rate.numerator, rate.denominator, max(1, round(fps))


def format_timecode(seconds, fps):
    if not math.isfinite(seconds):
        return "—"
    numerator, denominator, nominal = get_fps_spec(fps)
    frames = round(abs(seconds) * numerator / denominator)
    whole, frame = divmod(frames, nominal)
    hours, rest = divmod(whole, 3600)
    minutes, second = divmod(rest, 60)
    sign = "−" if seconds < 0 else ""
    return f"{sign}{hours:02d}:{minutes:02d}:{second:02d}:{frame:02d}"


def parse_timecode(value, fps):
    match = re.fullmatch(r"(\d+):([0-5]\d):([0-5]\d):(\d{2,3})", str(value).strip())
    numerator, denominator, nominal = get_fps_spec(fps)
    if not match or int(match[4]) >= nominal:
        raise ValueError(f"请输入 时:分:秒:帧，帧数为 00–{nominal - 1:02d}。")
    hours, minutes, seconds, frame = map(int, match.groups())
    frames = (hours * 3600 + minutes * 60 + seconds) * nominal + frame
    return frames * denominator / numerator


def last_frame_boundary(duration, fps):
    numerator, denominator, _ = get_fps_spec(fps)
    return math.floor(duration * numerator / denominator + 1e-9) * denominator / numerator


def clamp_subtitle_range(start, end, duration, fps):
    if not math.isfinite(start) or not math.isfinite(end):
        return None
    adjusted = max(0.0, start), min(end, last_frame_boundary(duration, fps)) if end > duration + .001 else end
    if adjusted != (start, end) and 0 <= adjusted[0] < adjusted[1] <= duration + .001:
        return adjusted
    return None


def timecode_problems(rows, duration, fps=25):
    previous_end = 0.0
    issues = []
    numerator, denominator, _ = get_fps_spec(fps)
    for index, row in enumerate(rows, 1):
        if not row["保留"]:
            continue
        start, end = row["开始(s)"], row["结束(s)"]
        if not (math.isfinite(start) and math.isfinite(end)):
            issues.append((index, "入点或出点无效，请重新输入时码"))
            continue
        for label, point in (("入点", start), ("出点", end)):
            if point < 0 or point > duration + .001:
                distance = abs(point) if point < 0 else point - duration
                frame_count = distance * numerator / denominator
                magnitude = "不到 1 帧" if frame_count < 1 else f"约 {round(frame_count)} 帧"
                boundary = "早于原片开始" if point < 0 else "超出原片结尾"
                issues.append((index, f"{label} {format_timecode(point, fps)} {boundary} {magnitude}"))
        if start >= min(end, duration):
            issues.append((index, "出点必须晚于入点"))
        if start < previous_end - .001:
            issues.append((index, f"入点与上一保留片段重叠或顺序倒置（上一句出点 {format_timecode(previous_end, fps)}）"))
        previous_end = max(previous_end, end)
    return issues


def output_interval(start, end, duration):
    """Represent a retained cue on the ASS centisecond clock shared by both previews."""
    if not (0 <= start < min(end, duration)) or end > duration + .001:
        return None
    first = round(start * 100)
    last = round(min(end, duration) * 100)
    if last <= first:
        if first + 1 <= round(duration * 100):
            last = first + 1
        else:
            first = max(0, last - 1)
    return first / 100, last / 100


def output_intervals(rows, duration):
    """Reserve one centisecond per visible cue, including at the media tail."""
    ticks = math.floor(duration * 100 + 1e-8)
    visible = []
    results = [None] * len(rows)
    for index, row in enumerate(rows):
        if row["保留"] and str(row["台词内容"]).strip():
            interval = output_interval(row["开始(s)"], row["结束(s)"], duration)
            if interval:
                visible.append((index, interval))
    previous = 0
    for position, (index, (start, end)) in enumerate(visible):
        latest = ticks - (len(visible) - position - 1)
        first = min(max(previous, round(start * 100)), latest - 1)
        last = min(max(first + 1, round(end * 100)), latest)
        if first < previous or abs(first - start * 100) > 1.001 or abs(last - end * 100) > 1.001:
            raise ValueError(f"第 {index + 1} 句字幕过密，请合并短句后再导出。")
        results[index] = (first / 100, last / 100)
        previous = last
    return results


def validate_realign_ranges(rows, duration, fps):
    """Validate every generated interval and the sequence of kept rows."""
    for index, row in enumerate(rows, 1):
        start, end = row["开始(s)"], row["结束(s)"]
        if not (0 <= start < end <= duration):
            raise ValueError(f"第 {index} 句时码无效，请在编辑区核对入点和出点。")
    issues = timecode_problems(rows, duration, fps)
    if issues:
        index, message = issues[0]
        raise ValueError(f"第 {index} 句：{message}。可在编辑区修正后重试。")



def weighted_time_ranges(start, end, weights):
    """Divide a valid interval without rounding internal boundaries."""
    total = sum(weights)
    consumed = 0
    point = start
    for weight in weights:
        consumed += weight
        boundary = end if consumed == total else start + (end - start) * consumed / total
        yield point, boundary
        point = boundary


def format_timecode_ms(seconds, separator=','):
    total_ms = max(0, int(round(seconds * 1000)))
    hh, remainder = divmod(total_ms, 3_600_000)
    mm, remainder = divmod(remainder, 60_000)
    ss, ms = divmod(remainder, 1000)
    return f"{hh:02d}:{mm:02d}:{ss:02d}{separator}{ms:03d}"

def get_clip_frames(row, fps_val, media_duration=None):
    numerator, denominator, _ = get_fps_spec(fps_val)
    start = round(float(row["开始(s)"]) * numerator / denominator)
    end = round(float(row["结束(s)"]) * numerator / denominator)
    if media_duration is not None:
        limit = max(1, math.ceil(media_duration * numerator / denominator - 1e-9))
        end = min(end, limit)
        start = min(start, limit - 1)
    return start, max(1, end - start)


def rough_clips(df, fps, media_duration=None):
    offset = 0
    for _, row in df.iterrows():
        if row.get("保留", True):
            start, duration = get_clip_frames(row, fps, media_duration)
            yield row, start, duration, offset
            offset += duration


def subtitle_cues(df, fps=None):
    if fps is not None:
        numerator, denominator, _ = get_fps_spec(fps)
        for row, _, duration, offset in rough_clips(df, fps):
            yield offset * denominator / numerator, (offset + duration) * denominator / numerator, row
    else:
        for _, row in df.iterrows():
            if row.get("保留", True):
                yield float(row["开始(s)"]), float(row["结束(s)"]), row


def generate_srt(df, fps=None):
    cues = [(start, end, str(row["台词内容"]).strip()) for start, end, row in subtitle_cues(df, fps)]
    return "".join(f"{number}\n{format_timecode_ms(start)} --> {format_timecode_ms(end)}\n{text}\n\n"
                   for number, (start, end, text) in enumerate((cue for cue in cues if cue[2]), 1))


def generate_vtt(df, fps=None):
    cues = ((start, end, escape(str(row["台词内容"]).strip(), quote=False))
            for start, end, row in subtitle_cues(df, fps))
    return "WEBVTT\n\n" + "".join(f"{format_timecode_ms(start, '.')} --> {format_timecode_ms(end, '.')}\n{text}\n\n"
                                    for start, end, text in cues if text)
