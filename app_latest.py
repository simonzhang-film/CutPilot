import os
import sys
import re
import io
import json
import time
import base64
from copy import deepcopy
import tempfile
import subprocess
import shutil
import math
import logging
import difflib
import hashlib
import uuid
from cutpilot_video import MoviePreview, TrackPreviewJob
from cutpilot_burnin import VideoExport, recover_exports
from cutpilot_transcript import apply_batch, batch_changes, comparison_clip, line_revision, remove_punctuation, save_line
from html import escape
from pathlib import Path
import pandas as pd
from PIL import Image
import streamlit as st
from cutpilot_locale import diagnostic, editor_strings, initialize, language_picker, suggestion_label, ui
from cutpilot_alignment import (
    ALIGNMENT_LANGUAGES, QwenSubtitleAligner, align_source_subtitles, check_alignment_pressure,
)
from cutpilot_downloads import ModelStore, cancel_downloads
from cutpilot_model_ui import model_center, wizard
from cutpilot_models import (
    ALIGNER, FAST, MODELS, PRECISE, SpeechEngine, asr_language, compute_vad_chunks, memory_pressure,
    engine_stage, runtime_model, speech_stage,
)
from cutpilot_interview import SUGGESTIONS_COLUMN, interview_suggestions, saved_interview_pauses
from cutpilot_timecode import (
    generate_srt, generate_vtt, rough_clips,
    clamp_subtitle_range, format_timecode, get_fps_spec, last_frame_boundary,
    parse_timecode, output_interval, timecode_problems, validate_realign_ranges, weighted_time_ranges,
)
from cutpilot_project import (
    DEFAULT_SUBTITLE_SETTINGS,
    atomic_json, check_subtitles, choose_path, keychain_secret, model_root, probe_media,
    project_path, read_project, read_project_snapshot, render_preview, save_project, subtitle_metrics, title_layout, wrap_subtitle,
)
import streamlit.components.v1 as components
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Pt, RGBColor, Inches
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT

# ----------------- 专属 Logo 图标探测 -----------------
LOGO_CANDIDATES = [
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "logo.png"),
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo.png"),
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Resources", "logo.png"),
    os.path.expanduser("~/Library/Application Support/CutPilot/logo.png"),
]
APP_LOGO_PATH = next((p for p in LOGO_CANDIDATES if os.path.exists(p)), None)
APP_LOGO_IMAGE = Image.open(APP_LOGO_PATH) if APP_LOGO_PATH else "✂️"

def get_logo_base64():
    if APP_LOGO_PATH and os.path.exists(APP_LOGO_PATH):
        try:
            with open(APP_LOGO_PATH, "rb") as f:
                return base64.b64encode(f.read()).decode("utf-8")
        except Exception:
            pass
    return ""

LOGO_B64 = get_logo_base64()

# ----------------- 页面基础配置 -----------------
initialize()
st.set_page_config(
    page_title="CutPilot Pro v2.2.4 · " + ui("字幕与粗剪"),
    layout="wide", 
    page_icon=APP_LOGO_IMAGE,
    initial_sidebar_state="expanded"
)

# ----------------- 苹果官方标准应用支持与模型存储区 -----------------
APP_SUPPORT_DIR = os.path.expanduser("~/Library/Application Support/CutPilot")
DEFAULT_MODELS_DIR = os.path.join(APP_SUPPORT_DIR, "models")
PROJECTS_DIR = Path(APP_SUPPORT_DIR) / "projects"

# ----------------- 配置文件与 API Key 本地持久化 -----------------
CONFIG_DIR = os.path.expanduser("~/.cutpilot")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
CREDENTIAL_FIELDS = ("dashscope_api_key", "volc_api_key")

def load_app_config():
    default_cfg = {
        "engine_type": "local",
        "models_dir": DEFAULT_MODELS_DIR,
        "dashscope_api_key": "",
        "dashscope_model": "paraformer-v2",
        "volc_api_key": "",
        "volc_app_id": "",
        "volc_resource_id": "volc.bigasr.auc_turbo"
    }
    stored = read_saved_config()
    default_cfg.update(stored)
    legacy = {field: stored[field] for field in CREDENTIAL_FIELDS if stored.get(field)}
    for field in CREDENTIAL_FIELDS:
        try:
            if field in legacy:
                default_cfg[field] = keychain_secret(field, legacy[field])
                del legacy[field]
            else:
                default_cfg[field] = keychain_secret(field)
        except (OSError, ImportError) as error:
            if field in legacy:
                st.sidebar.warning(ui('旧版凭证暂未迁移：{}', error))
    if any(stored.get(field) for field in CREDENTIAL_FIELDS) and len(legacy) < sum(bool(stored.get(field)) for field in CREDENTIAL_FIELDS):
        stored = {key: val for key, val in stored.items() if key not in CREDENTIAL_FIELDS}
        try:
            atomic_json(CONFIG_FILE, dict(stored, **legacy))
        except (OSError, ValueError) as error:
            st.sidebar.warning(ui('无法清理旧版配置中的凭证：{}', error))
    return default_cfg

def read_saved_config():
    try:
        with open(CONFIG_FILE, encoding="utf-8") as file:
            data = json.load(file)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}

def save_app_config(cfg):
    try:
        existing = read_saved_config()
        settings = {key: val for key, val in cfg.items() if key not in CREDENTIAL_FIELDS}
        # Preserve settings from 1.8 until their Keychain migration succeeds.
        settings.update({field: existing[field] for field in CREDENTIAL_FIELDS if existing.get(field)})
        atomic_json(CONFIG_FILE, settings)
        return True
    except (OSError, ValueError) as error:
        st.error(ui('设置未保存：{}', error))
        return False

def save_credential(field, value):
    try:
        keychain_secret(field, value)
        existing = read_saved_config()
        if field in existing:
            del existing[field]
            atomic_json(CONFIG_FILE, existing)
        return True
    except (OSError, ImportError, ValueError) as error:
        st.warning(ui('凭证未持久保存，当前会话仍可使用：{}', error))
        return False

if "app_config" not in st.session_state:
    recover_exports()
    st.session_state["app_config"] = load_app_config()
app_cfg = st.session_state["app_config"]
APP_MODELS_DIR = str(app_cfg.get("models_dir") or DEFAULT_MODELS_DIR)

@st.fragment(run_every=1)
def show_video_export(media, rows, layout, disabled):
    job = st.session_state.get("video_export")
    if st.session_state.get("export_save_error"):
        st.warning(st.session_state["export_save_error"])
    waiting = st.session_state.get("export_request")
    if st.button(ui('保存当前修改并导出 MP4'), type="primary", disabled=disabled or bool(waiting or (job and not job.finished))):
        st.session_state.pop("export_save_error", None)
        st.session_state["export_request"] = uuid.uuid4().hex
        st.rerun()
    if waiting:
        st.caption(ui('正在核对当前编辑的字幕…'))
        if st.button(ui('取消本次导出请求')):
            st.session_state.pop("export_request", None)
            st.rerun()
    if st.session_state.pop("export_ready", False) and not disabled:
        try:
            folder = choose_path(directory=True, prompt=ui("选择文件夹"))
            if folder:
                job = st.session_state["video_export"] = VideoExport(media, rows, layout, folder)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            st.error(ui('无法开始导出。{}', error))
    if job is None:
        return
    if job.finished:
        if job.result:
            st.success(ui('视频已导出到 {}', job.result))
        elif job.cancelled:
            st.info(ui('已取消视频导出。'))
        else:
            st.error(ui('视频导出失败。{}', diagnostic(job.error or '')))
    else:
        st.progress(job.progress, text=ui('正在导出视频 · {}', f'{job.progress:.0%}'))
        if st.button(ui('取消视频导出')):
            job.cancel()


@st.fragment(run_every=1)
def track_preview_progress(job):
    status = job.process.poll()
    if status is None:
        st.progress(job.progress, text=ui('正在准备所选音轨的画面预览…'))
        if st.button(ui('取消视频预览')):
            job.cancel()
            st.session_state.pop("track_job", None)
            st.rerun()
    else:
        st.session_state.pop("track_job", None)
        if status == 0:
            path = track_temp_file(str(job.path))
            try:
                st.session_state["movie_preview"] = MoviePreview(path)
            except OSError as error:
                st.session_state["movie_preview_error"] = str(error)
        else:
            st.session_state["movie_preview_error"] = ui('准备视频预览失败')
        st.rerun()


def cleanup_session_temp_files():
    job = st.session_state.pop("track_job", None)
    if job:
        job.cancel()
    for path in st.session_state.pop("_temp_files", []):
        try:
            if path and os.path.exists(path):
                os.remove(path)
        except OSError:
            pass

def persist_working_project():
    state = st.session_state
    if "cut_data" not in state or "media_info" not in state:
        return
    try:
        state["project_content"] = save_project(
            state["project_file"], state["media_info"], state["cut_data"].to_dict("records"),
            state.get("subtitle_settings", {}), expected_content=state["project_content"],
        )
    except (OSError, ValueError, TypeError) as error:
        st.error(ui('项目自动保存失败：{}', error))

def apply_interview_suggestions(dataframe, pauses):
    labels = interview_suggestions(dataframe.to_dict("records"), pauses)
    dataframe[SUGGESTIONS_COLUMN] = ["；".join(choices) for choices in labels]


def save_preview_setting(field, widget_key):
    # Widget callbacks run before the page renders. The player and still preview
    # can therefore use the same saved revision without a second page rerun.
    settings = {**DEFAULT_SUBTITLE_SETTINGS, **st.session_state.get("subtitle_settings", {})}
    settings[field] = st.session_state[widget_key]
    st.session_state["subtitle_settings"] = settings
    persist_working_project()


@st.cache_data(max_entries=8, show_spinner=False)
def cached_subtitle_checks(rows, layout, duration, fps):
    return check_subtitles(rows, layout, duration, fps)


def refresh_edited_project():
    persist_working_project()
    st.session_state.pop("editor_source", None)
    st.session_state["editor_revision"] = st.session_state.get("editor_revision", 0) + 1
    st.rerun()

def set_media(info, record=None, source_project=None, project_content=None):
    state = st.session_state
    if record:
        saved_track = record["media"].get("audio_index", info["audio_index"])
        if saved_track not in [track["index"] for track in info["audio_tracks"]]:
            raise ValueError("原工程选用的音轨在此素材中不存在。")
        info["audio_index"] = saved_track
    cleanup_session_temp_files()
    for key in ("cut_data", "audio_path", "audio_preview_path", "audio_url", "audio_b64",
                "export_request", "export_ready", "export_save_error", "movie_preview_error", "audio_mime", "batch_undo", "batch_notice", "line_receipt", "line_focus", "editor_source", "subtitle_settings", "interview_notice", "realign_preview"):
        state.pop(key, None)
    state["editor_revision"] = state.get("editor_revision", 0) + 1
    previous_movie = state.pop("movie_preview", None)
    if previous_movie:
        previous_movie.close()
    state["transcript_session"] = uuid.uuid4().hex
    state["media_info"] = info
    state["media_path"] = info["path"]
    state["media_name"] = Path(info["path"]).name
    state["media_duration"] = info["duration"]
    state["has_video"] = info["has_video"]
    state["project_file"] = source_project or project_path(PROJECTS_DIR, info)
    state["project_content"] = project_content
    if record:
        state["cut_data"] = pd.DataFrame(record["rows"])
        state["subtitle_settings"] = record.get("layout", {})


# The original cache remains readable alongside the managed releases.
DOWNLOADABLE_RESOURCES = {
    key: dict(id=key, title=title, ms_model_id=f"Qwen/{title}", hf_model_id=f"Qwen/{title}",
              min_expected_size_mb=minimum)
    for key, title, minimum in ((PRECISE, MODELS[PRECISE], 1500), (FAST, MODELS[FAST], 600),
                                (ALIGNER, MODELS[ALIGNER], 500))
}

def _calc_dir_size_and_validity(path, min_mb=500):
    directory = Path(path)
    try:
        if not (directory / "config.json").is_file():
            return 0, False
        for index_name in ("model.safetensors.index.json", "pytorch_model.bin.index.json"):
            index = directory / index_name
            if index.is_file():
                weight_map = json.loads(index.read_text(encoding="utf-8"))["weight_map"]
                shards = set(weight_map.values())
                if not shards or any(
                    not isinstance(name, str) or Path(name).name != name
                    or (directory / name).stat().st_size == 0 for name in shards
                ):
                    return 0, False
                size = sum((directory / name).stat().st_size for name in shards)
                return size, size >= min_mb * 1024 * 1024
        weights = [p for p in directory.iterdir()
                   if p.suffix in {".safetensors", ".bin", ".pt"} and p.is_file()
                   and not re.search(r"-\d+-of-\d+\.", p.name)]
        size = sum(p.stat().st_size for p in weights)
        return size, bool(weights) and size >= min_mb * 1024 * 1024
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return 0, False


def find_local_resource_dir(res_info, model_directory=None):
    """Resolve complete model snapshots in the configured cache."""
    try:
        root = model_root(model_directory or APP_MODELS_DIR)
    except OSError:
        return None, 0
    active = ModelStore(root).active(res_info["hf_model_id"])
    if active is not None:
        size, valid = _calc_dir_size_and_validity(active, res_info["min_expected_size_mb"])
        if valid:
            return str(active), size
    ms_id = res_info["ms_model_id"]
    owner, name = ms_id.split("/", 1)
    ms_cache_paths = [
        Path(owner) / name.replace(".", "___"),
        Path(ms_id),
        Path(ms_id.replace("/", "--")),
    ]
    hf_cache_path = "models--" + res_info["hf_model_id"].replace("/", "--")
    candidates = [
        root / cache / model_path
        for cache in ("modelscope", "modelscope/models", "modelscope/hub")
        for model_path in ms_cache_paths
    ]
    candidates += [
        root / "huggingface" / hf_cache_path,
        root / "huggingface" / "hub" / hf_cache_path,
        root / res_info["id"],
    ]
    if root == Path(DEFAULT_MODELS_DIR).expanduser().resolve():
        candidates += [
            Path.home() / ".cache" / cache / model_path
            for cache in ("modelscope", "modelscope/models", "modelscope/hub")
            for model_path in ms_cache_paths
        ]
        candidates += [
            Path.home() / ".cache/huggingface/hub" / hf_cache_path,
            Path(__file__).resolve().parent / "models" / res_info["id"],
        ]

    for directory in candidates:
        try:
            snapshots = sorted((directory / "snapshots").iterdir())
        except OSError:
            snapshots = []
        for candidate in [*snapshots, directory]:
            if not all((candidate / name).is_file() for name in ("preprocessor_config.json", "tokenizer_config.json")):
                continue
            size, valid = _calc_dir_size_and_validity(candidate, res_info["min_expected_size_mb"])
            if valid:
                return str(candidate), size
    return None, 0


def format_file_size(size_bytes):
    if size_bytes >= 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024 * 1024):.2f} GiB"
    elif size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    else:
        return f"{size_bytes / 1024:.0f} KB"

# ----------------- 阿里百炼与火山引擎连通性检测 -----------------
def test_dashscope_key(api_key):
    import requests
    try:
        url = "https://dashscope.aliyuncs.com/compatible-mode/v1/models"
        res = requests.get(url, headers={"Authorization": f"Bearer {api_key.strip()}"}, timeout=8)
        if res.status_code == 200:
            return True, "✅ 阿里百炼 API Key 验证通过！"
        else:
            return False, f"❌ 验证未通过 (HTTP {res.status_code})"
    except Exception as e:
        return False, f"❌ 连接超时或网络异常: {str(e)[:80]}"

def test_volcengine_key(api_key, app_id, resource_id):
    import requests
    import uuid
    try:
        url = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash"
        headers = {
            "X-Api-Key": api_key.strip(),
            "X-Api-Resource-Id": (resource_id or "volc.bigasr.auc_turbo").strip(),
            "X-Api-Request-Id": str(uuid.uuid4()),
            "X-Api-Sequence": "-1",
            "Content-Type": "application/json"
        }
        if app_id and app_id.strip():
            headers["X-Api-App-Key"] = app_id.strip()
        res = requests.post(url, headers=headers, json={"user": {"uid": "test"}, "audio": {"format": "wav", "data": ""}}, timeout=8)
        status = res.headers.get("X-Api-Status-Code", "")
        msg = res.headers.get("X-Api-Message", "")
        if status == "20000000" or "empty audio" in msg.lower() or "audio data is empty" in msg.lower():
            return True, "✅ 火山引擎 API Key 鉴权验证通过！"
        elif status:
            return False, f"❌ 火山引擎鉴权提示 ({status}): {msg}"
        else:
            return False, f"❌ 验证未通过 (HTTP {res.status_code})"
    except Exception as e:
        return False, f"❌ 连接超时或网络异常: {str(e)[:80]}"

def apply_model_config(updated):
    if not save_app_config(updated):
        return False
    st.session_state["app_config"] = updated
    st.session_state["sync_model_widgets"] = True
    return True


if st.session_state.pop("sync_model_widgets", False):
    for key in ("selected_engine_mode", "local_model_choice"):
        st.session_state.pop(key, None)

model_inventory = {key: find_local_resource_dir(info) for key, info in DOWNLOADABLE_RESOURCES.items()}
profile = app_cfg.get("local_ai_profile") or {}
show_model_wizard = not app_cfg.get("model_wizard_done") and not read_saved_config()

