"""Single-line transcript edits and bounded source audio previews."""
import hashlib
import json
import math
import re
import subprocess

from cutpilot_project import save_project


def line_revision(row):
    fields = [row[key] for key in ("台词内容", "保留", "开始(s)", "结束(s)")]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


def remove_punctuation(text):
    return re.sub(r"[，。！？、“”‘’：；,.!?:;]", "", text)


def commit_rows(state, updated):
    content = save_project(state["project_file"], state["media_info"], updated.to_dict("records"),
                           state.get("subtitle_settings", {}), expected_content=state["project_content"])
    state["project_content"] = content
    state["cut_data"] = updated
    state.pop("editor_source", None)
    state["editor_revision"] = state.get("editor_revision", 0) + 1


def batch_changes(frame, transform):
    changes = []
    for index, row in enumerate(frame.to_dict("records")):
        before = str(row["台词内容"])
        after = transform(before)
        if before != after:
            changes.append((index, line_revision(row), before, after))
    return changes


def apply_batch(state, changes):
    updated = state["cut_data"].copy()
    for index, token, _, after in changes:
        if index >= len(updated) or line_revision(updated.iloc[index].to_dict()) != token:
            raise ValueError("这些台词已有后续修改，无法应用这批操作。")
        updated.at[updated.index[index], "台词内容"] = after
    commit_rows(state, updated)
    return [(index, line_revision(updated.iloc[index].to_dict()), after, before)
            for index, _, before, after in changes]


def save_line(state, change):
    frame = state["cut_data"]
    index = change.get("index")
    if type(index) is not int or not 0 <= index < len(frame):
        raise ValueError("找不到这句台词。")
    if change.get("revision") != line_revision(frame.iloc[index].to_dict()):
        raise ValueError("这句台词已有修改，请比对项目内容后重新编辑。")
    text, keep = change.get("text"), change.get("keep")
    if not isinstance(text, str) or type(keep) is not bool:
        raise ValueError("台词内容或保留状态无效。")
    updated = frame.copy()
    updated.at[frame.index[index], "台词内容"] = text
    updated.at[frame.index[index], "保留"] = keep
    commit_rows(state, updated)


def comparison_clip(source, start, end, audio_index=None):
    if not all(map(math.isfinite, (start, end))) or not 0 <= start < end or end - start > 90:
        raise ValueError("试听片段需在 90 秒以内且时码有效。")
    # Keep the same time origin as the aligner, including leading silence.
    audio_filter = f"aresample=16000:async=1:first_pts=0,atrim=start={start}:end={end},asetpts=PTS-STARTPTS"
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(source), *(["-map", f"0:{audio_index}"] if audio_index is not None else []), "-vn", "-af", audio_filter,
         "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", "pipe:1"],
        check=True, capture_output=True,
    )
    return result.stdout
