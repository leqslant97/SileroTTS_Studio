"""Паузы в метках глав соответствуют целому числу PCM-отсчётов FFmpeg."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_regressions import studio


class GroupedTimecodeSampleGridTests(unittest.TestCase):
    def test_grouped_fragments_keep_ffmpeg_pause_rounding_and_edge_samples(self):
        rate = 22050
        timeline = studio._timecode_timeline_from_samples(
            ["a", "b", "c", "d"], [2205] * 4,
            [{"title": "Первая", "source_count": 2},
             {"title": "Вторая", "source_count": 2}],
            sample_rate=rate, pause_ms=10, pause_start_ms=10, pause_end_ms=30,
        )
        # atrim=duration округляет 220.5 до 221; крайние паузы используют
        # явный end_sample=round(...), то есть 220 и 662 отсчёта.
        first_end = 220 + 2 * 2205 + 2 * 221
        total = 220 + 4 * 2205 + 3 * 221 + 662
        self.assertAlmostEqual(timeline[0]["start"], 0)
        self.assertAlmostEqual(timeline[0]["end"], first_end / rate, places=12)
        self.assertAlmostEqual(timeline[1]["start"], first_end / rate, places=12)
        self.assertAlmostEqual(timeline[1]["end"], total / rate, places=12)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Нужны FFmpeg и FFprobe")
class M4BPauseSampleGridTests(unittest.TestCase):
    @staticmethod
    def ffmpeg(arguments):
        return subprocess.run(
            [studio.get_ffmpeg_path(), "-v", "error", "-nostdin", *arguments],
            check=True, capture_output=True,
        ).stdout

    def test_m4b_chapters_match_decoded_samples_and_fractional_sample_pauses(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "short.wav"
            self.ffmpeg([
                "-y", "-f", "lavfi", "-i",
                "sine=frequency=731:sample_rate=48000:duration=0.037",
                "-ac", "1", str(source),
            ])
            count = 120
            for rate, pause_ms in ((22050, 10), (44100, 5), (48000, 10)):
                with self.subTest(rate=rate, pause_ms=pause_ms):
                    speech_samples = len(self.ffmpeg([
                        "-i", str(source), "-ar", str(rate), "-ac", "1",
                        "-f", "s16le", "pipe:1",
                    ])) // 2
                    pause_samples = len(self.ffmpeg([
                        "-f", "lavfi", "-i", f"anullsrc=r={rate}:cl=mono",
                        "-af", f"atrim=duration={pause_ms / 1000:.6f}",
                        "-f", "s16le", "pipe:1",
                    ])) // 2
                    self.assertEqual(pause_samples, (rate * pause_ms + 500) // 1000)
                    output = root / f"samples_{rate}.m4b"
                    studio._export_m4b_ffmpeg(
                        [source] * count, output, sample_rate=rate,
                        pause_ms=pause_ms, pause_start_ms=pause_ms,
                        pause_end_ms=3 * pause_ms,
                        chapters=[{"title": f"Глава {i + 1}", "duration": 9}
                                  for i in range(count)],
                    )
                    probe = subprocess.run([
                        studio.get_ffprobe_path(), "-v", "error", "-show_streams",
                        "-show_chapters", "-of", "json", str(output),
                    ], check=True, capture_output=True)
                    data = json.loads(probe.stdout)
                    self.assertEqual(len(data["chapters"]), count)
                    cursor = 0
                    for index, chapter in enumerate(data["chapters"]):
                        self.assertAlmostEqual(float(chapter["start_time"]), cursor / rate, delta=0.00055)
                        cursor += speech_samples
                        if index == 0:
                            cursor += round(rate * pause_ms / 1000)
                        cursor += (pause_samples if index < count - 1
                                   else round(rate * 3 * pause_ms / 1000))
                        self.assertAlmostEqual(float(chapter["end_time"]), cursor / rate, delta=0.00055)
                    audio = next(item for item in data["streams"] if item["codec_type"] == "audio")
                    self.assertAlmostEqual(float(audio["duration"]), cursor / rate, delta=0.001)


if __name__ == "__main__":
    unittest.main()
