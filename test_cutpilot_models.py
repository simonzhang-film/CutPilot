import hashlib
from fractions import Fraction
import io
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from cutpilot_downloads import DownloadCancelled, ModelFile, ModelStore, Release
from cutpilot_models import (
    FAST, GIB, PRECISE, Hardware, asr_language, compute_vad_chunks, recommend, runtime_model, speech_stage,
)
import pandas as pd

from cutpilot_timecode import generate_srt, generate_vtt, get_fps_spec, rough_clips, validate_realign_ranges


class SubtitleExportTests(unittest.TestCase):
    def test_rough_subtitles_follow_kept_clips_and_count_silent_clips(self):
        rows = pd.DataFrame([
            {"开始(s)": 1., "结束(s)": 2., "台词内容": "跳过", "保留": False},
            {"开始(s)": 4., "结束(s)": 5., "台词内容": "  ", "保留": True},
            {"开始(s)": 60., "结束(s)": 62.1, "台词内容": "片段 <第二句>", "保留": True},
        ])
        for fps in (23.976, 25, 29.97):
            with self.subTest(fps=fps):
                clips = list(rough_clips(rows, fps))
                self.assertEqual(len(clips), 2)
                self.assertEqual(clips[1][3], clips[0][2])
                rate, scale, _ = get_fps_spec(fps)
                start_ms = round(Fraction(clips[1][3] * scale * 1000, rate))
                self.assertIn(f"00:00:01,{start_ms - 1000:03d} --> ", generate_srt(rows, fps))
                self.assertIn("00:01:00,000 --> ", generate_srt(rows))
                self.assertNotIn("跳过", generate_srt(rows, fps))
                self.assertIn("片段 &lt;第二句&gt;", generate_vtt(rows, fps))


class RecommendationTests(unittest.TestCase):
    def test_dialect_documentary_hardware_matrix(self):
        for memory, expected in ((8, FAST), (16, PRECISE), (24, PRECISE), (32, PRECISE)):
            with self.subTest(memory=memory):
                hardware = Hardware("arm64", "15.7", "Test fixture", memory * GIB, "正常", 10 * GIB)
                self.assertEqual(recommend(hardware, "采访纪录片", "中文方言", "精度")[0], expected)
                self.assertEqual(recommend(hardware, "采访纪录片", "中文方言", "速度")[0], FAST)
                self.assertIsNone(asr_language("中文方言"))

    def test_pressure_only_falls_back_to_installed_model(self):
        self.assertEqual(runtime_model(PRECISE, "偏高", True), FAST)
        self.assertEqual(runtime_model(PRECISE, "未知", True), PRECISE)
        with self.assertRaisesRegex(RuntimeError, "偏高"):
            runtime_model(PRECISE, "偏高", False)
        with self.assertRaisesRegex(RuntimeError, "严重"):
            runtime_model(FAST, "严重", True)

    def test_two_hour_chunk_coverage(self):
        duration = 7200.015
        pauses = [(time - .1, time + .1) for time in range(15, 7200, 15)]
        chunks = compute_vad_chunks(duration, pauses)
        self.assertEqual(chunks[0][0], 0)
        self.assertEqual(chunks[-1][1], duration)
        self.assertTrue(all(0 < (end - start) <= 22 for start, end in chunks))
        self.assertTrue(all(end == next_start for (_, end), (next_start, _) in zip(chunks, chunks[1:])))

    def test_stage_releases_even_after_processing_error(self):
        released = []
        with self.assertRaises(ValueError):
            with speech_stage(object, lambda: released.append(True)) as engine:
                raise ValueError("test")
        self.assertIsNone(engine.backend)
        self.assertEqual(released, [True])


class Response(io.BytesIO):
    def __init__(self, content, status=200, content_range=None):
        super().__init__(content)
        self.status = status
        self.headers = {"Content-Range": content_range}


class ModelStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.content = b"trusted model"
        checksum = hashlib.sha256(self.content).hexdigest()
        file = ModelFile("model.safetensors", len(self.content), checksum)
        self.first = Release("Qwen/Test", "a" * 40, (file,))
        self.second = Release("Qwen/Test", "b" * 40, (file,))
        self.store = ModelStore(self.root, (self.first, self.second))
        self.cancelled = threading.Event()
        self.progress = []
        reserve = patch("cutpilot_downloads.RESERVE", 0)
        reserve.start()
        self.addCleanup(reserve.stop)

    def install(self, release, opener):
        self.store.install(release, self.cancelled, self.progress.append, opener)

    def test_active_model_detects_damage_after_activation(self):
        self.install(self.first, lambda *a, **k: Response(self.content))
        self.store.activate(self.first.repo, self.first.revision)
        directory = self.store.active(self.first.repo)
        (directory / self.first.files[0].name).write_bytes(b"?" * len(self.content))
        self.assertIsNone(self.store.active(self.first.repo))
        self.install(self.first, lambda *a, **k: Response(self.content))
        self.assertEqual(self.store.active(self.first.repo), directory)

    def test_repair_same_size_corruption(self):
        self.install(self.first, lambda *a, **k: Response(self.content))
        path = self.store.directory(self.first) / self.first.files[0].name
        path.write_bytes(b"?" * len(self.content))
        with self.assertRaises(ValueError):
            self.store.activate(self.first.repo, self.first.revision)
        self.install(self.first, lambda *a, **k: Response(self.content))
        self.store.activate(self.first.repo, self.first.revision)
        self.assertEqual(path.read_bytes(), self.content)

    def test_interrupted_download_resumes_in_new_store(self):
        with self.assertRaisesRegex(OSError, "中断"):
            self.install(self.first, lambda *_args, **_kwargs: Response(self.content[:5]))
        self.store = ModelStore(self.root, (self.first, self.second))

        def resume(request, **_kwargs):
            self.assertEqual(request.get_header("Range"), "bytes=5-")
            return Response(self.content[5:], 206, f"bytes 5-{len(self.content) - 1}/{len(self.content)}")

        self.install(self.first, resume)
        self.assertTrue(self.store.installed(self.first))
        self.assertIsNone(self.store.active(self.first.repo))
        self.store.activate(self.first.repo, self.first.revision)
        self.assertEqual(self.store.active(self.first.repo), self.store.directory(self.first))

    def test_bad_range_leaves_partial_unchanged(self):
        with self.assertRaises(OSError):
            self.install(self.first, lambda *_args, **_kwargs: Response(self.content[:5]))
        with self.assertRaisesRegex(OSError, "不匹配"):
            self.install(self.first, lambda *_args, **_kwargs: Response(self.content[5:], 206, "bytes 0-4/13"))
        self.assertFalse(self.store.installed(self.first))
        self.install(self.first, lambda *_args, **_kwargs: Response(self.content))
        self.assertTrue(self.store.installed(self.first))

    def test_modelscope_200_with_content_range_resumes_huggingface_partial(self):
        release = Release(self.first.repo, self.first.revision, self.first.files, "c" * 40)
        self.store = ModelStore(self.root, (release,))
        with self.assertRaisesRegex(OSError, "中断"):
            self.install(release, lambda *_args, **_kwargs: Response(self.content[:5]))

        def resume(request, **_kwargs):
            self.assertIn("modelscope.cn", request.full_url)
            self.assertEqual(request.get_header("Range"), "bytes=5-")
            return Response(self.content[5:], 200, f"bytes 5-{len(self.content) - 1}/{len(self.content)}")

        self.store.install(release, self.cancelled, self.progress.append, resume, source="modelscope")
        self.assertTrue(self.store.installed(release))

    def test_corruption_removed_and_retry_can_install(self):
        with self.assertRaisesRegex(OSError, "SHA-256"):
            self.install(self.first, lambda *_args, **_kwargs: Response(b"?" * len(self.content)))

        def fresh(request, **_kwargs):
            self.assertIsNone(request.get_header("Range"))
            return Response(self.content)

        self.install(self.first, fresh)
        self.assertTrue(self.store.installed(self.first))

    def test_disk_check_precedes_transfer(self):
        with patch("cutpilot_downloads.shutil.disk_usage") as usage:
            usage.return_value.free = len(self.content) - 1
            with self.assertRaisesRegex(OSError, "空间不足"):
                self.install(self.first, lambda *_args, **_kwargs: self.fail("download attempted"))

    def test_cancel_retry_reuse_and_rollback(self):
        def cancel(size):
            if size:
                self.cancelled.set()

        with self.assertRaises(DownloadCancelled):
            self.store.install(self.first, self.cancelled, cancel,
                               lambda *_args, **_kwargs: Response(self.content))
        self.assertFalse(self.store.installed(self.first))
        self.cancelled.clear()
        self.install(self.first, lambda *_args, **_kwargs: self.fail("partial cache not reused"))
        self.install(self.first, lambda *_args, **_kwargs: self.fail("finished cache not reused"))
        self.store.activate(self.first.repo, self.first.revision)
        self.install(self.second, lambda *_args, **_kwargs: Response(self.content))
        self.store.activate(self.second.repo, self.second.revision)
        self.assertEqual(self.store.active(self.second.repo), self.store.directory(self.second))
        self.store.activate(self.first.repo, self.first.revision)
        self.assertEqual(self.store.active(self.first.repo), self.store.directory(self.first))


class SubtitleRangeTests(unittest.TestCase):
    def test_exact_media_end_and_fractional_fps(self):
        for fps in (23.976, 25, 29.97):
            with self.subTest(fps=fps):
                validate_realign_ranges([{"保留": True, "开始(s)": 0., "结束(s)": 2.015}], 2.015, fps)

    def test_all_rows_checked_even_if_cut(self):
        for start, end in ((-0.01, 1), (1, 1), (0, 2.0001), (float("nan"), 1)):
            with self.subTest(start=start, end=end):
                with self.assertRaisesRegex(ValueError, "第 1 句"):
                    validate_realign_ranges([{"保留": False, "开始(s)": start, "结束(s)": end}], 2, 25)


if __name__ == "__main__":
    unittest.main()
