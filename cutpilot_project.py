"""Media, project persistence, and subtitle geometry for CutPilot."""
import fcntl
import hashlib
import io
import json
import math
import os
import re
import unicodedata
import subprocess
import tempfile
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from cutpilot_timecode import timecode_problems

MEDIA_EXTENSIONS = {".mov", ".mp4", ".mxf", ".mkv", ".wav", ".mp3", ".m4a", ".aif", ".aiff", ".flac"}
FONT_PATH = "/System/Library/Fonts/STHeiti Medium.ttc"
PROJECT_SCHEMA = 1
DEFAULT_SUBTITLE_SETTINGS = {"aspect": "跟随原片", "bottom": 12, "font": 4.2, "stroke": 1, "shadow_opacity": 0, "shadow_offset": 4}


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(value, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def choose_path(directory=False, *, prompt=None):
    prompt = prompt or ("选择文件夹" if directory else "选择原始素材")
    target = "folder" if directory else "file"
    result = subprocess.run(
        ["/usr/bin/osascript", "-e",
         f'POSIX path of (choose {target} with prompt "CutPilot Pro · {prompt}")'],
        capture_output=True, text=True, timeout=300,
    )
    if result.returncode and "(-128)" in result.stderr:
        return None
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "无法打开访达选择窗口")
    return result.stdout.rstrip("\n") or None


def model_root(root, create=False):
    path = Path(root).expanduser().resolve()
    if path.parts[:2] == ("/", "Volumes"):
        if len(path.parts) < 3 or not os.path.ismount(Path(*path.parts[:3])):
            raise OSError("模型外接磁盘未挂载，请重新连接磁盘。")
    if create:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=path):
            pass
    return path


def probe_media(path):
    path = Path(path).expanduser().resolve(strict=True)
    if not path.is_file() or path.suffix.lower() not in MEDIA_EXTENSIONS:
        raise ValueError("请选择受支持的本地音视频文件。")
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, text=True, check=True, timeout=30,
    )
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video" and
                  not s.get("disposition", {}).get("attached_pic")), None)
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    audio = next((s for s in audio_streams if s.get("disposition", {}).get("default")),
                 audio_streams[0] if audio_streams else None)
    if audio is None:
        raise ValueError("素材没有可用于转写的音轨。")
    duration = float(data.get("format", {}).get("duration") or audio.get("duration") or 0)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("无法读取有效的素材时长。")
    width, height, fps = 1920, 1080, 25.0
    if video:
        width, height = video["width"], video["height"]
        rotation = next((item.get("rotation", 0) for item in video.get("side_data_list", [])
                         if "rotation" in item), 0)
        if int(rotation) % 180 == 90:
            width, height = height, width
        rate = video.get("avg_frame_rate")
        if rate and rate != "0/0":
            fps = float(Fraction(rate))
    info = path.stat()
    return dict(path=str(path), duration=duration, width=width, height=height, fps=fps,
                has_video=video is not None, video_index=video["index"] if video else None,
                audio_index=audio["index"],
                audio_tracks=[dict(index=s["index"], language=s.get("tags", {}).get("language", ""),
                                   title=s.get("tags", {}).get("title", ""), channels=s.get("channels"))
                              for s in audio_streams],
                size=info.st_size, mtime_ns=info.st_mtime_ns)


def project_path(directory, media):
    key = hashlib.sha256(os.fsencode(media["path"])).hexdigest()[:24]
    return Path(directory) / f"{key}.json"


def read_project_snapshot(path):
    content = Path(path).read_bytes()
    record = json.loads(content)
    if record.get("schema") != PROJECT_SCHEMA or not isinstance(record.get("rows"), list):
        raise ValueError("项目文件版本或内容无效。")
    return record, content


def read_project(path):
    return read_project_snapshot(path)[0]


_ALLOW_ANY_REVISION = object()


