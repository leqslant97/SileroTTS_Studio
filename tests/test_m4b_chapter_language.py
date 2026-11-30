"""Проверяет язык текстовой дорожки глав M4B и её публикацию."""

import json
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_regressions import studio


def _box(kind, payload=b"", *, extended=False, zero_size=False):
    if zero_size:
        return struct.pack(">I4s", 0, kind) + payload
    if extended:
        return struct.pack(">I4sQ", 1, kind, len(payload) + 16) + payload
    return struct.pack(">I4s", len(payload) + 8, kind) + payload


def _track(handler, language, *, version=0, extended=False,
           zero_size_child=False, truncated_mdhd=False):
    language_offset = 20 if version == 0 else 32
    payload_size = language_offset + (2 if truncated_mdhd else 4)
    mdhd_payload = bytearray(payload_size)
    mdhd_payload[0] = version
    if not truncated_mdhd:
        mdhd_payload[language_offset:language_offset + 2] = language
    hdlr = _box(b"hdlr", b"\0" * 8 + handler + b"\0" * 12)
    mdhd = _box(b"mdhd", mdhd_payload)
    children = hdlr + mdhd
    if zero_size_child:
        children += _box(b"free", b"tail", zero_size=True)
    mdia = _box(b"mdia", children)
    track_header_size = 16 if extended else 8
    language_offset_in_track = (
        track_header_size + 8 + len(hdlr) + 8 + language_offset
    )
    return _box(b"trak", mdia, extended=extended), language_offset_in_track


def _mp4(tracks, *, moov_tail=b"", zero_size_mdat=True):
    ftyp = _box(b"ftyp", b"M4B \0\0\0\0M4B ", extended=True)
    moov_payload = b"".join(track for track, _offset in tracks) + moov_tail
    moov = _box(b"moov", moov_payload)
    offsets = []
    cursor = len(ftyp) + 8
    for track, offset in tracks:
        offsets.append(cursor + offset)
        cursor += len(track)
    mdat = _box(b"mdat", b"encoded audio payload\0" * 40,
                zero_size=zero_size_mdat)
    return ftyp + moov + mdat, tuple(offsets)


class M4BChapterLanguageTests(unittest.TestCase):
    def test_patches_only_text_mdhd_v0_and_v1_with_extended_and_zero_size_boxes(self):
        tracks = [
            _track(b"soun", b"\x4a\xb3", version=0),
            _track(b"text", b"\x15\xc7", version=0, extended=True,
                   zero_size_child=True),
            _track(b"text", b"\x4a\xb3", version=1),
            _track(b"sbtl", b"\x15\xc7", version=1),
        ]
        original, offsets = _mp4(tracks)
        expected = bytearray(original)
        expected[offsets[1]:offsets[1] + 2] = b"\x4a\xb3"
        expected[offsets[2]:offsets[2] + 2] = b"\x4a\xb3"

        with tempfile.TemporaryDirectory() as tempdir:
            path = Path(tempdir) / "chapters.m4b"
            path.write_bytes(original)

            changed = studio._set_m4b_chapter_language(path, "ru")

            self.assertEqual(changed, 2)
            self.assertEqual(path.read_bytes(), bytes(expected))

    def test_non_text_tracks_are_untouched_and_missing_text_is_a_noop(self):
        tracks = [
            _track(b"soun", b"\x4a\xb3"),
            _track(b"sbtl", b"\x15\xc7", version=1),
        ]
        original, _offsets = _mp4(tracks)
        with tempfile.TemporaryDirectory() as tempdir:
            path = Path(tempdir) / "without-chapter-track.m4b"
            path.write_bytes(original)

            changed = studio._set_m4b_chapter_language(path, "en")

            self.assertEqual(changed, 0)
            self.assertEqual(path.read_bytes(), original)

    def test_large_mdat_is_skipped_without_reading_or_copying_audio(self):
        original, _offsets = _mp4([_track(b"text", b"\x15\xc7")])
        with tempfile.TemporaryDirectory() as tempdir:
            path = Path(tempdir) / "large-book.m4b"
            path.write_bytes(original)
            with path.open("r+b") as file:
                file.truncate(8 * 1024 * 1024)
            read_sizes = []
            real_open = open

            class BoundedReader:
                def __init__(self, *args, **kwargs):
                    self.file = real_open(*args, **kwargs)

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    self.file.close()

                def __getattr__(self, name):
                    return getattr(self.file, name)

                def read(self, size=-1):
                    self_test.assertGreaterEqual(size, 0)
                    self_test.assertLessEqual(size, 8)
                    read_sizes.append(size)
                    return self.file.read(size)

            self_test = self
            with mock.patch.object(studio, "open", BoundedReader, create=True):
                self.assertEqual(studio._set_m4b_chapter_language(path, "ru"), 1)
            self.assertLess(sum(read_sizes), 512)
            self.assertEqual(path.stat().st_size, 8 * 1024 * 1024)

    def test_malformed_boxes_and_truncated_mdhd_do_not_partially_patch(self):
        valid_text_track = _track(b"text", b"\x15\xc7")
        malformed, _offsets = _mp4(
            [valid_text_track], moov_tail=b"\0\0\0\x07broken"
        )
        truncated, _offsets = _mp4([
            valid_text_track,
            _track(b"text", b"\0\0", truncated_mdhd=True),
        ])
        out_of_bounds = b"\0\0\0\x30moov" + b"short"

        with tempfile.TemporaryDirectory() as tempdir:
            for index, original in enumerate((malformed, truncated, out_of_bounds)):
                with self.subTest(case=index):
                    path = Path(tempdir) / f"broken-{index}.m4b"
                    path.write_bytes(original)

                    with self.assertRaises(ValueError):
                        studio._set_m4b_chapter_language(path, "ru")

                    self.assertEqual(path.read_bytes(), original)

    def test_malformed_ffmpeg_output_is_not_published(self):
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            source = root / "source.wav"
            source.write_bytes(b"source placeholder")
            output = root / "book.m4b"
            output.write_bytes(b"previous published book")

            def write_stage(_sources, destination, **_kwargs):
                Path(destination).write_bytes(b"encoded stage")

            def write_malformed_output(command, **_kwargs):
                Path(command[-1]).write_bytes(b"bad MP4")

            with mock.patch.object(studio, "_export_merged_audio_ffmpeg",
                                   side_effect=write_stage), \
                 mock.patch.object(studio, "_run_ffmpeg_checked",
                                   side_effect=write_malformed_output):
                with self.assertRaises(ValueError):
                    studio._export_m4b_ffmpeg(
                        (source,), output,
                        chapters=({"title": "Глава", "duration": 0.2},),
                    )

            self.assertEqual(output.read_bytes(), b"previous published book")
            self.assertEqual(list(root.glob(".*.tmp.m4b")), [])

    def test_cancellation_after_ffmpeg_keeps_previous_publication(self):
        source_mp4, _offsets = _mp4([_track(b"soun", b"\x4a\xb3")])
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            source = root / "source.wav"
            source.write_bytes(b"source placeholder")
            output = root / "book.m4b"
            output.write_bytes(b"previous published book")
            state = {"cancelled": False}

            def write_stage(_sources, destination, **_kwargs):
                Path(destination).write_bytes(b"encoded stage")

            def finish_ffmpeg(command, **_kwargs):
                Path(command[-1]).write_bytes(source_mp4)
                state["cancelled"] = True

            with mock.patch.object(studio, "_export_merged_audio_ffmpeg",
                                   side_effect=write_stage), \
                 mock.patch.object(studio, "_run_ffmpeg_checked",
                                   side_effect=finish_ffmpeg):
                with self.assertRaises(InterruptedError):
                    studio._export_m4b_ffmpeg(
                        (source,), output,
                        chapters=({"title": "Глава", "duration": 0.2},),
                        cancelled=lambda: state["cancelled"],
                    )

            self.assertEqual(output.read_bytes(), b"previous published book")
            self.assertEqual(list(root.glob(".*.tmp.m4b")), [])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "Нужны FFmpeg и FFprobe")
