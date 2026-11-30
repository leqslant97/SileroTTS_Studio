"""Границы парсеров книг, шаблонов и локального экспорта перед выпуском."""

import copy
import json
import os
import subprocess
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest import mock

from test_regressions import studio


class TemplateBoundaryTests(unittest.TestCase):
    def test_plain_width_is_bounded_in_validation_and_rendering(self):
        context = {"title": "Глава", "parts": 2, "chapter_count": 3,
                   "first_index": 1, "volume_chapter_count": 2}
        for field in context:
            template = "{" + field + ":181}"
            with self.subTest(field=field, stage="validate"):
                with self.assertRaises(studio.TemplateError):
                    studio.validate_filename_template(template, context)
            for render in (studio.render_output_file_template,
                           studio.render_m4b_part_template,
                           studio.render_m4b_chapter_title):
                with self.subTest(field=field, render=render.__name__):
                    with self.assertRaises(studio.TemplateError):
                        render(template, context)

    def test_unconsumed_counter_spec_cannot_become_python_width(self):
        with self.assertRaises(studio.TemplateError):
            studio.render_template_with_counter_starts(
                "{num:181}", {"num": 1}, {"num"},
            )
        # В метках частей chapter задаёт ширину; в имени файла он задаёт старт.
        with self.assertRaises(studio.TemplateError):
            studio.render_m4b_part_template("{chapter:181}", {"chapter": 1})
        self.assertEqual(studio.render_output_file_template(
            "{chapter:181}", {"chapter": 1}), "181")

    def test_large_starts_and_small_widths_keep_their_meaning(self):
        for width in (3, 9, 10, 12, 180):
            with self.subTest(width=width):
                self.assertEqual(studio.render_output_file_template(
                    "{parts:" + str(width) + "}", {"parts": 2}), format(2, str(width)))
        self.assertEqual(studio.render_output_file_template(
            "{index:123456}-{parts:3}", {"index": 2, "parts": 2}),
            "123457-  2")
        self.assertEqual(studio.render_m4b_chapter_title(
            "{global_index:123456}", {"global_index": 1}), "123456")
        self.assertEqual(studio.render_book_import_filename(
            "{num:123456}", book_name="Книга", chapter_title="Глава"),
            "123456.txt")


class BookParserBoundaryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_fb2_parser_failure_does_not_retry_with_default_parser(self):
        from lxml import etree

        path = self.root / "book.fb2"
        path.write_text("<FictionBook><body><p>Текст.</p></body></FictionBook>",
                        encoding="utf-8")
        with (mock.patch.object(etree, "XMLParser", side_effect=RuntimeError("parser failed")),
              mock.patch.object(studio, "BeautifulSoup") as parse):
            with self.assertRaisesRegex(RuntimeError, "parser failed"):
                studio.BookExtractor.extract_fb2(path)
        parse.assert_not_called()

    def test_fb2_without_xml_root_is_reported_as_invalid(self):
        path = self.root / "empty.fb2"
        path.write_text("<?xml version='1.0'?><!-- empty -->", encoding="utf-8")
        with self.assertRaises(ValueError):
            studio.BookExtractor.extract_fb2(path)

    def test_fb2_resource_limit_never_publishes_partial_book(self):
        from contextlib import ExitStack
        from lxml import etree

        path = self.root / "nested.fb2"
        path.write_text(
            "<FictionBook><body><p>Before.</p><section><p>Middle.</p></section>"
            "<p>After.</p></body></FictionBook>", encoding="utf-8",
        )
        output = self.root / "output"
        output.mkdir()
        sentinel = output / "kept.txt"
        sentinel.write_text("keep", encoding="utf-8")
        partial_xml = b"<FictionBook><body><p>Before.</p></body></FictionBook>"
        partial_root = etree.fromstring(partial_xml)
        parse_soup = studio.BeautifulSoup
        # Моделируем усечение обычной книги, не полагаясь на предел конкретного libxml2.
        for stage in ("tree", "soup"):
            for error_type, message in (
                (etree.ErrorTypes.ERR_RESOURCE_LIMIT, "Resource limit exceeded"),
                (etree.ErrorTypes.ERR_INTERNAL_ERROR,
                 "Excessive depth in document: use XML_PARSE_HUGE option"),
                (etree.ErrorTypes.ERR_INTERNAL_ERROR, "internal error: Huge input lookup"),
            ):
                with self.subTest(stage=stage, message=message), ExitStack() as stack:
                    errors = [mock.Mock(type=error_type, message=message)]
                    partial_soup = parse_soup(partial_xml, "xml")
                    if stage == "tree":
                        stack.enter_context(mock.patch.object(
                            etree, "XMLParser", return_value=mock.Mock(error_log=errors),
                        ))
                        stack.enter_context(mock.patch.object(
                            etree, "fromstring", return_value=partial_root,
                        ))
                        parse = stack.enter_context(mock.patch.object(
                            studio, "BeautifulSoup", return_value=partial_soup,
                        ))
                    else:
                        partial_soup.builder.parser = mock.Mock(feed_error_log=errors)
                        stack.enter_context(mock.patch.object(
                            studio, "BeautifulSoup", return_value=partial_soup,
                        ))
                    with self.assertLogs(level="ERROR"):
                        result = studio.BookExtractor.import_files([path], output, "{num}")
                    self.assertIsNotNone(result[0]["error"])
                    self.assertEqual(result[0]["saved_files"], [])
                    self.assertEqual(list(output.iterdir()), [sentinel])
                    self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
                    if stage == "tree":
                        parse.assert_not_called()

    def test_fb2_nested_book_is_complete_or_not_published(self):
        path = self.root / "nested.fb2"
        path.write_text(
            "<FictionBook><body><p>Before.</p>" + "<section>" * 260
            + "<p>Deep text.</p>" + "</section>" * 260
            + "<p>After.</p></body></FictionBook>", encoding="utf-8",
        )
        output = self.root / "output"
        output.mkdir()
        sentinel = output / "kept.txt"
        sentinel.write_text("keep", encoding="utf-8")
        result = studio.BookExtractor.import_files([path], output, "{num}")
        if result[0]["error"] is None:
            self.assertEqual("\n".join(
                (output / name).read_text(encoding="utf-8")
                for name in result[0]["saved_files"]
            ), "Before.\nDeep text.\nAfter.")
        else:
            self.assertEqual(result[0]["saved_files"], [])
            self.assertEqual(list(output.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")

    def test_fb2_complete_parse_imports_all_text(self):
        path = self.root / "complete.fb2"
        path.write_text(
            "<FictionBook><body><p>Before.</p><section><section><p>Middle.</p>"
            "</section></section><p>After.</p></body></FictionBook>", encoding="utf-8",
        )
        output = self.root / "output"
        result = studio.BookExtractor.import_files([path], output, "{num}")
        self.assertIsNone(result[0]["error"])
        self.assertEqual(len(result[0]["saved_files"]), 3)
        self.assertEqual("\n".join(
            (output / name).read_text(encoding="utf-8")
            for name in result[0]["saved_files"]
        ), "Before.\nMiddle.\nAfter.")

    def test_fb2_recoverable_markup_keeps_all_text(self):
        path = self.root / "repairable.fb2"
        path.write_text(
            "<FictionBook><body><p>First.</p><p>Last.</body></FictionBook>",
            encoding="utf-8",
        )
        self.assertEqual(studio.BookExtractor.extract_fb2(path), (
            [("Книга", "First.\nLast.")], "",
        ))

    def test_fb2_recovered_internal_markup_error_does_not_discard_full_book(self):
        from lxml import etree

        path = self.root / "recovered.fb2"
        raw = b"<FictionBook><body><p>First.</p><p>Last.</p></body></FictionBook>"
        path.write_bytes(raw)
        root = etree.fromstring(raw)
        error = mock.Mock(type=etree.ErrorTypes.ERR_INTERNAL_ERROR,
                          message="xmlParseStartTag: problem parsing attributes")
        with (mock.patch.object(etree, "XMLParser",
                                return_value=mock.Mock(error_log=[error])),
              mock.patch.object(etree, "fromstring", return_value=root)):
            self.assertEqual(studio.BookExtractor.extract_fb2(path), (
                [("Книга", "First.\nLast.")], "",
            ))

    def test_fb2_cp1251_keeps_text_author_and_ignores_binary(self):
        from lxml import etree

        path = self.root / "legacy.fb2"
        path.write_bytes((
            '<?xml version="1.0" encoding="windows-1251"?>'
            '<FictionBook><description><title-info><author><first-name>Иван</first-name>'
            '<last-name>Петров</last-name></author></title-info></description>'
            '<binary>IMAGE_DATA</binary><p>Обычный текст.</p></FictionBook>'
        ).encode("cp1251"))
        parser = etree.XMLParser
        with mock.patch.object(etree, "XMLParser", wraps=parser) as create_parser:
            chapters, author = studio.BookExtractor.extract_fb2(path)
        self.assertEqual((chapters, author), ([("Книга", "Обычный текст.")], "Иван Петров"))
        flags = create_parser.call_args_list[0].kwargs
        self.assertEqual({key: flags[key] for key in
                          ("resolve_entities", "no_network", "load_dtd")},
                         {"resolve_entities": False, "no_network": True, "load_dtd": False})

    def test_epub_excludes_nonreading_html_and_preserves_body(self):
        item = studio.epub.EpubHtml(uid="chapter", file_name="chapter.xhtml")
        item.content = (b"<html><head><title>HEAD</title></head><body>"
                        b"<style>STYLE</style><script>SCRIPT</script>"
                        b"<noscript>FALLBACK</noscript><template>TEMPLATE</template>"
                        b"<p>Visible <em>text</em>.</p></body></html>")
        book = mock.Mock()
        book.get_metadata.return_value = []
        book.get_items.return_value = [item]
        book.spine = [(item.id, "yes")]
        book.toc = (studio.epub.Link(item.file_name, "Chapter", item.id),)
        with mock.patch.object(studio.epub, "read_epub", return_value=book):
            self.assertEqual(studio.BookExtractor.extract_epub("book.epub"),
                             ([("Chapter", "Visible text.")], ""))

    def test_import_unicode_names_fit_filesystem_and_keep_collisions(self):
        chapters = [("Глава", "Первый текст."), ("Глава", "Второй текст.")]
        output = self.root / "output"
        output.mkdir()
        (output / "kept.txt").mkdir()
        saved = studio.BookExtractor.save_chapters(
            chapters, output, "К" * 170 + ".epub", "{name}",
        )
        self.assertEqual(len(set(saved)), 2)
        self.assertTrue(all(len(name.encode("utf-8")) <= 240 for name in saved))
        self.assertEqual([(output / name).read_text(encoding="utf-8") for name in saved],
                         [text for _title, text in chapters])
        self.assertTrue((output / "kept.txt").is_dir())


class AudioBoundaryTests(unittest.TestCase):
    def test_pitch_timeline_uses_same_rounded_rate_as_filter(self):
        sample_rate, pitch = 48000, 1.00002
        rate = int(next(value.split("=", 1)[1] for value in
                        studio._ffmpeg_audio_effect_filters(pitch=pitch,
                                                          sample_rate=sample_rate)
                        if value.startswith("asetrate=")))
        timeline = studio._timecode_timeline_from_samples(
            ["first.wav", "last.wav"], [sample_rate * 36000, sample_rate],
            [{"title": "First"}, {"title": "Last"}],
            sample_rate=sample_rate, pitch=pitch,
        )
        self.assertAlmostEqual(timeline[1]["start"], 36000 * pitch * sample_rate / rate,
                               places=8)

    def test_lossless_bitrate_does_not_become_auto_lossy_target(self):
        for codec in ("pcm_s16le", "pcm_s24be", "pcm_f32le", "flac", "alac"):
            with self.subTest(codec=codec):
                profile = studio._select_merge_audio_profile(
                    ["input"], "mp3", _probed_profiles=[{
                        "codec": codec, "sample_rate": 48000,
                        "channels": 1, "bitrate": 2304000,
                    }],
                )
                self.assertIsNone(profile["bitrate"])


class CoverSnapshotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.snapshots = self.root / "snapshots"
        patch = mock.patch.object(studio, "SESSION_TEMP_DIR", self.snapshots)
        patch.start()
        self.addCleanup(patch.stop)

    def test_snapshot_uses_open_file_when_selected_path_is_renamed(self):
        cover = self.root / "cover.png"
        original = b"\x89PNG\r\n\x1a\noriginal cover"
        cover.write_bytes(original)
        replacement = self.root / "edited.png"
        replacement.write_bytes(b"\x89PNG\r\n\x1a\nedited cover")
        copyfileobj = studio.shutil.copyfileobj

        def copy_opened(source, output):
            try:
                os.replace(replacement, cover)
            except PermissionError:
                if os.name != "nt":
                    raise
                # Windows может удерживать запись каталога до закрытия источника.
                self.assertEqual(cover.read_bytes(), original)
            copyfileobj(source, output)

        with mock.patch.object(studio.shutil, "copyfileobj", side_effect=copy_opened):
            snapshot = studio._snapshot_export_cover(cover)
        if replacement.exists():
            os.replace(replacement, cover)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.read_bytes(), original)
        self.assertNotEqual(cover.read_bytes(), original)
        self.assertEqual(studio._cover_mime_type(snapshot), "image/png")

    def test_edit_during_copy_skips_cover_and_cleans_snapshot(self):
        cover = self.root / "cover.jpg"
        cover.write_bytes(b"\xff\xd8\xfforiginal cover")
        copyfileobj = studio.shutil.copyfileobj

        def copy_and_edit(source, output):
            copyfileobj(source, output)
            cover.write_bytes(b"\xff\xd8\xffedited cover with another size")

        with (mock.patch.object(studio.shutil, "copyfileobj", side_effect=copy_and_edit),
              self.assertLogs(level="WARNING")):
            self.assertIsNone(studio._snapshot_export_cover(cover))
        self.assertEqual(list(self.snapshots.iterdir()), [])
        self.assertIn(b"edited cover", cover.read_bytes())

    def test_no_cover_missing_file_and_directory_create_no_snapshot(self):
        self.assertIsNone(studio._snapshot_export_cover(None))
        with self.assertLogs(level="WARNING"):
            self.assertIsNone(studio._snapshot_export_cover(self.root / "absent.png"))
            self.assertIsNone(studio._snapshot_export_cover(self.root))
        self.assertFalse(self.snapshots.exists())

    def test_explicit_symlink_to_regular_cover_remains_supported(self):
        cover = self.root / "cover.png"
        cover.write_bytes(b"\x89PNG\r\n\x1a\nordinary cover")
        link = self.root / "selected.png"
        try:
            link.symlink_to(cover)
        except OSError as exc:
            self.skipTest(f"Символические ссылки недоступны: {exc}")
        snapshot = studio._snapshot_export_cover(link)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.read_bytes(), cover.read_bytes())

    def test_m4b_failure_cleans_cover_snapshot_and_keeps_existing_output(self):
        cover = self.root / "cover.jpg"
        cover.write_bytes(b"\xff\xd8\xffordinary cover")
        source = self.root / "source.wav"
        source.write_bytes(b"ordinary source")
        output = self.root / "book.m4b"
        output.write_bytes(b"previous complete output")
        with mock.patch.object(studio, "_export_merged_audio_ffmpeg", side_effect=RuntimeError("stopped")):
            with self.assertRaisesRegex(RuntimeError, "stopped"):
                studio._export_m4b_ffmpeg([source], output, chapters=[("Chapter", .1)], cover=cover)
        self.assertEqual(output.read_bytes(), b"previous complete output")
        self.assertEqual(list(self.snapshots.iterdir()), [])

    def test_busy_cover_cleanup_preserves_the_encoder_error(self):
        cover = self.root / "cover.png"
        cover.write_bytes(b"ordinary selected image")
        source = self.root / "source.wav"
        source.touch()
        unlink = Path.unlink

        def unlink_unless_busy(path, *args, **kwargs):
            if path.parent == self.snapshots and path.name.startswith("cover_"):
                raise PermissionError("cover is busy")
            return unlink(path, *args, **kwargs)

        with (
            mock.patch.object(Path, "unlink", unlink_unless_busy),
            mock.patch.object(studio, "_export_merged_audio_ffmpeg", side_effect=RuntimeError("encoding stopped")),
            self.assertLogs(level="WARNING") as captured,
            self.assertRaisesRegex(RuntimeError, "encoding stopped"),
        ):
            studio._export_m4b_ffmpeg([source], self.root / "out.m4b",
                                      chapters=[("Chapter", .1)], cover=cover)
        self.assertIn("cover is busy", " ".join(captured.output))


class LocalFfmpegBoundaryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def make_wav(self, name="source.wav", *, sample_rate=48000):
        path = self.root / name
        with wave.open(str(path), "wb") as output:
            output.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
            output.writeframes(b"\x00\x00" * (sample_rate // 10))
        return path

    def run_process(self, command):
        return subprocess.run(command, check=True, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=30)

    def probe(self, path):
        return json.loads(self.run_process([
            studio.get_ffprobe_path(), "-v", "error", "-show_format",
            "-show_chapters", "-show_streams", "-of", "json", str(path),
        ]).stdout)

    def test_ffmetadata_roundtrip_preserves_escaped_keys_lines_and_chapters(self):
        metadata = self.root / "chapters.ffmeta"
        metadata.write_text(studio.build_ffmetadata_chapters(
            [{"title": "Глава\nвторая", "start": 0.0, "end": .1}],
            metadata={"title": "A\\B=;#\r\nСледующая строка", "my=key;#": "one\ntwo"},
        ), encoding="utf-8", newline="\n")
        data = self.probe(metadata)
        self.assertEqual(data["format"]["tags"]["title"], "A\\B=;#\nСледующая строка")
        self.assertEqual(data["format"]["tags"]["my=key;#"], "one\ntwo")
        self.assertEqual(data["chapters"][0]["tags"]["title"], "Глава\nвторая")
        self.assertAlmostEqual(float(data["chapters"][0]["end_time"]), .1)

    def test_cache_vorbis_transcode_keeps_decodable_sample_count(self):
        for sample_rate in (44100, 48000):
            with self.subTest(sample_rate=sample_rate):
                source = self.make_wav(f"source-{sample_rate}.wav", sample_rate=sample_rate)
                cached = self.root / f"sentence-{sample_rate}.ogg"
                self.run_process([
                    studio.get_ffmpeg_path(), "-nostdin", "-y", "-v", "error",
                    "-i", str(source), "-c:a", "libvorbis", str(cached),
                ])

                def decoded_samples():
                    result = self.run_process([
                        studio.get_ffmpeg_path(), "-nostdin", "-v", "error", "-i", str(cached),
                        "-map", "0:a:0", "-ar", "48000", "-ac", "1", "-f", "f32le", "-",
                    ])
                    return len(result.stdout) // 4

                original_samples = decoded_samples()
                self.assertGreater(original_samples, 0)
                result = studio._transcode_cache_audio_to_opus(cached)
                self.assertEqual(result[0], "converted")
                self.assertEqual(decoded_samples(), original_samples)
                studio._validate_cached_ogg_audio_file(cached)

    def test_concat_quote_paths_preserve_pcm_and_reject_controls_without_leftovers(self):
        sources = [self.make_wav("Глава 'one'.wav"), self.make_wav("Глава two.wav")]
        with mock.patch.object(studio, "SESSION_TEMP_DIR", self.root / "manifests"):
            manifest = studio._create_ffmpeg_concat_manifest(sources)
            self.addCleanup(manifest.unlink, missing_ok=True)
            output = self.root / "combined.wav"
            self.run_process([
                studio.get_ffmpeg_path(), "-nostdin", "-y", "-v", "error",
                "-f", "concat", "-safe", "0", "-i", str(manifest),
                "-c:a", "pcm_s16le", str(output),
            ])
            with wave.open(str(output), "rb") as audio:
                self.assertEqual(audio.getnframes(), 9600)
            expected = set(manifest.parent.iterdir())
            for control in ("\n", "\r", "\x00"):
                with self.subTest(control=repr(control)):
                    with self.assertRaises(ValueError):
                        studio._create_ffmpeg_concat_manifest(["ordinary" + control + "name.wav"])
                    self.assertEqual(set(manifest.parent.iterdir()), expected)

    def test_regular_exports_use_snapshot_after_selected_image_is_removed(self):
        source = self.make_wav()
        snapshot_cover = studio._snapshot_export_cover

        def snapshot_then_remove_selected_file(path):
            snapshot = snapshot_cover(path)
            if snapshot is not None:
                Path(path).unlink()
            return snapshot

        for image_format in ("jpg", "png"):
            cover = self.root / ("cover." + image_format)
            self.run_process([
                studio.get_ffmpeg_path(), "-nostdin", "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=green:s=16x16", "-frames:v", "1", str(cover),
            ])
            image = cover.read_bytes()
            for output_format in ("mp3", "m4a"):
                with self.subTest(image=image_format, output=output_format):
                    cover.write_bytes(image)
                    output = self.root / (image_format + "." + output_format)
                    with mock.patch.object(studio, "_snapshot_export_cover", side_effect=snapshot_then_remove_selected_file):
                        studio._export_single_audio_ffmpeg(source, output, output_format=output_format,
                                                           cover=cover, sample_rate="48000", channels="mono")
                    data = self.probe(output)
                    pictures = [stream for stream in data["streams"]
                                if stream.get("disposition", {}).get("attached_pic")]
                    self.assertEqual(len(pictures), 1)
                    self.assertEqual(pictures[0]["width"], 16)

    def test_both_book_export_paths_accept_local_cover_with_unicode_tags(self):
        source = self.make_wav()
        cover = self.root / "cover.png"
        self.run_process([
            studio.get_ffmpeg_path(), "-nostdin", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=green:s=16x16", "-frames:v", "1", str(cover),
        ])
        cover_bytes = cover.read_bytes()
        snapshot_cover = studio._snapshot_export_cover
        snapshots = []

        def snapshot_then_remove_selected_file(path):
            snapshot = snapshot_cover(path)
            if snapshot is not None:
                snapshots.append(snapshot)
                Path(path).unlink()
            return snapshot

        m4b = self.root / "book.m4b"
        chapter_title = "Глава\nвторая"
        with mock.patch.object(studio, "_snapshot_export_cover", side_effect=snapshot_then_remove_selected_file):
            studio._export_m4b_ffmpeg([source], m4b, chapters=[(chapter_title, .1)],
                                      tags={"title": "Книга"}, cover=cover)
        data = self.probe(m4b)
        self.assertEqual(data["chapters"][0]["tags"]["title"], chapter_title)
        self.assertEqual(data["format"]["tags"]["title"], "Книга")
        self.assertTrue(any(stream.get("disposition", {}).get("attached_pic")
                            for stream in data["streams"]))
        self.assertTrue(all(not snapshot.exists() for snapshot in snapshots))

        cover.write_bytes(cover_bytes)
        cache_audio = self.root / "sentence.ogg"
        self.run_process([
            studio.get_ffmpeg_path(), "-nostdin", "-y", "-v", "error", "-i", str(source),
            "-c:a", "libopus", "-b:a", "48k", str(cache_audio),
        ])
        processor = object.__new__(studio.TTSProcessor)
        processor.cfg = copy.deepcopy(studio.DEFAULT_CONFIG)
        processor.cfg.update(output_format="mp3", output_bitrate="128k", tag_cover=str(cover),
                             tag_title="Книга", apply_output_tags=True)
        processor.is_stopped = False
        processor.encode_semaphore = None
        processor.cache_lock = threading.RLock()
        processor.processing_statuses_ram = {}
        result = mock.Mock()
        mp3 = self.root / ("К" * 118 + ".mp3")
        with mock.patch.object(studio, "_snapshot_export_cover", side_effect=snapshot_then_remove_selected_file):
            processor._merge_save_and_notify([cache_audio], mp3, mp3.name, False, result)
        self.assertIn("-nostdin", processor._last_ffmpeg_save_command)
        self.assertLessEqual(len(Path(processor._last_ffmpeg_save_command[-1]).name.encode("utf-8")), 255)
        self.assertEqual(result.call_args.args[1], "success")
        data = self.probe(mp3)
        self.assertEqual(data["format"]["tags"]["title"], "Книга")
        self.assertTrue(any(stream.get("disposition", {}).get("attached_pic")
                            for stream in data["streams"]))
        self.assertTrue(all(not snapshot.exists() for snapshot in snapshots))


if __name__ == "__main__":
    unittest.main()