def save_project(path, media, rows, layout, *, expected_content=_ALLOW_ANY_REVISION):
    path = Path(path)
    record = dict(schema=PROJECT_SCHEMA, media=media, rows=rows, layout=layout)
    encoded = json.dumps(record, ensure_ascii=False, sort_keys=True, allow_nan=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            current = path.read_bytes()
        except FileNotFoundError:
            current = None
        if expected_content is not _ALLOW_ANY_REVISION and current != expected_content:
            raise ValueError("磁盘上的项目已有修改，请重新打开项目再保存。")
        if current is not None:
            try:
                if json.dumps(json.loads(current), ensure_ascii=False, sort_keys=True) == encoded:
                    return current
            except ValueError:
                pass
        atomic_json(path, record)
        return path.read_bytes()


def title_layout(media, aspect, bottom, font_percent, stroke=DEFAULT_SUBTITLE_SETTINGS["stroke"], shadow_opacity=0, shadow_offset=4):
    width, height = media["width"], media["height"]
    if aspect == "16:9":
        width, height = 1920, 1080
    elif aspect == "9:16":
        width, height = 1080, 1920
    font_size = max(12, round(height * font_percent / 100))
    return dict(width=width, height=height, bottom=bottom, font_size=font_size, stroke=stroke,
                shadow_opacity=shadow_opacity, shadow_offset=shadow_offset)


@lru_cache(maxsize=12)
def subtitle_font(size):
    return ImageFont.truetype(FONT_PATH, size)


def wrap_subtitle(text, layout):
    shadow = layout["shadow_offset"] if layout.get("shadow_opacity") else 0
    available = max(1, int(layout["width"] * .8) - 2 * (layout["stroke"] + shadow + 1))
    return _wrap_subtitle(str(text).strip().replace("\r\n", "\n").replace("\r", "\n"),
                          layout["font_size"], available)


@lru_cache(maxsize=4096)
def word_interiors(text):
    """Map macOS UTF-16 word ranges to Python character boundaries."""
    protected = set()
    try:
        import CoreFoundation as cf
    except ImportError:
        cf = None
    if cf and re.search(r"[\u3400-\u9fff]", text):
        offsets = [0]
        for char in text:
            offsets.append(offsets[-1] + (2 if ord(char) > 0xffff else 1))
        tokenizer = cf.CFStringTokenizerCreate(None, text, (0, offsets[-1]), 0,
                                               cf.CFLocaleCreate(None, "zh_CN"))
        inside = set()
        while cf.CFStringTokenizerAdvanceToNextToken(tokenizer):
            start, length = cf.CFStringTokenizerGetCurrentTokenRange(tokenizer)
            inside.update(range(start + 1, start + length))
        protected.update(i for i, offset in enumerate(offsets) if offset in inside)
    for match in re.finditer(r"\d+(?:[./:-]\d+)*(?:年月日|年|月|日|秒|分钟|公里|公斤|元|%|倍|万|亿)|[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*|采访|纪录片|普通话", text):
        protected.update(range(match.start() + 1, match.end()))
    return frozenset(protected)


def choose_break(text, start, end):
    if end >= len(text):
        return len(text)
    protected = word_interiors(text)
    closing = "，。！？、；：,.!?;:）】》”’"
    target = end
    if len(text) - end <= (end - start) * .65:
        target = (start + len(text)) / 2

    def score(i):
        left, right = text[i-1:i+1]
        if right in closing or left in "（【《“‘" or unicodedata.combining(right):
            return (0, i)
        if left in closing:
            return (5, i)
        if i in protected:
            return (1, i)
        if left.isspace() or right.isspace():
            return (4, -abs(i - target))
        return (2 if right in "的了着" else 3, -abs(i - target))

    return max(range(end, start + int((end - start) * .45), -1), key=score)


def split_caption(text, limit):
    pieces = []
    start = 0
    while start < len(text):
        end = choose_break(text, start, start + max(1, limit))
        piece = text[start:end].strip()
        if piece:
            pieces.append(piece)
        start = end
    return pieces


@lru_cache(maxsize=8192)
def _wrap_subtitle(text, size, available):
    font = subtitle_font(size)
    result = []
    # Each explicit line is wrapped independently.
    # Prefer a clause boundary near the end of the line, then a word boundary.
    for paragraph in text.split("\n"):
        start = 0
        while start < len(paragraph):
            low, high = start + 1, min(len(paragraph), start + max(8, available * 2))
            while low < high:
                mid = (low + high + 1) // 2
                if font.getlength(paragraph[start:mid]) <= available:
                    low = mid
                else:
                    high = mid - 1
            end = low
            if end < len(paragraph):
                end = choose_break(paragraph, start, end)
            result.append(paragraph[start:end])
            start = end
        if not paragraph:
            result.append("")
    return "\n".join(result)


def subtitle_metrics(text, layout):
    width, height = layout["width"], layout["height"]
    size = layout["font_size"]
    font = subtitle_font(size)
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    stroke = layout["stroke"]
    spacing = max(4, size // 5)
    box = draw.multiline_textbbox((0, 0), str(text), font=font,
                                  align="center", spacing=spacing, stroke_width=stroke)
    left, right = (width - (box[2] - box[0])) / 2, (width + (box[2] - box[0])) / 2
    bottom = height * (1 - layout["bottom"] / 100)
    top = bottom - (box[3] - box[1])
    return font, stroke, spacing, box, (left, top, right, bottom)


def check_subtitles(rows, layout, duration, fps=25):
    width, height = layout["width"], layout["height"]
    issues = timecode_problems(rows, duration, fps)
    for index, row in enumerate(rows, 1):
        if not row["保留"]:
            continue
        text = wrap_subtitle(row["台词内容"], layout)
        _, _, _, _, (left, top, right, bottom) = subtitle_metrics(text, layout)
        if layout.get("shadow_opacity"):
            right += layout["shadow_offset"]
            bottom += layout["shadow_offset"]
        overflow = max(width * .1 - left, height * .1 - top, right - width * .9, bottom - height * .9)
        if overflow > 0.001:
            issues.append((index, f"超出标题安全区 {math.ceil(overflow)} px"))
        if len(text.splitlines()) > 2:
            issues.append((index, "超过两行"))
        start, end = row["开始(s)"], row["结束(s)"]
        if 0 <= start < end <= duration + .001 and end - start < .25:
            issues.append((index, "显示少于 0.25 秒"))
    return issues


@lru_cache(maxsize=2)
def preview_frame(path, video_index, seconds, mtime_ns):
    result = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-ss", str(max(0, seconds)),
             "-i", path, "-map", f'0:{video_index}',
             "-frames:v", "1", "-vf", "scale=1280:1280:force_original_aspect_ratio=decrease",
             "-c:v", "png", "-f", "image2pipe", "-"],
            capture_output=True, check=True, timeout=20,
        )
    return result.stdout


