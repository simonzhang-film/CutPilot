"use strict";
const byId = id => document.getElementById(id);
const audio = byId("audio"), lines = byId("lines"), field = byId("text"), keep = byId("keep");
const notice = byId("notice"), follow = byId("follow"), search = byId("search");
let args, selected = -1, views = [], visible = [], dirty = false, pending = null, baseRevision;
let clipEnd = null, focusToken, lastAck, lastSource;
let subtitles;
const t = (key, n) => (args?.strings?.[key] ?? key).replace("{}", String(n));
function localize() {
    document.documentElement.lang = args.language;
    document.querySelectorAll("[data-ui]").forEach(el => { el.textContent = t(el.dataset.ui); });
    document.querySelectorAll("[data-aria]").forEach(el => el.setAttribute("aria-label", t(el.dataset.aria)));
    search.placeholder = t("搜索台词");
    if (dirty && !pending) notice.textContent = t("有未保存修改");
}
function labelFor(index) {
    const row = args.rows[index];
    if (row) byId("title").textContent = [t("第 {} 句", index + 1), row.tc + " – " + row.out, row.tag, row.suggestion].filter(Boolean).join(" · ");
}
const picture = byId("picture"), outputCue = byId("outputCue");
let nativeFullscreen = false;
let realTimeRows = [], lastExportRequest, restoredProject;

function updateOutputCue() {
    if (!args?.movie) return;
    const cues = Array.from(subtitles?.activeCues || []);
    outputCue.textContent = cues.map(cue => realTimeRows[Number(cue.id)]?.outputText || "").join("\n");
}

function updateCueMode() {
    if (!subtitles) return;
    const enabled = args.movie && byId("showSubs").checked;
    const output = byId("previewMode").value === "output";
    const showOutput = output && !nativeFullscreen && !document.fullscreenElement;
    subtitles.mode = enabled && !showOutput ? "showing" : "hidden";
    outputCue.hidden = !enabled || !showOutput;
    updateOutputCue();
}

function updateAppearance() {
    if (!args?.movie || !args.layout) return;
    const {width, height, bottom, font_size, stroke, shadow_opacity, shadow_offset} = args.layout;
    const output = byId("previewMode").value === "output";
    const sourceRatio = audio.videoWidth && audio.videoHeight ? audio.videoWidth / audio.videoHeight : 16 / 9;
    picture.classList.toggle("output", output);
    picture.style.setProperty("--preview-ratio", output ? width / height : sourceRatio);
    picture.style.setProperty("--preview-max-width", (470 * width / height) + "px");
    byId("safeToggle").hidden = !output;
    byId("safeArea").hidden = !(output && byId("showSafe").checked);
    const scale = picture.clientWidth / width;
    const offset = shadow_offset * scale;
    audio.style.setProperty("--subtitle-shadow", shadow_opacity ? offset + "px " + offset + "px 0 rgba(0,0,0," + shadow_opacity / 100 + ")" : "none");
    outputCue.style.setProperty("--subtitle-shadow", audio.style.getPropertyValue("--subtitle-shadow"));
    outputCue.style.setProperty("--cue-size", font_size * scale + "px");
    outputCue.style.setProperty("--cue-stroke", 2 * stroke * scale + "px");
    outputCue.style.setProperty("--cue-bottom", bottom + "%");
    updateCueMode();
}

new ResizeObserver(updateAppearance).observe(picture);
byId("previewMode").onchange = () => { syncSubtitles(); updateAppearance(); };
byId("showSafe").onchange = updateAppearance;

audio.addEventListener("loadedmetadata", updateAppearance);
audio.addEventListener("webkitbeginfullscreen", () => {nativeFullscreen = true; updateCueMode();});
audio.addEventListener("webkitendfullscreen", () => {nativeFullscreen = false; updateCueMode();});
document.addEventListener("fullscreenchange", updateCueMode);

