"""Empty JSON mutations preserve the chosen backend and recoverable audio."""

import base64
import copy
import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_regressions as regression

studio = regression.studio


class JsonCacheAuthorityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.main = self.cache / "sentence_cache.json"
        self.backup = self.cache / "sentence_cache.json.bak"
        self.database = self.cache / studio._CACHE_DATABASE_NAME
        self.marker = self.cache / studio._CACHE_BACKEND_MARKER
        self.audio = self.cache / "audio" / ("a" * 32 + ".ogg")
        self.audio.parent.mkdir()
        self.audio.write_bytes(b"retained until the index and mirror are published")
        self.records = {"removed": {"file_name": self.audio.name, "created_at": 1.0}}

    def selected_json(self, *, retained_sqlite=False):
        if retained_sqlite:
            index = studio.acquire_sqlite_cache_index(self.cache)
            try:
                index.upsert("removed", self.records["removed"])
            finally:
                studio.release_sqlite_cache_index(index)
            studio.switch_sqlite_cache_to_json(self.cache)
        else:
            self.main.write_text("{}", encoding="utf-8")
        studio.write_cache_index_atomic(self.cache, self.records)

    def assert_empty_json(self):
        self.assertEqual(studio.get_active_cache_backend(self.cache), "json")
        self.assertEqual(json.loads(self.main.read_text(encoding="utf-8")), {})
        self.assertEqual(json.loads(self.backup.read_text(encoding="utf-8")), {})
        self.assertFalse(self.marker.exists())

    def test_empty_mutations_keep_json_selected_and_do_not_adopt_retained_sqlite(self):
        self.selected_json(retained_sqlite=True)
        database_bytes = self.database.read_bytes()
        for operation in (studio.write_cache_index_atomic, studio.remove_cache_index_files,
                          studio.clear_cache_storage):
            with self.subTest(operation=operation.__name__):
                studio.write_cache_index_atomic(self.cache, self.records)
                self.audio.write_bytes(b"audio")
                if operation is studio.write_cache_index_atomic:
                    operation(self.cache, {})
                else:
                    operation(self.cache)
                self.assert_empty_json()
                self.assertEqual(self.database.read_bytes(), database_bytes)
                self.assertEqual(self.audio.exists(), operation is not studio.clear_cache_storage)
                self.main.write_text("{damaged", encoding="utf-8")
                recovered, source, errors = studio.read_cache_index_with_backup(self.main)
                self.assertEqual(recovered, {})
                self.assertEqual(source, self.backup)
                self.assertEqual(len(errors), 1)
                self.assertEqual(studio.get_active_cache_backend(self.cache), "json")

    def test_clear_without_retained_sqlite_keeps_json_selected(self):
        self.selected_json()
        studio.clear_cache_storage(self.cache)
        self.assert_empty_json()
        self.assertFalse(self.audio.exists())
        self.assertFalse(self.database.exists())

    def test_failed_index_or_mirror_publication_keeps_audio_and_allows_clear_retry(self):
        real_replace = studio.os.replace
        real_sync = studio._fsync_cache_directory
        for phase in ("main_replace", "main_directory_sync", "mirror_copy", "mirror_replace",
                      "mirror_directory_sync"):
            with self.subTest(phase=phase):
                self.selected_json()
                self.audio.write_bytes(b"audio")
                directory_syncs = [0]

                def replace(source, destination):
                    if ((phase == "main_replace" and Path(destination) == self.main)
                            or (phase == "mirror_replace" and Path(destination) == self.backup)):
                        raise OSError("publication failed")
                    return real_replace(source, destination)

                def sync(directory):
                    directory_syncs[0] += 1
                    if ((phase == "main_directory_sync" and directory_syncs[0] == 1)
                            or (phase == "mirror_directory_sync" and directory_syncs[0] == 2)):
                        raise OSError("publication failed")
                    return real_sync(directory)

                copy_patch = (mock.patch.object(studio.shutil, "copy2", side_effect=OSError("publication failed"))
                              if phase == "mirror_copy" else mock.patch.object(studio.shutil, "copy2", wraps=studio.shutil.copy2))
                with copy_patch, mock.patch.object(studio.os, "replace", side_effect=replace), \
                        mock.patch.object(studio, "_fsync_cache_directory", side_effect=sync):
                    with self.assertRaisesRegex(OSError, "publication failed"):
                        studio.clear_cache_storage(self.cache)
                self.assertTrue(self.audio.exists())
                self.assertEqual(studio.get_active_cache_backend(self.cache), "json")
                self.assertFalse(list(self.cache.glob(".*.tmp")))
                studio.clear_cache_storage(self.cache)
                self.assert_empty_json()
                self.assertFalse(self.audio.exists())

    def test_mirror_write_access_and_sync_precede_audio_removal(self):
        self.selected_json()
        real_fsync = studio.os.fsync
        real_replace = studio.os.replace
        file_syncs = [0]
        directory_syncs = [0]

        def sync_file(descriptor):
            self.assertTrue(self.audio.exists())
            studio.os.write(descriptor, b"")
            file_syncs[0] += 1
            return real_fsync(descriptor)

        def sync_directory(directory):
            self.assertEqual(Path(directory), self.cache)
            self.assertTrue(self.audio.exists())
            directory_syncs[0] += 1

        def replace(source, destination):
            expected_syncs = 1 if Path(destination) == self.main else 2
            self.assertEqual(file_syncs[0], expected_syncs)
            return real_replace(source, destination)

        with mock.patch.object(studio.os, "fsync", side_effect=sync_file), \
                mock.patch.object(studio.os, "replace", side_effect=replace), \
                mock.patch.object(studio, "_fsync_cache_directory", side_effect=sync_directory):
            studio.clear_cache_storage(self.cache)
        self.assertEqual(file_syncs[0], 2)
        self.assertEqual(directory_syncs[0], 2)
        self.assert_empty_json()
        self.assertFalse(self.audio.exists())

    def test_failed_file_sync_keeps_audio_before_clear_retry(self):
        real_fsync = studio.os.fsync
        for fail_at in (1, 2):
            with self.subTest(file_sync=fail_at):
                self.selected_json()
                self.audio.write_bytes(b"audio")
                file_syncs = [0]

                def sync_file(descriptor):
                    if stat.S_ISREG(studio.os.fstat(descriptor).st_mode):
                        file_syncs[0] += 1
                        if file_syncs[0] == fail_at:
                            raise OSError("file sync failed")
                    return real_fsync(descriptor)

                with mock.patch.object(studio.os, "fsync", side_effect=sync_file):
                    with self.assertRaisesRegex(OSError, "file sync failed"):
                        studio.clear_cache_storage(self.cache)
                self.assertTrue(self.audio.exists())
                self.assertEqual(studio.get_active_cache_backend(self.cache), "json")
                studio.clear_cache_storage(self.cache)
                self.assert_empty_json()
                self.assertFalse(self.audio.exists())

    def test_failed_mirror_write_keeps_evicted_metadata_and_audio_for_retry(self):
        retained = self.cache / "audio" / ("b" * 32 + ".ogg")
        retained.write_bytes(b"still referenced audio")
        self.records["retained"] = {"file_name": retained.name, "created_at": studio.time.time()}
        self.selected_json()
        config = copy.deepcopy(studio.DEFAULT_CONFIG)
        config.update(cache_dir=str(self.cache), input_dir=str(self.root / "input"),
                      output_dir=str(self.root / "output"), normalizer_enabled=False,
                      enable_cache_ttl=True, cache_ttl_hours=1)
        processor = studio.TTSProcessor(config, shared_processing_statuses={})
        self.addCleanup(processor.cleanup_transient_audio_files)
        processor.unsaved_cache_items = 1
        with mock.patch.object(studio.shutil, "copy2", side_effect=OSError("mirror failed")), \
                self.assertLogs(level="ERROR"):
            self.assertFalse(processor.flush_cache())
        self.assertIn("removed", processor.cache)
        self.assertEqual(processor.unsaved_cache_items, 1)
        self.assertTrue(self.audio.exists())
        self.assertTrue(processor.flush_cache())
        self.assertEqual(set(processor.cache), {"retained"})
        self.assertEqual(set(json.loads(self.main.read_text())), {"retained"})
        self.assertEqual(json.loads(self.main.read_text()), json.loads(self.backup.read_text()))
        self.assertEqual(studio.get_active_cache_backend(self.cache), "json")
        self.assertFalse(self.audio.exists())
        self.assertTrue(retained.exists())

    def test_new_audio_remains_usable_after_partially_published_json_save(self):
        self.selected_json()
        config = copy.deepcopy(studio.DEFAULT_CONFIG)
        config.update(cache_dir=str(self.cache), input_dir=str(self.root / "input"),
                      output_dir=str(self.root / "output"), normalizer_enabled=False,
                      auto_trim_silence=False, cache_save_frequency=1,
                      api_time_window=0, api_max_requests=100, max_retries=3)
        processor = studio.TTSProcessor(config, shared_processing_statuses={})
        self.addCleanup(processor.cleanup_transient_audio_files)
        audio = regression.CacheBehaviorTests.complete_cached_opus()
        response = mock.Mock(status_code=200)
        response.json.return_value = {"results": [{"audio": base64.b64encode(audio).decode("ascii")}]}
        processor.session.post = mock.Mock(return_value=response)
        real_replace = studio.os.replace
        for phase in ("main_directory_sync", "mirror_copy", "mirror_replace"):
            with self.subTest(phase=phase):
                text = f"Новая фраза {phase}."

                def replace(source, destination):
                    if phase == "mirror_replace" and Path(destination) == self.backup:
                        raise OSError("save failed")
                    return real_replace(source, destination)

                copy_patch = (mock.patch.object(studio.shutil, "copy2", side_effect=OSError("save failed"))
                              if phase == "mirror_copy" else mock.patch.object(studio.shutil, "copy2", wraps=studio.shutil.copy2))
                directory_patch = (mock.patch.object(studio, "_fsync_cache_directory", side_effect=OSError("save failed"))
                                   if phase == "main_directory_sync" else mock.patch.object(studio, "_fsync_cache_directory", wraps=studio._fsync_cache_directory))
                with copy_patch, directory_patch, \
                        mock.patch.object(studio.os, "replace", side_effect=replace), \
                        self.assertLogs(level="ERROR"):
                    result, success = processor.synthesize_sentence(text, text)
                self.assertTrue(success)
                self.assertEqual(result.read_bytes(), audio)
                key = processor.get_hash(text)
                self.assertEqual(processor.cache[key]["file_name"], result.name)
                self.assertEqual(json.loads(self.main.read_text())[key]["file_name"], result.name)
                self.assertEqual(processor.unsaved_cache_items, 1)
                request_count = processor.session.post.call_count
                self.assertEqual(processor.synthesize_sentence(text, text), (result, True))
                self.assertEqual(processor.session.post.call_count, request_count)
                self.assertTrue(processor.flush_cache())
                self.assertEqual(processor.unsaved_cache_items, 0)
                self.assertEqual(json.loads(self.main.read_text()), json.loads(self.backup.read_text()))
                self.assertEqual(result.read_bytes(), audio)

    def test_windows_directory_sync_does_not_open_or_fsync_a_directory(self):
        operating_system = mock.Mock()
        operating_system.name = "nt"
        with mock.patch.object(studio, "os", operating_system):
            studio._fsync_cache_directory(self.cache)
        operating_system.open.assert_not_called()
        operating_system.fsync.assert_not_called()

    def test_sqlite_clear_preserves_its_backend_and_does_not_create_json(self):
        index = studio.acquire_sqlite_cache_index(self.cache)
        try:
            index.upsert("removed", self.records["removed"])
        finally:
            studio.release_sqlite_cache_index(index)
        studio.clear_cache_storage(self.cache)
        self.assertEqual(studio.get_active_cache_backend(self.cache), "sqlite")
        self.assertTrue(self.marker.is_file())
        self.assertFalse(self.main.exists())
        self.assertFalse(self.backup.exists())
        self.assertFalse(self.audio.exists())
        index = studio.acquire_sqlite_cache_index(self.cache)
        try:
            self.assertEqual(index.count(), 0)
        finally:
            studio.release_sqlite_cache_index(index)


if __name__ == "__main__":
    unittest.main()