def render_preview(media, seconds, text, layout):
    width, height = layout["width"], layout["height"]
    text = wrap_subtitle(text, layout)
    scale = min(1.0, 900 / width, 650 / height)
    width, height = max(1, round(width * scale)), max(1, round(height * scale))
    layout = dict(layout, width=width, height=height,
                  font_size=max(1, round(layout["font_size"] * scale)),
                  stroke=max(int(layout["stroke"] > 0), round(layout["stroke"] * scale)),
                  shadow_offset=max(int(layout.get("shadow_offset", 0) > 0),
                                    round(layout.get("shadow_offset", 0) * scale)))
    canvas = Image.new("RGB", (width, height), "#121923")
    if media["has_video"]:
        data = preview_frame(media["path"], media["video_index"], seconds, os.stat(media["path"]).st_mtime_ns)
        if data:
            frame = ImageOps.contain(Image.open(io.BytesIO(data)).convert("RGB"), (width, height))
            canvas.paste(frame, ((width - frame.width) // 2, (height - frame.height) // 2))
    draw = ImageDraw.Draw(canvas)
    for margin, color in ((.05, "#8194a8"), (.10, "#5eead4")):
        draw.rectangle((width * margin, height * margin, width * (1 - margin), height * (1 - margin)),
                       outline=color, width=max(2, height // 540))
    font, stroke, spacing, box, (left, top, _, _) = subtitle_metrics(text, layout)
    if layout.get("shadow_opacity"):
        offset = layout["shadow_offset"]
        alpha = round(255 * layout["shadow_opacity"] / 100)
        shadow = Image.new("L", canvas.size)
        ImageDraw.Draw(shadow).multiline_text((left - box[0] + offset, top - box[1] + offset),
            text, font=font, spacing=spacing, align="center", fill=alpha, stroke_width=stroke, stroke_fill=alpha)
        canvas.paste("black", (0, 0, width, height), shadow)
    draw.multiline_text((left - box[0], top - box[1]), text, font=font, spacing=spacing,
                        align="center", fill="white", stroke_width=stroke, stroke_fill="black")
    return canvas


def keychain_secret(account, value=None):
    """Read, replace, or remove a CutPilot credential from the user's Keychain."""
    import Security as sec

    query = {
        sec.kSecClass: sec.kSecClassGenericPassword,
        sec.kSecAttrService: "com.cutpilot.ai",
        sec.kSecAttrAccount: account,
    }
    if value is None:
        status, data = sec.SecItemCopyMatching({**query, sec.kSecReturnData: True}, None)
        if status == sec.errSecSuccess:
            return bytes(data).decode("utf-8")
    elif value == "":
        status = sec.SecItemDelete(query)
        if status == sec.errSecSuccess:
            return ""
    else:
        data = {sec.kSecValueData: value.encode("utf-8")}
        status = sec.SecItemUpdate(query, data)
        if status == sec.errSecItemNotFound:
            status, _ = sec.SecItemAdd({**query, **data}, None)
        if status == sec.errSecSuccess:
            return value
    if status == sec.errSecItemNotFound and (value is None or value == ""):
        return ""
    raise OSError(f"无法访问 macOS 钥匙串（系统错误 {status}）。")
