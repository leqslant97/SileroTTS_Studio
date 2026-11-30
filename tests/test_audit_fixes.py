"""Regression tests for code, security, and UI audit fixes."""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_regressions import studio


class AuditCoreAndSecurityTests(unittest.TestCase):
    def test_matching_normalizer_profile_entry_matches_builtin_tts_and_safe(self):
        cfg = studio.normalize_config(copy.deepcopy(studio.DEFAULT_CONFIG))
        matched_tts = studio.matching_normalizer_profile_entry(cfg)
        self.assertIsNotNone(matched_tts)
        self.assertEqual(matched_tts["id"], "builtin:tts")

        safe_profile = next(
            e["profile"]
            for e in studio.builtin_normalizer_profile_entries()
            if e["id"] == "builtin:safe"
        )
        safe_cfg = studio.apply_normalizer_profile(cfg, safe_profile)
        matched_safe = studio.matching_normalizer_profile_entry(safe_cfg)
        self.assertIsNotNone(matched_safe)
        self.assertEqual(matched_safe["id"], "builtin:safe")

    def test_escape_ffmetadata_value_and_chapters_validation(self):
        self.assertEqual(
            studio.escape_ffmetadata_value("a\\b=c;d#e\r\nnext"),
            "a\\\\b\\=c\\;d\\#e\\\nnext",
        )
        meta = studio.build_ffmetadata_chapters(
            [{"title": "Глава 1", "start": 0.0, "end": 5.0}],
            metadata={"my=key": "val\n2"},
        )
        self.assertIn("my\\=key=val\\\n2", meta)
        with self.assertRaises(ValueError):
            studio.build_ffmetadata_chapters([{"title": "Bad", "start": 10.0, "end": 5.0}])

    def test_glossary_regex_preserves_literal_tab_character(self):
        proc = object.__new__(studio.TTSProcessor)
        proc.load_glossary_data({"regex_rules": [{"pattern": r"foo", "repl": "a\tb"}]})
        self.assertEqual(proc.apply_regex_rules("foo"), "a\tb")

        proc.load_glossary_data(
            {"regex_rules": [{"pattern": r"foo", "repl": "a\tb", "verbatim": True}]}
        )
        segments = proc._apply_verbatim_regex_segments([("foo", False)])
        self.assertEqual(segments, [("a\tb", True)])

    def test_concat_manifest_rejects_newline_injection(self):
        with self.assertRaises(ValueError):
            studio._create_ffmpeg_concat_manifest(["/tmp/evil\nfile '/etc/passwd'"])

    def test_redact_api_token_handles_json_escaped_and_url_userinfo(self):
        token = 'sec"ret\\tok'
        msg = f'payload={json.dumps({"token": token})} url=https://user:pass@example.com/api'
        redacted = studio._redact_api_token(msg, token)
        self.assertNotIn(token, redacted)
        self.assertNotIn(json.dumps(token)[1:-1], redacted)
        self.assertNotIn("user:pass", redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_validate_filename_template_caps_width_specifier(self):
        studio.validate_filename_template("{num:03d}_{num:00d}_{num:10:03d}_{num:auto}", {"num"})
        with self.assertRaises(studio.TemplateError):
            studio.validate_filename_template("{num:0999999999d}", {"num"})

    def test_timecode_preset_tolerates_incomplete_braces(self):
        self.assertEqual(studio.timecode_preset_for_template("{start:youtube"), "custom")

    def test_validate_timecode_timeline_reports_both_warnings(self):
        warnings = studio.validate_timecode_timeline(
            [
                {"start": 0.0, "end": 5.0, "duration": 5.0, "title": "Short"},
                {"start": 5.0, "end": 5.0, "duration": 0.0, "title": "Dup"},
                {"start": 5.0, "end": 20.0, "duration": 15.0, "title": "SameSecond"},
            ],
            preset=studio.TIMECODE_PRESET_YOUTUBE,
        )
        self.assertTrue(any("возрастать" in w for w in warnings))
        self.assertTrue(any("10 секунд" in w for w in warnings))

    def test_timecode_timeline_from_samples_clamps_end_ge_start(self):
        timeline = studio._timecode_timeline_from_samples(
            ["a.wav", "b.wav"],
            [48000, 48000],
            [{"title": "A", "source_count": 1}, {"title": "B", "source_count": 1}],
            sample_rate=48000,
            output_samples=40000,
        )
        self.assertGreaterEqual(timeline[-1]["end"], timeline[-1]["start"])

    def test_sanitize_filename_component_checks_reserved_after_truncation_and_strips_del(self):
        self.assertNotEqual(
            studio.sanitize_filename_component("CON_extra", max_length=3).upper(),
            "CON",
        )
        self.assertNotIn("\x7f", studio.sanitize_filename_component("ab\x7fcd"))

    def test_render_book_import_filename_preserves_prefix_before_slash_with_txt(self):
        name = studio.render_book_import_filename(
            "{author} - {title}.txt",
            book_name="Book",
            chapter_title="Глава 1",
            author="Иванов/Петров",
            chapter_position=1,
            chapter_count=1,
        )
        self.assertIn("Иванов_Петров", name)
        self.assertTrue(name.endswith(".txt"))

    def test_create_zip_archive_atomic_rejects_symlink_and_preserves_dotted_stem(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            src.mkdir()
            (src / "a.txt").write_text("ok", encoding="utf-8")

            out = studio.create_zip_archive_atomic(src, root / "backup_2026.11.28")
            self.assertEqual(out.name, "backup_2026.11.28.zip")
            self.assertTrue(out.is_file())

            target = root / "victim.zip"
            target.write_bytes(b"keep")
            link = root / "link.zip"
            try:
                os.symlink(target, link)
            except OSError:
                if os.name != "nt":
                    raise
                canonical_link = link.parent.resolve() / link.name
                with mock.patch.object(
                    Path, "is_symlink", autospec=True,
                    side_effect=lambda path: path == canonical_link,
                ):
                    with self.assertRaises(ValueError):
                        studio.create_zip_archive_atomic(src, link)
            else:
                with self.assertRaises(ValueError):
                    studio.create_zip_archive_atomic(src, link)
            self.assertEqual(target.read_bytes(), b"keep")

    def test_normalize_config_strips_url_rejects_bool_and_validates_steps(self):
        cfg = studio.normalize_config(
            {
                "api_url": "  https://iq3g.silero.ai/enhanced_voice  ",
                "pause_sentence": True,
                "fx_speed": False,
                "api_steps": "invalid_steps",
            }
        )
        self.assertEqual(cfg["api_url"], "https://iq3g.silero.ai/enhanced_voice")
        self.assertEqual(cfg["pause_sentence"], studio.DEFAULT_CONFIG["pause_sentence"])
        self.assertEqual(cfg["fx_speed"], studio.DEFAULT_CONFIG["fx_speed"])
        self.assertEqual(cfg["api_steps"], studio.DEFAULT_CONFIG["api_steps"])

    def test_ffmpeg_audio_effect_filters_clamps_asetrate_and_aecho(self):
        filters = studio._ffmpeg_audio_effect_filters(
            speed=1.0, pitch=1e-7, echo=True, echo_delay=0, echo_decay=5.0, sample_rate=48000
        )
        self.assertIn("asetrate=1", filters)
        self.assertIn("aecho=0.8:0.8:1:1.0", filters)

    def test_zero_ms_pauses_are_skipped_in_synthesis_tasks(self):
        proc = object.__new__(studio.TTSProcessor)
        proc.cfg = copy.deepcopy(studio.DEFAULT_CONFIG)
        proc.cfg.update(
            synthesis_mode="full",
            pause_separator=0,
            pause_paragraph=0,
            pause_speech=0,
            pause_colon=0,
            text_is_prepared=True,
            separator_symbols="***",
        )
        proc.is_stopped = False
        proc.separators = ["***"]
        proc.glossary = studio.empty_glossary_data()
        proc.glossary_regex = []
        proc._normalization_context_cache = {}
        tasks = proc._build_synthesis_tasks("Первый абзац.\n***\nВторой абзац.")
        self.assertFalse(any(t[0] == "__SILENCE__" and t[1] == 0 for t in tasks))

    def test_book_extractor_hardening_epub_fb2_and_cp1251_txt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fb2 = root / "no_body.fb2"
            fb2.write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                "<FictionBook><description><title-info><book-title>Title</book-title></title-info></description>"
                "<binary id='c.jpg'>BASE64DATA</binary><p>Текст книги</p></FictionBook>",
                encoding="utf-8",
            )
            chapters, _author = studio.BookExtractor.extract_fb2(fb2)
            self.assertNotIn("BASE64DATA", chapters[0][1])
            self.assertIn("Текст книги", chapters[0][1])

            txt = root / "win.txt"
            txt.write_bytes("Глава 1\nПривет из CP1251!".encode("cp1251"))
            parts = studio.BookExtractor.split_txt_by_regex(txt, r"^Глава \d+")
            self.assertIn("Привет из CP1251!", parts[0][1])

    def test_sqlite_non_runtime_replace_rejected_and_stage_cleans_writer_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            src.mkdir()
            source_json = src / "sentence_cache.json"
            source_json.write_text("{}", encoding="utf-8")
            dest = root / "out" / "staged.sqlite"
            dest.parent.mkdir()
            studio.stage_sqlite_cache_metadata(source_json, dest)
            leftover_locks = list(dest.parent.glob("*.writer.lock"))
            self.assertEqual(leftover_locks, [])

            idx = studio.SQLiteCacheIndex(dest, runtime=False)
            try:
                with self.assertRaises(RuntimeError):
                    idx.replace_audio_file("a.ogg", dest, "opus")
            finally:
                idx.close()


class AuditUIHelperTests(unittest.TestCase):
    def test_dialog_mousewheel_and_template_preset(self):
        app = object.__new__(studio.TTSApp)
        canvas = mock.Mock()
        canvas.winfo_exists.return_value = True
        canvas.winfo_height.return_value = 100
        canvas.winfo_children.return_value = []
        inner = mock.Mock()
        inner.winfo_reqheight.return_value = 400
        toplevel = mock.Mock()
        bound = {}
        toplevel.bind.side_effect = lambda seq, fn, add=None: bound.setdefault(seq, fn)
        app._bind_dialog_canvas_mousewheel(toplevel, canvas, inner)
        event = mock.Mock(widget=canvas, delta=-1, num=None)
        bound["<MouseWheel>"](event)
        canvas.yview_scroll.assert_called_with(1, "units")

        presets = dict(studio.TEMPLATE_HELPER_CONTEXTS["m4b_tree_split"]["presets"])
        self.assertEqual(presets["Название части"], "{group}. Часть {part}")


if __name__ == "__main__":
    unittest.main()