# ----------------- 侧边栏设置与外观主题 -----------------
with st.sidebar:
    st.subheader(ui('工作台设置'))
    language_picker()
    if st.session_state.pop("language_notice", False):
        st.warning(ui("原生菜单将在下次启动时更新。"))
    theme_choice = st.selectbox(
        ui('界面外观'),
        ["深色", "浅色（柔和）", "跟随系统外观"],
        index=0,
        key="app_theme_mode", format_func=ui,
        label_visibility="visible",
        help=ui('选择深色、浅色，或跟随系统设置。')
    )

    st.markdown(f"<br><p style='font-size:1.05rem; font-weight:700; margin-bottom:0.4rem;'>{ui('语音引擎配置')}</p>", unsafe_allow_html=True)
    
    engine_type_names = {
        "local": "本地离线引擎 (Qwen3-ASR)",
        "dashscope": "阿里百炼 (DashScope 语音识别)",
        "volcengine": "火山引擎 (豆包语音大模型)"
    }
    engine_keys = list(engine_type_names.keys())
    saved_engine = app_cfg.get("engine_type", "local")
    if saved_engine not in engine_keys:
        saved_engine = "local"
    current_engine_idx = engine_keys.index(saved_engine)
    
    selected_engine = st.selectbox(
        ui('引擎运行环境'),
        engine_keys,
        index=current_engine_idx,
        format_func=lambda k: ui(engine_type_names[k]),
        label_visibility="collapsed",
        key="selected_engine_mode"
    )
    if selected_engine != app_cfg.get("engine_type"):
        app_cfg["engine_type"] = selected_engine
        save_app_config(app_cfg)

    asr_choices = (PRECISE, FAST)
    selected_res_key = app_cfg.get("local_asr", PRECISE)
    if selected_res_key not in asr_choices:
        selected_res_key = PRECISE
    if selected_engine == "local":
        selected_res_key = st.selectbox(ui('语音识别模型'), asr_choices,
                                        index=asr_choices.index(selected_res_key),
                                        format_func=MODELS.__getitem__, key="local_model_choice")
        if selected_res_key != app_cfg.get("local_asr", PRECISE):
            if save_app_config(dict(app_cfg, local_asr=selected_res_key)):
                app_cfg["local_asr"] = selected_res_key
    selected_res = DOWNLOADABLE_RESOURCES[selected_res_key]
    sel_path, sel_size = model_inventory[selected_res_key]
    is_sel_ready = bool(sel_path)

    if selected_engine == "local":
        if is_sel_ready:
            st.markdown(f"""
                <div style="padding: 6px 10px; background: rgba(16, 185, 129, 0.12); border: 1px solid rgba(16, 185, 129, 0.35); border-radius: 6px; margin: 4px 0 8px 0;">
                    <span style="font-size: 0.8rem; color: var(--badge-text-title); font-weight: 600;">{ui('本地已就绪 ({}) • 可离线转写', format_file_size(sel_size))}</span>
                </div>
            """, unsafe_allow_html=True)
        else:
            st.markdown(f"""
                <div style="padding: 6px 10px; background: rgba(245, 158, 11, 0.12); border: 1px solid rgba(245, 158, 11, 0.35); border-radius: 6px; margin: 4px 0 8px 0;">
                    <span style="font-size: 0.8rem; color: #f59e0b; font-weight: 600;">{ui('需要安装模型 (请打开模型管理中心) • 建议先下载')}</span>
                </div>
            """, unsafe_allow_html=True)

        st.caption(ui('模型目录 · {}', APP_MODELS_DIR))
        col_models, col_default = st.columns(2)
        with col_models:
            if st.button(ui('选择模型文件夹'), key="choose_model_dir"):
                try:
                    parent = choose_path(directory=True, prompt=ui("选择文件夹"))
                    if parent:
                        root = model_root(Path(parent) / "CutPilot Models", create=True)
                        updated = dict(app_cfg, models_dir=str(root))
                        if save_app_config(updated):
                            st.session_state["app_config"] = updated
                            st.rerun()
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                    st.error(diagnostic(str(error)))
        with col_default:
            if st.button(ui('恢复默认'), key="default_model_dir"):
                updated = dict(app_cfg, models_dir=DEFAULT_MODELS_DIR)
                if save_app_config(updated):
                    st.session_state["app_config"] = updated
                    st.rerun()
        try:
            model_root(APP_MODELS_DIR)
        except OSError as error:
            st.warning(diagnostic(str(error)))
    elif selected_engine == "dashscope":
        st.markdown(f"""
            <div style="padding: 8px 12px; background: rgba(59, 130, 246, 0.12); border: 1px solid rgba(59, 130, 246, 0.3); border-radius: 8px; margin: 4px 0 8px 0;">
                <div style="font-size: 0.82rem; color: var(--info-text); font-weight: 600;">{ui('阿里百炼 (DashScope) 语音识别')}</div>
                <div style="font-size: 0.73rem; color: var(--text-subtitle); margin-top: 2px;">{ui('SenseVoice / Paraformer 极速多语种与分句时码提取')}</div>
            </div>
        """, unsafe_allow_html=True)
        ds_key_input = st.text_input(
            "DashScope API Key",
            value=app_cfg.get("dashscope_api_key", ""),
            type="password",
            placeholder="sk-...",
            help=ui('阿里云百炼平台 API Key')
        )
        if ds_key_input != app_cfg.get("dashscope_api_key"):
            app_cfg["dashscope_api_key"] = ds_key_input
            save_credential("dashscope_api_key", ds_key_input)
            
        dashscope_model_map = {
            "paraformer-v2": "Paraformer-v2 (影视会议专业版，推荐)",
            "qwen3-asr-flash-filetrans": "Qwen3-ASR-Flash (千问语音大模型)",
            "paraformer-v1": "Paraformer-v1 (经典稳定版)"
        }
        ds_cur_model = app_cfg.get("dashscope_model", "paraformer-v2")
        if ds_cur_model not in dashscope_model_map:
            ds_cur_model = "paraformer-v2"
        ds_model_sel = st.selectbox(
            ui('百炼识别模型'),
            list(dashscope_model_map.keys()),
            index=list(dashscope_model_map.keys()).index(ds_cur_model),
            format_func=lambda k: ui(dashscope_model_map[k])
        )
        if ds_model_sel != app_cfg.get("dashscope_model"):
            app_cfg["dashscope_model"] = ds_model_sel
            save_app_config(app_cfg)
            
        col_ds1, col_ds2 = st.columns(2)
        with col_ds1:
            if st.button(ui('保存配置'), key="btn_save_ds", use_container_width=True):
                if save_app_config(app_cfg):
                    st.success(ui('设置已保存。'))
        with col_ds2:
            if st.button(ui('测试连通'), key="btn_test_ds", use_container_width=True):
                if not ds_key_input:
                    st.warning(ui('请先输入 API Key！'))
                else:
                    with st.spinner(ui('连通性验证中...')):
                        ok, msg = test_dashscope_key(ds_key_input)
                        if ok:
                            st.success(diagnostic(msg))
                        else:
                            st.error(diagnostic(msg))
    elif selected_engine == "volcengine":
        st.markdown(f"""
            <div style="padding: 8px 12px; background: rgba(249, 115, 22, 0.12); border: 1px solid rgba(249, 115, 22, 0.3); border-radius: 8px; margin: 4px 0 8px 0;">
                <div style="font-size: 0.82rem; color: #fb923c; font-weight: 600;">{ui('火山引擎豆包语音识别')}</div>
                <div style="font-size: 0.73rem; color: var(--text-subtitle); margin-top: 2px;">{ui('字节跳动语音大模型，极速流式转写与智能断句')}</div>
            </div>
        """, unsafe_allow_html=True)
        volc_key_input = st.text_input(
            ui('火山引擎 API Key / Access Token'),
            value=app_cfg.get("volc_api_key", ""),
            type="password",
            placeholder=ui('输入 API Key 或 Token'),
            help=ui('火山引擎控制台语音识别授权凭证')
        )
        if volc_key_input != app_cfg.get("volc_api_key"):
            app_cfg["volc_api_key"] = volc_key_input
            save_credential("volc_api_key", volc_key_input)
            
        volc_appid_input = st.text_input(
            ui('App ID (应用标识)'),
            value=app_cfg.get("volc_app_id", ""),
            placeholder=ui('例如：1234567890 (可选)'),
            help=ui('火山引擎语音应用 AppID')
        )
        if volc_appid_input != app_cfg.get("volc_app_id"):
            app_cfg["volc_app_id"] = volc_appid_input
            save_app_config(app_cfg)
            
        volc_model_map = {
            "volc.bigasr.auc_turbo": "大模型极速版 (Flash API 推荐)",
            "volc.seedasr.auc": "豆包语音识别模型 2.0 (标准版)"
        }
        volc_cur_res = app_cfg.get("volc_resource_id", "volc.bigasr.auc_turbo")
        if volc_cur_res not in volc_model_map:
            volc_cur_res = "volc.bigasr.auc_turbo"
        volc_res_sel = st.selectbox(
            ui('模型资源 ID'),
            list(volc_model_map.keys()),
            index=list(volc_model_map.keys()).index(volc_cur_res),
            format_func=lambda k: ui(volc_model_map[k])
        )
        if volc_res_sel != app_cfg.get("volc_resource_id"):
            app_cfg["volc_resource_id"] = volc_res_sel
            save_app_config(app_cfg)
            
        col_vc1, col_vc2 = st.columns(2)
        with col_vc1:
            if st.button(ui('保存配置'), key="btn_save_vc", use_container_width=True):
                if save_app_config(app_cfg):
                    st.success(ui('设置已保存。'))
        with col_vc2:
            if st.button(ui('测试连通'), key="btn_test_vc", use_container_width=True):
                if not volc_key_input:
                    st.warning(ui('请先输入 API Key！'))
                else:
                    with st.spinner(ui('连通性验证中...')):
                        ok, msg = test_volcengine_key(volc_key_input, volc_appid_input, volc_res_sel)
                        if ok:
                            st.success(diagnostic(msg))
                        else:
                            st.error(diagnostic(msg))

    if st.button(ui('重新打开 AI 配置向导'), width="stretch"):
        show_model_wizard = True

    with st.expander(ui('模型管理中心'), expanded=st.session_state.pop("model_center_open", False)):
        try:
            store = ModelStore(APP_MODELS_DIR)
        except OSError as error:
            st.warning(diagnostic(str(error)))
        else:
            model_center(store, model_inventory, selected_res_key)

    st.markdown(f"<br><p style='font-size:1.05rem; font-weight:700; margin-bottom:0.4rem;'>{ui('字幕断句设置')}</p>", unsafe_allow_html=True)
    target_max_chars = st.slider(
        ui('断句时每行目标字数'),
        min_value=8, max_value=22, value=14, step=1, key="max_line_chars",
        help=ui('用于自动断句。字幕是否超出安全区，以画面预览中的检查结果为准。')
    )

    if st.button(ui('退出 CutPilot'), width="stretch"):
        control = os.environ.get("CUTPILOT_EXPORT_CONTROL")
        if control:
            (Path(control) / "request-quit").touch()
        else:
            st.session_state["confirm_exit"] = True
    if st.session_state.get("confirm_exit"):
        job = st.session_state.get("video_export")
        if job and not job.finished and st.button(ui('继续导出')):
            st.session_state.pop("confirm_exit")
            st.rerun()
        if not job or job.finished or st.button(ui('取消导出并退出')):
            if job and not job.finished:
                job.cancel()
                job.thread.join(timeout=5)
                if not job.finished:
                    st.warning(ui('正在等待编码器退出。'))
                    st.stop()
            cancel_downloads()
            cleanup_session_temp_files()
            os._exit(0)

# ----------------- 注入主题与高级定制 CSS -----------------
light_theme_vars = """
        --bg-main: #eceff3;
        --bg-sidebar: #e7ebf1;
        --bg-card: #f6f8fb;
        --border-card: #cdd5e1;
        --text-title: #28354a;
        --text-subtitle: #48566c;
        --text-body: #334258;
        --input-bg: #eef2f7;
        --input-border: #a7b4c7;
        --input-text: #28354a;
        --card-shadow: none;
        --card-hover-shadow: 0 7px 18px rgba(68, 61, 47, 0.08);
        --primary-accent: #35547e;
        --action-bg: #dce7f7;
        --action-hover: #cbdcf3;
        --action-shadow: 0 2px 8px rgba(49, 74, 109, .10);
        --action-text: #263f62;
        --action-border: #b4c6e0;
        --disabled-bg: #e8edf4;
        --disabled-text: #536177;
        --status-warning: #784a18;
        --info-text: #304e78;
        --section-accent: #839cbd;
        --uploader-bg: #eef2f7;
        --tab-bg: #e6edf6;
        --badge-bg: #e0e9f6;
        --badge-border: #bdcee3;
        --badge-text-title: #304f78;
        --badge-text-sub: #44546b;
"""
dark_theme_vars = """
        --bg-main: #191b1e;
        --bg-sidebar: #181a1c;
        --bg-card: #222529;
        --border-card: #41454b;
        --text-title: #f8fafc;
        --text-subtitle: #94a3b8;
        --text-body: #cbd5e1;
        --input-bg: #282d32;
        --input-border: #334155;
        --input-text: #f8fafc;
        --card-shadow: none;
        --card-hover-shadow: none;
        --primary-accent: #3b82f6;
        --action-bg: #305c89;
        --action-hover: #386c9c;
        --action-shadow: none;
        --action-text: #ffffff;
        --action-border: #465ed3;
        --disabled-bg: #222c3c;
        --disabled-text: #9cabc0;
        --status-warning: #f6bb68;
        --info-text: #93c5fd;
        --section-accent: #73879a;
        --uploader-bg: #222529;
        --tab-bg: #24272b;
        --badge-bg: rgba(16, 185, 129, 0.12);
        --badge-border: rgba(16, 185, 129, 0.25);
        --badge-text-title: #10b981;
        --badge-text-sub: #94a3b8;
"""
is_light_theme = "浅色" in theme_choice
follows_system_theme = "跟随系统" in theme_choice
theme_vars = light_theme_vars if is_light_theme else dark_theme_vars
sys_override = (
    f"@media (prefers-color-scheme: light) {{ :root {{ {light_theme_vars} }} }}"
    if follows_system_theme else ""
)

