import io
import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from test_regressions import studio


class ExportAudioProfileCaptureTests(unittest.TestCase):
    @staticmethod
    def make_app(output_format):
        app = object.__new__(studio.TTSApp)
        for name, value in {
            "export_fmt_var": output_format,
            "export_bitrate_var": "128k",
            "export_m4b_bitrate_var": "96k",
            "export_sample_rate_var": "48000",
            "export_channels_var": "mono",
            "export_apply_fx_var": True,
            "exp_speed_var": 1.2,
            "exp_pitch_var": 0.9,
            "exp_echo_var": True,
            "exp_delay_var": 420,
            "exp_decay_var": 0.4,
        }.items():
            setattr(app, name, mock.Mock(get=mock.Mock(return_value=value)))
        return app

    def test_m4b_capture_preserves_aac_settings_and_original_container(self):
        app = self.make_app("m4b")

        profile = app._audio_profile_from_current_ui("export", "Текущий экспорт")

        self.assertEqual(profile["audio"], {
            "format": "m4a", "bitrate": "96k", "sample_rate": "48000",
            "channels": "mono", "effects": {
                "enabled": True, "speed": 1.2, "pitch": 0.9, "echo": True,
                "echo_delay": 420, "echo_decay": 0.4,
            },
        })
        self.assertEqual(
            studio.normalize_audio_profile(
                json.loads(json.dumps(profile)), require_envelope=True,
            ),
            profile,
        )
        self.assertEqual(app.export_fmt_var.get(), "m4b")
        self.assertEqual(app.export_bitrate_var.get(), "128k")
        for name, variable in vars(app).items():
            if name.endswith("_var"):
                variable.set.assert_not_called()

    def test_other_containers_keep_their_own_format_and_bitrate(self):
        for output_format in ("mp3", "wav", "ogg", "opus", "m4a"):
            with self.subTest(output_format=output_format):
                app = self.make_app(output_format)
                profile = app._audio_profile_from_current_ui("export")
                self.assertEqual(profile["audio"]["format"], output_format)
                self.assertEqual(
                    profile["audio"]["bitrate"],
                    "auto" if output_format == "wav" else "128k",
                )


class ExportCancellationTests(unittest.TestCase):
    def test_cancelled_remux_does_not_start_ffmpeg(self):
        process = mock.Mock(returncode=0, stderr=io.BytesIO())
        process.poll.return_value = 0
        with mock.patch.object(studio.subprocess, "Popen", return_value=process) as popen:
            with self.assertRaises(InterruptedError):
                studio._run_ffmpeg_checked(["ffmpeg"], cancelled=lambda: True)
        popen.assert_not_called()

    def test_remux_detects_stop_at_process_completion(self):
        stopped = threading.Event()
        process = mock.Mock(returncode=0, stderr=io.BytesIO())

        def completed():
            stopped.set()
            return 0

        process.poll.side_effect = completed
        with mock.patch.object(studio.subprocess, "Popen", return_value=process):
            with self.assertRaises(InterruptedError):
                studio._run_ffmpeg_checked(
                    ["ffmpeg"], cancelled=stopped.is_set
                )

    def test_stopped_encoders_preserve_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            sources = [folder / "chapter1.mp3", folder / "chapter2.mp3"]
            for source in sources:
                source.write_bytes(b"source")
            output = folder / "book.mp3"
            profile = {
                "sample_rate": 48000,
                "channels": 1,
                "channel_layout": "mono",
                "bitrate": "128k",
            }

            for copy_stream in (False, True):
                with self.subTest(copy_stream=copy_stream):
                    stopped = threading.Event()
                    output.write_bytes(b"previous complete output")
                    process = mock.Mock(returncode=0)

                    def completed():
                        stopped.set()
                        return 0

                    def start(command, **_kwargs):
                        Path(command[-1]).write_bytes(b"new output")
                        return process

                    process.poll.side_effect = completed
                    with (
                        mock.patch.object(studio.subprocess, "Popen", side_effect=start),
                        mock.patch.object(studio, "SESSION_TEMP_DIR", folder),
                        mock.patch.object(studio, "_select_merge_audio_profile", return_value=profile),
                    ):
                        with self.assertRaises(InterruptedError):
                            if copy_stream:
                                studio._run_ffmpeg_stream_copy_concat(
                                    sources[:1], output, cancelled=stopped.is_set
                                )
                            else:
                                studio._export_merged_audio_ffmpeg(
                                    sources,
                                    output,
                                    output_format="mp3",
                                    cancelled=stopped.is_set,
                                    _probed_profiles=[None, None],
                                )
                    self.assertEqual(output.read_bytes(), b"previous complete output")
                    self.assertEqual(set(folder.iterdir()), {*sources, output})

    def test_m4b_stop_before_publication_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "chapter.mp3"
            source.write_bytes(b"source")
            encoded = folder / "prepared.m4a"
            encoded.write_bytes(b"prepared AAC")
            output = folder / ("a" * 180 + ".m4b")
            output.write_bytes(b"previous complete M4B")
            stopped = threading.Event()

            def remux(_command, *, out_path, **_kwargs):
                Path(out_path).write_bytes(b"new M4B")
                stopped.set()

            with mock.patch.object(studio, "_run_ffmpeg_checked", side_effect=remux):
                with self.assertRaises(InterruptedError):
                    studio._export_m4b_ffmpeg(
                        [source],
                        output,
                        chapters=[{"title": "Глава", "duration": 1}],
                        preencoded_audio=encoded,
                        cancelled=stopped.is_set,
                    )
            self.assertEqual(output.read_bytes(), b"previous complete M4B")
            self.assertEqual(set(folder.iterdir()), {source, encoded, output})


