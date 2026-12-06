"""Регрессионные тесты по итогам независимого аудита 2026-12-05 (без дисплея и сети)."""

import os
import subprocess
import tempfile
import types
import unittest
import wave
import zipfile
from pathlib import Path
from unittest import mock

from test_regressions import studio


class Audit20261205RegressionsTests(unittest.TestCase):
    def test_book_extractor_rejects_oversized_zip_member_before_decompression(self):
        with tempfile.TemporaryDirectory() as td:
            bomb = Path(td) / "oversized.docx"
            with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("word/document.xml", b" " * (2 * 1024 * 1024))
            with mock.patch.object(
                studio.BookExtractor, "MAX_ZIP_MEMBER_UNCOMPRESSED_BYTES", 512 * 1024
            ):
                with self.assertRaisesRegex(ValueError, "превышает допустимый размер"):
                    studio.BookExtractor.extract_docx(str(bomb))

    def test_book_extractor_rejects_suspicious_zip_compression_ratio(self):
        with tempfile.TemporaryDirectory() as td:
            bomb = Path(td) / "ratio.epub"
            # 2 MiB of zeros compresses to ~2 KiB (ratio > 500x)
            with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("OEBPS/ch1.xhtml", b"\x00" * (2 * 1024 * 1024))
            with self.assertRaisesRegex(ValueError, "Подозрительная степень сжатия"):
                studio.BookExtractor.extract_epub(str(bomb))

    def test_book_extractor_rejects_excessive_zip_member_count(self):
        with tempfile.TemporaryDirectory() as td:
            many = Path(td) / "many.epub"
            with zipfile.ZipFile(many, "w", compression=zipfile.ZIP_STORED) as zf:
                for i in range(10):
                    zf.writestr(f"f{i}.txt", b"x")
            with mock.patch.object(studio.BookExtractor, "MAX_ZIP_MEMBERS", 5):
                with self.assertRaisesRegex(ValueError, "слишком много элементов"):
                    studio.BookExtractor.extract_epub(str(many))

    def test_ffprobe_helpers_handle_leading_dash_relative_filename(self):
        with tempfile.TemporaryDirectory() as td:
            dash_wav = Path(td) / "-v.wav"
            with wave.open(str(dash_wav), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(b"\x01\x00" * 12000)

            orig_cwd = os.getcwd()
            try:
                os.chdir(td)
                dur = studio._probe_audio_duration("-v.wav")
                prof = studio._probe_audio_stream_profile("-v.wav")
                app = object.__new__(studio.TTSApp)
                meta = app.get_audio_metadata("-v.wav")
            finally:
                os.chdir(orig_cwd)

            self.assertAlmostEqual(dur, 0.5, delta=0.05)
            self.assertIsNotNone(prof)
            self.assertEqual(prof["sample_rate"], 24000)
            self.assertAlmostEqual(meta["duration"], 0.5, delta=0.05)

    def test_get_audio_metadata_passes_timeout_and_devnull(self):
        app = object.__new__(studio.TTSApp)
        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "-sample.wav"
            wav_path.write_bytes(b"RIFF")
            with mock.patch.object(
                studio.subprocess,
                "check_output",
                return_value=b'{"format": {"duration": "1.25", "tags": {"title": "T"}}, "streams": []}',
            ) as check_out:
                meta = app.get_audio_metadata(str(wav_path))
            self.assertEqual(meta["duration"], 1.25)
            self.assertEqual(meta["title"], "T")
            _, kwargs = check_out.call_args
            self.assertEqual(kwargs.get("timeout"), 30)
            self.assertEqual(kwargs.get("stdin"), subprocess.DEVNULL)
            cmd = check_out.call_args.args[0]
            self.assertEqual(cmd[-1], str(wav_path.resolve()))

    def test_macos_paste_prefers_pbpaste_utf8_over_stale_tk_clipboard(self):
        app = object.__new__(studio.TTSApp)
        app.root = mock.Mock(spec=studio.tk.Misc)
        app.root.clipboard_get.return_value = "Устаревший текст Tk"
        app.root.after_idle.side_effect = lambda fn: fn()

        class FakeEntry(studio.tk.Entry):
            def __init__(self):
                self.inserted = []

            def selection_present(self):
                return False

            def insert(self, index, text):
                self.inserted.append((index, text))

        widget = FakeEntry()
        event = types.SimpleNamespace(widget=widget)

        with mock.patch.object(studio.sys, "platform", "darwin"), \
             mock.patch.object(
                 studio.subprocess,
                 "check_output",
                 return_value="Актуальная кириллица из NSPasteboard",
             ) as pbpaste_mock:
            result = app._paste_clipboard_once(event)

        self.assertEqual(result, "break")
        self.assertEqual(
            widget.inserted,
            [(studio.tk.INSERT, "Актуальная кириллица из NSPasteboard")],
        )
        pbpaste_mock.assert_called_once()
        app.root.clipboard_get.assert_not_called()

    def test_macos_paste_falls_back_to_tk_clipboard_if_pbpaste_fails(self):
        app = object.__new__(studio.TTSApp)
        app.root = mock.Mock(spec=studio.tk.Misc)
        app.root.clipboard_get.return_value = "Резервный текст Tk"
        app.root.after_idle.side_effect = lambda fn: fn()

        class FakeEntry(studio.tk.Entry):
            def __init__(self):
                self.inserted = []

            def selection_present(self):
                return False

            def insert(self, index, text):
                self.inserted.append((index, text))

        widget = FakeEntry()
        event = types.SimpleNamespace(widget=widget)

        with mock.patch.object(studio.sys, "platform", "darwin"), \
             mock.patch.object(
                 studio.subprocess, "check_output", side_effect=OSError("no pbpaste")
             ):
            result = app._paste_clipboard_once(event)

        self.assertEqual(result, "break")
        self.assertEqual(widget.inserted, [(studio.tk.INSERT, "Резервный текст Tk")])


if __name__ == "__main__":
    unittest.main()
