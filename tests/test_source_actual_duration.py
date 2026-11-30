"""Фактическая длительность относится только к опубликованной версии аудио."""

import copy
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests.test_regressions import studio
from test_source_session import MemoryTree
import test_source_group_runtime as runtime
import test_source_session as sessions


class SourceOutputDurationMeasurementTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.output = self.directory / "chapter.mp3"
        self.output.write_bytes(b"published audio")
        self.record = {
            "path": self.output, "file_ids": ("chapter",),
            "kind": "file", "target_index": 2,
        }

    def test_unchanged_output_reuses_measurement_without_another_probe(self):
        with mock.patch.object(studio, "_probe_audio_duration", return_value=61.25) as probe:
            measured = studio.measure_source_output_duration(self.record)
            cached_before = copy.deepcopy(measured)
            reused = studio.measure_source_output_duration(self.record, measured)

        probe.assert_called_once_with(str(self.output.resolve()))
        self.assertEqual(measured, cached_before)
        self.assertEqual(reused, measured)
        self.assertEqual(measured["path"], str(self.output.resolve()))
        self.assertEqual(measured["file_ids"], ("chapter",))
        self.assertEqual(measured["seconds"], 61.25)
        self.assertEqual(measured["target_index"], 2)
        stat = self.output.stat()
        self.assertEqual(measured["signature"], [
            stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_dev,
        ])

    def test_replaced_output_is_measured_again(self):
        with mock.patch.object(studio, "_probe_audio_duration", return_value=12.0):
            cached = studio.measure_source_output_duration(self.record)
        replacement = self.directory / "replacement.mp3"
        replacement.write_bytes(b"different published audio")
        replacement.replace(self.output)

        with mock.patch.object(studio, "_probe_audio_duration", return_value=24.0) as probe:
            measured = studio.measure_source_output_duration(self.record, cached)

        probe.assert_called_once()
        self.assertEqual(measured["seconds"], 24.0)
        self.assertNotEqual(measured["signature"], cached["signature"])
        self.assertEqual(cached["seconds"], 12.0)

    def test_replacement_during_probe_rejects_the_measurement(self):
        def replace_during_probe(_path):
            replacement = self.directory / "replacement.mp3"
            replacement.write_bytes(b"new file written while metadata was read")
            replacement.replace(self.output)
            return 17.0

        with mock.patch.object(studio, "_probe_audio_duration", side_effect=replace_during_probe):
            self.assertIsNone(studio.measure_source_output_duration(self.record))

    def test_missing_output_and_unknown_duration_do_not_become_zero_actual(self):
        self.output.unlink()
        with mock.patch.object(studio, "_probe_audio_duration") as probe:
            self.assertIsNone(studio.measure_source_output_duration(self.record))
        probe.assert_not_called()
        self.output.write_bytes(b"metadata unavailable")
        with mock.patch.object(studio, "_probe_audio_duration", return_value=0.0):
            self.assertIsNone(studio.measure_source_output_duration(self.record))


class SourceActualDurationColumnTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.app = object.__new__(studio.TTSApp)
        self.app.config = copy.deepcopy(studio.DEFAULT_CONFIG)
        self.app.tree = MemoryTree()
        self.app.tree.insert("", "end", iid="book", values=("Группа", "Книга"))
        self.app.tree.insert("book", "end", iid="group", values=("Группа", "Часть"))
        self.app.tree.insert("group", "end", iid="a", values=("Очередь", "a.txt"))
        self.app.tree.insert("group", "end", iid="b", values=("Очередь", "b.txt"))
        self.app._source_path_by_id = {}
        for key in ("a", "b"):
            path = self.directory / f"{key}.txt"
            path.write_text(f"Текст {key}", encoding="utf-8")
            self.app._source_path_by_id[key] = path
        self.app._source_group_ids = {"book", "group"}
        self.app._source_plan_estimates = {"a": 60.0, "b": 40.0}
        self.app._source_plan_revision = 7
        self.app._source_output_durations = {}
        self.app._source_duration_config_signature = self.settings_signature()
        self.app._schedule_source_session_save = mock.Mock()

    def settings_signature(self):
        return self.app._source_duration_settings_signature()

    def measurement(self, members, seconds, *, target=0, kind="file", filename=None):
        filename = filename or f"{kind}-{target}-{'-'.join(members)}.mp3"
        output = self.directory / filename
        output.write_bytes(f"audio {filename}".encode())
        record = {
            "path": output, "file_ids": tuple(members),
            "kind": kind, "target_index": target,
        }
        with mock.patch.object(studio, "_probe_audio_duration", return_value=float(seconds)):
            return studio.measure_source_output_duration(record)

    def remember(self, *measurements, revision=None, signature=None):
        self.app._remember_source_output_durations(
            self.app._source_plan_revision if revision is None else revision,
            self.settings_signature() if signature is None else signature,
            tuple(measurements),
        )

    def label(self, item):
        return self.app.tree.item(item, "values")[2]

    def assert_range(self, item, start, end):
        self.assertEqual([part.strip() for part in self.label(item).split("–")], [start, end])

    def test_actual_outputs_replace_estimates_and_formats_show_the_range(self):
        self.app._refresh_source_duration_column()
        self.assertEqual(self.label("a"), "≈ 01:00")
        self.remember(
            self.measurement(("a",), 10, target=0),
            self.measurement(("a",), 20, target=1),
        )

        self.assert_range("a", "00:10", "00:20")
        self.assertEqual(self.app.tree.item("a", "values")[:2], ("Очередь", "a.txt"))
        self.assertEqual(self.label("b"), "≈ 00:40")

    def test_subsecond_differences_do_not_create_an_identical_range(self):
        self.remember(
            self.measurement(("a",), 10.1, target=0),
            self.measurement(("a",), 10.9, target=1),
        )
        self.assertEqual(self.label("a"), "00:10")

    def test_nested_groups_sum_only_a_common_completed_target(self):
        self.remember(
            self.measurement(("a",), 10, target=0),
            self.measurement(("a",), 100, target=1),
            self.measurement(("b",), 20, target=0),
            self.measurement(("b",), 200, target=2),
        )
        self.assertEqual(self.label("group"), "00:30")
        self.assertEqual(self.label("book"), "00:30")
        self.assert_range("a", "00:10", "01:40")
        self.assert_range("b", "00:20", "03:20")

    def test_direct_group_output_overrides_its_child_sum_with_effect_tail(self):
        self.remember(
            self.measurement(("a",), 10, target=0),
            self.measurement(("b",), 20, target=0),
            self.measurement(("a", "b"), 34, target=0, kind="group"),
            self.measurement(("a", "b"), 30, target=1, kind="m4b"),
        )
        self.assert_range("group", "00:30", "00:34")
        self.assert_range("book", "00:30", "00:34")
        self.assertEqual(self.label("a"), "00:10")
        self.assertEqual(self.label("b"), "00:20")

    def test_group_only_output_keeps_unmeasured_chapters_as_estimates(self):
        self.remember(self.measurement(("a", "b"), 34, kind="group"))
        self.assertEqual(self.label("group"), "00:34")
        self.assertEqual(self.label("a"), "≈ 01:00")
        self.assertEqual(self.label("b"), "≈ 00:40")

    def test_unknown_child_does_not_make_a_partial_sum_look_complete(self):
        del self.app._source_plan_estimates["b"]
        self.remember(self.measurement(("a",), 10))
        self.assertEqual(self.label("a"), "00:10")
        self.assertEqual(self.label("b"), "")
        self.assertEqual(self.label("group"), "")
        self.assertEqual(self.label("book"), "")

    def test_mixed_actual_and_estimate_remains_an_estimate(self):
        self.remember(self.measurement(("a",), 10))
        self.assertEqual(self.label("group"), "≈ 00:50")
        self.assertEqual(self.label("book"), "≈ 00:50")

    def test_incremental_update_rechecks_a_deleted_replaced_or_returned_sibling_output(self):
        for changed in ("deleted", "replaced", "temporarily moved"):
            with self.subTest(changed=changed):
                self.app._source_output_durations = {}
                self.app._refresh_source_duration_column()
                a = self.measurement(("a",), 10)
                b = self.measurement(("b",), 20)
                self.remember(a, b)
                self.assertEqual(self.label("group"), "00:30")
                output = Path(b["path"])
                if changed == "deleted":
                    output.unlink()
                elif changed == "temporarily moved":
                    saved = self.directory / "temporarily-moved-sibling.mp3"
                    output.rename(saved)
                else:
                    replacement = self.directory / "new-sibling.mp3"
                    replacement.write_bytes(b"different published sibling audio")
                    replacement.replace(output)

                self.remember(self.measurement(("a",), 15))

                self.assertEqual(self.label("b"), "≈ 00:40")
                self.assertEqual(self.label("group"), "≈ 00:55")
                self.assertEqual(self.label("book"), "≈ 00:55")
                if changed == "temporarily moved":
                    saved.rename(output)
                    self.remember(self.measurement(("a",), 16))
                    self.assertEqual(self.label("b"), "00:20")
                    self.assertEqual(self.label("group"), "00:36")
                    self.assertEqual(self.label("book"), "00:36")

    def test_revision_settings_file_changes_and_missing_members_reject_stale_results(self):
        measured = self.measurement(("a",), 10)
        self.remember(measured, revision=self.app._source_plan_revision - 1)
        self.assertEqual(self.app._source_output_durations, {})
        self.remember(measured, signature="settings from the previous run")
        self.assertEqual(self.app._source_output_durations, {})
        Path(measured["path"]).write_bytes(b"changed published file")
        self.remember(measured)
        self.assertEqual(self.app._source_output_durations, {})
        unknown = self.measurement(("removed-chapter",), 10)
        self.remember(unknown)
        self.assertEqual(self.app._source_output_durations, {})

    def test_audio_settings_change_invalidates_previously_accepted_actual_values(self):
        self.remember(self.measurement(("a",), 10))
        self.assertEqual(self.label("a"), "00:10")
        self.app.config["fx_speed"] = 1.5
        self.app._sync_source_duration_settings()
        self.assertEqual(self.label("a"), "≈ 01:00")

    def test_previous_input_root_callback_is_rejected_even_with_matching_ids_and_revision(self):
        measured = self.measurement(("a",), 10)
        old_signature = self.settings_signature()
        another_source = self.directory / "another-book"
        another_source.mkdir()
        another_path = another_source / "a.txt"
        another_path.write_text("Другая книга с тем же именем главы.", encoding="utf-8")
        self.app.config["input_dir"] = str(another_source)
        self.app._source_path_by_id["a"] = another_path

        self.remember(measured, signature=old_signature)

        self.assertEqual(self.app._source_output_durations, {})
        self.app._refresh_source_duration_column()
        self.assertEqual(self.label("a"), "≈ 01:00")


