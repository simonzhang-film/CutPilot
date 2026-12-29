"""Streamlit configuration wizard and model management."""
from concurrent.futures import ThreadPoolExecutor
import urllib.request

import streamlit as st
from cutpilot_locale import diagnostic, language_picker, ui

from cutpilot_downloads import RELEASES, RESERVE, SOURCES, ModelStore, current_download, start_download
from cutpilot_models import (
    ALIGNER, FAST, GIB, LANGUAGES, MODELS, PREFERENCES, PRECISE, SCENARIOS, detect_hardware, recommend,
)


@st.cache_data(ttl=30, show_spinner=False)
def source_status():
    release = RELEASES[0]

    def reachable(source):
        try:
            request = urllib.request.Request(release.file_url(source, "config.json"), method="HEAD")
            with urllib.request.urlopen(request, timeout=2):
                return True
        except OSError:
            return False

    with ThreadPoolExecutor(max_workers=len(SOURCES)) as executor:
        sources = release.sources()
        return dict(zip(sources, executor.map(reachable, sources)))


PURPOSE = {FAST: "语音转文字 · 轻量", PRECISE: "语音转文字 · 高精度", ALIGNER: "校准字幕时间"}


def hardware_summary(hardware):
    memory = f"{hardware.memory / GIB:.0f} GB" if hardware.memory else ui("未知")
    free = f"{hardware.disk / GIB:.1f} GiB" if hardware.disk is not None else ui("未知")
    reachable = [ui(SOURCES[key].split(" · ")[0]) for key, available in source_status().items() if available]
    network = "、".join(reachable) or ui("暂时无法连接")
    st.caption(ui('{} · macOS {} · 内存 {}（压力{}）· 模型磁盘剩余 {} · 官方源 {}', hardware.chip or hardware.architecture, hardware.macos or ui("未知"), memory, ui(hardware.pressure), free, network))
    if not hardware.supported:
        st.warning(ui('此开发版面向搭载 Apple 芯片、运行 macOS 15 或更新版本的 Mac。'))


def wizard(config, model_root, inventory, save):
    @st.dialog(ui('配置本地 AI'), width="large", dismissible=False)
    def show():
        language_picker(wizard=True)
        hardware = detect_hardware(model_root)
        profile = config.get("local_ai_profile") or {}
        options = st.columns(3)
        values = {}
        for column, label, key, choices in zip(
            options, ("使用场景", "素材语言", "处理偏好"), ("scenario", "language", "preference"),
            (SCENARIOS, LANGUAGES, PREFERENCES),
        ):
            with column:
                previous = profile.get(key)
                values[key] = st.selectbox(ui(label), choices, format_func=ui,
                                           index=choices.index(previous) if previous in choices else 0,
                                           key=f"wizard_{key}")
        default_model, reason = recommend(hardware, **values)
        if default_model == PRECISE and not inventory[PRECISE][0] and inventory[FAST][0]:
            versions = ModelStore(model_root).versions(f"Qwen/{MODELS[PRECISE]}")
            needed = versions[0].size + RESERVE if versions else None
            if not any(source_status().values()) or (needed and hardware.disk is not None and hardware.disk < needed):
                default_model, reason = FAST, "优先使用已安装的轻量模型，可立即离线转写。"
        if hardware.memory == 16 * GIB and default_model == PRECISE:
            reason = ui(reason) + ui(" 当前为 16 GB，建议关闭其他高内存应用；遇到内存压力可选轻量模型。")
        scenario = values["scenario"]
        values["interview"] = st.checkbox(ui('智能精剪建议（本机规则，手动扫描）'),
                                          key="wizard_interview", value=profile.get("interview", scenario in SCENARIOS[1:]))
        values["enhanced"] = st.checkbox(ui('增强断句（本机规则，应用前可预览）'),
                                          key="wizard_enhanced", value=profile.get("enhanced", True))
        selected = default_model
        expert = st.toggle(ui("专家模式"), key="wizard_expert")
        if expert:
            choices = (default_model, *[key for key in inventory if key not in (default_model, ALIGNER)])
            selected = st.selectbox(ui('语音识别'), choices, format_func=MODELS.__getitem__,
                                    key="wizard_asr", index=choices.index(config["local_asr"]) if config.get("local_asr") in choices else 0)
            st.caption(ui('可在字幕编辑区手动用原声校准入出点。') if inventory[ALIGNER][0]
                       else ui('安装逐字对齐模型后，可在字幕编辑区校准入出点。'))
        st.markdown(ui('**{} · {} · {}优先**', ui(values['language']), ui(values['scenario']), ui(values['preference'])))
        st.write(ui(PURPOSE[selected] if expert else reason))
        with st.expander(ui('查看技术详情')):
            st.write(MODELS[selected])
            hardware_summary(hardware)
        if expert and selected == PRECISE and (hardware.memory or 0) < 16 * GIB:
            st.warning(ui('高精度模型需要较多内存。'))
        updated = dict(config, local_ai_profile=values, local_asr=selected, engine_type="local", model_wizard_done=True)
        use, skip = st.columns(2)
        if inventory[selected][0]:
            st.caption(ui('模型已安装，可离线转写。'))
            if use.button(ui('使用已有模型，进入工作台'), type="primary", width="stretch") and save(updated):
                st.rerun()
        else:
            with use.popover(ui('查看下载大小'), type="primary", width="stretch"):
                release = next(item for item in RELEASES if item.repo == f"Qwen/{MODELS[selected]}")
                st.markdown(f"**{MODELS[selected]} · {release.size / GIB:.2f} GiB**")
                free = f"{hardware.disk / GIB:.1f} GiB" if hardware.disk is not None else ui("未知")
                st.caption(ui('模型盘可用 {} · 安装时预留 {} GiB。下载完成后在模型管理中心启用版本。', free, f'{RESERVE / GIB:.1f}'))
                choices = sorted(release.sources(), key=lambda key: not source_status().get(key, False))
                source = st.selectbox(ui('官方下载源'), choices, format_func=lambda key: ui(SOURCES[key]))
                if st.button(ui('确认下载并进入工作台'), type="primary"):
                    try:
                        start_download(ModelStore(model_root), release, source)
                    except (RuntimeError, OSError) as error:
                        st.error(ui('无法开始下载：{}', error))
                    else:
                        if save(updated):
                            st.session_state["model_center_open"] = True
                            st.rerun()
                if st.button(ui('保存配置，稍后下载')) and save(updated):
                    st.rerun()
        if skip.button(ui('跳过，进入工作台'), width="stretch"):
            if save(dict(config, model_wizard_done=True)):
                st.rerun()

    show()