function syncSubtitles() {
    if (!subtitles) {
        subtitles = audio.addTextTrack("captions", t("项目字幕"), "und");
        subtitles.addEventListener("cuechange", updateOutputCue);
    }
    subtitles.mode = "hidden";
    for (const cue of Array.from(subtitles.cues || [])) subtitles.removeCue(cue);
    realTimeRows = args.rows;
    const output = byId("previewMode").value === "output";
    if (args.movie) args.rows.forEach((row, index) => {
        const text = output ? row.outputText : row.text;
        if (row.end > row.start && row.start >= 0 && text?.trim()) {
            const literal = text.replaceAll("&", "&amp;").replaceAll("<", "&lt;");
            const cue = new VTTCue(output ? row.outputStart : row.start, output ? row.outputEnd : row.end, literal);
            cue.id = String(index);
            subtitles.addCue(cue);
        }
    });
    updateCueMode();
}
byId("showSubs").onchange = updateCueMode;
audio.addEventListener("error", () => {notice.textContent = t("此素材无法直接播放，可关闭「带字幕播放原片」并生成试听音频。");});
const system = matchMedia("(prefers-color-scheme: dark)");
function theme() {
    document.documentElement.classList.toggle("dark", args?.theme === "dark" || (args?.theme === "auto" && system.matches));
}
system.addEventListener("change", theme);
function send(type, fields = {}) {
    parent.postMessage({isStreamlitMessage: true, type: "streamlit:" + type, ...fields}, location.origin);
}
new ResizeObserver(() => send("setFrameHeight", {height: Math.ceil(document.body.getBoundingClientRect().height) + 4})).observe(document.body);
function controls() {
    field.disabled = keep.disabled = Boolean(pending);
    byId("save").disabled = byId("discard").disabled = !dirty || Boolean(pending);
    byId("replay").disabled = !args?.source;
}
function select(index, reveal = false) {
    if (dirty || pending) {
        notice.textContent = t("请先保存或放弃当前修改。");
        return false;
    }
    views[selected]?.classList.remove("active");
    selected = index >= 0 && index < args.rows.length ? index : -1;
    byId("detail").hidden = selected < 0;
    if (selected < 0) return false;
    const row = args.rows[index];
    views[index].classList.add("active");
    if (reveal) {
        const listBox = lines.getBoundingClientRect(), rowBox = views[index].getBoundingClientRect();
        if (rowBox.top < listBox.top || rowBox.bottom > listBox.bottom)
            lines.scrollTop += rowBox.top - listBox.top - lines.clientHeight / 3;
    }
    field.value = row.text;
    keep.checked = row.keep;
    baseRevision = row.revision;
    byId("conflict").hidden = true;
    labelFor(index);
    controls();
    return true;
}
function filter() {
    visible = [];
    const term = search.value.trim().toLocaleLowerCase();
    args.rows.forEach((row, i) => {
        const match = [row.text, row.tag, row.suggestion].join(" ").toLocaleLowerCase().includes(term);
        views[i].style.display = match ? "" : "none";
        if (match) visible.push(i);
    });
    byId("count").textContent = t("{} 句", visible.length);
    const outsideSearch = !visible.includes(selected);
    const status = byId("searchStatus");
    status.hidden = !((dirty || pending) && outsideSearch) && visible.length > 0;
    status.textContent = ((dirty || pending) && outsideSearch)
        ? t("当前草稿在第 {} 句，位于搜索结果之外。", selected + 1)
        : t("没有匹配的台词，可以清空搜索。");
    if (outsideSearch && !dirty && !pending) select(visible[0] ?? -1);
}
function playLine(i) {
    if (i < 0 || !args.source) return;
    const row = args.rows[i];
    if (!(row.start >= 0 && row.end > row.start)) {
        notice.textContent = t("请先修正这句的入点和出点。"); return;
    }
    audio.currentTime = row.start;
    clipEnd = row.end;
    audio.play().catch(() => {notice.textContent = t("音频暂时无法播放，请重新生成试听音频。");});
}
function boundPlayback() {
    if (clipEnd !== null && audio.currentTime >= clipEnd) {audio.pause(); clipEnd = null;}
    if (!audio.paused && clipEnd !== null) requestAnimationFrame(boundPlayback);
}
audio.addEventListener("playing", boundPlayback);
audio.addEventListener("pause", () => {clipEnd = null;});
audio.addEventListener("timeupdate", () => {
    if (audio.paused || clipEnd !== null || !follow.checked || dirty || pending || !args) return;
    const t = audio.currentTime, current = args.rows[selected];
    if (current && t >= current.start && t < current.end) return;
    const i = visible.find(i => args.rows[i].start <= t && t < args.rows[i].end);
    if (i !== undefined && i !== selected) select(i, true);
});
function build() {
    const fragment = document.createDocumentFragment();
    views = args.rows.map((row, i) => {
        const line = document.createElement("div"), play = document.createElement("button");
        const time = document.createElement("span"), text = document.createElement("span");
        line.className = "row"; play.textContent = "▶"; play.disabled = !args.source;
        play.setAttribute("aria-label", t("试听第 {} 句", i + 1));
        time.className = "tc"; time.textContent = row.tc;
        text.textContent = (row.keep ? "" : t("〔跳过〕")) + row.text;
        line.append(play, time, text); fragment.append(line);
        line.onclick = event => {
            if (select(i)) {
                if (event.target === play) { playLine(i); lines.focus({preventScroll:true}); }
                else { if (args.movie && audio.readyState && row.start >= 0) {audio.pause(); audio.currentTime = row.start;} follow.checked = false; field.focus({preventScroll:true}); }
            }
        };
        return line;
    });
    lines.replaceChildren(fragment);
    filter();
}
search.oninput = () => {follow.checked = false; filter();};
lines.onkeydown = event => {
    if (event.target !== lines || !visible.length) return;
    const pos = visible.indexOf(selected);
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault(); follow.checked = false;
        select(visible[Math.max(0, Math.min(visible.length - 1, pos + (event.key === "ArrowDown" ? 1 : -1)))], true);
    } else if (event.key === " ") {
        event.preventDefault();
        if (!visible.includes(selected)) return;
        if (audio.paused) playLine(selected); else audio.pause();
    }
};
field.onfocus = () => {follow.checked = false;};
function draftKey() { return "cutpilot-draft:" + args.projectKey; }
function draftValue() {
    return {index:selected, revision:baseRevision, text:field.value, keep:keep.checked};
}
function cacheDraft(value) {
    try {
        if (value) sessionStorage.setItem(draftKey(), JSON.stringify(value));
        else sessionStorage.removeItem(draftKey());
    } catch { /* The live editor still holds the draft when storage is full. */ }
}
field.oninput = keep.onchange = () => {
    cacheDraft(draftValue());
    dirty = true; follow.checked = false; notice.textContent = t("有未保存修改"); controls();
};
byId("replay").onclick = () => playLine(selected);
byId("discard").onclick = () => {cacheDraft(null); dirty = false; select(selected); filter(); notice.textContent = "";};
byId("save").onclick = () => {
    if (!dirty || pending) return;
    submit();
};
function submit(exportRequest) {
    pending = crypto.randomUUID();
    controls();
    const value = dirty ? draftValue() : {clean:true};
    send("setComponentValue", {dataType:"json", value:{...value, id:pending, exportRequest}});
}
window.addEventListener("message", event => {
    if (event.source !== parent || event.origin !== location.origin || event.data.type !== "streamlit:render") return;
    const next = event.data.args;
    const languageChanged = args?.language !== next.language;
    const rebuild = languageChanged || !args || args.revision !== next.revision || args.source !== next.source || args.movie !== next.movie;
    args = next;
    if (languageChanged) localize();
    byId("workspace").classList.toggle("split", Boolean(args.movie));
    theme();
    if (lastSource !== args.source) {
        lastSource = args.source;
        if (args.source) audio.src = args.source; else audio.removeAttribute("src");
        audio.hidden = !args.source;
    }
    const ack = args.receipt;
    if (ack && ack.id !== lastAck && ack.id === pending) {
        lastAck = ack.id; pending = null;
        if (ack.ok) {
            cacheDraft(null);
            dirty = false;
        } else if (typeof ack.current === "string") {
            byId("currentText").textContent = ack.current;
            byId("conflict").hidden = false;
        }
        notice.textContent = ack.message; controls();
    }
    if (rebuild) {
        audio.classList.toggle("movie", !!args.movie);
        picture.classList.toggle("movie", !!args.movie);
        byId("videoTools").hidden = !args.movie;
        byId("subToggle").hidden = !args.movie;
        syncSubtitles();
        build();
        if (!dirty && !pending && selected >= 0) select(selected);
        else { views[selected]?.classList.add("active"); labelFor(selected); }
    } else if (ack?.ok && !dirty) {
        filter();
    }
    if (restoredProject !== args.projectKey) {
        restoredProject = args.projectKey;
        let draft;
        try {draft = JSON.parse(sessionStorage.getItem(draftKey()));} catch {}
        if (draft && select(draft.index, true)) {
            field.value = draft.text;
            keep.checked = draft.keep;
            baseRevision = draft.revision;
            dirty = true;
            notice.textContent = t("已恢复未保存的校对草稿。");
            controls();
        }
    }
    if (args.exportRequest && args.exportRequest !== lastExportRequest && !pending) {
        lastExportRequest = args.exportRequest;
        submit(args.exportRequest);
    }
    updateAppearance();
    if (args.focus && args.focus.token !== focusToken) {
        focusToken = args.focus.token;
        if (!dirty && !pending) {search.value = ""; filter(); follow.checked = false;}
        if (select(args.focus.index, true)) {
            field.focus(); window.frameElement?.scrollIntoView({block:"center"});
        }
    }
});
send("componentReady", {apiVersion:1});
