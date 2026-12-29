"""Export an MP4 with the current project's retained subtitles burned in."""
from pathlib import Path
from contextlib import contextmanager
import fcntl
import json
import uuid
import math
import os
import subprocess
import tempfile
import threading

from cutpilot_timecode import output_intervals, timecode_problems
from cutpilot_project import wrap_subtitle


def ass_time(seconds):
    centiseconds = max(0, round(seconds * 100))
    minutes, rest = divmod(centiseconds, 6000)
    hours, minutes = divmod(minutes, 60)
    seconds, fraction = divmod(rest, 100)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{fraction:02d}"


def ass_script(rows, layout, duration):
    width, height = layout["width"], layout["height"]
    alpha = round(255 * (1 - layout["shadow_opacity"] / 100))
    baseline = round(height * (1 - layout["bottom"] / 100))
    shadow = layout["shadow_offset"] if layout["shadow_opacity"] else 0
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: CutPilot,Heiti SC,{layout['font_size']},&H00FFFFFF,&H00FFFFFF,&H00000000,&H{alpha:02X}000000,0,0,0,0,100,100,0,0,1,{layout['stroke']},{shadow},2,0,0,0,1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    position = rf"{{\pos({width / 2:g},{baseline})}}"
    for row, interval in zip(rows, output_intervals(rows, duration)):
        if interval is None:
            continue
        text = wrap_subtitle(row["台词内容"], layout)
        if not text:
            continue
        text = (text.replace("\\", "\\\u200b").replace("{", r"\{").replace("}", r"\}")
                .replace("\r\n", "\n").replace("\r", "\n").replace("\n", r"\N"))
        start, end = interval
        lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},CutPilot,,0,0,0,,{position}{text}")
    return "\n".join(lines) + "\n"


def verify_source(media):
    path = Path(media["path"])
    info = path.stat()
    if info.st_size != media["size"] or info.st_mtime_ns != media["mtime_ns"]:
        raise ValueError("原片已更改。请重新打开项目并核对素材。")
    return path


def publish_movie(movie, directory, stem):
    number = 1
    while True:
        suffix = f"_{number}" if number > 1 else ""
        destination = directory / f"{stem}{suffix}.mp4"
        try:
            # Reserve the destination exclusively before publishing on the same filesystem.
            with destination.open("xb"):
                pass
        except FileExistsError:
            number += 1
            continue
        try:
            os.replace(movie, destination)
        except OSError:
            destination.unlink()
            raise
        return destination


def export_registry():
    return Path.home() / "Library/Application Support/CutPilot/export-jobs"


def recover_exports():
    """Only unlink the two known files in a recorded directory with matching identity."""
    for record in export_registry().glob("*.json"):
        try:
            with record.open() as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                entry = json.load(handle)
                scratch = Path(entry["path"])
                if scratch.name != ".cutpilot-export-" + record.stem:
                    continue
                # Keep the record if a removable destination is disconnected.
                if not scratch.parent.is_dir():
                    continue
                if scratch.exists():
                    if scratch.is_symlink() or scratch.stat().st_ino != entry["inode"] or scratch.stat().st_dev != entry["device"]:
                        continue
                    for name in ("subtitles.ass", "video.mp4"):
                        (scratch / name).unlink(missing_ok=True)
                    scratch.rmdir()
                record.unlink(missing_ok=True)
        except (OSError, ValueError, KeyError, TypeError):
            continue


