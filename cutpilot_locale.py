"""Translate presentation strings, never the persisted ASR/profile/project values."""
from functools import lru_cache
import json
import locale
import os
from pathlib import Path
import re
import subprocess
import sys

import streamlit as st

from cutpilot_project import atomic_json


LANGUAGES = {"system": "跟随系统 / System", "zh-Hans": "简体中文", "zh-Hant": "繁體中文", "en": "English"}
ASSETS = Path(__file__).with_name("assets")


def preference_path():
    return Path.home() / ".cutpilot" / "interface.json"


def read_language():
    try:
        value = json.loads(preference_path().read_text(encoding="utf-8"))["language"]
        if isinstance(value, str) and value in LANGUAGES:
            return value
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return "system"


@lru_cache(maxsize=1)
def system_tag():
    if os.environ.get("CUTPILOT_SYSTEM_LANGUAGE"):
        return os.environ["CUTPILOT_SYSTEM_LANGUAGE"]
    if sys.platform == "darwin":
        try:
            result = subprocess.check_output(
                ["/usr/bin/defaults", "read", "-g", "AppleLanguages"],
                timeout=2, text=True, stderr=subprocess.DEVNULL)
            return result.split("(", 1)[1].split(",")[0].split(")")[0].strip(' "\n')
        except (OSError, subprocess.SubprocessError, IndexError):
            pass
    return locale.getlocale()[0] or "zh-Hans"


def resolve_language(choice, system):
    if choice in LANGUAGES and choice != "system":
        return choice
    parts = system.lower().replace("_", "-").split("-")
    if parts[0] == "en":
        return "en"
    if parts[0] == "zh" and "hans" not in parts and {"hant", "tw", "hk", "mo"}.intersection(parts):
        return "zh-Hant"
    return "zh-Hans"


def initialize():
    state = st.session_state
    if "interface_choice" not in state:
        state.interface_choice = read_language()
    state.workbench_language = resolve_language(state.interface_choice, system_tag())


def language_picker(*, wizard=False):
    state = st.session_state
    key = "interface_wizard" if wizard else "interface_sidebar"
    # Selectboxes are separate widgets because the first-run dialog blocks the sidebar.
    choice = st.selectbox(ui("界面语言 / Language"), list(LANGUAGES),
                          index=list(LANGUAGES).index(state.interface_choice),
                          format_func=LANGUAGES.__getitem__, key=key)
    if choice == state.interface_choice:
        return
    try:
        atomic_json(preference_path(), {"language": choice})
    except OSError as error:
        st.error(ui("语言设置未保存：{}", error))
        return
    state.interface_choice = choice
    state.pop("interface_sidebar" if wizard else "interface_wizard", None)
    control = os.environ.get("CUTPILOT_EXPORT_CONTROL")
    if control:
        try:
            (Path(control) / "language-changed").touch()
        except OSError:
            state.language_notice = True
    if wizard:
        state.reopen_language_wizard = True
    st.rerun()


@lru_cache(maxsize=3)
def catalog(code):
    if code not in ("en", "zh-Hant"):
        return {}
    return json.loads((ASSETS / f"{code}.json").read_text(encoding="utf-8"))


def ui(message, *args):
    translated = catalog(st.session_state.get("workbench_language")).get(message, message)
    if not args:
        return translated
    return translated.format(*(diagnostic(str(arg)) if isinstance(arg, Exception) else arg for arg in args))


def diagnostic(message):
    """Only substitute known diagnostic templates, leaving source names and external messages alone."""
    translated = ui(message)
    if translated != message:
        return translated
    for template in (
        "超出标题安全区 {} px", "请输入 时:分:秒:帧，帧数为 00–{}。",
        "第 {} 句时码无效，请在编辑区核对入点和出点。", "第 {} 句：{}。可在编辑区修正后重试。",
        "第 {} 句：{}", "{} 的 SHA-256 校验失败，重试会重新下载此文件。",
        "入点与上一保留片段重叠或顺序倒置（上一句出点 {}）",
        "出点必须晚于入点，且两者都在 00:00:00:00 ～ {} 内。",
        "长停顿 {} 秒（{}–{} 秒）", "口头禅 · {}", "近似重复回答 · 与第 {} 句相似",
    ):
        match = re.fullmatch("(.+?)".join(map(re.escape, template.split("{}"))), message)
        if match:
            return ui(template, *match.groups())
    match = re.fullmatch(r"(入点|出点) (\S+) (早于原片开始|超出原片结尾) (不到 1 帧|约 \d+ 帧)", message)
    if match:
        point, tc, problem, amount = match.groups()
        distance = ui(amount) if amount.startswith("不到") else ui("约 {} 帧", amount.split()[1])
        return ui("{} {} {} {}", ui(point), tc, ui(problem), distance)
    return message


def suggestion_label(text):
    return "；".join(diagnostic(part) for part in text.split("；")) if text else text


@lru_cache(maxsize=1)
def editor_keys():
    return json.loads((ASSETS / "editor-strings.json").read_text(encoding="utf-8"))


def editor_strings():
    return {key: ui(key) for key in editor_keys()}