def model_center(store, inventory, selected):
    hardware_summary(detect_hardware(store.root))
    _download_controls(store, inventory, selected)



@st.fragment(run_every=1)
def _download_controls(store, inventory, selected):
    job = current_download(store)
    if job:
        if job.status == "running":
            st.progress(min(1., job.received / job.release.size),
                        text=ui('接收与校验 · {} / {} GiB', f'{job.received / GIB:.2f}', f'{job.release.size / GIB:.2f}'))
            if st.button(ui('取消下载')):
                job.cancel.set()
            return
        if job.status == "failed":
            st.error(ui('下载失败：{}', diagnostic(str(job.error))))
        elif job.status == "cancelled":
            st.info(ui('已取消。再次确认下载会继续传输。'))
        else:
            st.success(ui('已校验并安装。选择该版本后启用。'))

    for key in (selected, *(model for model in MODELS if model != selected)):
        title = MODELS[key]
        repo = f"Qwen/{title}"
        versions = store.versions(repo)
        st.markdown(f"**{ui(PURPOSE[key])}**")
        st.caption(title)
        if key == ALIGNER:
            st.caption(ui('可选 · 在字幕编辑区用原声校准入出点'))
        path, _ = inventory[key]
        active = store.active(repo)
        if active is not None:
            st.caption(ui('使用已校验版本 {}', active.name[:10]))
        elif store.selection(repo):
            st.warning(ui('已选模型文件缺失或损坏，请校验并修复。'))
        elif path:
            st.caption(ui('检测到现有离线缓存。'))
        else:
            st.caption(ui('需要下载后才能在本机对齐。') if key == ALIGNER else ui('需要下载后才能离线转写。'))
        for version in versions:
            revision = version.revision
            if store.installed(version):
                if store.selection(repo) != revision and st.button(
                    ui('启用版本 {}', revision[:10]), key=f"activate-{revision}"
                ):
                    try:
                        store.activate(repo, revision)
                        st.rerun()
                    except (OSError, ValueError) as error:
                        st.error(diagnostic(str(error)))
            label = ui('校验并修复') if store.installed(version) else ui('下载 {} GiB · {}', f'{version.size / GIB:.2f}', revision[:10])
            with st.popover(label):
                choices = sorted(version.sources(), key=lambda source: not source_status().get(source, False))
                source = st.selectbox(ui('下载源'), choices, format_func=lambda key: ui(SOURCES[key]), key=f"source-{revision}")
                st.caption(ui('Apache-2.0 · {} 字节', f'{version.size:,}'))
                if st.button(ui('确认下载 / 重试'), key=f"download-{revision}"):
                    try:
                        start_download(store, version, source)
                        st.rerun()
                    except RuntimeError as error:
                        st.error(diagnostic(str(error)))
        if active is not None and st.button(ui('停用此版本'), key=f"restore-{repo}", help=ui('存在旧缓存时，停用后可继续使用旧缓存。')):
            try:
                store.activate(repo, None)
                st.rerun()
            except OSError as error:
                st.error(diagnostic(str(error)))
