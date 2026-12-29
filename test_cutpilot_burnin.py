from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import sys
import time
import os
import numpy as np

from cutpilot_video import selected_track_movie
from cutpilot_burnin import VideoExport, recover_exports
from cutpilot_project import probe_media, title_layout, wrap_subtitle


class BurnInTests(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(self.enterContext(TemporaryDirectory()))
        self.registry = self.scratch / "registry"
        self.enterContext(patch("cutpilot_burnin.export_registry", return_value=self.registry))

    def test_portrait_wrap_and_resegment(self):
        from cutpilot_project import split_caption
        layout = title_layout(dict(width=1080, height=1920), "跟随原片", 12, 4.2)
        text = "这次我们回到了成都，重新找到了当年接受采访的老师。"
        for result in [wrap_subtitle(text, layout), "\n".join(split_caption(text, 10))]:
            self.assertIn("采访", result)
            self.assertEqual(result.replace("\n", ""), text)

    def test_fine_preview_details(self):
        from PIL import ImageChops
        from cutpilot_project import render_preview
        media = dict(width=3840, height=2160, has_video=False)

        def preview(stroke, offset):
            layout = title_layout(media, "跟随原片", 12, 4.2, stroke, 100, offset)
            return render_preview(media, 0, "采访字幕", layout)

        self.assertIsNotNone(ImageChops.difference(preview(0, 4), preview(1, 4)).getbbox())
        self.assertIsNotNone(ImageChops.difference(preview(1, 0), preview(1, 2)).getbbox())

    def test_short_cues_and_tail(self):
        from cutpilot_timecode import get_clip_frames, output_intervals
        rows = [{"保留": True, "开始(s)": a, "结束(s)": b, "台词内容": "测试"}
                for a, b in [(0, .501), (.501, .504), (.504, 1)]]
        self.assertEqual(output_intervals(rows, 1), [(0, .5), (.5, .51), (.51, 1)])
        self.assertEqual(get_clip_frames({"开始(s)": 9.981, "结束(s)": 10}, 25, 10), (249, 1))
        with self.assertRaises(ValueError):
            output_intervals([dict(rows[0], **{"结束(s)": .002})] * 3, .002)

    def test_chinese_wrap_respects_manual_break_and_punctuation(self):
        layout = title_layout(dict(width=320, height=180), "跟随原片", 15, 9)
        text = "我们后来又回了一趟成都，才找到当年接受采访的那位老师。"
        wrapped = wrap_subtitle(text + "\n20公里", layout)
        self.assertIn("成都，\n", wrapped)
        self.assertTrue(wrapped.endswith("\n20公里"))
        self.assertEqual(wrapped.replace("\n", ""), text + "20公里")

    def test_multi_track_tail_rounding_and_long_caption(self):
        source = self.scratch / "bilingual.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:size=640x360:d=2",
                        "-f", "lavfi", "-i", "sine=frequency=440:d=2", "-f", "lavfi", "-i", "sine=frequency=880:d=2",
                        "-map", "0:v", "-map", "1:a", "-map", "2:a", "-disposition:a:0", "0",
                        "-disposition:a:1", "default", "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
        media = probe_media(source)
        self.assertEqual(media["audio_index"], 2)
        layout = title_layout(media, "跟随原片", 15, 6)
        rows = [{"保留": True, "开始(s)": 0., "结束(s)": 2.0005, "台词内容": "画面字幕测试" * 14},
                {"保留": False, "开始(s)": 2., "结束(s)": 4., "台词内容": "跳过"}]
        for track, hz in ((2, 880), (1, 440)):
            media["audio_index"] = track
            job = VideoExport(media, rows, layout, self.scratch)
            job.thread.join(timeout=20)
            self.assertIsNotNone(job.result, job.error)
            preview = selected_track_movie(media)
            self.addCleanup(preview.unlink, missing_ok=True)
            self.assertEqual(len(probe_media(preview)["audio_tracks"]), 1)
            for path in (preview, job.result):
                samples = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path),
                    "-vn", "-ss", "0.3", "-t", "1", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"])
                self.assertEqual(int(np.argmax(abs(np.fft.rfft(np.frombuffer(samples, np.int16))))), hz)
            raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(job.result), "-ss", "1",
                "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"])
            y, x = np.where(np.frombuffer(raw, np.uint8).reshape(360, 640) > 210)
            self.assertGreater(x.min(), 60)
            self.assertLess(x.max(), 580)
            self.assertGreater(y.max() - y.min(), layout["font_size"] * 2)
        self.assertEqual(rows[0]["结束(s)"], 2.0005)
        with self.assertRaisesRegex(ValueError, "第 1 句"):
            VideoExport(media, [dict(rows[0], **{"结束(s)": 3.})], layout, self.scratch)

    def test_native_shutdown_signal_cancels_active_encode_and_cleans_files(self):
        source = self.scratch / "quit.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:d=8",
                        "-f", "lavfi", "-i", "sine=d=8", "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
        media = probe_media(source)
        with patch.dict(os.environ, {"CUTPILOT_EXPORT_CONTROL": str(self.scratch)}):
            job = VideoExport(media, [{"保留": True, "开始(s)": 0., "结束(s)": 8., "台词内容": "正在导出"}],
                              title_layout(media, "9:16", 15, 5), self.scratch)
            deadline = time.monotonic() + 8
            while job.process is None and not job.finished and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertIsNotNone(job.process)
            self.assertTrue(job.marker.exists())
            (self.scratch / "cancel-exports").touch()
            job.thread.join(timeout=8)
            self.assertTrue(job.finished and job.cancelled)
            self.assertFalse(job.marker.exists())
            self.assertIsNone(job.result)
            self.assertFalse(list(self.scratch.glob(".cutpilot-export-*")))
            self.assertFalse(list(self.registry.iterdir()))

    def test_recovery_after_abrupt_process_exit_preserves_unrelated_files(self):
        from cutpilot_burnin import export_workspace
        code = """
import os, sys
from pathlib import Path
import cutpilot_burnin as c
c.export_registry = lambda: Path(sys.argv[1])
with c.export_workspace(Path(sys.argv[2])) as (scratch, _):
    (scratch / 'subtitles.ass').write_text('private')
    (scratch / 'video.mp4').touch()
    os._exit(17)
"""
        proc = subprocess.run([sys.executable, "-c", code, str(self.registry), str(self.scratch)])
        self.assertEqual(proc.returncode, 17)
        abandoned, = self.scratch.glob(".cutpilot-export-*")
        unrelated = self.scratch / ".cutpilot-export-user"
        unrelated.mkdir()
        with export_workspace(self.scratch) as (live, _):
            recover_exports()
            self.assertTrue(live.is_dir())
            self.assertTrue(unrelated.is_dir())
            self.assertFalse(abandoned.exists())
            recover_exports()
        self.assertEqual(list(self.registry.iterdir()), [])

    def test_export_burns_only_kept_subtitles_and_preserves_audio(self):
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            source = directory / "采访 测试.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:size=320x180:duration=3:rate=25",
                 "-f", "lavfi", "-i", "sine=duration=3", "-c:v", "libx264", "-c:a", "aac", str(source)],
                check=True,
            )
            media = probe_media(source)
            layout = title_layout(media, "跟随原片", 15, 9, 1, 60, 3)
            rows = [
                {"保留": True, "开始(s)": .8, "结束(s)": 1.8, "台词内容": "你好，字幕测试\n第二行"},
                {"保留": False, "开始(s)": 2., "结束(s)": 2.7, "台词内容": "跳过"},
            ]
            existing = directory / "采访 测试_带字幕.mp4"
            existing.write_bytes(b"existing export")
            job = VideoExport(media, rows, layout, directory)
            job.thread.join(timeout=25)
            if not job.finished:
                job.cancel()
                job.thread.join()
                self.fail("Export timed out")
            self.assertIsNone(job.error)
            self.assertEqual(job.result.name, "采访 测试_带字幕_2.mp4")
            self.assertEqual(existing.read_bytes(), b"existing export")
            self.assertAlmostEqual(probe_media(job.result)["duration"], media["duration"], delta=.05)
            self.assertFalse(list(directory.glob(".cutpilot-export-*")))
            for second, has_subtitle in ((.3, False), (1.2, True), (2.4, False)):
                frame = subprocess.check_output(
                    ["ffmpeg", "-v", "error", "-ss", str(second), "-i", str(job.result),
                     "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                )
                self.assertEqual(len(frame), 320 * 180)
                self.assertEqual(sum(pixel > 210 for pixel in frame) > 20, has_subtitle)