st.markdown(f"""
    <style>
        :root {{
            {theme_vars}
        }}
        {sys_override}

        /* 隐藏原生的 header 和 footer */
        header[data-testid="stHeader"] {{background: var(--bg-main);}}
        [data-testid="stAppDeployButton"], [data-testid="stMainMenu"], #MainMenu {{display: none !important;}}
        .stApp [data-testid="stMainBlockContainer"] {{padding-inline: clamp(1rem, 3vw, 3rem);}}
        .stApp [data-testid="stSelectbox"] [role="combobox"] {{
            background: var(--input-bg) !important; color: var(--input-text) !important;
        }}
        footer {{visibility: hidden;}}
        
        
        
        
        
        /* 全局字体与排版优化 */
        html, body, .stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"], section.main {{
            background-color: var(--bg-main) !important;
            color: var(--text-body) !important;
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
            -webkit-font-smoothing: antialiased;
        }}

        /* 侧边栏整体美化 */
        [data-testid="stSidebar"], section[data-testid="stSidebar"] > div {{
            background-color: var(--bg-sidebar) !important;
            border-right: 1px solid var(--border-card) !important;
        }}
        [data-testid="stSidebar"] h2,
        [data-testid="stSidebar"] p,
        [data-testid="stSidebar"] span,
        [data-testid="stSidebar"] label {{
            color: var(--text-title);
        }}
        [data-testid="stSidebar"] .caption,
        [data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {{
            color: var(--text-subtitle) !important;
        }}

        /* 卡片容器：针对 st.container(border=True) 赋予现代立体卡片质感 */
        [data-testid="stVerticalBlockBorderWrapper"] {{
            background-color: var(--bg-card) !important;
            border-radius: 10px !important;
            border: 1px solid var(--border-card) !important;
            box-shadow: var(--card-shadow) !important;
            padding: 22px 24px !important;
            margin-bottom: 24px !important;
            transition: transform 0.25s ease, box-shadow 0.25s ease, border-color 0.25s ease !important;
        }}
        [data-testid="stVerticalBlockBorderWrapper"]:hover {{
            border-color: var(--border-card) !important;
        }}

        /* 标题带炫彩左边框 */
        .section-title {{
            font-size: 1.25rem;
            font-weight: 700;
            margin-bottom: 1.2rem;
            color: var(--text-title) !important;
            display: flex;
            align-items: center;
        }}
        /* 按钮美化 */
        .stButton > button {{
            border-radius: 10px;
            font-weight: 600;
            font-size: 15px;
            letter-spacing: 0.5px;
            transition: all 0.25s cubic-bezier(0.4, 0, 0.2, 1) !important;
            border: none !important;
        }}
        .stButton > button:is([kind="primary"], [data-testid="stBaseButton-primary"]) {{
            background: var(--action-bg) !important;
            color: var(--action-text) !important;
            border: 1px solid var(--action-border) !important;
            box-shadow: var(--action-shadow) !important;
        }}
        .stButton > button:is([kind="primary"], [data-testid="stBaseButton-primary"]):hover:not(:disabled) {{
            background: var(--action-hover) !important;
            
            box-shadow: var(--action-shadow) !important;
        }}
        .stButton > button:is([kind="secondary"], [data-testid="stBaseButton-secondary"]) {{
            background: var(--input-bg) !important;
            color: var(--text-title) !important;
            border: 1px solid var(--input-border) !important;
        }}
        .stButton > button:is([kind="secondary"], [data-testid="stBaseButton-secondary"]):hover:not(:disabled) {{
            border-color: var(--primary-accent) !important;
            color: var(--primary-accent) !important;
            
        }}

        .stButton > button p, .stButton > button span {{
            color: inherit !important;
        }}
        .stButton > button:disabled {{
            background: var(--disabled-bg) !important;
            color: var(--disabled-text) !important;
            border: 1px solid var(--input-border) !important;
            box-shadow: none !important;
            opacity: 1;
        }}
        .stButton > button:focus-visible {{
            outline: 2px solid var(--primary-accent);
            outline-offset: 2px;
        }}
        [data-testid="stWidgetLabel"] p, [data-testid="stCaptionContainer"] p,
        [data-testid="stExpander"] summary p {{
            color: var(--text-subtitle) !important;
            opacity: 1;
        }}
        input::placeholder {{
            color: var(--text-subtitle) !important;
            opacity: 1;
        }}

        /* 标签页优化 */
        .stTabs [data-baseweb="tab-list"] {{
            background-color: var(--tab-bg) !important;
            padding: 0.5rem 1rem;
            border-radius: 12px 12px 0 0;
            border-bottom: 1px solid var(--border-card);
            gap: 20px;
        }}
        .stTabs [data-baseweb="tab"] {{
            color: var(--text-subtitle) !important;
            font-weight: 600;
            font-size: 0.95rem;
            padding-bottom: 10px;
        }}
        .stTabs [aria-selected="true"] {{
            color: var(--primary-accent) !important;
        }}
        .stTabs [data-baseweb="tab-highlight"] {{
            background-color: var(--primary-accent) !important;
            height: 3px;
            border-radius: 3px 3px 0 0;
        }}

        /* 输入框和 SelectBox */
        div[data-baseweb="select"] > div,
        div[data-baseweb="input"] > div,
        div[data-baseweb="base-input"] > div {{
            background-color: var(--input-bg) !important;
            border-radius: 8px !important;
            border: 1px solid var(--input-border) !important;
            color: var(--input-text) !important;
        }}
        div[data-baseweb="select"] span,
        div[data-baseweb="select"] div,
        div[data-baseweb="input"] input {{
            color: var(--input-text) !important;
        }}

        /* 文件上传区域美化 */
        [data-testid="stFileUploader"] section {{
            background-color: var(--uploader-bg) !important;
            border: 1.5px dashed var(--border-card) !important;
            border-radius: 12px !important;
        }}
        [data-testid="stFileUploader"] section:hover {{
            border-color: var(--primary-accent) !important;
        }}
        [data-testid="stFileUploader"] [data-testid="stFileUploaderDropzoneInstructions"] span,
        [data-testid="stFileUploader"] [data-testid="stFileUploaderDropzoneInstructions"] small {{
            color: var(--text-subtitle) !important;
        }}

        /* 数据表格与编辑器 */
        [data-testid="stDataFrame"], [data-testid="stDataEditor"] {{
            background-color: var(--bg-card) !important;
            border-radius: 12px;
            overflow: hidden;
            border: 1px solid var(--border-card);
        }}

        /* 全局标题与文本色彩确保高对比度 */
        h1, h2, h3, h4, h5, h6 {{
            color: var(--text-title) !important;
        }}
        p, span, label, div[data-testid="stMarkdownContainer"] p {{
            color: var(--text-body);
        }}
    </style>
""", unsafe_allow_html=True)

# ----------------- 本地文件保存弹窗 -----------------
if st.session_state.pop("reopen_language_wizard", False) or show_model_wizard:
    wizard(app_cfg, APP_MODELS_DIR, model_inventory, apply_model_config)

def save_file_locally(content, default_name, ext, is_bytes=False):
    """
    通过 macOS 原生 AppleScript 唤起系统级置顶保存对话框。
    彻底摆脱对外部 Python 运行时与 AppKit/Tkinter 依赖，100% 解决窗口压底与无响应问题。
    """
    clean_ext = ext.lstrip(".")
    full_default = default_name if default_name.endswith(ext) else f"{default_name}{ext}"

    # 1. 严格转义字符：反斜杠和双引号
    escaped_default = full_default.replace('\\', '\\\\').replace('"', '\\"')

    # 2. 标准 AppleScript 脚本：仅对 System Events 设 4 秒探测超时，用户选文件对话框不设超时限制
    osa_code = f'''
    set frontAppName to "Finder"
    try
        with timeout of 4 seconds
            tell application "System Events"
                set frontAppName to name of first process whose frontmost is true
            end tell
        end timeout
    end try
    try
        tell application frontAppName
            activate
            set chosenFile to choose file name with prompt "{ui('选择保存位置')}" default name "{escaped_default}"
            return POSIX path of chosenFile
        end tell
    on error errMsg number errNum
        if errNum is -128 then
            return "CANCELED"
        end if
        return "ERROR:" & errMsg
    end try
    '''

    fallback_osa = f'''
    try
        set f to choose file name with prompt "{ui('选择保存位置')}" default name "{escaped_default}"
        return POSIX path of f
    on error errMsg number errNum
        if errNum is -128 then
            return "CANCELED"
        end if
        return "ERROR:" & errMsg
    end try
    '''

    try:
        res = subprocess.run(["osascript", "-e", osa_code], capture_output=True, text=True, check=False)
        output = res.stdout.strip()
        if output == "CANCELED":
            st.info(ui('已取消保存操作'))
            return False
        elif output.startswith("ERROR:") or res.returncode != 0:
            # 回退至无进程绑定的基础 osascript 方式
            fb_res = subprocess.run(["osascript", "-e", fallback_osa], capture_output=True, text=True, check=False)
            output = fb_res.stdout.strip()
            if output == "CANCELED":
                st.info(ui('已取消保存操作'))
                return False
            elif fb_res.returncode != 0 or not output or output.startswith("ERROR:"):
                st.info(ui('已取消保存或未选择路径'))
                return False

        path = output
        if path:
            if not path.endswith(ext):
                path = f"{path}{ext}"
            mode = "wb" if is_bytes else "w"
            encoding = None if is_bytes else "utf-8"
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            with open(path, mode, encoding=encoding) as f:
                f.write(content)
            st.success(ui('✅ 已成功保存至: {}', path))
            return True
        return False
    except Exception as e:
        # 终极保底：保存至当前用户的 Downloads 目录，遇同名自动递增序号防止覆盖
        try:
            stem, suffix = os.path.splitext(full_default)
            downloads_dir = os.path.expanduser("~/Downloads")
            fallback_path = os.path.join(downloads_dir, full_default)
            counter = 1
            while os.path.exists(fallback_path):
                fallback_path = os.path.join(downloads_dir, f"{stem}_{counter}{suffix}")
                counter += 1
            mode = "wb" if is_bytes else "w"
            encoding = None if is_bytes else "utf-8"
            os.makedirs(os.path.dirname(os.path.abspath(fallback_path)), exist_ok=True)
            with open(fallback_path, mode, encoding=encoding) as f:
                f.write(content)
            st.success(ui('✅ 已备用保存至下载目录: {}', fallback_path))
            return True
        except Exception as fb_err:
            st.error(ui('保存失败: {}', fb_err))
            return False

def track_temp_file(path):
    st.session_state.setdefault("_temp_files", []).append(path)
    return path

# ----------------- 核心音视频处理函数 -----------------
def detect_media_streams(media_path):
    """检测素材是否包含视频流与音频流。"""
    ext = Path(media_path).suffix.lower()
    audio_only_exts = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".wma"}
    if ext in audio_only_exts:
        return {"has_video": False, "has_audio": True}
    
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_type",
        "-of", "default=noprint_wrappers=1:nokey=1",
        media_path
    ]
    try:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        has_video = "video" in result.stdout.lower()
    except Exception:
        has_video = ext in {".mp4", ".mov", ".mkv", ".avi", ".flv", ".webm"}
    return {"has_video": has_video, "has_audio": True}

def extract_audio(input_media_path, output_wav_path, audio_index):
    cmd = ["ffmpeg", "-y", "-i", input_media_path, "-map", f"0:{audio_index}", "-af", "aresample=16000:async=1:first_pts=0", "-ac", "1", "-ar", "16000", "-vn", output_wav_path]
    result = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "无法提取音轨。")

def generate_preview_audio(wav_path):
    """为前端流式播放生成高压缩比的轻量 MP3 预览音频，极大节省内存与传输带宽。"""
    if not wav_path or not os.path.exists(wav_path):
        return wav_path
    mp3_path = os.path.splitext(wav_path)[0] + "_preview.mp3"
    if os.path.exists(mp3_path) and os.path.getsize(mp3_path) > 0:
        return mp3_path
    cmd = [
        "ffmpeg", "-y", "-i", wav_path,
        "-ac", "1",
        "-ar", "16000",
        "-codec:a", "libmp3lame",
        "-b:a", "48k",
        mp3_path
    ]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        return track_temp_file(mp3_path)
    except Exception:
        return wav_path

def get_streamable_media_url(file_path, mimetype="audio/mp3"):
    """尝试通过 Streamlit 的内部 MediaFileManager 将本地音频注册为流式 HTTP 端点。"""
    if not file_path or not os.path.exists(file_path):
        return ""
    try:
        from streamlit.runtime import exists, get_instance
        if exists():
            return get_instance().media_file_mgr.add(file_path, mimetype, "cutpilot_continuous_player")
    except Exception:
        pass
    return ""

def get_audio_duration(file_path):
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", file_path]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        return float(result.stdout.strip())
    except Exception:
        return 0.0

def frames_to_fcpx_time(frames, fps_val):
    rate_num, rate_den, _ = get_fps_spec(fps_val)
    return f"{frames * rate_den}/{rate_num}s"

# ----------------- 语音转写推理 -----------------
class TransformerASRAdapter:
    """当未安装 qwen_asr 时，使用 transformers AutoProcessor + AutoModel 进行特征提取与解码的兜底适配器"""
    def __init__(self, model, processor, device):
        self.model = model
        self.processor = processor
        self.device = device

    def transcribe(self, audio, language="Chinese"):
        import torch
        wav, sr = audio
        if wav.ndim > 1:
            wav = wav.mean(axis=1)
        
        if hasattr(self.processor, "__call__"):
            inputs = self.processor(wav, sampling_rate=sr, return_tensors="pt")
            inputs = {k: v.to(self.device) for k, v in inputs.items()}
            with torch.no_grad():
                if hasattr(self.model, "generate"):
                    generated_ids = self.model.generate(**inputs, max_new_tokens=256)
                    if hasattr(self.processor, "batch_decode"):
                        transcription = self.processor.batch_decode(generated_ids, skip_special_tokens=True)[0]
                    else:
                        transcription = str(generated_ids)
                else:
                    raise RuntimeError("当前模型不支持 generate 方法")
            return transcription.strip()
        else:
            raise RuntimeError("AutoProcessor 初始化异常，无法提取音频特征")

def load_local_model(model_id, model_directory):
    import torch
    # 优先检测本地已存在的目录，若已就绪直接载入，免联网检查
    found_dir = None
    for res in DOWNLOADABLE_RESOURCES.values():
        if res.get("ms_model_id") == model_id or res.get("hf_model_id") == model_id:
            p, sz = find_local_resource_dir(res, model_directory)
            if p and sz > 0:
                found_dir = p
                break
    
    if found_dir:
        model_dir = found_dir
    else:
        raise RuntimeError("本地模型未就绪，请检查模型目录或重新下载。")

    device = "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")
    
    # 方案 1: 优先尝试官方原生 qwen_asr
    try:
        from qwen_asr import Qwen3ASRModel
        model = Qwen3ASRModel.from_pretrained(
            model_dir,
            dtype=torch.float16 if device in ["cuda", "mps"] else torch.float32,
            device_map=device, local_files_only=True
        )
        return model
    except ImportError:
        pass
    except Exception as e:
        print(f"通过 qwen_asr 加载模型失败 ({e})，尝试使用 transformers 适配层...")

    # 方案 2: 使用 transformers AutoProcessor + AutoModel / AutoModelForCausalLM 适配
    try:
        from transformers import AutoProcessor, AutoModel
        try:
            from transformers import AutoModelForCausalLM
            model = AutoModelForCausalLM.from_pretrained(
                model_dir,
                local_files_only=True, trust_remote_code=False,
                torch_dtype=torch.float16 if device in ["cuda", "mps"] else torch.float32
            ).to(device)
        except Exception:
            model = AutoModel.from_pretrained(
                model_dir,
                local_files_only=True, trust_remote_code=False,
                torch_dtype=torch.float16 if device in ["cuda", "mps"] else torch.float32
            ).to(device)
        
        processor = AutoProcessor.from_pretrained(model_dir, local_files_only=True, trust_remote_code=False)
        return TransformerASRAdapter(model, processor, device)
    except Exception as exc:
        raise RuntimeError(
            f"加载语音识别引擎失败！\n"
            f"建议在终端执行安装推荐依赖包：\n"
            f"  pip install qwen-asr soundfile\n"
            f"详细错误: {exc}"
        ) from exc

def check_alignment_source(media):
    source = Path(media["path"])
    info = source.stat()
    if info.st_size != media["size"] or info.st_mtime_ns != media["mtime_ns"]:
        raise ValueError("原片已更改，请重新打开项目并核对原片。")
    return source


def release_model_memory():
    torch = sys.modules.get("torch")
    if torch is None:
        return
    if torch.backends.mps.is_available():
        torch.mps.empty_cache()
    elif torch.cuda.is_available():
        torch.cuda.empty_cache()


def detect_silence_intervals(wav_path, min_silence_dur=0.25, noise_thresh_db=-30, strict=False, audio_index=None):
    """
    基于 FFmpeg 原生 silencedetect 高性能无依赖提取音频停顿/静音区间。
    在 M 系列芯片上以 500x-1000x 实时倍速极速完成分析。
    """
    cmd = [
        "ffmpeg", "-v", "info",
        "-nostdin", "-i", wav_path,
        "-map", f"0:{audio_index}" if audio_index is not None else "0:a:0", "-vn", "-af", f"silencedetect=noise={noise_thresh_db}dB:d={min_silence_dur}",
        "-f", "null", "-"
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, check=False)
        if res.returncode and strict:
            raise RuntimeError("无法读取原片音轨。")
        output = res.stderr or ""
        starts = re.findall(r"silence_start:\s*(-?\d+(?:\.\d+)?)", output)
        ends = re.findall(r"silence_end:\s*(-?\d+(?:\.\d+)?)", output)
        intervals = []
        for s, e in zip(starts, ends):
            intervals.append((max(0.0, float(s)), float(e)))
        return intervals
    except Exception:
        if strict:
            raise
        return []

def run_base_transcribe(model: SpeechEngine, wav_path, total_dur, language):
    # 1. 采用 VAD 预分析语音呼吸停顿与静音节点
    silence_intervals = detect_silence_intervals(wav_path)
    chunks = compute_vad_chunks(total_dur, silence_intervals, min_chunk=10.0, target_chunk=15.0, max_chunk=22.0)
    
    total_steps = max(1, len(chunks))
    raw_segments = []
    prog = st.progress(0.0)
    
    for step, (chunk_start, chunk_end) in enumerate(chunks):
        dur = chunk_end - chunk_start
        with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tmp_c:
            c_path = tmp_c.name
        cmd = ["ffmpeg", "-y", "-ss", str(chunk_start), "-i", wav_path, "-t", str(dur), "-c", "copy", c_path]
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            text = model.transcribe(c_path, language)
        except Exception as exc:
            raise RuntimeError(f"{chunk_start:.2f}s–{chunk_end:.2f}s 的转写失败：{exc}") from exc
        finally:
            if os.path.exists(c_path):
                os.remove(c_path)
            
        text = text.strip()
        if text:
            raw_segments.append({
                "保留": True,
                "开始(s)": chunk_start,
                "结束(s)": chunk_end,
                "标签": "#普通",
                "台词内容": text
            })
        prog.progress(min(1.0, (step + 1) / total_steps))
    prog.empty()
    return raw_segments

