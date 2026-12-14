import io
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
import soundfile

from cutpilot_alignment import SAMPLE_RATE, align_source_subtitles, align_subtitle_rows, aligned_range
from cutpilot_project import probe_media
from cutpilot_transcript import comparison_clip


def token(text, start, end):
    return SimpleNamespace(text=text, start_time=start, end_time=end)


def line(start, end, text, keep=True):
    return {"开始(s)": start, "结束(s)": end, "台词内容": text, "保留": keep, "标签": "#金句"}


class AlignmentTests(unittest.TestCase):
    def test_time_is_source_relative_and_frame_quantized(self):
        result = aligned_range([token("校", .48, .64), token("准", .64, .96)],
                               "校准。", 5, 2, 5, 7, 29.97)
        self.assertIsNotNone(result)
        start, end = result
        self.assertLessEqual(start, 5.48)
        self.assertGreaterEqual(end, 5.96)
        self.assertAlmostEqual(start * 30000 / 1001, round(start * 30000 / 1001))
        self.assertAlmostEqual(end * 30000 / 1001, round(end * 30000 / 1001))

    def test_interior_zero_span_allowed_but_unreliable_output_rejected(self):
        valid = [token("一", .1, .3), token("句", .3, .3), token("话", .3, .6)]
        self.assertIsNotNone(aligned_range(valid, "一句话", 0, 1, 0, 1, 25))
        for items in (
            valid[:-1], [*valid[:-1], token("话", .3, 1.1)],
            [*valid[:-1], token("话", .25, .6)], [*valid[:-1], token("话", .4, .4)],
            [*valid[:-1], token("话", .3, float("nan"))],
        ):
            with self.subTest(items=items):
                self.assertIsNone(aligned_range(items, "一句话", 0, 1, 0, 1, 25))

    def test_keeps_cut_rows_and_skips_silence(self):
        rows = [line(0, 2, "校准"), line(2, 3, "剪掉", keep=False), line(3, 4, "没有声音")]
        engine = Mock()
        engine.align.return_value = [token("校", .4, .6), token("准", .6, 1.2)]
        wav = io.BytesIO()
        soundfile.write(wav, np.concatenate((np.full(2 * SAMPLE_RATE, .1), np.zeros(2 * SAMPLE_RATE))),
                        SAMPLE_RATE, format="WAV")
        wav.seek(0)
        with soundfile.SoundFile(wav) as audio, patch("cutpilot_alignment.memory_pressure", return_value="正常"):
            preview = align_subtitle_rows(audio, rows, 4, 25, engine, "Chinese", Mock())
        self.assertEqual(preview.rows[0], line(.32, 1.28, "校准"))
        self.assertEqual(preview.rows[1:], rows[1:])
        self.assertEqual(rows[0], line(0, 2, "校准"))
        self.assertEqual(preview.skipped, {2: "没有足够音量的音轨"})
        engine.align.assert_called_once()

    def test_pressure_aborts_without_mutating_rows(self):
        rows = [line(0, 1, "校准")]
        audio = SimpleNamespace(samplerate=SAMPLE_RATE, channels=1, frames=SAMPLE_RATE)
        with patch("cutpilot_alignment.memory_pressure", return_value="偏高"):
            with self.assertRaisesRegex(RuntimeError, "内存压力"):
                align_subtitle_rows(audio, rows, 1, 25, Mock(), "Chinese", Mock())
        self.assertEqual(rows, [line(0, 1, "校准")])

    def test_comparison_clips_have_subframe_precision_and_source_offset(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / "delayed.mkv"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error",
                            "-f", "lavfi", "-i", "color=size=32x32:rate=25:duration=3",
                            "-itsoffset", "1", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                            "-c:v", "ffv1", "-c:a", "pcm_s16le", str(source)], check=True)
            original, rate = soundfile.read(io.BytesIO(comparison_clip(source, .32, 1.28)))
            aligned, _ = soundfile.read(io.BytesIO(comparison_clip(source, 1.12, 1.28)))
            self.assertEqual((len(original), len(aligned), rate), (15360, 2560, 16000))
            self.assertLess(np.abs(original[:10000]).max(), .001)
            self.assertGreater(np.abs(aligned).max(), .05)
            np.testing.assert_allclose(original[-2560:], aligned)

    def test_delayed_audio_retains_source_timeline_offset(self):
        with TemporaryDirectory() as folder, patch("cutpilot_alignment.memory_pressure", return_value="正常"):
            source = Path(folder) / "delay.mkv"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error",
                            "-f", "lavfi", "-i", "color=size=32x32:rate=25:duration=4",
                            "-itsoffset", "1", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                            "-c:v", "ffv1", "-c:a", "pcm_s16le", str(source)], check=True)
            media = probe_media(source)
            self.assertEqual(media["duration"], 4)

            def align(samples, _text, _language):
                audible = np.flatnonzero(np.abs(samples) > .01)
                start = audible[0] / SAMPLE_RATE
                self.assertAlmostEqual(start, 1, delta=.03)
                return [token("校", start, 1.4), token("准", 1.4, 1.9)]

            engine = Mock()
            engine.align.side_effect = align
            preview = align_source_subtitles(source, [line(0, 2.5, "校准")], 4, 25, engine, "Chinese", Mock())
            self.assertAlmostEqual(preview.rows[0]["开始(s)"], .92, delta=.04)
            self.assertLess(preview.rows[0]["结束(s)"], 2.1)


if __name__ == "__main__":
    unittest.main()