class M4BChapterLanguageIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.directory = Path(cls.temporary.name)
        cls.sources = []
        for index, (frequency, duration) in enumerate(((440, 0.25), (660, 0.4))):
            source = cls.directory / f"chapter-{index + 1}.wav"
            subprocess.run(
                [studio.get_ffmpeg_path(), "-y", "-v", "error", "-f", "lavfi",
                 "-i", f"sine=frequency={frequency}:sample_rate=48000:duration={duration}",
                 "-ac", "1", "-c:a", "pcm_s16le", str(source)],
                check=True, capture_output=True,
            )
            cls.sources.append(source)

    def _probe(self, path):
        result = subprocess.run(
            [studio.get_ffprobe_path(), "-v", "error", "-show_streams",
             "-show_chapters", "-of", "json", str(path)],
            check=True, capture_output=True, text=True,
        )
        return json.loads(result.stdout)

    def test_default_and_tag_language_reach_audio_and_chapter_track(self):
        chapters = (
            {"title": "Первая глава", "duration": 0.25},
            {"title": "Вторая глава", "duration": 0.4},
        )
        for name, tags, expected_language in (
            ("default", None, "rus"),
            ("tag", {"language": "en"}, "eng"),
        ):
            with self.subTest(language=expected_language):
                output = self.directory / f"{name}.m4b"
                studio._export_m4b_ffmpeg(
                    self.sources, output, chapters=chapters, tags=tags,
                )

                probe = self._probe(output)
                audio = next(s for s in probe["streams"]
                             if s.get("codec_type") == "audio")
                chapter_track = next(s for s in probe["streams"]
                                     if s.get("codec_type") == "data")
                self.assertEqual(audio["tags"]["language"], expected_language)
                self.assertEqual(chapter_track["tags"]["language"], expected_language)
                self.assertEqual(
                    [chapter["tags"]["title"] for chapter in probe["chapters"]],
                    ["Первая глава", "Вторая глава"],
                )
                self.assertEqual(len(probe["chapters"]), 2)
                self.assertAlmostEqual(float(probe["chapters"][0]["start_time"]),
                                       0.0, delta=0.001)
                self.assertAlmostEqual(float(probe["chapters"][0]["end_time"]),
                                       0.25, delta=0.001)
                self.assertAlmostEqual(float(probe["chapters"][1]["start_time"]),
                                       0.25, delta=0.001)
                self.assertAlmostEqual(float(probe["chapters"][1]["end_time"]),
                                       0.65, delta=0.001)


if __name__ == "__main__":
    unittest.main()
