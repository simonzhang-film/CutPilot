import json
import os
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

from starlette.testclient import TestClient
from streamlit import config
from streamlit.runtime import Runtime
from streamlit.proto.BackMsg_pb2 import BackMsg
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg
from streamlit.web.server.server import Server
from streamlit.web.server.starlette.starlette_app import create_starlette_app

from cutpilot_models import GIB, Hardware, PRECISE
from cutpilot_project import probe_media, project_path, read_project, save_project


class WorkbenchTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "CUTPILOT_SYSTEM_LANGUAGE": "zh-Hans", "CUTPILOT_EXPORT_CONTROL": str(self.home)}))
        config.set_option("server.enableXsrfProtection", True)
        config.set_option("server.fileWatcherType", "none")
        self.enterContext(patch.object(Runtime, "_instance", None))
        runtime = Server(str(Path(__file__).with_name("app_latest.py")), False)._runtime
        client = self.enterContext(TestClient(create_starlette_app(runtime), base_url="http://localhost"))
        self.assertEqual(client.get("/_stcore/health").status_code, 200)
        self.enterContext(patch("streamlit.web.server.starlette.starlette_app_utils.validate_xsrf_token",
                                return_value=True))
        self.ws = self.enterContext(client.websocket_connect(
            "/_stcore/stream", headers={"Origin": "http://localhost"}))
        self.widgets = {}
        self.values = {}

    def render(self, changes=()):
        request = BackMsg()
        request.rerun_script.SetInParent()
        states = request.rerun_script.widget_states
        updates = {}
        for label, field, value in changes:
            widget = self.widgets[label]
            updates[widget.id] = (field, value)
            if field != "trigger_value":
                self.values[widget.id] = (field, value)
        for widget_id, (field, value) in (self.values | updates).items():
            state = states.widgets.add()
            state.id = widget_id
            if field == "double_array_value":
                state.double_array_value.data.extend(value)
            else:
                setattr(state, field, value)
        self.ws.send_bytes(request.SerializeToString())
        self.extra_runs = 0
        self.images = 0
        self.labels = []
        self.widgets = {}
        for _ in range(1000):
            message = ForwardMsg.FromString(self.ws.receive_bytes())
            if message.HasField("script_finished"):
                if message.script_finished == ForwardMsg.FINISHED_EARLY_FOR_RERUN:
                    self.extra_runs += 1
                    self.widgets = {}
                    continue
                self.assertEqual(message.script_finished, ForwardMsg.FINISHED_SUCCESSFULLY)
                return
            if not message.delta.HasField("new_element"):
                continue
            element = message.delta.new_element
            if element.WhichOneof("type") == "imgs":
                self.images += 1
            self.assertFalse(element.HasField("exception"), element.exception)
            if element.HasField("component_instance"):
                self.transcript = element.component_instance
                self.widgets["台词校对组件"] = self.transcript
            widget = getattr(element, element.WhichOneof("type"))
            if hasattr(widget, "label") and hasattr(widget, "id"):
                self.widgets[widget.label] = widget
            for attribute in ("label", "body"):
                if hasattr(widget, attribute):
                    self.labels.append(getattr(widget, attribute))
        self.fail("Workbench render did not finish")

    def test_switch_in_wizard(self):
        with patch("cutpilot_model_ui.source_status", return_value={}):
            self.render()
            self.render((("使用场景", "string_value", "采访纪录片"),
                         ("素材语言", "string_value", "中文方言"),
                         ("处理偏好", "string_value", "精度"),
                         ("界面语言 / Language", "string_value", "English")))
            self.assertIn("Skip to workspace", self.widgets)
            self.assertIn("Workspace settings", self.labels)
            self.assertEqual(json.loads((self.home / ".cutpilot/interface.json").read_text()), {"language": "en"})
            self.assertTrue((self.home / "language-changed").exists())
            self.assertFalse((self.home / ".cutpilot/config.json").exists())
            self.render((("Save settings and download later", "trigger_value", True),))
            profile = json.loads((self.home / ".cutpilot/config.json").read_text())["local_ai_profile"]
            self.assertEqual((profile["scenario"], profile["language"], profile["preference"]),
                             ("采访纪录片", "中文方言", "精度"))

    def test_switch_with_project(self):
        source = self.home / "fixture.wav"
        with wave.open(str(source), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(bytes(16000 * 2))
        cfg = self.home / ".cutpilot/config.json"
        cfg.parent.mkdir()
        cfg.write_text(json.dumps({"model_wizard_done": True, "local_ai_profile": {"language": "中文方言"}}))
        original_config = cfg.read_bytes()
        media = probe_media(source)
        project = project_path(self.home / "Library/Application Support/CutPilot/projects", media)
        rows = [{"保留": True, "开始(s)": 0., "结束(s)": .8, "标签": "#金句", "台词内容": "字幕设置 設定 Keep"}]
        save_project(project, media, rows, {})
        self.render()
        self.render((("素材路径", "string_value", str(source)), ("打开路径", "trigger_value", True)))
        original = project.read_bytes()
        before = json.loads(self.transcript.json_args)
        for label, choice, code, save in (
            ("界面语言 / Language", "English", "en", "Save line"),
            ("Interface language", "繁體中文", "zh-Hant", "儲存這句"),
            ("介面語言 / Language", "跟随系统 / System", "zh-Hans", "保存这句"),
        ):
            self.render(((label, "string_value", choice),))
            args = json.loads(self.transcript.json_args)
            self.assertEqual(args["language"], code)
            self.assertEqual(args["strings"]["保存这句"], save)
            self.assertEqual(args["rows"][0]["text"], rows[0]["台词内容"])
            self.assertEqual(args["rows"][0]["revision"], before["rows"][0]["revision"])
            self.assertEqual(project.read_bytes(), original)
            self.assertEqual(cfg.read_bytes(), original_config)

    def test_download_requires_the_confirmation_button(self):
        with patch("cutpilot_model_ui.start_download") as download:
            self.render()
            self.assertIn("确认下载并进入工作台", self.widgets)
            download.assert_not_called()
            self.render((("确认下载并进入工作台", "trigger_value", True),))
            download.assert_called_once()
            self.assertTrue(json.loads((self.home / ".cutpilot/config.json").read_text())["model_wizard_done"])

    def test_wizard_uses_installed_model_offline(self):
        cache = self.home / "Library/Application Support/CutPilot/models/qwen3_asr_06b"
        cache.mkdir(parents=True)
        for name in ("config.json", "preprocessor_config.json", "tokenizer_config.json"):
            (cache / name).write_text("{}")
        with (cache / "model.safetensors").open("wb") as file:
            file.truncate(601 * 1024**2)
        with patch("cutpilot_model_ui.start_download") as download:
            self.render()
            self.render((("使用已有模型，进入工作台", "trigger_value", True),))
            download.assert_not_called()
            self.assertEqual(json.loads((self.home / ".cutpilot/config.json").read_text())["local_asr"], "qwen3_asr_06b")

    def test_fcpxml_selected_track_wrapping_and_last_frame(self):
        import xml.etree.ElementTree as xml
        from cutpilot_project import title_layout, wrap_subtitle
        source = self.home / "tracks.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=180x320:d=2:r=25",
                        "-f", "lavfi", "-i", "sine=d=2", "-map", "0:v", "-map", "1:a", "-map", "1:a",
                        "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
        media = probe_media(source)
        media["audio_index"] = media["audio_tracks"][1]["index"]
        project = project_path(self.home / "Library/Application Support/CutPilot/projects", media)
        text = "这次我们回到了成都，重新找到了当年接受采访的老师。"
        rows = [{"保留": True, "开始(s)": 1.981, "结束(s)": 2., "标签": "#普通", "台词内容": text}]
        save_project(project, media, rows, {})
        self.render()
        self.render((("跳过，进入工作台", "trigger_value", True),))
        self.render((("素材路径", "string_value", str(source)), ("打开路径", "trigger_value", True)))
        target = self.home / "export.fcpxml"
        run = subprocess.run

        def save_dialog(args, **kwargs):
            if args[0] == "osascript":
                return subprocess.CompletedProcess(args, 0, str(target), "")
            return run(args, **kwargs)

        with patch("subprocess.run", side_effect=save_dialog):
            self.render((("Final Cut Pro 时间线", "trigger_value", True),))
        clip = xml.parse(target).find(".//asset-clip")
        self.assertEqual((clip.get("start"), clip.get("duration")), ("49/25s", "1/25s"))
        self.assertEqual([t.get("enabled") for t in clip.findall("audio-channel-source")], ["0", "1"])
        expected = wrap_subtitle(text, title_layout(media, "跟随原片", 12, 4.2))
        self.assertEqual(clip.find("title/text/text-style").text, expected)

    def test_video_export_waits_for_current_draft_and_stops_on_conflict(self):
        source = self.home / "draft.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=320x180:duration=2",
                        "-f", "lavfi", "-i", "sine=duration=2", "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
        media = probe_media(source)
        project = project_path(self.home / "Library/Application Support/CutPilot/projects", media)
        rows = [{"保留": True, "开始(s)": .2, "结束(s)": 1.8, "标签": "#普通", "台词内容": "旧台词"}]
        save_project(project, media, rows, {})
        label = "保存当前修改并导出 MP4"
        with patch("cutpilot_video.MoviePreview", return_value=SimpleNamespace(url="")), \
             patch("cutpilot_project.choose_path", return_value=str(self.home)) as choose:
            self.render()
            self.render((("跳过，进入工作台", "trigger_value", True),))
            self.render((("素材路径", "string_value", str(source)), ("打开路径", "trigger_value", True)))
            self.render(((label, "trigger_value", True),))
            args = json.loads(self.transcript.json_args)
            self.assertTrue(args["exportRequest"])
            choose.assert_not_called()
            draft = dict(id="flush-draft", index=0, keep=True, text="已核对的新台词",
                         revision=args["rows"][0]["revision"], exportRequest=args["exportRequest"])
            self.render((("台词校对组件", "json_value", json.dumps(draft)),))
            choose.assert_called_once()
            self.assertEqual(read_project(project)["rows"][0]["台词内容"], draft["text"])
            output = self.home / "draft_带字幕.mp4"
            deadline = time.monotonic() + 10
            while not output.exists() and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertTrue(probe_media(output)["has_video"])
            self.render()
            self.render(((label, "trigger_value", True),))
            token = json.loads(self.transcript.json_args)["exportRequest"]
            stale = dict(draft, id="stale-flush", exportRequest=token)
            self.render((("台词校对组件", "json_value", json.dumps(stale)),))
            self.assertFalse(json.loads(self.transcript.json_args)["receipt"]["ok"])
            self.assertTrue(any("导出已停止" in label for label in self.labels))
            choose.assert_called_once()

    def test_wizard_project_and_subtitle_preview(self):
        source = self.home / "fixture.wav"
        with wave.open(str(source), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(bytes(5 * 16000 * 2))
        media = probe_media(source)
        project = project_path(self.home / "Library/Application Support/CutPilot/projects", media)
        rows = [
            {"保留": True, "开始(s)": 0.0, "结束(s)": 0.015, "标签": "#普通",
             "台词内容": "这句非常短但是故意写成一条很长很长的字幕用于时码测试"},
            {"保留": False, "开始(s)": 0.3, "结束(s)": 0.6, "标签": "#金句", "台词内容": "跳过这句"},
        ]
        save_project(project, media, rows, {})
        hardware = Hardware("arm64", "15.7", "Test", 16 * GIB, "正常", 10 * GIB)
        with patch("cutpilot_model_ui.detect_hardware", return_value=hardware):
            self.render()
            self.assertIn("保存配置，稍后下载", self.widgets)
            self.render((
                ("使用场景", "string_value", "采访纪录片"), ("素材语言", "string_value", "中文方言"),
                ("处理偏好", "string_value", "精度"), ("智能精剪建议（本机规则，手动扫描）", "bool_value", True),
                ("保存配置，稍后下载", "trigger_value", True),
            ))
            settings = json.loads((self.home / ".cutpilot/config.json").read_text())
            self.assertEqual(settings["local_asr"], PRECISE)
            self.assertEqual(settings["local_ai_profile"], dict(
                scenario="采访纪录片", language="中文方言", preference="精度", interview=True, enhanced=True,
            ))
            self.render((("重新打开 AI 配置向导", "trigger_value", True),))
            self.render((("跳过，进入工作台", "trigger_value", True),))
            self.assertEqual(json.loads((self.home / ".cutpilot/config.json").read_text()), settings)
            self.assertEqual(read_project(project)["rows"], rows)
        self.render((("素材路径", "string_value", str(source)), ("打开路径", "trigger_value", True)))
        self.assertIn("扫描采访精剪建议", self.widgets)
        self.render((("显示画面预览", "bool_value", True),))
        initial = json.loads(self.transcript.json_args)
        for opacity in (35, 80, 0):
            self.render((("黑色阴影不透明度（%）", "double_array_value", [opacity]),))
            self.assertEqual(self.extra_runs, 0)
            self.assertGreater(self.images, 0)
            self.assertEqual(read_project(project)["layout"]["shadow_opacity"], opacity)
        args = json.loads(self.transcript.json_args)
        self.assertEqual(args["revision"], initial["revision"])
        change = dict(id="edit-first", index=0, text="改好一个字，\n" + rows[0]["台词内容"], keep=True,
                      revision=initial["rows"][0]["revision"])
        self.render((("台词校对组件", "json_value", json.dumps(change)),))
        self.assertTrue(json.loads(self.transcript.json_args)["receipt"]["ok"])
        self.assertEqual(read_project(project)["rows"][0]["台词内容"], change["text"])
        stale = dict(change, id="stale", text="过期修改")
        self.render((("台词校对组件", "json_value", json.dumps(stale)),))
        self.assertFalse(json.loads(self.transcript.json_args)["receipt"]["ok"])
        self.assertEqual(read_project(project)["rows"][0]["台词内容"], change["text"])
        self.assertEqual(json.loads(self.transcript.json_args)["receipt"]["current"], change["text"])
        self.render((("批量操作", "string_value", "删除标点"),))
        self.assertEqual(read_project(project)["rows"][0]["台词内容"], change["text"])
        self.render((("应用到 1 句", "trigger_value", True),))
        self.assertEqual(read_project(project)["rows"][0]["台词内容"], change["text"].replace("，", ""))
        self.render((("撤销上次批量修改（1 句）", "trigger_value", True),))
        self.assertEqual(read_project(project)["rows"][0]["台词内容"], change["text"])
        self.render((("扫描采访精剪建议", "trigger_value", True),))
        scanned = read_project(project)["rows"]
        self.assertIn("精剪建议", scanned[0])
        self.render((("开始调整字幕", "trigger_value", True),))
        self.assertIn("应用断句结果", self.widgets.keys())
        self.assertEqual(read_project(project)["rows"], scanned)
        self.render((("应用断句结果", "trigger_value", True),))
        revised = read_project(project)["rows"]
        self.assertGreater(len(revised), len(scanned))
        self.assertTrue(all(0 <= row["开始(s)"] < row["结束(s)"] <= 5 for row in revised))
        self.assertEqual(revised[-1]["标签"], "#金句")
        self.assertFalse(revised[-1]["保留"])

        invalid = [dict(rows[0], **{"结束(s)": 5.001})]
        save_project(project, media, invalid, {})
        self.render((("打开路径", "trigger_value", True),))
        self.render((("开始调整字幕", "trigger_value", True),))
        self.assertNotIn("应用断句结果", self.widgets.keys())
        self.assertTrue(any("字幕调整失败" in label for label in self.labels))
        self.assertEqual(read_project(project)["rows"], invalid)

        # An existing cache makes the optional alignment action available.
        cache = self.home / "Library/Application Support/CutPilot/models/qwen3_aligner_06b"
        cache.mkdir(parents=True)
        for name in ("config.json", "preprocessor_config.json", "tokenizer_config.json"):
            (cache / name).write_text("{}")
        with (cache / "model.safetensors").open("wb") as file:
            file.truncate(500 * 1024 * 1024)
        with wave.open(str(source), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x80\x10" * (2 * 16000) + bytes(3 * 16000 * 2))
        media = probe_media(source)
        aligned_input = [
            {"保留": True, "开始(s)": 0., "结束(s)": 2., "标签": "#金句", "台词内容": "校准"},
            {"保留": False, "开始(s)": 2., "结束(s)": 3., "标签": "#普通", "台词内容": "保留编辑决定"},
            {"保留": True, "开始(s)": 3., "结束(s)": 4., "标签": "#普通", "台词内容": "静音"},
        ]
        save_project(project, media, aligned_input, {})
        engine = Mock()
        engine.align.return_value = [
            SimpleNamespace(text="校", start_time=.4, end_time=.6),
            SimpleNamespace(text="准", start_time=.6, end_time=1.2),
        ]
        with patch("cutpilot_alignment.QwenSubtitleAligner", return_value=engine),                 patch("cutpilot_alignment.memory_pressure", return_value="正常"):
            self.render((("打开路径", "trigger_value", True),))
            self.render((("生成原声对齐预览", "trigger_value", True),))
            self.assertIn("应用 1 句的时码", self.widgets)
            self.assertEqual(read_project(project)["rows"], aligned_input)
            self.render((("载入这句的试听片段", "trigger_value", True),))
            self.assertIn("校准后", self.labels)
            self.assertEqual(read_project(project)["rows"], aligned_input)
            self.render((("放弃对齐预览", "trigger_value", True),))
            self.assertEqual(read_project(project)["rows"], aligned_input)
            self.render((("生成原声对齐预览", "trigger_value", True),))
            external_edit = [dict(aligned_input[0], 标签="#人工标注"), *aligned_input[1:]]
            save_project(project, media, external_edit, read_project(project)["layout"])
            self.render((("应用 1 句的时码", "trigger_value", True),))
            self.assertTrue(any("磁盘上的项目已有修改" in label for label in self.labels))
            self.assertEqual(read_project(project)["rows"], external_edit)
            self.render((("打开路径", "trigger_value", True),))
            self.render((("生成原声对齐预览", "trigger_value", True),))
            self.render((("应用 1 句的时码", "trigger_value", True),))
            revised = read_project(project)["rows"]
            expected = dict(external_edit[0], **{"开始(s)": .32, "结束(s)": 1.28})
            self.assertEqual(revised, [expected, *external_edit[1:]])


if __name__ == "__main__":
    unittest.main()