# ----------------- 阿里百炼与火山引擎云端语音引擎 -----------------
def transcribe_dashscope(api_key, wav_path, total_dur, model="paraformer-v2"):
    import requests
    import time
    if not api_key or not api_key.strip():
        raise ValueError("请先在左侧边栏填写有效的阿里百炼 API Key！")
    
    api_key = api_key.strip()
    headers_auth = {"Authorization": f"Bearer {api_key}"}
    
    # 步骤 1: 准备上传音频（超大音频智能压缩为轻量 16k mono MP3 极大加速网络上传并避免超时）
    upload_file_path = wav_path
    temp_mp3 = None
    upload_mime = "audio/wav"
    if os.path.exists(wav_path) and os.path.getsize(wav_path) > 30 * 1024 * 1024:
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as tmp_f:
                temp_mp3 = tmp_f.name
            subprocess.run([
                "ffmpeg", "-y", "-i", wav_path,
                "-ar", "16000", "-ac", "1", "-b:a", "64k",
                temp_mp3
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            upload_file_path = temp_mp3
            upload_mime = "audio/mp3"
        except Exception:
            upload_file_path = wav_path
            upload_mime = "audio/wav"

    try:
        upload_url = "https://dashscope.aliyuncs.com/api/v1/files"
        filename = os.path.basename(upload_file_path)
        with open(upload_file_path, "rb") as f:
            files = {"file": (filename, f, upload_mime)}
            data = {"purpose": "inference"}
            res = requests.post(upload_url, headers=headers_auth, files=files, data=data, timeout=180)
        if res.status_code != 200:
            err_msg = res.text
            try:
                err_msg = res.json().get("message", res.text)
            except Exception:
                pass
            raise RuntimeError(f"百炼音频上传失败 (HTTP {res.status_code}): {err_msg}")
            
        upload_res = res.json()
        file_id = upload_res.get("output", {}).get("uploaded_files", [{}])[0].get("file_id")
        if not file_id:
            raise RuntimeError(f"解析百炼上传凭证失败: {upload_res}")
            
        file_info_url = f"https://dashscope.aliyuncs.com/api/v1/files/{file_id}"
        res_info = requests.get(file_info_url, headers=headers_auth, timeout=60)
        if res_info.status_code != 200:
            raise RuntimeError(f"获取百炼文件详情失败: {res_info.text}")
        audio_url = res_info.json().get("output", {}).get("url")
        if not audio_url:
            raise RuntimeError(f"未能获取音频访问地址: {res_info.text}")
            
        # 步骤 2: 提交异步转写任务
        asr_submit_url = "https://dashscope.aliyuncs.com/api/v1/services/audio/asr/transcription"
        payload = {
            "model": model,
            "input": {"file_urls": [audio_url]},
            "parameters": {"enable_words": True, "enable_itn": True}
        }
        submit_res = requests.post(asr_submit_url, headers={**headers_auth, "Content-Type": "application/json"}, json=payload, timeout=60)
        if submit_res.status_code != 200:
            raise RuntimeError(f"提交百炼语音转写任务失败: {submit_res.text}")
        task_id = submit_res.json().get("output", {}).get("task_id")
        if not task_id:
            raise RuntimeError(f"未能获取转写任务 ID: {submit_res.json()}")
            
        # 步骤 3: 轮询结果
        query_url = f"https://dashscope.aliyuncs.com/api/v1/tasks/{task_id}"
        max_wait = 360
        start_t = time.time()
        raw_segments = []
        
        status_placeholder = st.empty()
        while time.time() - start_t < max_wait:
            try:
                poll_res = requests.get(query_url, headers=headers_auth, timeout=30)
            except Exception:
                time.sleep(2)
                continue

            if poll_res.status_code == 200:
                poll_json = poll_res.json()
                status = poll_json.get("output", {}).get("task_status")
                status_placeholder.info(ui('⏳ 阿里百炼转写处理中 (状态: {}, 已耗时 {}s)...', status, int(time.time() - start_t)))
                if status == "SUCCEEDED":
                    status_placeholder.empty()
                    results = poll_json.get("output", {}).get("results", [])
                    if results and "transcription_url" in results[0]:
                        trans_url = results[0]["transcription_url"]
                        content_res = requests.get(trans_url, timeout=60)
                        detail_data = content_res.json()
                        for tr in detail_data.get("transcripts", []):
                            sentences = tr.get("sentences", [])
                            if sentences:
                                for s in sentences:
                                    text = s.get("text", "").strip()
                                    if text:
                                        raw_segments.append({
                                            "保留": True,
                                            "开始(s)": round(s.get("begin_time", 0) / 1000.0, 2),
                                            "结束(s)": round(s.get("end_time", 0) / 1000.0, 2),
                                            "标签": "#普通",
                                            "台词内容": text
                                        })
                            elif tr.get("text"):
                                raw_segments.append({
                                    "保留": True,
                                    "开始(s)": 0.0,
                                    "结束(s)": round(total_dur, 2),
                                    "标签": "#普通",
                                    "台词内容": tr.get("text").strip()
                                })
                    break
                elif status in ["FAILED", "CANCELED"]:
                    status_placeholder.empty()
                    code = poll_json.get("output", {}).get("code", "")
                    msg = poll_json.get("output", {}).get("message", "任务转写失败")
                    raise RuntimeError(f"百炼转写失败 ({code}): {msg}")
            time.sleep(2)
            
        status_placeholder.empty()
        if not raw_segments:
            if time.time() - start_t >= max_wait:
                raise TimeoutError("阿里百炼语音识别超时（已等待 6 分钟），请重试或检查音频文件。")
        return raw_segments
    finally:
        if temp_mp3 and os.path.exists(temp_mp3):
            try:
                os.remove(temp_mp3)
            except OSError:
                pass

def transcribe_volcengine(api_key, app_id, resource_id, wav_path, total_dur):
    import requests
    import uuid
    import base64
    if not api_key or not api_key.strip():
        raise ValueError("请先在左侧边栏填写有效的火山引擎 API Key / Access Token！")
        
    api_key = api_key.strip()
    resource_id = (resource_id or "volc.bigasr.auc_turbo").strip()
    flash_url = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash"
    
    chunk_len = 50.0
    curr = 0.0
    raw_segments = []
    total_steps = max(1, int((total_dur + chunk_len - 1) // chunk_len))
    prog = st.progress(0.0, text=ui('正在通过火山引擎豆包大模型识别...'))
    step = 0
    
    while curr < total_dur:
        dur = min(chunk_len, total_dur - curr)
        with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tmp_c:
            c_path = tmp_c.name
            
        cmd = ["ffmpeg", "-y", "-ss", str(curr), "-i", wav_path, "-t", str(dur), "-c", "copy", c_path]
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            with open(c_path, "rb") as f:
                b64_data = base64.b64encode(f.read()).decode("utf-8")
                
            headers = {
                "X-Api-Key": api_key,
                "X-Api-Resource-Id": resource_id,
                "X-Api-Request-Id": str(uuid.uuid4()),
                "X-Api-Sequence": "-1",
                "Content-Type": "application/json"
            }
            if app_id and app_id.strip():
                headers["X-Api-App-Key"] = app_id.strip()
            if not api_key.startswith("volc_") and len(api_key) > 20:
                headers["Authorization"] = f"Bearer; {api_key}"
                
            payload = {
                "user": {"uid": f"cutpilot_{uuid.uuid4().hex[:8]}"},
                "audio": {"format": "wav", "data": b64_data},
                "request": {
                    "model_name": "bigmodel",
                    "enable_itn": True,
                    "enable_punc": True,
                    "show_utterances": True
                }
            }
            res = requests.post(flash_url, headers=headers, json=payload, timeout=60)
            status_code_header = res.headers.get("X-Api-Status-Code")
            if status_code_header and status_code_header != "20000000":
                msg = res.headers.get("X-Api-Message", res.text)
                raise RuntimeError(f"火山引擎返回异常 ({status_code_header}): {msg}")
                
            res_json = res.json()
            result = res_json.get("result", {})
            utterances = result.get("utterances", [])
            if utterances:
                for u in utterances:
                    txt = u.get("text", "").strip()
                    if txt:
                        s_sec = round(curr + (u.get("start_time", 0) / 1000.0), 2)
                        e_sec = round(curr + (u.get("end_time", dur * 1000) / 1000.0), 2)
                        raw_segments.append({
                            "保留": True,
                            "开始(s)": s_sec,
                            "结束(s)": e_sec,
                            "标签": "#普通",
                            "台词内容": txt
                        })
            else:
                chunk_txt = result.get("text", "").strip()
                if chunk_txt:
                    raw_segments.append({
                        "保留": True,
                        "开始(s)": round(curr, 2),
                        "结束(s)": round(curr + dur, 2),
                        "标签": "#普通",
                        "台词内容": chunk_txt
                    })
        finally:
            if os.path.exists(c_path):
                os.remove(c_path)
                
        curr += dur
        step += 1
        prog.progress(min(1.0, step / total_steps), text=ui('火山引擎识别进度: {}/{}', step, total_steps))
        
    prog.empty()
    return raw_segments

# ----------------- 100% 逐字无损规整算法 -----------------
def lossless_resegment_to_target(df, max_chars=14):
    char_stream = []
    for _, row in df.iterrows():
        text = str(row.get("台词内容", ""))
        s = float(row.get("开始(s)", 0.0))
        e = float(row.get("结束(s)", 0.0))
        tag = row.get("标签", "#普通")
        keep = row.get("保留", True)
        
        if not text:
            continue
            
        dur = max(0.05, e - s)
        n = len(text)
        char_dur = dur / n
        
        for idx, ch in enumerate(text):
            ch_s = s + idx * char_dur
            ch_e = ch_s + char_dur
            char_stream.append({
                "char": ch,
                "s": ch_s,
                "e": ch_e,
                "tag": tag,
                "keep": keep
            })
            
    if not char_stream:
        return df

    new_rows = []
    i = 0
    total_len = len(char_stream)
    
    while i < total_len:
        window_end = min(total_len, i + max_chars)
        window_chars = [char_stream[k]["char"] for k in range(i, window_end)]
        
        split_at = len(window_chars)
        # 不跨越已有的保留状态或标签边界，避免重排后改变剪辑决策。
        first = char_stream[i]
        for local_idx, item in enumerate(char_stream[i + 1:window_end], start=1):
            if item["tag"] != first["tag"] or item["keep"] != first["keep"]:
                split_at = local_idx
                break
        if window_end < total_len:
            # 1. 优先在常见标点符号处断开
            punct_found = False
            for idx_back in range(split_at - 1, max(3, split_at - 6), -1):
                if window_chars[idx_back] in ["，", ",", "。", "！", "？", "；", ";", "、", " ", "…"]:
                    split_at = idx_back + 1
                    punct_found = True
                    break
            # 2. 词边界保护：避免在英文字词、数字或复合连词中间强行切断
            if not punct_found and split_at > 4 and (i + split_at < total_len):
                prev_c = char_stream[i + split_at - 1]["char"]
                next_c = char_stream[i + split_at]["char"]
                if prev_c.isalnum() and next_c.isalnum():
                    for idx_back in range(split_at - 1, max(3, split_at - 6), -1):
                        if not char_stream[i + idx_back]["char"].isalnum():
                            split_at = idx_back + 1
                            break
                    
        line_chars = char_stream[i : i + split_at]
        line_text = "".join([c["char"] for c in line_chars])
        line_s = round(line_chars[0]["s"], 2)
        line_e = round(line_chars[-1]["e"], 2)
        line_tag = line_chars[0]["tag"]
        line_keep = line_chars[0]["keep"]
        
        if line_text:
            new_rows.append({
                "保留": line_keep,
                "开始(s)": line_s,
                "结束(s)": line_e,
                "标签": line_tag,
                "台词内容": line_text
            })
        i += split_at
        
    res_df = pd.DataFrame(new_rows)
    # SubFix 风格文本守恒断言：确保重排规整前后字符绝对 0 丢失
    orig_text = strip_punctuation_and_spaces("".join(str(r) for r in df["台词内容"]))
    new_text = strip_punctuation_and_spaces("".join(str(r) for r in res_df["台词内容"]))
    if orig_text != new_text:
        return df
    return res_df

# ----------------- AI 语义断句与时码再校准算法 -----------------
def local_semantic_realign(df, max_chars=14, max_gap=1.2, merge=True):
    raw_list = []
    for _, row in df.iterrows():
        raw_list.append({
            "start": float(row.get("开始(s)", 0.0)),
            "end": float(row.get("结束(s)", 0.0)),
            "tag": str(row.get("标签", "#普通")),
            "text": str(row.get("台词内容", "")).strip(),
            "keep": bool(row.get("保留", True))
        })
    if not raw_list:
        return df

    dangling_ends = ("的", "地", "得", "和", "跟", "与", "同", "及", "而", "因为", "所以", "如果", "虽然", 
                     "主要", "把", "被", "在", "向", "往", "关于", "对于", "这个", "那个", "一种", "一个", "就是", "还有", "当时")
    dangling_starts = ("的", "地", "得", "了", "着", "过", "呢", "吧", "啊", "呀", "吗", "嘛", "啦", "等等", "来说", "而言", "去", "做")

    merged = []
    i = 0
    while i < len(raw_list):
        cur = dict(raw_list[i])
        while merge and i + 1 < len(raw_list):
            next_seg = raw_list[i + 1]
            gap = next_seg["start"] - cur["end"]
            combined_len = len(cur["text"]) + len(next_seg["text"])

            should_merge = False
            if gap <= max_gap * 1.5 and (any(cur["text"].endswith(w) for w in dangling_ends) or any(next_seg["text"].startswith(w) for w in dangling_starts)):
                should_merge = True
            elif gap <= max_gap and (len(cur["text"]) <= 4 or len(next_seg["text"]) <= 4) and combined_len <= max_chars + 4:
                should_merge = True
            elif gap <= 0.35 and combined_len <= max_chars:
                should_merge = True

            if should_merge:
                # 保留/剔除和标签属于人工编辑决策，不能在语义合并时悄悄吞掉。
                if next_seg["keep"] != cur["keep"] or next_seg["tag"] != cur["tag"]:
                    should_merge = False

            if should_merge and next_seg["end"] >= cur["end"]:
                left, right = cur["text"], next_seg["text"]
                ascii_boundary = re.search(r"[a-zA-Z0-9]$", left) and re.match(r"[a-zA-Z0-9]", right)
                cur["text"] = left + (" " if ascii_boundary else "") + right
                cur["end"] = next_seg["end"]
                i += 1
            else:
                break
        merged.append(cur)
        i += 1

    final_rows = []
    for item in merged:
        text = item["text"].strip()
        start = item["start"]
        end = item["end"]
        tag = item["tag"]
        keep = item["keep"]

        if len(text) <= max_chars:
            final_rows.append({
                "保留": keep,
                "开始(s)": start,
                "结束(s)": end,
                "标签": tag,
                "台词内容": text
            })
            continue

        pieces = []
        rem = text
        while len(rem) > max_chars:
            window = rem[:max_chars + 2]
            found = False
            for sep in ["，", ",", " ", "、", "；", ";", "！", "？", "：", "。"]:
                pos = window.rfind(sep)
                if pos >= 4:
                    cut_idx = pos if sep == " " else pos + 1
                    pieces.append(rem[:cut_idx].strip())
                    rem = rem[pos+1:].strip()
                    found = True
                    break
            if not found:
                for sep in ["的", "了", "在", "是", "把"]:
                    pos = window.rfind(sep)
                    if 4 <= pos <= max_chars:
                        pieces.append(rem[:pos+1].strip())
                        rem = rem[pos+1:].strip()
                        found = True
                        break
            if not found:
                pieces.append(rem[:max_chars].strip())
                rem = rem[max_chars:].strip()
        if rem:
            pieces.append(rem.strip())

        if len(pieces) > 1 and len(pieces[-1]) <= 3:
            combined_p = pieces[-2] + pieces[-1]
            if len(combined_p) <= max_chars:
                pieces = pieces[:-2] + [combined_p]
            else:
                mid = len(combined_p) // 2
                pieces[-2] = combined_p[:mid]
                pieces[-1] = combined_p[mid:]

        ranges = weighted_time_ranges(start, end, [len(piece) for piece in pieces])
        for piece, (piece_start, piece_end) in zip(pieces, ranges):
            final_rows.append({
                "保留": keep,
                "开始(s)": piece_start,
                "结束(s)": piece_end,
                "标签": tag,
                "台词内容": piece
            })

    return pd.DataFrame(final_rows)

def strip_punctuation_and_spaces(text):
    """去除中英文标点符号与空白字符，仅保留核心文本用于内容一致性比对。"""
    return re.sub(r"[\s\.,\/#!$%\^&\*;:{}=\-_`~()\"'，。！？、“”‘’：；（）《》、\n\r\t]+", "", str(text))

def split_oversized_segment(text, start, end, tag, max_chars):
    """当 LLM 返回单句超过 max_chars 时，自动在标点、连接词或字数中间做平滑二次切分，平分时码，避免硬报错阻断。"""
    if len(text) <= max_chars:
        return [{"start": start, "end": end, "tag": tag, "text": text}]

    pieces = []
    rem = text
    while len(rem) > max_chars:
        window = rem[:max_chars + 2]
        found = False
        for sep in ["，", ",", " ", "、", "；", ";", "！", "？", "：", "。"]:
            pos = window.rfind(sep)
            if pos >= 3:
                pieces.append(rem[:pos+1].strip())
                rem = rem[pos+1:].strip()
                found = True
                break
        if not found:
            for sep in ["或者", "通过", "但是", "因为", "所以", "如果", "虽然", "以及", "的", "了", "在", "是", "把"]:
                pos = window.rfind(sep)
                if 3 <= pos <= max_chars:
                    cut_pos = pos + len(sep)
                    pieces.append(rem[:cut_pos].strip())
                    rem = rem[cut_pos:].strip()
                    found = True
                    break
        if not found:
            pieces.append(rem[:max_chars].strip())
            rem = rem[max_chars:].strip()
    if rem:
        pieces.append(rem.strip())

    if len(pieces) > 1 and len(pieces[-1]) <= 2:
        combined = pieces[-2] + pieces[-1]
        if len(combined) <= max_chars:
            pieces = pieces[:-2] + [combined]
        else:
            mid = len(combined) // 2
            pieces[-2] = combined[:mid]
            pieces[-1] = combined[mid:]

    ranges = weighted_time_ranges(start, end, [len(piece) for piece in pieces])
    return [{"start": piece_start, "end": piece_end, "tag": tag, "text": piece}
            for piece, (piece_start, piece_end) in zip(pieces, ranges)]


def repair_and_extract_json(text):
    """鲁棒的 JSON 解析器，自动处理 Markdown 标记、未闭合尾部、缺失括号及断片提取。"""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.MULTILINE).strip()
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return data
    except Exception:
        pass
    
    # 尝试寻找最后一个完整的 '}' 并补齐 ']'
    last_brace = text.rfind("}")
    if last_brace != -1:
        truncated = text[:last_brace + 1].strip()
        first_bracket = truncated.find("[")
        if first_bracket != -1:
            candidate = truncated[first_bracket:] + "]"
            try:
                data = json.loads(candidate)
                if isinstance(data, list):
                    return data
            except Exception:
                pass
    
    # 正则独立提取闭合的单个 JSON 对象
    items = []
    for match in re.finditer(r'\{[^{}]*\}', text, flags=re.DOTALL):
        try:
            obj = json.loads(match.group(0))
            if isinstance(obj, dict):
                items.append(obj)
        except Exception:
            pass
    if items:
        return items
    raise ValueError(f"无法解析云端返回的 JSON 数据 (字符长度: {len(text)})")

def validate_llm_realign(items, source_text, max_chars, media_duration):
    if not isinstance(items, list) or not items:
        raise ValueError("云端返回不是非空的 JSON 数组")

    allowed_tags = {"#金句", "#核心观点", "#需B-Roll", "#废话冗余", "#普通", "#引言", "#争议点"}
    validated = []
    previous_start = -1.0
    reconstructed_text = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        text = str(item.get("t", item.get("text", ""))).strip()
        if not text:
            continue
        start = float(item.get("s", item.get("start", -1)))
        end = float(item.get("e", item.get("end", -1)))
        tag = str(item.get("tag", "#普通"))
        if tag not in allowed_tags:
            tag = "#普通"
        if not all(math.isfinite(value) for value in (start, end)) or start < 0 or end <= start:
            continue
        if end > media_duration or start < previous_start:
            raise ValueError("云端返回的时码越界或顺序无效")
        previous_start = start
        reconstructed_text.append(text)

        # 若单句偶发超出 max_chars，由兜底算法平滑自动二次切分，绝不崩溃中断
        sub_segs = split_oversized_segment(text, start, end, tag, max_chars)
        validated.extend(sub_segs)

    # 字符一致性比对：剥离标点与空格后计算序列相似度，允许微小格式/虚词容差
    clean_reconstructed = strip_punctuation_and_spaces("".join(reconstructed_text))
    clean_source = strip_punctuation_and_spaces(source_text)

    if clean_reconstructed != clean_source:
        similarity = difflib.SequenceMatcher(None, clean_source, clean_reconstructed).ratio() if clean_source else 1.0
        if similarity < 0.85:
            raise ValueError(
                f"云端审校结果偏离原始台词过大（文本相似度仅为 {similarity * 100:.1f}%，低于 85% 阈值）。"
            )
    return validated

def llm_deep_realign(api_key, df, max_chars=14, batch_size=25):
    """吸收 SubFix 分批调度与发音守恒锁设计，将长音频字幕分批处理并容灾保底，彻底避免单次 token 溢出截断。"""
    from openai import OpenAI
    client = OpenAI(
        api_key=api_key,
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1", timeout=20, max_retries=1
    )

    if df.empty:
        return df

    total_rows = len(df)
    batches = []
    start_row = 0
    while start_row < total_rows:
        first = df.iloc[start_row]
        end_row = start_row + 1
        while end_row < min(total_rows, start_row + batch_size):
            row = df.iloc[end_row]
            if row["保留"] != first["保留"] or row["标签"] != first["标签"]:
                break
            end_row += 1
        batches.append(df.iloc[start_row:end_row])
        start_row = end_row
    total_batches = len(batches)
    all_reconstructed_items = []

    progress_bar = None
    try:
        progress_bar = st.progress(0.0, text=ui('正在启动云端智能审校 (共 {} 句, {} 批)...', total_rows, total_batches))
    except Exception:
        pass

    for b_idx, batch_df in enumerate(batches):

        batch_start_s = float(batch_df.iloc[0]["开始(s)"])
        batch_end_s = float(batch_df.iloc[-1]["结束(s)"])
        batch_source_text = "".join(str(r["台词内容"]) for _, r in batch_df.iterrows())

        if progress_bar:
            progress_bar.progress(
                b_idx / total_batches,
                text=ui('AI 智能审校中 (第 {}/{} 批: {}s - {}s)...', b_idx + 1, total_batches, f'{batch_start_s:.1f}', f'{batch_end_s:.1f}')
            )

        raw_payload = []
        for _, r in batch_df.iterrows():
            raw_payload.append({
                "s": float(r["开始(s)"]),
                "e": float(r["结束(s)"]),
                "t": str(r["台词内容"])
            })

        prompt = f"""你是一名资深影视纪录片剪辑师。以下是当前对白切片（时码区间: {batch_start_s:.2f}s - {batch_end_s:.2f}s）。
任务与铁律：
1. 【发音守恒锁】ASR 只会声学听错，绝对不会自己近义词替换！严禁润色或擅自更换用词（例如严禁将'然后'改成'接着'），严禁加字减字。如果原文是口语，保留口语；仅在发音相近的同音别字处修正；
2. 梳理中文自然口语，将破碎断句重新黏合成通顺句子；
3. 对超过 {max_chars} 字的句子在自然语意处合理断句；每句不得超过 {max_chars} 字；
4. 合理计算起止时码（s为开始秒，e为结束秒），保证时码在 [{batch_start_s:.2f}, {batch_end_s:.2f}] 内严格单调递增；
5. 只返回每段的 t、s 和 e 字段；
6. 严格只输出纯 JSON 数组，严禁包含任何解释或 Markdown 格式代码块！

数据：
{json.dumps(raw_payload, ensure_ascii=False)}
"""
        use_fallback = False
        batch_items = []
        try:
            resp = client.chat.completions.create(
                model="qwen-turbo",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.1,
                max_tokens=4096
            )
            raw_reply = resp.choices[0].message.content or ""
            batch_items = repair_and_extract_json(raw_reply)
        except Exception as err:
            try:
                st.warning(ui('第 {} 批云端响应异常（{}），已自动切换为本地启发式无损算法保底。', b_idx + 1, str(err)))
            except Exception:
                pass
            use_fallback = True

        if not use_fallback and all(isinstance(item, dict) for item in batch_items):
            reconstructed_txt = "".join(str(it.get("t", it.get("text", ""))) for it in batch_items)
            clean_rec = strip_punctuation_and_spaces(reconstructed_txt)
            clean_src = strip_punctuation_and_spaces(batch_source_text)
            sim = difflib.SequenceMatcher(None, clean_src, clean_rec).ratio() if clean_src else 1.0
            if sim < 0.85:
                try:
                    st.warning(ui('第 {} 批云端文本相似度偏低 ({}%)，为防止文字失真已自动采用本地启发式保底。', b_idx + 1, f'{sim * 100:.1f}'))
                except Exception:
                    pass
                use_fallback = True

        if use_fallback:
            fallback_df = local_semantic_realign(batch_df, max_chars)
            for _, r in fallback_df.iterrows():
                all_reconstructed_items.append({
                    "start": float(r["开始(s)"]),
                    "end": float(r["结束(s)"]),
                    "tag": str(r.get("标签", "#普通")),
                    "text": str(r["台词内容"]),
                    "keep": bool(r.get("保留", True))
                })
        else:
            try:
                validated_batch = validate_llm_realign(batch_items, batch_source_text, max_chars, batch_end_s)
                first = batch_df.iloc[0]
                if any(item["start"] < batch_start_s or item["end"] > batch_end_s
                       or item["start"] >= item["end"] for item in validated_batch):
                    raise ValueError("断句结果超出原台词的时码范围")
                all_reconstructed_items.extend(
                    dict(item, keep=bool(first["保留"]), tag=str(first["标签"])) for item in validated_batch
                )
            except Exception as val_err:
                try:
                    st.warning(ui('第 {} 批云端文本守恒校验未通过 ({})，自动采用本地启发式无损保底。', b_idx + 1, val_err))
                except Exception:
                    pass
                fallback_df = local_semantic_realign(batch_df, max_chars)
                for _, r in fallback_df.iterrows():
                    all_reconstructed_items.append({
                        "start": float(r["开始(s)"]),
                        "end": float(r["结束(s)"]),
                        "tag": str(r.get("标签", "#普通")),
                        "text": str(r["台词内容"]),
                        "keep": bool(r.get("保留", True))
                    })

    if progress_bar:
        progress_bar.progress(1.0, text=ui('字幕断句和时间调整完成。'))
        time.sleep(0.3)
        progress_bar.empty()

    reconstructed = []
    for it in all_reconstructed_items:
        keep_status = it.get("keep")
        if keep_status is None:
            keep_status = (it["tag"] != "#废话冗余")
        reconstructed.append({
            "保留": bool(keep_status),
            "开始(s)": it["start"],
            "结束(s)": it["end"],
            "标签": it["tag"],
            "台词内容": it["text"]
        })
    return pd.DataFrame(reconstructed)

# ----------------- 剪辑软件工程导出 -----------------
def generate_fcpxml(df, media_path, fps_val, has_video, media, layout):
    import xml.etree.ElementTree as xml

    def time(frames):
        return frames_to_fcpx_time(frames, fps_val)

    def element(parent, tag, **attributes):
        return xml.SubElement(parent, tag, {k: str(v) for k, v in attributes.items()})

    numerator, denominator, _ = get_fps_spec(fps_val)
    root = xml.Element("fcpxml", version="1.10")
    resources = element(root, "resources")
    element(resources, "format", id="r_out", width=layout["width"], height=layout["height"],
            frameDuration=time(1))
    element(resources, "format", id="r_src", width=media["width"], height=media["height"],
            frameDuration=frames_to_fcpx_time(1, media["fps"]))
    element(resources, "effect", id="r_title", name="Basic Title",
            uid=".../Titles.localized/Bumper:Opener.localized/Basic Title.localized/Basic Title.moti")
    source_num, source_den, _ = get_fps_spec(media["fps"])
    asset = element(resources, "asset", id="r2", name=Path(media_path).name, start="0s",
                    duration=frames_to_fcpx_time(max(1, math.ceil(media["duration"] * source_num / source_den)), media["fps"]),
                    format="r_src", hasAudio="1", hasVideo=int(has_video))
    element(asset, "media-rep", kind="original-media", src=Path(media_path).resolve().as_uri())
    event = element(element(root, "library"), "event", name="CutPilot")
    project = element(event, "project", name=Path(media_path).stem + " · 粗剪")
    sequence = element(project, "sequence", format="r_out", tcStart="0s", tcFormat="NDF")
    spine = element(sequence, "spine")
    offset = 0
    for i, (row, start, duration, clip_offset) in enumerate(rough_clips(df, fps_val), 1):
        subtitle = str(row["台词内容"])
        name = f'{row["标签"]} {subtitle[:20]}'
        clip = element(spine, "asset-clip", ref="r2", offset=time(clip_offset),
                       name=name, start=time(start), duration=time(duration))
        title = element(clip, "title", ref="r_title", lane=1, offset=time(start), start="0s",
                        duration=time(duration), name=subtitle[:20])
        content = element(title, "text")
        style_id = f"ts_{i}"
        element(content, "text-style", ref=style_id).text = subtitle
        style = element(title, "text-style-def", id=style_id)
        _, stroke, _, _, (_, top, _, bottom) = subtitle_metrics(subtitle, layout)
        element(style, "text-style", font="Heiti SC",
                fontSize=layout["font_size"],
                fontColor="1 1 1 1", strokeColor="0 0 0 1",
                strokeWidth=stroke, alignment="center", **(dict(
                    shadowColor=f"0 0 0 {layout['shadow_opacity'] / 100:.2f}",
                    shadowOffset=f"{layout['shadow_offset']} {-layout['shadow_offset']}"
                ) if layout.get("shadow_opacity") else {}))
        vertical = (0.5 - (top + bottom) / (2 * layout["height"])) * 100
        element(title, "adjust-transform", position=f"0 {vertical:.4f}")
        element(clip, "marker", start=time(start), duration=time(1), value=name)
        offset = clip_offset + duration
    if not offset:
        element(spine, "gap", offset="0s", start="0s", duration=time(1), name="无保留片段")
    sequence.set("duration", time(max(1, offset)))
    xml.indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + xml.tostring(root, encoding="unicode")


def generate_premiere_xml(df, media_path, fps_val, has_video=True):
    rate_num, rate_den, timebase = get_fps_spec(fps_val)
    ntsc = "TRUE" if rate_den != 1 else "FALSE"
    offset_frames = 0
    clip_id_counter = 1
    media_name = escape(os.path.basename(media_path), quote=True)
    media_uri = escape(Path(media_path).resolve().as_uri(), quote=True)

    max_sec = 10.0
    if not df.empty:
        try:
            max_sec = max(float(df["结束(s)"].max()), 10.0)
        except Exception:
            max_sec = 3600.0
    total_asset_frames = max(1, int(round((max_sec + 2.0) * rate_num / rate_den)))

    if has_video:
        video_clip_items = ""
        audio_clip_items = ""
        for _, row in df.iterrows():
            if not row["保留"]:
                continue
            start_sec, end_sec = float(row["开始(s)"]), float(row["结束(s)"])
            dur_frames = max(1, int(round((end_sec - start_sec) * rate_num / rate_den)))
            in_frame = int(round(start_sec * rate_num / rate_den))
            out_frame = in_frame + dur_frames
            raw_tag = str(row.get("标签", "#普通"))
            raw_text = str(row["台词内容"])
            clip_name = escape(f"[{raw_tag}] {raw_text[:12]}", quote=True)
            
            file_ref = '<file id="file-1"/>'
            if clip_id_counter == 1:
                file_ref = f'''<file id="file-1">
                    <name>{media_name}</name>
                    <pathurl>{media_uri}</pathurl>
                    <rate><timebase>{timebase}</timebase><ntsc>{ntsc}</ntsc></rate>
                    <duration>{total_asset_frames}</duration>
                    <media>
                        <video>
                            <samplecharacteristics>
                                <width>1920</width>
                                <height>1080</height>
                                <rate><timebase>{timebase}</timebase><ntsc>{ntsc}</ntsc></rate>
                            </samplecharacteristics>
                        </video>
                        <audio>
                            <samplecharacteristics>
                                <depth>16</depth>
                                <samplerate>48000</samplerate>
                            </samplecharacteristics>
                            <channelcount>2</channelcount>
                        </audio>
                    </media>
                </file>'''

            video_clip_items += f"""
            <clipitem id="clipitem-v{clip_id_counter}">
                <name>{clip_name}</name>
                <duration>{dur_frames}</duration>
                <rate><timebase>{timebase}</timebase><ntsc>{ntsc}</ntsc></rate>
                <start>{offset_frames}</start>
                <end>{offset_frames + dur_frames}</end>
                <in>{in_frame}</in>
                <out>{out_frame}</out>
                {file_ref}
                <sourcetrack><mediatype>video</mediatype><trackindex>1</trackindex></sourcetrack>
            </clipitem>"""

            audio_clip_items += f"""
            <clipitem id="clipitem-a{clip_id_counter}">
                <name>{clip_name}</name>
                <duration>{dur_frames}</duration>
                <rate><timebase>{timebase}</timebase><ntsc>{ntsc}</ntsc></rate>
                <start>{offset_frames}</start>
                <end>{offset_frames + dur_frames}</end>
                <in>{in_frame}</in>
                <out>{out_frame}</out>
                <file id="file-1"/>
                <sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack>
            </clipitem>"""
            offset_frames += dur_frames
            clip_id_counter += 1

        media_block = f"""
      <video>
        <format>
          <samplecharacteristics>
            <width>1920</width>
            <height>1080</height>
            <rate><timebase>{timebase}</timebase><ntsc>{ntsc}</ntsc></rate>
          </samplecharacteristics>
        </format>
        <track>{video_clip_items}
        </track>
      </video>
      <audio>
        <numOutputChannels>2</numOutputChannels>
        <format>
          <samplecharacteristics>
            <depth>16</depth>
            <samplerate>48000</samplerate>
          </samplecharacteristics>
        </format>
        <track>{audio_clip_items}
        </track>
      </audio>"""
    else:
        audio_clip_items = ""
        for _, row in df.iterrows():
            if not row["保留"]:
                continue
            start_sec, end_sec = float(row["开始(s)"]), float(row["结束(s)"])
            dur_frames = max(1, int(round((end_sec - start_sec) * rate_num / rate_den)))
            in_frame = int(round(start_sec * rate_num / rate_den))
            out_frame = in_frame + dur_frames
            raw_tag = str(row.get("标签", "#普通"))
            raw_text = str(row["台词内容"])
            clip_name = escape(f"[{raw_tag}] {raw_text[:12]}", quote=True)
            
            file_ref = '<file id="file-1"/>'
            if clip_id_counter == 1:
                file_ref = f'''<file id="file-1">
                    <name>{media_name}</name>
                    <pathurl>{media_uri}</pathurl>
                    <rate><timebase>{timebase}</timebase><ntsc>{ntsc}</ntsc></rate>
                    <duration>{total_asset_frames}</duration>
                    <media>
                        <audio>
                            <samplecharacteristics>
                                <depth>16</depth>
                                <samplerate>48000</samplerate>
                            </samplecharacteristics>
                            <channelcount>2</channelcount>
                        </audio>
                    </media>
                </file>'''

            audio_clip_items += f"""
            <clipitem id="clipitem-a{clip_id_counter}">
                <name>{clip_name}</name>
                <duration>{dur_frames}</duration>
                <rate><timebase>{timebase}</timebase><ntsc>{ntsc}</ntsc></rate>
                <start>{offset_frames}</start>
                <end>{offset_frames + dur_frames}</end>
                <in>{in_frame}</in>
                <out>{out_frame}</out>
                {file_ref}
                <sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack>
            </clipitem>"""
            offset_frames += dur_frames
            clip_id_counter += 1

        media_block = f"""
      <audio>
        <numOutputChannels>2</numOutputChannels>
        <format>
          <samplecharacteristics>
            <depth>16</depth>
            <samplerate>48000</samplerate>
          </samplecharacteristics>
        </format>
        <track>{audio_clip_items}
        </track>
      </audio>"""

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE xmeml>
<xmeml version="4">
  <sequence id="sequence-1">
    <name>AI_RoughCut_Premiere</name>
    <duration>{offset_frames}</duration>
    <rate><timebase>{timebase}</timebase><ntsc>{ntsc}</ntsc></rate>
    <media>{media_block}
    </media>
  </sequence>
</xmeml>"""

def _apply_yahei_font(run, size_pt=10.5, bold=False, color_rgb=None):
    run.font.name = 'Microsoft YaHei'
    run._element.rPr.rFonts.set(qn('w:eastAsia'), 'Microsoft YaHei')
    run._element.rPr.rFonts.set(qn('w:ascii'), 'Microsoft YaHei')
    run._element.rPr.rFonts.set(qn('w:hAnsi'), 'Microsoft YaHei')
    run.font.size = Pt(size_pt)
    run.bold = bold
    if color_rgb:
        run.font.color.rgb = RGBColor(*color_rgb)

def generate_docx(df, media_name, fps_val):
    doc = Document()
    
    # 全局设置 Normal 样式为微软雅黑
    normal_style = doc.styles['Normal']
    normal_style.font.name = 'Microsoft YaHei'
    normal_style._element.rPr.rFonts.set(qn('w:eastAsia'), 'Microsoft YaHei')
    normal_style._element.rPr.rFonts.set(qn('w:ascii'), 'Microsoft YaHei')
    normal_style._element.rPr.rFonts.set(qn('w:hAnsi'), 'Microsoft YaHei')
    normal_style.font.size = Pt(10.5)

    title_p = doc.add_paragraph()
    title_p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title_p.paragraph_format.space_before = Pt(0)
    title_p.paragraph_format.space_after = Pt(6)
    run_t = title_p.add_run("🎬 场记台词与粗剪索引表")
    _apply_yahei_font(run_t, size_pt=18, bold=True, color_rgb=(37, 99, 235))

    meta_p = doc.add_paragraph()
    meta_p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    meta_p.paragraph_format.space_after = Pt(14)
    kept_df = df[df["保留"]] if ("保留" in df.columns and not df.empty) else df
    run_m = meta_p.add_run(f"素材文件：{media_name}  |  工程帧率：{fps_val} fps  |  有效台词：{len(kept_df)} 句  |  微软雅黑排版")
    _apply_yahei_font(run_m, size_pt=9.5, color_rgb=(100, 116, 139))

    # 表格仅 3 列：时间码、标签、内容（彻底移除剪辑决策）
    table = doc.add_table(rows=1, cols=3)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = 'Table Grid'
    
    hdr_cells = table.rows[0].cells
    hdr_titles = ['时间码', '标签', '内容']
    col_widths = [Inches(1.8), Inches(1.2), Inches(4.2)]
    
    for i, title in enumerate(hdr_titles):
        cell = hdr_cells[i]
        cell.width = col_widths[i]
        p = cell.paragraphs[0]
        p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(4)
        p.paragraph_format.space_after = Pt(4)
        run = p.add_run(title)
        _apply_yahei_font(run, size_pt=10.5, bold=True, color_rgb=(255, 255, 255))
        shading = parse_xml(r'<w:shd {} w:fill="2563EB"/>'.format(nsdecls('w')))
        cell._tc.get_or_add_tcPr().append(shading)

    for _, row in kept_df.iterrows():
        row_cells = table.add_row().cells
        for i in range(3):
            row_cells[i].width = col_widths[i]
            
        start_tc = format_timecode(row["开始(s)"], fps_val)
        end_tc = format_timecode(row["结束(s)"], fps_val)
        
        # 单元格 0: 时间码
        p0 = row_cells[0].paragraphs[0]
        p0.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p0.paragraph_format.space_before = Pt(3)
        p0.paragraph_format.space_after = Pt(3)
        r0 = p0.add_run(f"{start_tc}\n➔ {end_tc}")
        _apply_yahei_font(r0, size_pt=9.5, color_rgb=(71, 85, 105))
        
        # 单元格 1: 标签
        p1 = row_cells[1].paragraphs[0]
        p1.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p1.paragraph_format.space_before = Pt(3)
        p1.paragraph_format.space_after = Pt(3)
        tag_str = str(row.get("标签", "#普通"))
        r1 = p1.add_run(tag_str)
        _apply_yahei_font(r1, size_pt=9.5, bold=True, color_rgb=(37, 99, 235))
        
        # 单元格 2: 内容
        p2 = row_cells[2].paragraphs[0]
        p2.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p2.paragraph_format.space_before = Pt(3)
        p2.paragraph_format.space_after = Pt(3)
        r2 = p2.add_run(str(row["台词内容"]))
        _apply_yahei_font(r2, size_pt=10.0, color_rgb=(30, 41, 59))

    bio = io.BytesIO()
    doc.save(bio)
    return bio.getvalue()

def generate_pure_dialogue_docx(df, media_name, fps_val):
    doc = Document()
    
    # 全局设置 Normal 样式为微软雅黑
    normal_style = doc.styles['Normal']
    normal_style.font.name = 'Microsoft YaHei'
    normal_style._element.rPr.rFonts.set(qn('w:eastAsia'), 'Microsoft YaHei')
    normal_style._element.rPr.rFonts.set(qn('w:ascii'), 'Microsoft YaHei')
    normal_style._element.rPr.rFonts.set(qn('w:hAnsi'), 'Microsoft YaHei')
    normal_style.font.size = Pt(11)

    title_p = doc.add_paragraph()
    title_p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title_p.paragraph_format.space_before = Pt(0)
    title_p.paragraph_format.space_after = Pt(6)
    base_name = os.path.splitext(os.path.basename(media_name))[0] if media_name else "素材"
    run_t = title_p.add_run(f"🎬 {base_name} 纯台词文稿")
    _apply_yahei_font(run_t, size_pt=18, bold=True, color_rgb=(37, 99, 235))

    meta_p = doc.add_paragraph()
    meta_p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    meta_p.paragraph_format.space_after = Pt(16)
    kept_df = df[df["保留"]] if ("保留" in df.columns and not df.empty) else df
    total_lines = len(kept_df)
    run_m = meta_p.add_run(f"素材：{media_name}  |  有效台词：{total_lines} 句  |  工程帧率：{fps_val} fps  |  纯台词无表格排版")
    _apply_yahei_font(run_m, size_pt=9.5, color_rgb=(100, 116, 139))

    # 正文：无任何表格，纯台词剧本文档排版
    for _, row in kept_df.iterrows():
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(3)
        p.paragraph_format.space_after = Pt(5)
        p.paragraph_format.line_spacing = 1.35
        
        start_tc = format_timecode(row["开始(s)"], fps_val)
        tag_str = str(row.get("标签", "")).strip()
        tag_display = f" {tag_str}" if tag_str else ""
        
        # 时码与标签前缀（浅灰精致标识）
        prefix_run = p.add_run(f"[{start_tc}{tag_display}]  ")
        _apply_yahei_font(prefix_run, size_pt=9.5, bold=False, color_rgb=(100, 116, 139))
        
        # 台词正文（微软雅黑、适读字体）
        text_run = p.add_run(str(row["台词内容"]))
        _apply_yahei_font(text_run, size_pt=11, bold=False, color_rgb=(30, 41, 59))

    bio = io.BytesIO()
    doc.save(bio)
    return bio.getvalue()

# ----------------- 界面主逻辑 -----------------
project_name = st.session_state.get("media_name")
st.title(project_name or "CutPilot Pro")
st.caption(("CutPilot Pro " if project_name else "") + "2.2.4 · " + ui("字幕与粗剪"))
with st.expander(ui('原片与项目'), expanded=not bool(project_name)):
    st.caption(ui('选择本地或外接硬盘上的原片，也可以继续已有项目。'))
    col_source, col_projects = st.columns([1, 2])
    with col_projects:
        known_projects = {}
        for saved in sorted(PROJECTS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                saved_record = read_project(saved)
                known_projects[saved] = saved_record["media"]["path"]
            except (OSError, ValueError, KeyError, TypeError):
                continue
        project_selection = st.selectbox(ui('最近项目'), [None, *known_projects],
            format_func=lambda item: known_projects[item] if item else ui("选择已保存的项目"), key="recent_project")
        if project_selection and st.button(ui('打开项目')):
            try:
                record, content = read_project_snapshot(project_selection)
                info = probe_media(record["media"]["path"])
                if any(info[k] != record["media"][k] for k in ("size", "mtime_ns")):
                    raise ValueError("原片已变化，请使用原片或重新转写。")
                set_media(info, record, project_selection, content)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                st.error(ui('无法打开项目。请连接原素材磁盘或重新关联：{}', error))
        if project_selection and st.button(ui('重新关联该项目的原片')):
            try:
                selected = choose_path(prompt=ui("选择原始素材"))
                if selected:
                    record, content = read_project_snapshot(project_selection)
                    info = probe_media(selected)
                    if info["size"] != record["media"]["size"] or abs(info["duration"] - record["media"]["duration"]) > .05:
                        raise ValueError("文件大小或时长与原素材不一致。")
                    set_media(info, record, project_selection, content)
                    persist_working_project()
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                st.error(ui('重新关联失败：{}', error))
    with col_source:
        typed_path = st.text_input(ui('素材路径'), key='media_path_input', placeholder=ui('/Volumes/…/采访.mov'))
        select_source = st.button(ui('从访达选择原片'), type="primary")
        open_path = st.button(ui('打开路径'), disabled=not typed_path.strip())
        if select_source or open_path:
            try:
                selected = choose_path(prompt=ui("选择原始素材")) if select_source else typed_path.strip()
                if selected:
                    info = probe_media(selected)
                    saved = project_path(PROJECTS_DIR, info)
                    record, content = read_project_snapshot(saved) if saved.exists() else (None, None)
                    if record and any(info[k] != record["media"][k] for k in ("size", "mtime_ns")):
                        raise ValueError("同路径原片已变化，请换用另一文件名保留原项目。")
                    set_media(info, record, project_content=content)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                st.error(ui('无法载入原片：{}', error))

    media_info = st.session_state.get("media_info")
    if media_info:
        local_media_path = media_info["path"]
        st.markdown(f"**{Path(local_media_path).name}**")
        st.caption(ui('{} × {} · {} fps · {} 秒', media_info['width'], media_info['height'], f"{media_info['fps']:.3f}", f"{media_info['duration']:.1f}"))
        tracks = media_info["audio_tracks"]
        if len(tracks) > 1:
            choices = [track["index"] for track in tracks]
            labels = {track["index"]: " · ".join(filter(None, [ui("音轨 {}", i), track["title"],
                       track["language"], ui("{} 声道", track["channels"]) if track["channels"] else ""]))
                      for i, track in enumerate(tracks, 1)}
            chosen = st.selectbox(ui('项目音轨'), choices, index=choices.index(media_info["audio_index"]),
                                  format_func=labels.get, key=f"track_{st.session_state['transcript_session']}",
                                  help=ui('用于试听、转写、对齐和视频导出。切换后可继续校对已有字幕。'))
            if chosen != media_info["audio_index"]:
                updated = dict(media_info, audio_index=chosen)
                try:
                    if "cut_data" in st.session_state:
                        st.session_state["project_content"] = save_project(
                            st.session_state["project_file"], updated, st.session_state["cut_data"].to_dict("records"),
                            st.session_state.get("subtitle_settings", {}), expected_content=st.session_state["project_content"])
                except (OSError, ValueError) as error:
                    st.error(ui('音轨切换未生效：{}', error))
                    st.stop()
                media_info = st.session_state["media_info"] = updated
                previous_movie = st.session_state.pop("movie_preview", None)
                if previous_movie:
                    previous_movie.close()
                for key in ("audio_path", "audio_preview_path", "audio_mime", "realign_preview", "interview_notice", "movie_preview_error"):
                    st.session_state.pop(key, None)
                cleanup_session_temp_files()
        if not Path(local_media_path).is_file():
            st.warning(ui('原片不可用，请重新连接磁盘。已有校对结果仍可保存。'))

        active_engine = app_cfg.get("engine_type", "local")
        if active_engine == "dashscope":
            btn_title = ui('🚀 启动阿里百炼语音识别 (云端高速)')
            btn_tip = ui('当前选用【阿里百炼云端引擎】，将自动调用百炼平台语音模型处理')
        elif active_engine == "volcengine":
            btn_title = ui('🚀 启动火山引擎语音识别 (云端高速)')
            btn_tip = ui('当前选用【火山引擎豆包语音】，将自动调用字节跳动语音大模型极速处理')
        else:
            btn_title = ui('🚀 启动本地语音识别引擎 (纯本地)')
            btn_tip = ui('使用 {} 在这台 Mac 上转写。', selected_res['title'])

        col_upload1, col_upload2, col_upload3 = st.columns([1, 2, 1])
        with col_upload2:
            st.write("")
            if active_engine == "local" and not is_sel_ready:
                st.info(ui('请在模型管理中心确认下载 {}，或切换到已有模型。', selected_res['title']))
            else:
                st.caption(btn_tip)
                
            if st.button(btn_title, type="primary", use_container_width=True,
                         disabled=(not Path(local_media_path).is_file() or "cut_data" in st.session_state
                                   or (active_engine == "local" and not is_sel_ready))):
                try:
                    tmp_wav = st.session_state.get("audio_path")
                    if not tmp_wav or not os.path.exists(tmp_wav):
                        with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tmp_wav_file:
                            tmp_wav = track_temp_file(tmp_wav_file.name)
                        with st.spinner(ui('正在提取音频特征...')):
                            extract_audio(local_media_path, tmp_wav, media_info["audio_index"])
                    total_dur = get_audio_duration(tmp_wav)
                    if total_dur <= 0:
                        raise RuntimeError("无法读取音频时长，请确认素材含有可解码的音轨")

                    if active_engine == "dashscope":
                        ds_key = app_cfg.get("dashscope_api_key", "").strip()
                        if not ds_key:
                            st.error(ui('请先在左侧边栏【语音引擎配置】中填入 DashScope API Key！'))
                            st.stop()
                        ds_model = app_cfg.get("dashscope_model", "paraformer-v2")
                        with st.spinner(ui('正在通过阿里百炼 ({}) 进行高精度语音转写...', ds_model)):
                            raw_segments = transcribe_dashscope(ds_key, tmp_wav, total_dur, model=ds_model)
                    elif active_engine == "volcengine":
                        vc_key = app_cfg.get("volc_api_key", "").strip()
                        if not vc_key:
                            st.error(ui('请先在左侧边栏【语音引擎配置】中填入火山引擎 API Key / Access Token！'))
                            st.stop()
                        vc_appid = app_cfg.get("volc_app_id", "").strip()
                        vc_res = app_cfg.get("volc_resource_id", "volc.bigasr.auc_turbo").strip()
                        with st.spinner(ui('正在通过火山引擎豆包语音大模型进行识别...')):
                            raw_segments = transcribe_volcengine(vc_key, vc_appid, vc_res, tmp_wav, total_dur)
                    else:
                        run_key = runtime_model(selected_res_key, memory_pressure(), bool(model_inventory[FAST][0]))
                        if run_key != selected_res_key:
                            st.warning(ui('内存压力偏高，本次任务使用已安装的轻量模型。'))
                        repo = DOWNLOADABLE_RESOURCES[run_key]["hf_model_id"]
                        with st.spinner(ui('正在用 {} 转写音频…', MODELS[run_key])):
                            with speech_stage(lambda: load_local_model(repo, APP_MODELS_DIR), release_model_memory) as model:
                                raw_segments = run_base_transcribe(
                                    model, tmp_wav, min(total_dur, media_info["duration"]),
                                    asr_language(profile.get("language")),
                                )

                    if not raw_segments:
                        raise RuntimeError("未识别到台词；请检查音轨、模型或素材语言")
                    st.session_state["cut_data"] = pd.DataFrame(raw_segments)
                    st.session_state["media_name"] = Path(local_media_path).name
                    st.session_state["media_path"] = local_media_path
                    persist_working_project()
                    st.session_state["audio_path"] = tmp_wav
                    
                    # 生成轻量预览音频（48k单声道 MP3），大幅缩减体积并加速网页播放
                    preview_audio = generate_preview_audio(tmp_wav)
                    st.session_state["audio_preview_path"] = preview_audio
                    preview_mime = "audio/mp3" if preview_audio.endswith(".mp3") else "audio/wav"
                    st.session_state["audio_mime"] = preview_mime

                    st.success(ui('转写完毕！已载入时间码与台词。'))
                except Exception as e:
                    st.error(ui('转写失败: {}', e))

# ----------------- 交互与精修模块 -----------------
if "cut_data" in st.session_state:
    fps = float(st.session_state["media_info"]["fps"])
    
    with st.container(border=True):
        st.markdown(f"<div class='section-title'>{ui('试听与校对')}</div>", unsafe_allow_html=True)

        if not st.session_state.get("audio_preview_path") and Path(st.session_state["media_path"]).is_file():
            if st.button(ui('生成试听音频')):
                try:
                    with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as audio:
                        wav = track_temp_file(audio.name)
                    extract_audio(st.session_state["media_path"], wav, st.session_state["media_info"]["audio_index"])
                    st.session_state["audio_path"] = wav
                    audio_preview = generate_preview_audio(wav)
                    st.session_state["audio_preview_path"] = audio_preview
                    st.session_state["audio_mime"] = "audio/mp3" if audio_preview.endswith(".mp3") else "audio/wav"
                except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                    st.error(ui('生成试听失败：{}', error))
        if profile.get("interview", True):
            with st.expander(ui('采访精剪建议')):
                st.caption(ui('扫描长停顿、口头禅、重说、近似重复回答和金句候选。结果会显示在标签旁，供你试听和确认。'))
                if st.button(ui('扫描采访精剪建议')):
                    dataframe = st.session_state["cut_data"]
                    source = Path(st.session_state["media_path"])
                    pauses = []
                    pause_error = None
                    if source.is_file():
                        try:
                            with st.spinner(ui('正在检查台词和原片音轨…')):
                                pauses = detect_silence_intervals(str(source), 1.2, -32, strict=True, audio_index=st.session_state["media_info"]["audio_index"])
                        except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                            pause_error = ui("未检查音频停顿：{}", error)
                    else:
                        pause_error = ui("原片未连接，本次只检查台词。")
                    if pause_error:
                        st.session_state["interview_notice"] = pause_error
                    else:
                        st.session_state.pop("interview_notice", None)
                    apply_interview_suggestions(dataframe, pauses)
                    refresh_edited_project()
            if profile.get("interview", True) and st.session_state.get("interview_notice"):
                st.warning(st.session_state["interview_notice"])
            if profile.get("interview", True) and SUGGESTIONS_COLUMN in st.session_state["cut_data"]:
                count = int(st.session_state["cut_data"][SUGGESTIONS_COLUMN].fillna("").ne("").sum())
                st.caption(ui('标出了 {} 句。确认金句后，在「编辑全部台词、标签与时码」的标签里选择 #金句。', count))

        frame = st.session_state["cut_data"]
        audio_path = st.session_state.get("audio_preview_path") or st.session_state.get("audio_path")
        audio_mime = st.session_state.get("audio_mime", "audio/mpeg")
        audio_source = get_streamable_media_url(audio_path, audio_mime)
        if not audio_source and audio_path and Path(audio_path).is_file() and Path(audio_path).stat().st_size <= 30 * 1024**2:
            audio_source = f"data:{audio_mime};base64," + base64.b64encode(Path(audio_path).read_bytes()).decode()
        transcript_rows = [
            dict(revision=line_revision(row), text=str(row["台词内容"]), keep=bool(row.get("保留", True)), tag=ui(str(row.get("标签", ""))),
                 suggestion=suggestion_label(str(row.get(SUGGESTIONS_COLUMN) or "")), start=row["开始(s)"], end=row["结束(s)"],
                 tc=format_timecode(row["开始(s)"], fps), out=format_timecode(row["结束(s)"], fps))
            for row in frame.to_dict("records")
        ]
        transcript = components.declare_component("transcript", path=Path(__file__).parent / "assets/transcript")
        receipt = st.session_state.get("line_receipt") or {}
        movie_url = ""
        if st.session_state["has_video"] and st.toggle(ui('带字幕播放原片'), key='play_movie', value=True):
            try:
                source = check_alignment_source(st.session_state["media_info"])
                media = st.session_state["media_info"]
                if "movie_preview" not in st.session_state:
                    multiple = len(media["audio_tracks"]) > 1
                    if multiple:
                        if transcript_rows:
                            cue = st.selectbox(ui('选择试听字幕'), range(len(transcript_rows)),
                                format_func=lambda i: f"{i+1} · {transcript_rows[i]['text'][:48]}")
                            if st.button(ui('试听所选音轨片段')):
                                start = max(0., transcript_rows[cue]["start"])
                                length = min(10., media["duration"] - start)
                                if length > 0:
                                    clip = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", str(start),
                                        "-i", str(source), "-map", f"0:{media['audio_index']}", "-t", str(length),
                                        "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", "-"],
                                        capture_output=True, check=True, timeout=30)
                                    st.audio(clip.stdout, format="audio/wav")
                        job = st.session_state.get("track_job")
                        if job is None and st.button(ui('准备所选音轨的视频预览')):
                            job = st.session_state["track_job"] = TrackPreviewJob(media)
                            st.session_state.pop("movie_preview_error", None)
                        if job:
                            track_preview_progress(job)
                    else:
                        st.session_state["movie_preview"] = MoviePreview(source)
                if "movie_preview" in st.session_state:
                    movie_url = st.session_state["movie_preview"].url
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                st.session_state["movie_preview_error"] = str(error)
            if st.session_state.get("movie_preview_error"):
                st.warning(ui('原片预览不可用：{}', diagnostic(st.session_state['movie_preview_error'])))
        appearance = {**DEFAULT_SUBTITLE_SETTINGS, **st.session_state.get("subtitle_settings", {})}
        preview_layout = title_layout(st.session_state["media_info"], appearance["aspect"], appearance["bottom"], appearance["font"],
                                      appearance["stroke"], appearance["shadow_opacity"], appearance["shadow_offset"])
        for row in transcript_rows:
            interval = output_interval(row["start"], row["end"], media_info["duration"]) if row["keep"] else None
            row["outputText"] = wrap_subtitle(row["text"], preview_layout) if interval else ""
            if interval:
                row["outputStart"], row["outputEnd"] = interval
        list_revision = hashlib.sha256(json.dumps(transcript_rows, ensure_ascii=False).encode()).hexdigest()
        change = transcript(language=st.session_state.workbench_language, strings=editor_strings(),
            movie=bool(movie_url),
            layout=preview_layout,
            projectKey=str(st.session_state["project_file"]), exportRequest=st.session_state.get("export_request"),
            rows=transcript_rows, source=movie_url or audio_source, revision=list_revision,
            theme="auto" if follows_system_theme else ("light" if is_light_theme else "dark"),
            focus=st.session_state.get("line_focus"), receipt=receipt,
            key=f"transcript-{st.session_state['transcript_session']}",
        )
        if isinstance(change, dict) and change.get("id") and change["id"] != receipt.get("id"):
            try:
                export_token = change.get("exportRequest")
                if export_token and export_token != st.session_state.get("export_request"):
                    raise ValueError("导出请求已取消。")
                if export_token and change.get("clean") is True:
                    if Path(st.session_state["project_file"]).read_bytes() != st.session_state["project_content"]:
                        raise ValueError("磁盘上的项目已有修改，请重新打开再导出。")
                else:
                    save_line(st.session_state, change)
                if export_token:
                    st.session_state["export_ready"] = True
            except (OSError, ValueError, TypeError) as error:
                current = st.session_state["cut_data"]
                index = change.get("index")
                text = current.iloc[index]["台词内容"] if type(index) is int and 0 <= index < len(current) else None
                result = dict(ok=False, message=ui("未保存 · {}", error), current=text)
                if change.get("exportRequest"):
                    st.session_state["export_save_error"] = ui("导出已停止：{}", error)
            else:
                result = dict(ok=True, message=ui("已核对导出字幕") if export_token else ui("已保存到项目"))
            if export_token and export_token == st.session_state.get("export_request"):
                st.session_state.pop("export_request", None)
            st.session_state["line_receipt"] = dict(result, id=change["id"])
            st.rerun()

    # ----------------- AI 语义缝合与时间码精修 -----------------
    editor_key = f"project_editor_{st.session_state.get('editor_revision', 0)}"
    editor_state = st.session_state.get(editor_key)
    with st.container(border=True):
        st.markdown(f"<div class='section-title'>{ui('调整断句与时码')}</div>", unsafe_allow_html=True)
        
        col_ai1, col_ai2 = st.columns([3, 2])
        with col_ai1:
            mode_labels = {"local": "在本机处理", "cloud": "云端处理（阿里百炼，需要 API Key）"}
            realign_mode = st.radio(
                ui('处理方式'), list(mode_labels), format_func=lambda k: ui(mode_labels[k]), key="realign_mode", horizontal=True
            )
            opt_key = ""
            if realign_mode == "cloud":
                opt_key = st.text_input(
                    "DashScope API Key", value=app_cfg.get("dashscope_api_key", ""),
                    type="password", placeholder="sk-...",
                    help=ui('自动同步侧边栏已保存的百炼 Key'),
                ).strip()
        with col_ai2:
            st.markdown(f"<div style='padding: 8px 12px; background: rgba(59, 130, 246, 0.08); border-radius: 8px; color: var(--primary-accent); font-size: 0.85rem; margin-bottom: 8px;'>{ui('根据停顿和语意生成断句预览。确认后才保存字幕和时码。')}</div>", unsafe_allow_html=True)
            if st.button(ui('开始调整字幕'), type="primary", use_container_width=True):
                if realign_mode == "cloud" and not opt_key:
                    st.error(ui('请填入阿里百炼 API Key，或选择「在本机处理」。'))
                else:
                    st.session_state.pop("realign_preview", None)
                    current = st.session_state["cut_data"]
                    duration = st.session_state["media_duration"]
                    try:
                        validate_realign_ranges(current.to_dict("records"), duration, fps)
                        if realign_mode == "local":
                            with st.spinner(ui('正在本机调整字幕断句和时间…')):
                                adjusted = local_semantic_realign(current, target_max_chars, merge=profile.get("enhanced", True))
                        else:
                            adjusted = llm_deep_realign(
                                opt_key, current, target_max_chars,
                            )
                        if adjusted.empty:
                            raise ValueError("断句未生成字幕")
                        validate_realign_ranges(adjusted.to_dict("records"), duration, fps)
                        if SUGGESTIONS_COLUMN in current:
                            pauses = saved_interview_pauses(current[SUGGESTIONS_COLUMN])
                            apply_interview_suggestions(adjusted, pauses)
                    except Exception as error:
                        logging.getLogger(__name__).exception("Subtitle realignment failed")
                        st.error(ui('字幕调整失败：{}', error))
                    else:
                        st.session_state["realign_preview"] = dict(
                            original=current.copy(deep=True), adjusted=adjusted, editor_state=deepcopy(editor_state),
                        )
        with st.expander(ui('用原声校准字幕入出点')):
            st.caption(ui('在本机按原片音轨校准现有台词。确认前可对照原时码。'))
            if not model_inventory[ALIGNER][0]:
                st.info(ui('请先在模型管理中心安装并启用 Qwen3-ForcedAligner。'))
            else:
                language = st.selectbox(ui('对齐语言'), list(ALIGNMENT_LANGUAGES), format_func=ui, key="align_language")
                if st.button(ui('生成原声对齐预览')):
                    st.session_state.pop("realign_preview", None)
                    current = st.session_state["cut_data"]
                    media = st.session_state["media_info"]
                    try:
                        source = check_alignment_source(media)
                        saved_content = st.session_state["project_content"]
                        if saved_content is None or Path(st.session_state["project_file"]).read_bytes() != saved_content:
                            raise ValueError("磁盘上有其他版本的台词，请重新打开项目再对齐。")
                        rows = current.to_dict("records")
                        validate_realign_ranges(rows, media["duration"], fps)
                        check_alignment_pressure()
                        model, _ = find_local_resource_dir(DOWNLOADABLE_RESOURCES[ALIGNER])
                        if not model:
                            raise RuntimeError("对齐模型不可用，请检查模型目录。")
                        progress = st.progress(0.0, text=ui('准备对齐模型和音轨…'))
                        try:
                            with engine_stage(lambda: QwenSubtitleAligner(model), release_model_memory) as engine:
                                preview = align_source_subtitles(
                                    source, rows, media["duration"], fps, engine, ALIGNMENT_LANGUAGES[language],
                                    lambda done, total: progress.progress((done - 1) / total, text=ui('正在检查第 {} / {} 句', done, total)),
                                    audio_index=media["audio_index"],
                                )
                        finally:
                            progress.empty()
                        check_alignment_source(media)
                    except Exception as error:
                        logging.getLogger(__name__).exception("Subtitle source alignment failed")
                        st.error(ui('原声对齐失败：{}', error))
                    else:
                        if preview.rows == rows:
                            st.info(ui('没有可应用的时码修改。保留原时码 {} 句。', len(preview.skipped)))
                        else:
                            st.session_state["realign_preview"] = dict(
                                original=current.copy(deep=True), adjusted=pd.DataFrame(preview.rows, index=current.index),
                                skipped=preview.skipped, editor_state=deepcopy(editor_state),
                            )

        pending = st.session_state.get("realign_preview")
        if pending is not None:
            original, adjusted = pending["original"], pending["adjusted"]
            source_alignment = "skipped" in pending
            if not original.equals(st.session_state["cut_data"]) or pending["editor_state"] != editor_state:
                st.session_state.pop("realign_preview", None)
                st.info(ui('原字幕已有修改，请重新生成预览。'))
            else:
                table = adjusted[["保留", "开始(s)", "结束(s)", "标签", "台词内容"]].assign(**{
                    column: adjusted[column].map(lambda value: format_timecode(value, fps))
                    for column in ("开始(s)", "结束(s)")
                }).rename(columns={"开始(s)": "入点", "结束(s)": "出点"})
                if source_alignment:
                    changed = (original[["开始(s)", "结束(s)"]] != adjusted[["开始(s)", "结束(s)"]]).any(axis=1)
                    st.caption(ui('原声对齐预览 · {} 句待更新 · {} 句保留原时码', changed.sum(), len(pending['skipped'])))
                    table.insert(1, "原入点", original["开始(s)"].map(lambda value: format_timecode(value, fps)))
                    table.insert(2, "原出点", original["结束(s)"].map(lambda value: format_timecode(value, fps)))
                    table["状态"] = [pending["skipped"].get(i, "待更新" if changed.iloc[i] else "保持原时码")
                                     for i in range(len(table))]
                    changes = [i for i, flag in enumerate(changed) if flag]
                    if st.checkbox(ui('只看有改动的句子'), key='only_changed_lines', value=True):
                        table = table.loc[changed]
                    index = st.selectbox(ui('对照试听'), changes, format_func=lambda i: ui("第 {} 句", i + 1) + f" · {adjusted.iloc[i]['台词内容'][:40]}")
                    before, after = original.iloc[index], adjusted.iloc[index]
                    shifts = []
                    for column, label in (("开始(s)", "开头"), ("结束(s)", "结尾")):
                        delta = after[column] - before[column]
                        if delta:
                            shifts.append(ui("{}{} {} 秒", ui(label), ui("后移" if delta > 0 else "前移"), f"{abs(delta):.2f}"))
                    st.caption(" · ".join(shifts))
                    if st.button(ui('载入这句的试听片段')):
                        try:
                            source = check_alignment_source(st.session_state["media_info"])
                            clips = [comparison_clip(source, row["开始(s)"], row["结束(s)"], st.session_state["media_info"]["audio_index"]) for row in (before, after)]
                            pending["clips"] = (index, clips)
                        except (OSError, ValueError, subprocess.SubprocessError) as error:
                            st.error(ui('试听片段读取失败：{}', error))
                    if pending.get("clips", (None,))[0] == index:
                        for column, label, clip in zip(st.columns(2), ("原片段", "校准后"), pending["clips"][1]):
                            column.caption(ui(label))
                            column.audio(clip, format="audio/wav")
                else:
                    st.caption(ui('断句预览 · {} 句 → {} 句', len(original), len(adjusted)))
                if "状态" in table:
                    table["状态"] = table["状态"].map(ui)
                table["标签"] = table["标签"].map(ui)
                st.dataframe(table.rename(columns=ui), hide_index=True)
                confirm, discard = st.columns(2)
                if discard.button(ui('放弃对齐预览') if source_alignment else ui('放弃断句预览')):
                    st.session_state.pop("realign_preview", None)
                    st.rerun()
                if confirm.button(ui('应用 {} 句的时码', len(changes)) if source_alignment else ui('应用断句结果'), type="primary"):
                    try:
                        project = Path(st.session_state["project_file"])
                        media = st.session_state["media_info"]
                        if source_alignment:
                            check_alignment_source(media)
                        st.session_state["project_content"] = save_project(
                            project, media, adjusted.to_dict("records"), st.session_state.get("subtitle_settings", {}),
                            expected_content=st.session_state["project_content"],
                        )
                    except (OSError, ValueError, TypeError) as error:
                        st.error(ui('字幕结果未保存：{}', error))
                    else:
                        st.session_state.pop("realign_preview", None)
                        st.session_state["cut_data"] = adjusted
                        st.session_state.pop("editor_source", None)
                        st.session_state["editor_revision"] = st.session_state.get("editor_revision", 0) + 1
                        st.rerun()

    with st.expander(ui('批量编辑台词')):
        state = st.session_state
        notice = state.pop("batch_notice", None)
        if notice:
            st.success(notice)
        undo = state.get("batch_undo")
        if undo and st.button(ui('撤销上次批量修改（{} 句）', len(undo))):
            try:
                apply_batch(state, undo)
            except (OSError, ValueError, TypeError) as error:
                st.error(diagnostic(str(error)))
            else:
                state.pop("batch_undo", None)
                state["batch_notice"] = ui("已撤销 {} 句的批量修改", len(undo))
                st.rerun()

        operation = st.radio(ui('批量操作'), ("查找与替换", "删除标点"), format_func=ui, key="batch_operation", horizontal=True)
        if operation == "查找与替换":
            left, right = st.columns(2)
            query = left.text_input(ui('要查找的文字'), key='batch_query')
            replacement = right.text_input(ui('替换为'), key='batch_replacement', placeholder=ui('留空会删除匹配的文字'))
            changes = batch_changes(state["cut_data"], lambda text: text.replace(query, replacement)) if query else []
        else:
            st.caption(ui('保留字幕里的手工换行。'))
            changes = batch_changes(state["cut_data"], remove_punctuation)

        st.caption(ui('将修改 {} 句', len(changes)))
        if changes:
            st.dataframe([{ui("第几句"): index + 1, ui("原台词"): before, ui("修改后"): after}
                          for index, _, before, after in changes[:5]], hide_index=True)
            if st.button(ui('应用到 {} 句', len(changes))):
                try:
                    state["batch_undo"] = apply_batch(state, changes)
                except (OSError, ValueError, TypeError) as error:
                    st.error(diagnostic(str(error)))
                else:
                    state["batch_notice"] = ui("已修改 {} 句", len(changes))
                    st.rerun()

    # ----------------- 最终场记编辑表格 -----------------
    with st.expander(ui('编辑全部台词、标签与时码')):
        if "editor_source" not in st.session_state:
            st.session_state["editor_source"] = st.session_state["cut_data"].copy(deep=True)
        raw_editor = st.session_state["editor_source"]
        time_columns = ("开始(s)", "结束(s)")
        draft_editor = raw_editor.copy()
        for column in time_columns:
            draft_editor[column] = raw_editor[column].map(lambda value: format_timecode(value, fps))
        draft_editor.insert(0, "句号", range(1, len(draft_editor) + 1))
        st.caption(ui('入点、出点使用 时:分:秒:帧。句号与下方的检查结果一致。'))
        edited = st.data_editor(
            draft_editor,
            key=editor_key,
            column_config={
                "句号": st.column_config.NumberColumn(ui('句号'), width=45, disabled=True),
                "保留": st.column_config.CheckboxColumn(ui('保留'), default=True, width="small"),
                "标签": st.column_config.SelectboxColumn(ui('标签'), format_func=ui, options=["#普通", "#金句", "#核心观点", "#废话冗余", "#需B-Roll", "#引言", "#争议点", "#长停顿", "#口头禅", "#重说", "#近似重复回答"], width=136),
                SUGGESTIONS_COLUMN: st.column_config.TextColumn(ui('精剪建议'), disabled=True, width="large"),
                "开始(s)": st.column_config.TextColumn(ui('入点'), width=105),
                "结束(s)": st.column_config.TextColumn(ui('出点'), width=105),
                "台词内容": st.column_config.TextColumn(ui('台词内容'), width="large"),
            },
            use_container_width=True,
            hide_index=True,
            height=350,
        )
        editor_errors = []
        result = edited.drop(columns="句号")
        for column, label in zip(time_columns, ("入点", "出点")):
            points = []
            for index, (updated, displayed, original) in enumerate(
                zip(edited[column], draft_editor[column], raw_editor[column]), 1
            ):
                if updated != displayed:
                    try:
                        original = parse_timecode(updated, fps)
                    except ValueError as error:
                        editor_errors.append((index, f"{ui(label)} · {diagnostic(str(error))}"))
                points.append(original)
            result[column] = points
        editor_changed = not st.session_state["cut_data"].equals(result)
        st.session_state["cut_data"] = result
        if editor_errors:
            st.error(ui('有时码无法读取，原时间已保留。请更正下列单元格。'))
            st.dataframe(pd.DataFrame(editor_errors, columns=[ui("句号"), ui("问题")]), hide_index=True)

    with st.container(border=True):
        st.subheader(ui('字幕预览与安全区'))
        media_info = st.session_state["media_info"]
        defaults = DEFAULT_SUBTITLE_SETTINGS
        settings = {**defaults, **st.session_state.get("subtitle_settings", {})}
        if st.button(ui('恢复默认参数')):
            settings = defaults.copy()
            st.session_state["subtitle_reset_count"] = st.session_state.get("subtitle_reset_count", 0) + 1
        revision = st.session_state.get("editor_revision", 0)
        controls_key = f"{revision}_{st.session_state.get('subtitle_reset_count', 0)}"
        col_ratio, col_margin, col_size, col_stroke = st.columns(4)
        aspects = ["跟随原片", "16:9", "9:16"]
        with col_ratio:
            aspect = st.selectbox(ui('输出画布'), aspects, format_func=ui, index=aspects.index(settings["aspect"]),
                                  key=f"aspect_{controls_key}", on_change=save_preview_setting, args=("aspect", f"aspect_{controls_key}"))
        with col_margin:
            margin = st.slider(ui('字幕底边距画面底边 (%)'), 3, 35, settings["bottom"],
                               key=f"margin_{controls_key}", on_change=save_preview_setting, args=("bottom", f"margin_{controls_key}"))
        with col_size:
            font_percent = st.slider(ui('字号大小'), 2.0, 9.0, settings["font"], step=.1,
                                     format="%.1f%%", key=f"font_{controls_key}", on_change=save_preview_setting, args=("font", f"font_{controls_key}"))
        with col_stroke:
            stroke = st.slider(ui('黑色描边厚度（像素）'), 0, 12, settings["stroke"],
                               key=f"stroke_{controls_key}", on_change=save_preview_setting, args=("stroke", f"stroke_{controls_key}"))
        strength, distance = st.columns(2)
        opacity = strength.slider(ui('黑色阴影不透明度（%）'), 0, 100, settings["shadow_opacity"], key=f"opacity_{controls_key}", on_change=save_preview_setting, args=("shadow_opacity", f"opacity_{controls_key}"))
        offset = distance.slider(ui('阴影向右下偏移（像素）'), 0, 24, settings["shadow_offset"], key=f"offset_{controls_key}", on_change=save_preview_setting, args=("shadow_offset", f"offset_{controls_key}"))
        layout = title_layout(media_info, aspect, margin, font_percent, stroke, opacity, offset)
        with col_size:
            st.caption(ui('当前画布字号 {} px', layout['font_size']))
        layout_settings = dict(aspect=aspect, bottom=margin, font=font_percent, stroke=stroke, shadow_opacity=opacity, shadow_offset=offset)
        if editor_changed or layout_settings != st.session_state.get("subtitle_settings"):
            st.session_state["subtitle_settings"] = layout_settings
            previous_content = st.session_state["project_content"]
            persist_working_project()
            if previous_content != st.session_state["project_content"]:
                st.rerun()
        fps = float(media_info["fps"])
        rows = st.session_state["cut_data"].to_dict("records")
        duration = media_info["duration"]
        geometry = dict(layout, shadow_opacity=bool(layout["shadow_opacity"]),
                        shadow_offset=layout["shadow_offset"] if layout["shadow_opacity"] else 0)
        issues = cached_subtitle_checks(rows, geometry, duration, fps)
        time_issues = timecode_problems(rows, duration, fps)
        invalid_time = bool(editor_errors or time_issues)
        source_available = Path(media_info["path"]).is_file()
        block_timeline = invalid_time or not source_available
        st.caption(ui('青色线为标题安全区（四边各 10%）。标题安全区按输出画布计算。'))
        if issues:
            st.warning(ui('发现 {} 项字幕或时间码问题', len(issues)))
            with st.expander(ui('查看检查结果')):
                st.dataframe(pd.DataFrame([(i, diagnostic(m)) for i, m in issues], columns=[ui("句号"), ui("问题")]), hide_index=True)
                layout_lines = sorted({line for line, issue in issues if issue == "超过两行" or "标题安全区" in issue})
                if layout_lines:
                    line = st.selectbox(ui('定位排版问题'), layout_lines, format_func=lambda n: ui("第 {} 句", n) + f" · {rows[n-1]['台词内容'][:36]}")
                    if st.button(ui('去校对这句字幕')):
                        st.session_state["line_focus"] = dict(index=line-1, token=uuid.uuid4().hex)
                        st.rerun()
        elif rows:
            st.success(ui('保留字幕全部位于标题安全区。'))
        if time_issues:
            st.markdown('<span id="repair-subtitle-timing"></span>', unsafe_allow_html=True)
            st.markdown(ui('**修正字幕时码**'))
            maximum = format_timecode(last_frame_boundary(duration, fps), fps)
            st.caption(ui('素材可用时码 00:00:00:00 ～ {}', maximum))
            problem_rows = sorted({line - 1 for line, _ in time_issues})
            repair_index = st.selectbox(
                ui('选择有问题的句子'), problem_rows,
                format_func=lambda i: ui("第 {} 句", i+1) + f" · {str(rows[i]['台词内容'])[:48]}",
                key=f"repair_index_{revision}",
            )
            if st.button(ui('在校对区定位这句')):
                st.session_state["line_focus"] = dict(index=repair_index, token=uuid.uuid4().hex)
                st.rerun()
            row = rows[repair_index]
            start, end = row["开始(s)"], row["结束(s)"]
            for line, message in time_issues:
                if line == repair_index + 1:
                    st.write(diagnostic(message))
            clamped = clamp_subtitle_range(start, end, duration, fps)
            if clamped:
                st.caption(ui('裁回素材范围后：{} ～ {}', format_timecode(clamped[0], fps), format_timecode(clamped[1], fps)))
                if st.button(ui('把这句裁回素材范围'), key=f"clamp_{revision}_{repair_index}"):
                    frame = st.session_state["cut_data"]
                    for column, value in zip(time_columns, clamped):
                        frame.at[frame.index[repair_index], column] = value
                    refresh_edited_project()
            repair_in, repair_out = st.columns(2)
            with repair_in:
                new_start = st.text_input(ui('修正入点'), value=format_timecode(start, fps),
                                          key=f"repair_in_{revision}_{repair_index}")
            with repair_out:
                new_end = st.text_input(ui('修正出点'), value=format_timecode(end, fps),
                                        key=f"repair_out_{revision}_{repair_index}")
            if st.button(ui('保存这句时码'), key=f"save_repair_{revision}_{repair_index}"):
                try:
                    fixed = parse_timecode(new_start, fps), parse_timecode(new_end, fps)
                    if not 0 <= fixed[0] < fixed[1] <= duration + .001:
                        raise ValueError(f"出点必须晚于入点，且两者都在 00:00:00:00 ～ {maximum} 内。")
                except ValueError as error:
                    st.error(diagnostic(str(error)))
                else:
                    frame = st.session_state["cut_data"]
                    for column, value in zip(time_columns, fixed):
                        frame.at[frame.index[repair_index], column] = value
                    refresh_edited_project()
        if rows:
            row_index = st.selectbox(ui('预览台词'), range(len(rows)),
                                     format_func=lambda i: f"{i + 1:03d} · {str(rows[i]['台词内容'])[:60]}")
            if st.checkbox(ui('显示画面预览'), key='preview_frame_enabled'):
                row = rows[row_index]
                try:
                    image = render_preview(media_info, float(row["开始(s)"]), str(row["台词内容"]) if row["保留"] else "", layout)
                    st.image(image, caption=ui('{} × {} · 字幕布局预览', layout['width'], layout['height']))
                except (ValueError, OSError, subprocess.SubprocessError) as error:
                    st.warning(ui('无法显示原片预览：{}', error))

    # ----------------- 导出模块 -----------------
    with st.container(border=True):
        st.markdown(f"<div class='section-title'>{ui('导出时间线、场记和字幕')}</div>", unsafe_allow_html=True)
        
        tab_nle, tab_doc, tab_sub, tab_video = st.tabs([ui('剪辑时间线'), ui('场记文档'), ui('字幕文件（SRT / VTT）'), ui('带字幕的视频')])

        with tab_nle:
            if not source_available:
                st.warning(ui('原片未连接，请重新连接素材后再导出时间线。'))
            if time_issues:
                lines = "、".join(str(line) for line in sorted({line for line, _ in time_issues}))
                st.warning(ui('第 {} 句有时码问题，修正后即可导出。', lines))
                st.markdown(ui('[返回第 5 部分「修正字幕时码」](#repair-subtitle-timing)'))
            if editor_errors:
                st.warning(ui('请先修正第 4 部分中无法读取的时码。'))
            st.caption(ui('字幕位置请在目标剪辑软件中开启安全区复核。'))
            st.markdown("<br/>", unsafe_allow_html=True)
            col_n1, col_n2, col_n3 = st.columns(3)
            has_video = st.session_state.get("has_video", True)
            with col_n1:
                if st.button(ui('Final Cut Pro 时间线'), disabled=block_timeline, use_container_width=True):
                    fcpxml_str = generate_fcpxml(st.session_state["cut_data"], st.session_state["media_path"], fps, has_video, media_info, layout)
                    save_file_locally(fcpxml_str, f"{os.path.splitext(st.session_state['media_name'])[0]}_FCP", ".fcpxml")
            with col_n2:
                if st.button(ui('Premiere Pro 原片字幕（.srt）'), disabled=invalid_time, use_container_width=True):
                    pr_srt_str = generate_srt(st.session_state["cut_data"])
                    save_file_locally(pr_srt_str, f"{os.path.splitext(st.session_state['media_name'])[0]}_Premiere_原片", ".srt")
            with col_n3:
                if st.button(ui('DaVinci Resolve 时间线'), disabled=block_timeline, use_container_width=True):
                    # DaVinci Resolve 导入带有原生 Basic Title 字幕轨的 FCPXML
                    resolve_xml_str = generate_fcpxml(st.session_state["cut_data"], st.session_state["media_path"], fps, has_video, media_info, layout)
                    save_file_locally(resolve_xml_str, f"{os.path.splitext(st.session_state['media_name'])[0]}_Resolve", ".fcpxml")

        with tab_doc:
            st.markdown("<br/>", unsafe_allow_html=True)
            col_d1, col_d2, col_d3, col_d4 = st.columns(4)
            with col_d1:
                if st.button(ui('纯台词文本 (.txt)'), use_container_width=True):
                    pure_txt = "\n".join(st.session_state["cut_data"][st.session_state["cut_data"]["保留"]]["台词内容"].tolist())
                    save_file_locally(pure_txt, f"{os.path.splitext(st.session_state['media_name'])[0]}_dialogue", ".txt")
            with col_d2:
                if st.button(ui('时码场记本 (.txt)'), use_container_width=True):
                    tc_txt = ""
                    for _, r in st.session_state["cut_data"].iterrows():
                        if r["保留"]:
                            tc_txt += f"[{format_timecode(r['开始(s)'], fps)} - {format_timecode(r['结束(s)'], fps)}] [{r.get('标签', '')}] {r['台词内容']}\n"
                    save_file_locally(tc_txt, f"{os.path.splitext(st.session_state['media_name'])[0]}_timecode", ".txt")
            with col_d3:
                if st.button(ui('排版场记表 (.docx)'), use_container_width=True):
                    docx_bytes = generate_docx(st.session_state["cut_data"], st.session_state["media_name"], fps)
                    save_file_locally(docx_bytes, f"{os.path.splitext(st.session_state['media_name'])[0]}_场记表", ".docx", is_bytes=True)
            with col_d4:
                if st.button(ui('纯台词文稿 (.docx)'), use_container_width=True):
                    dialogue_docx_bytes = generate_pure_dialogue_docx(st.session_state["cut_data"], st.session_state["media_name"], fps)
                    save_file_locally(dialogue_docx_bytes, f"{os.path.splitext(st.session_state['media_name'])[0]}_纯台词文稿", ".docx", is_bytes=True)
                
        with tab_sub:
            target = st.radio(ui('字幕要配哪条视频？'), ("原始素材", "CutPilot 粗剪时间线"), format_func=ui, key="subtitle_target", horizontal=True)
            rough = target == "CutPilot 粗剪时间线"
            timing_fps = fps if rough else None
            timing_suffix = "粗剪" if rough else "原片"
            st.caption(ui('粗剪字幕随保留片段顺序接排。') if rough else ui('原片字幕沿用素材时码。'))
            subtitle_rows = st.session_state["cut_data"]
            col_s1, col_s2 = st.columns(2)
            with col_s1:
                if st.button(ui('导出视频字幕（.srt）'), disabled=invalid_time, use_container_width=True):
                    srt_str = generate_srt(subtitle_rows, timing_fps)
                    save_file_locally(srt_str, f"{os.path.splitext(st.session_state['media_name'])[0]}_{timing_suffix}", ".srt")
            with col_s2:
                if st.button(ui('导出网页字幕（.vtt）'), disabled=invalid_time, use_container_width=True):
                    vtt_str = generate_vtt(subtitle_rows, timing_fps)
                    save_file_locally(vtt_str, f"{os.path.splitext(st.session_state['media_name'])[0]}_{timing_suffix}", ".vtt")


        with tab_video:
            st.caption(ui('导出完整原片为 MP4，使用当前字幕画布与样式。只有标记为「保留」的字幕会显示。'))
            has_cues = any(row["保留"] and str(row["台词内容"]).strip() for row in rows)
            disabled = block_timeline or not media_info["has_video"] or not has_cues
            if not media_info["has_video"]:
                st.info(ui('请选择带画面的素材。'))
            elif invalid_time:
                st.warning(ui('请先在「字幕预览与安全区」修正无效时码。'))
            elif not source_available:
                st.warning(ui('请重新连接原片，再导出视频。'))
            elif not has_cues:
                st.info(ui('请先保留至少一句字幕。'))
            show_video_export(media_info, rows, layout, disabled)