class SourceActualDurationRuntimeTests(unittest.TestCase):
    def make_case(self, targets=None):
        case = runtime.SourceGroupOutputRuntimeTests("runTest")
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.configure(targets or [{"format": "mp3", "assembly_mode": "files"}])
        app = case.app
        app.config = copy.deepcopy(studio.DEFAULT_CONFIG)
        app.config.update(case.config)
        app.tree = MemoryTree()
        app._source_group_ids = set()
        for group in case.groups:
            app.tree.insert("", "end", iid=group["id"], values=("Группа", group["name"]))
            app._source_group_ids.add(group["id"])
            for key in group["file_ids"]:
                app.tree.insert(group["id"], "end", iid=key, values=("Очередь", key))
        app._source_plan_estimates = {key: 60.0 for key in case.keys}
        app._source_output_durations = {}
        app._source_duration_config_signature = app._source_duration_settings_signature()
        app._schedule_source_session_save = mock.Mock()
        case.config["source_duration_settings_signature"] = app._source_duration_config_signature
        case.config["source_output_durations"] = {}
        return case

    def run_queue_in_worker(self, case, *, skip=True):
        case.config["source_output_durations"] = copy.deepcopy(case.app._source_output_durations)
        worker = threading.Thread(target=case.run_queue, kwargs={"skip": skip})
        worker.start()
        worker.join(5)
        self.assertFalse(worker.is_alive(), "Очередь не завершила фоновые измерения")

    def test_completed_and_skipped_outputs_use_one_probe_and_no_new_speech(self):
        case = self.make_case([
            {"format": "mp3", "assembly_mode": "files"},
            {"format": "opus", "assembly_mode": "files"},
        ])
        main_thread = threading.get_ident()
        probed = []

        def probe(path):
            self.assertNotEqual(threading.get_ident(), main_thread)
            self.assertTrue(Path(path).is_file(), "Измерение запущено до публикации аудио")
            probed.append(str(Path(path).resolve()))
            return 10.0 if Path(path).suffix == ".mp3" else 20.0

        with mock.patch.object(studio, "_probe_audio_duration", side_effect=probe):
            self.run_queue_in_worker(case)
            self.assertCountEqual(probed, [str(record["path"].resolve()) for record in case.records])
            self.assertEqual(len(case.app._source_output_durations), 8)
            self.assertEqual(case.app.tree.item(case.keys[0], "values")[2], "00:10–00:20")
            case.processor.process_text_file.reset_mock()
            self.run_queue_in_worker(case)

        case.processor.process_text_file.assert_not_called()
        self.assertEqual(len(probed), 8, "Пропущенный неизменённый выход измерен повторно")
        self.assertEqual(len(case.encoded), 8)

    def test_cold_resume_of_ready_files_and_m4b_measures_each_output_once(self):
        case = self.make_case([
            {"format": "mp3", "assembly_mode": "files"},
            {"format": "m4b"},
        ])
        case.app._source_plan_dirty = False
        for record in case.records:
            record["path"].parent.mkdir(parents=True, exist_ok=True)
            record["path"].write_bytes(b"existing complete output")
        chosen = str(next(record["path"] for record in case.records
                          if record["kind"] == "m4b").resolve())
        calls = []
        calls_lock = threading.Lock()
        duplicate = threading.Event()

        def probe(path):
            with calls_lock:
                calls.append(path)
                chosen_calls = calls.count(chosen)
            if path == chosen:
                if chosen_calls == 1:
                    # Удлиняем первый запрос метаданных: две фоновые ветки
                    # пропуска не должны запускать второй для того же файла.
                    duplicate.wait(0.25)
                else:
                    duplicate.set()
            return 25.0

        with mock.patch.object(studio, "_probe_audio_duration", side_effect=probe):
            self.run_queue_in_worker(case)

        self.assertFalse(duplicate.is_set())
        self.assertCountEqual(calls, [str(record["path"].resolve()) for record in case.records])
        case.processor.process_text_file.assert_not_called()
        self.assertEqual(case.encoded, [])

    def test_failed_rebuild_does_not_measure_the_old_output_at_the_same_path(self):
        case = self.make_case()
        failed = case.records[0]["path"]
        failed.parent.mkdir(parents=True, exist_ok=True)
        failed.write_bytes(b"previous complete audio")

        def encode(audio, output, **kwargs):
            if Path(output) == failed:
                raise RuntimeError("Encoder failed before publication")
            return case.encode(audio, output, **kwargs)

        with mock.patch.object(studio, "_export_merged_audio_ffmpeg", side_effect=encode), \
             mock.patch.object(studio, "_probe_audio_duration", return_value=12.0) as probe:
            self.run_queue_in_worker(case, skip=False)

        actual_paths = {call.args[0] for call in probe.call_args_list}
        self.assertNotIn(str(failed.resolve()), actual_paths)
        self.assertNotIn(str(failed.resolve()), case.app._source_output_durations)
        self.assertEqual(len(actual_paths), len(case.records) - 1)
        self.assertEqual(failed.read_bytes(), b"previous complete audio")

    def test_incomplete_speech_does_not_replace_estimated_length(self):
        case = self.make_case()
        incomplete = case.keys[0]

        def collect(path, **kwargs):
            result = case.collect(path, **kwargs)
            if Path(path) == case.paths[incomplete]:
                result["status"] = "warning"
            return result

        case.processor.process_text_file.side_effect = collect
        with mock.patch.object(studio, "_probe_audio_duration", return_value=10.0):
            self.run_queue_in_worker(case)

        self.assertFalse(any(incomplete in value["file_ids"]
                             for value in case.app._source_output_durations.values()))
        self.assertEqual(case.app.tree.item(incomplete, "values")[2], "≈ 01:00")
        self.assertEqual(len(case.app._source_output_durations), len(case.keys) - 1)

    def test_timecode_warning_still_accepts_the_complete_audio_length(self):
        case = self.make_case([{
            "format": "opus", "assembly_mode": "files",
            "timecodes": {"enabled": True, "preset": "youtube"},
        }])

        def encode_with_notice(audio, output, **kwargs):
            case.encode(audio, output, **kwargs)
            sidecar = studio.timecode_output_path(
                output, kwargs["timecodes"], context=kwargs.get("timecode_context"),
            )
            sidecar.write_text("00:00 Глава\n", encoding="utf-8")
            kwargs["_timecode_result"].update(path=sidecar, warnings=("Меньше трёх глав",))

        with mock.patch.object(studio, "_export_merged_audio_ffmpeg", side_effect=encode_with_notice), \
             mock.patch.object(studio, "_probe_audio_duration", return_value=10.0) as probe:
            self.run_queue_in_worker(case)

        self.assertEqual(probe.call_count, len(case.records))
        self.assertEqual(len(case.app._source_output_durations), len(case.records))
        self.assertTrue(all(case.app.tree.item(key, "values")[2] == "00:10" for key in case.keys))

    def test_late_legacy_completions_measure_their_own_output_and_ignore_warning(self):
        case = self.make_case()
        for key in ("synthesis_targets", "source_output_targets", "source_target_records", "source_m4b_groups"):
            case.config.pop(key, None)
            case.app.config.pop(key, None)
        case.config["source_multi_output"] = False
        case.app.config["source_multi_output"] = False
        case.config["source_duration_settings_signature"] = case.app._source_duration_settings_signature()
        case.app._source_duration_config_signature = case.config["source_duration_settings_signature"]
        completions = []

        def collect(path, **kwargs):
            completions.append((Path(path), Path(kwargs["output_path"]), kwargs["completion_callback"]))
            if len(completions) != len(case.keys):
                return

            def finish():
                for index, (source, output, callback) in reversed(tuple(enumerate(completions))):
                    output.write_bytes(f"legacy output {index}".encode())
                    callback(source.name, "warning" if index == 1 else "success")

            thread = threading.Thread(target=finish)
            case.processor.active_threads.append(thread)
            thread.start()

        case.processor.process_text_file.side_effect = collect
        with mock.patch.object(studio, "_probe_audio_duration", return_value=12.0) as probe:
            self.run_queue_in_worker(case, skip=False)

        expected = {str(output.resolve()) for index, (_, output, _) in enumerate(completions) if index != 1}
        self.assertEqual({call.args[0] for call in probe.call_args_list}, expected)
        self.assertEqual(set(case.app._source_output_durations), expected)
        for index, key in enumerate(case.keys):
            self.assertEqual(case.app.tree.item(key, "values")[2], "≈ 01:00" if index == 1 else "00:12")

    def test_stopped_queue_does_not_measure_any_output(self):
        case = self.make_case()
        case.processor.is_stopped = True
        with mock.patch.object(studio, "_probe_audio_duration") as probe:
            self.run_queue_in_worker(case)
        probe.assert_not_called()
        self.assertEqual(case.app._source_output_durations, {})

    def test_aac_draft_is_not_measured_before_final_m4b_publication(self):
        case = self.make_case([{"format": "m4b"}])
        case.config["source_m4b_auto_split_long"] = True
        stage_finished, release_final = threading.Event(), threading.Event()
        final_started = threading.Event()
        drafts = []
        published = []

        def m4b_target(_processor, record, *_args, **kwargs):
            stage = kwargs.get("audio_stage_path")
            if stage is not None:
                Path(stage).write_bytes(b"AAC draft")
                drafts.append(Path(stage))
                stage_finished.set()
                return {"status": "success", "stage_path": stage}
            self.assertTrue(stage_finished.is_set())
            final_started.set()
            if not release_final.wait(5):
                raise TimeoutError("Final output was not released")
            path = Path(record["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"published M4B")
            published.append(path)
            return {"status": "success", "path": path}

        def reflow(records, *_args, **_kwargs):
            return {"records": tuple(records), "changed": False,
                    "durations": {key: 1.0 for key in case.keys}}

        worker = None
        try:
            with mock.patch.object(studio, "run_source_synthesis_m4b_target", side_effect=m4b_target), \
                 mock.patch.object(studio, "reflow_source_m4b_target_records", side_effect=reflow), \
                 mock.patch.object(studio, "_measure_source_m4b_chapter_durations", return_value={}), \
                 mock.patch.object(studio, "_probe_audio_duration", return_value=25.0) as probe:
                worker = threading.Thread(target=case.run_queue)
                worker.start()
                self.assertTrue(final_started.wait(5), "Заключительная сборка M4B не началась")
                probe.assert_not_called()
                self.assertEqual(case.app._source_output_durations, {})
                release_final.set()
                worker.join(5)
                self.assertFalse(worker.is_alive())
                self.assertEqual({call.args[0] for call in probe.call_args_list},
                                 {str(path.resolve()) for path in published})
                self.assertEqual(len(probe.call_args_list), len(case.records))
                self.assertTrue(drafts)
        finally:
            release_final.set()
            if worker is not None:
                worker.join(5)


class SourceActualDurationSessionTests(unittest.TestCase):
    def make_session_case(self):
        case = sessions.SourceSessionTests("runTest")
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def prepare_saved_actual(self, case):
        app = case.app()
        app._source_plan_estimates = {"01.txt": 60.0}
        record = case.record()
        record["path"].write_bytes(b"complete published audio")
        with mock.patch.object(studio, "_probe_audio_duration", return_value=10.0):
            measured = studio.measure_source_output_duration(record)
        app._remember_source_output_durations(
            app._source_plan_revision, app._source_duration_settings_signature(), (measured,),
        )
        self.assertTrue(app._save_source_session())
        return app, measured

    def test_restart_restores_cached_actual_asynchronously_without_another_probe(self):
        case = self.make_session_case()
        first, measured = self.prepare_saved_actual(case)
        snapshot = first._build_source_session_snapshot()
        self.assertEqual(snapshot["output_durations"][measured["path"]], measured)
        self.assertEqual(snapshot["duration_settings_signature"], first._source_duration_settings_signature())
        posted = threading.Event()
        callbacks = []
        main_thread = threading.get_ident()

        def post(_app, callback, *args, **kwargs):
            self.assertNotEqual(threading.get_ident(), main_thread)
            callbacks.append((callback, args, kwargs))
            posted.set()

        with mock.patch.object(studio.TTSApp, "_post_to_ui", post), \
             mock.patch.object(studio, "_probe_audio_duration") as probe:
            second = case.app()
            self.assertTrue(posted.wait(5), "Восстановление не передало измерение в UI")
            self.assertFalse(getattr(second, "_source_output_durations", {}))
            for callback, args, kwargs in callbacks:
                callback(*args, **kwargs)

        probe.assert_not_called()
        self.assertEqual(second.tree.item("01.txt", "values")[2], "00:10")
        self.assertEqual(second._source_output_durations[measured["path"]]["seconds"], 10.0)

    def test_changed_input_or_settings_drops_saved_actual(self):
        for changed in ("input", "settings"):
            with self.subTest(changed=changed):
                case = self.make_session_case()
                _, measured = self.prepare_saved_actual(case)
                if changed == "input":
                    (case.source / "01.txt").write_text("Новая глава с другим содержимым.", encoding="utf-8")
                    config = None
                else:
                    config = {"fx_speed": 1.5}
                with mock.patch.object(studio, "_probe_audio_duration") as probe, \
                     mock.patch.object(studio.TTSApp, "_post_to_ui") as post:
                    restored = case.app(config)

                probe.assert_not_called()
                post.assert_not_called()
                self.assertNotIn(measured["path"], getattr(restored, "_source_output_durations", {}))
                self.assertEqual(restored.tree.item("01.txt", "values")[2], "≈ 01:00")

    def test_published_m4b_measurement_survives_adopting_its_reflowed_tree(self):
        case = self.make_session_case()
        app = case.app()
        completed = case.output_records(app)
        case.complete_outputs(app, completed)
        records = tuple(record for record in completed if record["kind"] == "m4b")
        self.assertEqual(len(records), 1)
        output = records[0]["path"]
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"published reflowed M4B")
        with mock.patch.object(studio, "_probe_audio_duration", return_value=75.0):
            measured = studio.measure_source_output_duration(records[0])
        app._remember_source_output_durations(
            app._source_plan_revision, app._source_duration_settings_signature(), (measured,),
        )
        previous_revision = app._source_plan_revision
        app._stage_source_m4b_ui_plan(
            records, {key: 1.0 for key in app._source_tree_file_ids()},
            app._source_tree_file_ids(), app._source_path_by_id,
        )

        self.assertTrue(app._apply_pending_source_m4b_ui_plan())

        self.assertGreater(app._source_plan_revision, previous_revision)
        group_ids = tuple(app._source_plan_groups)
        self.assertEqual(len(group_ids), 1)
        self.assertEqual(app.tree.item(group_ids[0], "values")[2], "01:15")
        self.assertEqual(app._source_output_durations[measured["path"]]["seconds"], 75.0)


if __name__ == "__main__":
    unittest.main()