@contextmanager
def export_workspace(directory):
    registry = export_registry()
    registry.mkdir(mode=0o700, parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    record = registry / (token + ".json")
    scratch = directory / (".cutpilot-export-" + token)
    with record.open("x") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            scratch.mkdir(mode=0o700)
        except OSError:
            record.unlink(missing_ok=True)
            raise
        try:
            info = scratch.stat()
            json.dump(dict(path=str(scratch), inode=info.st_ino, device=info.st_dev), handle)
            handle.flush()
            os.fsync(handle.fileno())
            yield scratch, handle.fileno()
        finally:
            for name in ("subtitles.ass", "video.mp4"):
                (scratch / name).unlink(missing_ok=True)
            scratch.rmdir()
            record.unlink(missing_ok=True)


class VideoExport:
    def __init__(self, media, rows, layout, directory):
        if not media["has_video"]:
            raise ValueError("请选择带画面的素材。")
        issues = timecode_problems(rows, media["duration"], media["fps"])
        if issues:
            index, message = issues[0]
            raise ValueError(f"第 {index} 句：{message}")
        rows = [dict(row) for row in rows if row["保留"]]
        if not any(row["保留"] and str(row["台词内容"]).strip() for row in rows):
            raise ValueError("请先保留至少一句有文字的字幕。")
        self.source = verify_source(media)
        self.duration = media["duration"]
        self.progress = 0.
        self.result = None
        self.error = None
        self.finished = False
        self.cancelled = False
        self.process = None
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self.run, args=(media, rows, layout, directory), daemon=True)
        control = os.environ.get("CUTPILOT_EXPORT_CONTROL")
        self.control = Path(control) if control else None
        self.marker = self.control / ("export-" + uuid.uuid4().hex) if control else None
        if self.control and (self.control / "cancel-exports").exists():
            raise ValueError("应用正在退出。")
        if self.marker:
            self.marker.touch(exist_ok=False)
        self.done = threading.Event()
        self.thread.start()
        if self.control:
            threading.Thread(target=self.watch_shutdown, daemon=True).start()

    def watch_shutdown(self):
        while not self.done.wait(.1):
            if (self.control / "cancel-exports").exists():
                self.cancel()
                return

    def cancel(self):
        with self.lock:
            if self.finished or self.result is not None:
                return
            self.cancelled = True
            if self.process and self.process.poll() is None:
                self.process.terminate()

    def run(self, media, rows, layout, directory):
        try:
            self.encode(media, rows, layout, directory)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            if not self.cancelled:
                self.error = str(error)
        finally:
            self.finished = True
            self.done.set()
            if self.marker:
                self.marker.unlink(missing_ok=True)

    def encode(self, media, rows, layout, directory):
        directory = Path(directory).resolve(strict=True)
        width, height = (max(2, math.ceil(layout[key] / 2) * 2) for key in ("width", "height"))
        fit_width = f"max(2,trunc(min({width},{height}*dar)/2)*2)"
        fit_height = f"max(2,trunc(min({height},{width}/dar)/2)*2)"
        filters = (f"scale=w='{fit_width}':h='{fit_height}',setsar=1,"
                   f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,ass=subtitles.ass")
        with export_workspace(directory) as (scratch, lease_fd):
            (scratch / "subtitles.ass").write_text(ass_script(rows, layout, self.duration), encoding="utf-8")
            movie = scratch / "video.mp4"
            command = [
                "ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-nostats", "-progress", "pipe:1",
                "-i", str(self.source), "-map", f"0:{media['video_index']}", "-map", f"0:{media['audio_index']}",
                "-vf", filters, "-fps_mode", "vfr", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(movie),
            ]
            with tempfile.TemporaryFile() as stderr:
                with self.lock:
                    if self.cancelled:
                        return
                    self.process = subprocess.Popen(command, cwd=scratch, stdout=subprocess.PIPE,
                                                    stderr=stderr, text=True, pass_fds=(lease_fd,))
                with self.process as process:
                    for line in process.stdout:
                        key, _, value = line.strip().partition("=")
                        if key == "out_time_us" and value.lstrip("-").isdigit():
                            self.progress = min(.99, max(0., int(value) / 1_000_000 / self.duration))
                    code = process.wait()
                with self.lock:
                    if self.cancelled:
                        return
                    if code:
                        stderr.seek(0, os.SEEK_END)
                        stderr.seek(max(0, stderr.tell() - 2048))
                        detail = stderr.read().decode(errors="replace").strip()
                        raise RuntimeError(detail or "无法编码此视频。")
                    verify_source(media)
                    self.result = publish_movie(movie, directory, f"{self.source.stem}_带字幕")
                    self.progress = 1.