class GroupTagInheritanceTests(unittest.TestCase):
    @staticmethod
    def make_app(source, *, file_language="", group_language="rus"):
        app = object.__new__(studio.TTSApp)
        app.lbl_export_status = object()
        app._post_status_label = mock.Mock()
        app.export_tree = mock.Mock()
        app.export_tree.get_children.side_effect = (
            lambda item="": ("file",) if item == "group" else ("group",)
        )
        app.export_files = {
            "file": {"path": str(source), "title": "Глава", "language": file_language}
        }
        app.export_groups = {"group": {"name": "Книга", "language": group_language}}
        app.export_targets = []
        for name, value in {
            "export_tags_only_var": True,
            "export_outdir_var": "",
            "export_apply_fx_var": False,
            "export_fmt_var": "mp3",
            "export_bitrate_var": "auto",
            "export_sample_rate_var": "auto",
            "export_channels_var": "auto",
        }.items():
            setattr(app, name, mock.Mock(get=lambda current=value: current))
        app.export_progress = mock.Mock()
        app.config = {}
        for name in (
            "save_settings", "_set_export_running_state",
            "_set_export_progress_indeterminate", "_show_error", "_show_warning",
            "_show_info", "_set_export_progress_value", "_set_export_status",
            "_finish_export_process_ui",
        ):
            setattr(app, name, mock.Mock())
        app._post_to_ui = lambda callback, *args, **kwargs: callback(*args, **kwargs)
        return app

    @staticmethod
    def run_export(app):
        with mock.patch.object(threading.Thread, "start"):
            app.start_export_process()
        app._export_thread._target()

    def test_tags_only_inherits_group_language_when_file_language_is_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "chapter.mp3"
            source.write_bytes(b"source")
            app = self.make_app(source)
            app._update_file_tags_inplace = mock.Mock(return_value=True)
            self.run_export(app)
            self.assertEqual(app._update_file_tags_inplace.call_args.args[1]["language"], "rus")
            app._show_error.assert_not_called()

    def test_tags_only_keeps_explicit_file_language(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "chapter.mp3"
            source.write_bytes(b"source")
            app = self.make_app(source, file_language="eng")
            app._update_file_tags_inplace = mock.Mock(return_value=True)
            self.run_export(app)
            self.assertEqual(app._update_file_tags_inplace.call_args.args[1]["language"], "eng")
            app._show_error.assert_not_called()

    @unittest.skipUnless(
        Path(studio.get_ffmpeg_path()).is_file()
        and Path(studio.get_ffprobe_path()).is_file(),
        "Для проверки необходимы FFmpeg и FFprobe",
    )
    def test_real_tags_only_writes_inherited_language_to_source(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "chapter.mp3"
            subprocess.run([
                studio.get_ffmpeg_path(), "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=duration=0.1",
                "-metadata", "language=eng", str(source),
            ], check=True)
            app = self.make_app(source)
            self.run_export(app)
            result = json.loads(subprocess.check_output([
                studio.get_ffprobe_path(), "-v", "error",
                "-show_format", "-of", "json", str(source),
            ]))
            self.assertEqual(result["format"]["tags"]["language"], "rus")
            self.assertEqual(list(Path(directory).iterdir()), [source])
            app._show_error.assert_not_called()


class InplaceMetadataAuditTests(unittest.TestCase):
    @staticmethod
    def make_app():
        app = object.__new__(studio.TTSApp)
        app.lbl_export_status = object()
        app._post_status_label = mock.Mock()
        return app

    @unittest.skipUnless(
        Path(studio.get_ffmpeg_path()).is_file()
        and Path(studio.get_ffprobe_path()).is_file(),
        "Для проверки необходимы FFmpeg и FFprobe",
    )
    def test_m4b_probe_reads_unicode_independently_of_system_encoding(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "chapter.wav"
            output = folder / "Книга.m4b"
            subprocess.run([
                studio.get_ffmpeg_path(), "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=duration=0.1", str(source),
            ], check=True)
            studio._export_m4b_ffmpeg(
                [source], output,
                chapters=[{"title": "Глава Ёж — 海", "duration": .1}],
                tags={"title": "Книга", "album": "Серия приключений"},
            )
            for encoding in ("cp1251", "cp1252"):
                with self.subTest(encoding=encoding), mock.patch.object(
                    subprocess, "_text_encoding", return_value=encoding,
                ):
                    result = studio.probe_m4b_chapters(output)
                    self.assertEqual(result["chapters"][0]["title"], "Глава Ёж — 海")
                    self.assertEqual(result["format"]["tags"]["title"], "Книга")
                    self.assertEqual(result["format"]["tags"]["album"], "Серия приключений")

    @unittest.skipUnless(
        Path(studio.get_ffmpeg_path()).is_file()
        and Path(studio.get_ffprobe_path()).is_file(),
        "Для проверки необходимы FFmpeg и FFprobe",
    )
    def test_m4b_cover_and_tags_keep_chapters_and_volume_numbers(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "chapter.wav"
            cover = folder / "cover.png"
            output = folder / ("a" * 180 + ".m4b")
            subprocess.run([
                studio.get_ffmpeg_path(), "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=duration=0.05", str(source),
            ], check=True)
            subprocess.run([
                studio.get_ffmpeg_path(), "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=red:s=32x32",
                "-frames:v", "1", str(cover),
            ], check=True)
            studio._export_m4b_ffmpeg(
                [source, source], output,
                chapters=[{"title": "Начало", "duration": .05},
                          {"title": "Конец", "duration": .05}],
                tags={"title": "Книга", "artist": "Старое имя"},
                disk_number=1, disk_total=3,
            )
            app = self.make_app()
            self.assertTrue(app._update_file_tags_inplace(
                output, {"title": "Новое название", "album": "Серия"},
                cover, "Книга",
            ))
            data = json.loads(subprocess.check_output([
                studio.get_ffprobe_path(), "-v", "error", "-show_format",
                "-show_streams", "-show_chapters", "-of", "json", str(output),
            ]))
            tags = data["format"]["tags"]
            self.assertEqual(tags["title"], "Новое название")
            self.assertEqual(tags["album"], "Серия")
            self.assertEqual(tags["disc"], "1/3")
            self.assertEqual(tags["track"], "1/3")
            self.assertNotIn("artist", tags)
            self.assertEqual([chapter["tags"]["title"] for chapter in data["chapters"]], ["Начало", "Конец"])
            covers = [stream for stream in data["streams"] if stream.get("disposition", {}).get("attached_pic")]
            self.assertEqual(len(covers), 1)
            self.assertEqual(covers[0]["width"], 32)

    def test_failed_xiph_cover_update_removes_temporary_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "chapter.opus"
            cover = folder / "cover.png"
            source.write_bytes(b"original audio")
            cover.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 524288)

            def fail(command, **_kwargs):
                self.assertLess(sum(len(str(arg)) for arg in command), 32768)
                metadata_path = Path(command[command.index("ffmetadata") + 2])
                self.assertGreater(metadata_path.stat().st_size, 524288)
                Path(command[-1]).write_bytes(b"partial output")
                return subprocess.CompletedProcess(command, 1, stderr=b"encoder error")

            app = self.make_app()
            with (
                mock.patch.object(studio, "SESSION_TEMP_DIR", folder),
                mock.patch.object(studio.subprocess, "run", side_effect=fail),
                self.assertLogs(level="ERROR"),
            ):
                self.assertFalse(app._update_file_tags_inplace(
                    source, {"title": "Глава"}, cover, "Глава"
                ))
            self.assertEqual(source.read_bytes(), b"original audio")
            self.assertEqual(set(folder.iterdir()), {source, cover})


class M4BTemplateConsistencyTests(unittest.TestCase):
    def test_source_metadata_filename_uses_physical_text_name(self):
        context = studio.source_m4b_metadata_context(
            {"input_dir": "/books"},
            {"group_name": "Том", "path": "/exports/Сборник.m4b",
             "source_paths": ("/books/001 Начало.txt", "/books/002 Продолжение.txt")},
        )
        self.assertEqual(context["filename"], "001 Начало")

    def test_export_fallback_uses_first_file_of_each_part(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            groups = {"book": {"name": "Книга", "merge": True}}
            children = {"book": ("a", "b")}
            files = {
                "a": {"path": str(folder / "Первый.mp3"), "title": "Метка 1", "duration": 1},
                "b": {"path": str(folder / "Второй.mp3"), "title": "Метка 2", "duration": 1},
            }
            target = studio.OutputTarget(
                format="m4b", filename_template="{filename}", max_chapters=1,
            ).to_dict()
            planned = studio.plan_export_target_paths(
                ("book",), children, groups, files, (target,), folder / "out"
            )
            paths = []
            app = object.__new__(studio.TTSApp)
            app.config = {}
            with mock.patch.object(
                studio, "_export_m4b_ffmpeg",
                side_effect=lambda _sources, output, **_kwargs: paths.append(output),
            ):
                app._run_output_target_set(
                    ("book",), children, groups, files, (target,), folder / "out",
                    _reuse_planned_records=True,
                )
            self.assertEqual(paths, [record["path"] for record in planned])
            self.assertTrue(paths[1].name.startswith("Второй"))


if __name__ == "__main__":
    unittest.main()
