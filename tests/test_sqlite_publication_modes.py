"""Owned Ogg publication and optional receipts preserve cache integrity."""

import contextlib
import json
import os
from pathlib import Path
import sqlite3
import unittest
from unittest import mock
import uuid

from tests import test_sqlite_cache_recovery as recovery
from tests import test_sqlite_cache_runtime_core as core

studio = core.studio


class SQLitePublicationModeTests(unittest.TestCase):
    setUpClass = classmethod(core.SQLiteRuntimeCoreTests.setUpClass.__func__)
    setUp = core.SQLiteRuntimeCoreTests.setUp
    close_indices = core.SQLiteRuntimeCoreTests.close_indices
    migrate = core.SQLiteRuntimeCoreTests.migrate
    acquire = core.SQLiteRuntimeCoreTests.acquire
    crash_copy = recovery.SQLiteRecoveryTests.crash_copy
    open_crash = recovery.SQLiteRecoveryTests.open_crash

    def owned(self):
        path = self.cache / "audio" / ("prepared_" + uuid.uuid4().hex + ".ogg")
        path.write_bytes(self.audio)
        return path

    def intents(self, cache=None):
        return list(((cache or self.cache) / "publication_intents").glob("*.json"))

    def committed(self, index, key="key"):
        with contextlib.closing(sqlite3.connect(index.path)) as connection:
            row = connection.execute("SELECT record_json FROM entries WHERE key=?", (key,)).fetchone()
        return None if row is None else json.loads(row[0])

    def retired(self, index):
        return {path for batch in index.collect_retired_audio() for path in batch}

    def test_default_borrowed_publication_preserves_input_and_writes_receipt(self):
        self.migrate({})
        index = self.acquire()
        with mock.patch.object(studio.shutil, "copyfile", wraps=studio.shutil.copyfile) as copy:
            published = index.publish_audio("key", self.prepared, {"unknown": ["ёж"]})
        self.assertEqual(copy.call_count, 1)
        self.assertEqual(self.prepared.read_bytes(), self.audio)
        self.assertEqual(published.read_bytes(), self.audio)
        self.assertEqual(index.get("key")["unknown"], ["ёж"])
        self.assertEqual(len(self.intents()), 1)
        self.assertIsNone(self.committed(index))
        index.flush()
        self.assertEqual(self.intents(), [])
        self.assertEqual(self.committed(index)["file_name"], published.name)

    def test_owned_publication_moves_original_inode_without_copying(self):
        self.migrate({})
        index = self.acquire()
        prepared = self.owned()
        identity = (prepared.stat().st_dev, prepared.stat().st_ino)
        with mock.patch.object(studio.shutil, "copyfile", side_effect=AssertionError("audio copy forbidden")):
            published = index.publish_audio("key", prepared, {"version": 1}, take_ownership=True)
        self.assertFalse(prepared.exists())
        self.assertEqual((published.stat().st_dev, published.stat().st_ino), identity)
        self.assertEqual(published.read_bytes(), self.audio)
        self.assertEqual(len(self.intents()), 1)
        index.flush()

    def test_owned_publication_without_journal_moves_audio_and_creates_no_receipt(self):
        self.migrate({})
        index = self.acquire()
        prepared = self.owned()
        with mock.patch.object(studio.shutil, "copyfile", side_effect=AssertionError("audio copy forbidden")), \
                mock.patch.object(studio, "_write_cache_json_durable", side_effect=AssertionError("receipt forbidden")):
            published = index.publish_audio("key", prepared, {"unknown": ["ёж"]},
                                            take_ownership=True, journal=False)
            self.assertEqual(index.get("key")["file_name"], published.name)
            self.assertIsNone(self.committed(index))
            index.flush()
        self.assertFalse(prepared.exists())
        self.assertEqual(published.read_bytes(), self.audio)
        self.assertEqual(self.committed(index)["unknown"], ["ёж"])
        self.assertFalse((self.cache / "publication_intents").exists())

    def test_owned_rejects_external_stable_missing_and_symlink_inputs_without_replacing_old_audio(self):
        self.migrate({})
        index = self.acquire()
        old = index.publish_audio("key", self.prepared, {"version": 1})
        index.flush()
        external = self.root / ("prepared_" + uuid.uuid4().hex + ".ogg")
        external.write_bytes(self.audio)
        wrong_name = self.cache / "audio" / "prepared.ogg"
        wrong_name.write_bytes(self.audio)
        missing = self.cache / "audio" / ("prepared_" + uuid.uuid4().hex + ".ogg")
        symbolic = self.cache / "audio" / ("prepared_" + uuid.uuid4().hex + ".ogg")
        symbolic.symlink_to(self.prepared)
        bad = self.owned()
        bad.write_bytes(self.audio[:-5])
        inputs = (external, old, wrong_name, missing, symbolic, bad)
        for journal in (True, False):
            for path in inputs:
                with self.subTest(path=path.name, journal=journal):
                    with self.assertRaises(ValueError):
                        index.publish_audio("key", path, {"version": 2},
                                            take_ownership=True, journal=journal)
                    self.assertEqual(index.get("key")["file_name"], old.name)
                    self.assertEqual(old.read_bytes(), self.audio)
        self.assertEqual(external.read_bytes(), self.audio)
        self.assertEqual(wrong_name.read_bytes(), self.audio)
        self.assertEqual(bad.read_bytes(), self.audio[:-5])
        self.assertTrue(symbolic.is_symlink())
        self.assertEqual(self.intents(), [])

    def test_rejected_borrowed_input_is_preserved_in_both_modes(self):
        self.migrate({})
        index = self.acquire()
        old = index.publish_audio("key", self.prepared, {"version": 1})
        index.flush()
        damaged = self.root / "damaged.ogg"
        damaged.write_bytes(self.audio[:-5])
        symbolic = self.root / "symbolic.ogg"
        symbolic.symlink_to(self.prepared)
        for journal in (True, False):
            for path in (damaged, symbolic):
                with self.subTest(journal=journal, path=path.name):
                    with self.assertRaises(ValueError):
                        index.publish_audio("key", path, {"version": 2}, journal=journal)
        self.assertEqual(damaged.read_bytes(), self.audio[:-5])
        self.assertTrue(symbolic.is_symlink())
        self.assertEqual(self.prepared.read_bytes(), self.audio)
        self.assertEqual(index.get("key")["file_name"], old.name)

    def test_owned_failure_before_receipt_removes_staging_and_keeps_prior_generation(self):
        self.migrate({})
        index = self.acquire()
        old = index.publish_audio("key", self.prepared, {"version": 1})
        index.flush()
        prepared = self.owned()
        with mock.patch.object(studio, "_write_cache_json_durable", side_effect=OSError("receipt failed")):
            with self.assertRaisesRegex(OSError, "receipt failed") as error:
                index.publish_audio("key", prepared, {"version": 2}, take_ownership=True)
        self.assertNotIsInstance(error.exception, studio.CachePublicationError)
        self.assertFalse(prepared.exists())
        self.assertEqual(list((self.cache / "audio").glob(".prepared_*.ogg")), [])
        self.assertEqual(self.intents(), [])
        self.assertEqual(index.get("key")["file_name"], old.name)
        self.assertEqual(old.read_bytes(), self.audio)

    def test_owned_failure_after_receipt_before_final_rename_recovers_from_crash(self):
        self.migrate({})
        index = self.acquire()
        prepared = self.owned()
        real_replace = os.replace

        def fail_final_rename(source, destination):
            if Path(source).name.startswith(".prepared_"):
                raise OSError("final rename failed")
            return real_replace(source, destination)

        with mock.patch.object(studio.os, "replace", side_effect=fail_final_rename):
            with self.assertRaises(studio.CachePublicationError):
                index.publish_audio("key", prepared, {"unknown": ["ёж"], "version": 2},
                                    take_ownership=True)
        self.assertFalse(prepared.exists())
        self.assertEqual(len(self.intents()), 1)
        restored = self.open_crash(self.crash_copy(index))
        self.assertEqual(restored.get("key")["unknown"], ["ёж"])
        self.assertEqual(restored.get("key")["version"], 2)
        self.assertEqual((restored.cache_dir / "audio" / restored.get("key")["file_name"]).read_bytes(), self.audio)
        self.assertEqual(self.intents(restored.cache_dir), [])

    def test_owned_receipt_directory_sync_failure_retains_recoverable_staging(self):
        self.migrate({})
        index = self.acquire()
        prepared = self.owned()
        real_sync = studio._fsync_cache_directory
        failed = False

        def fail_receipt_sync(path):
            nonlocal failed
            if Path(path).resolve() == (self.cache / "publication_intents").resolve() and not failed:
                failed = True
                raise OSError("receipt directory sync failed")
            return real_sync(path)

        with mock.patch.object(studio, "_fsync_cache_directory", side_effect=fail_receipt_sync):
            with self.assertRaises(studio.CachePublicationError):
                index.publish_audio("key", prepared, {"version": 2}, take_ownership=True)
        intent = json.loads(self.intents()[0].read_text())
        self.assertEqual((self.cache / "audio" / intent["prepared_name"]).read_bytes(), self.audio)
        self.assertEqual(index.recover_publications(), [])
        self.assertEqual(index.get("key")["version"], 2)
        self.assertEqual(self.intents(), [])

    def test_owned_failure_after_rename_before_store_recovers_exact_metadata(self):
        self.migrate({})
        index = self.acquire()
        prepared = self.owned()
        with mock.patch.object(index, "_store", side_effect=OSError("store failed")):
            with self.assertRaises(studio.CachePublicationError) as error:
                index.publish_audio("key", prepared, {"unknown": ["ёж"], "usage_count": 7},
                                    take_ownership=True)
        self.assertTrue(error.exception.published_path.is_file())
        restored = self.open_crash(self.crash_copy(index))
        self.assertEqual(restored.get("key")["usage_count"], 7)
        self.assertEqual(restored.get("key")["unknown"], ["ёж"])
        self.assertEqual(self.intents(restored.cache_dir), [])

    def test_owned_uncommitted_publication_recovers_after_crash(self):
        self.migrate({})
        index = self.acquire()
        published = index.publish_audio("key", self.owned(), {"version": 2}, take_ownership=True)
        self.assertIsNone(self.committed(index))
        restored = self.open_crash(self.crash_copy(index))
        self.assertEqual(restored.get("key")["file_name"], published.name)
        self.assertEqual(restored.get("key")["version"], 2)

    def test_unprotected_publication_preserves_borrowed_input_and_audio_sync(self):
        self.migrate({})
        index = self.acquire()
        with mock.patch.object(studio.os, "fsync", wraps=studio.os.fsync) as sync, \
                mock.patch.object(studio, "_fsync_cache_directory", wraps=studio._fsync_cache_directory) as directory_sync:
            published = index.publish_audio("key", self.prepared, {"version": 2}, journal=False)
        self.assertGreaterEqual(sync.call_count, 1)
        self.assertEqual([Path(call.args[0]).resolve() for call in directory_sync.call_args_list],
                         [(self.cache / "audio").resolve(), (self.cache / "audio").resolve()])
        self.assertEqual(self.prepared.read_bytes(), self.audio)
        self.assertEqual(published.read_bytes(), self.audio)
        self.assertEqual(self.intents(), [])
        index.flush()

    def test_unprotected_commit_failure_keeps_pending_and_retirements_for_retry(self):
        self.migrate({})
        index = self.acquire()
        old = index.publish_audio("key", self.prepared, {"version": 1})
        index.flush()
        published = index.publish_audio("key", self.prepared, {"version": 2}, journal=False)
        pending = index.pending_count
        with mock.patch.object(index, "_commit_transaction", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaisesRegex(sqlite3.OperationalError, "disk full"):
                index.flush()
        self.assertEqual(index.pending_count, pending)
        self.assertEqual(index.get("key")["file_name"], published.name)
        self.assertEqual(self.committed(index)["file_name"], old.name)
        with contextlib.closing(sqlite3.connect(index.path)) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM retired_audio").fetchone()[0], 0)
        self.assertEqual(self.intents(), [])
        index.flush()
        self.assertEqual(self.retired(index), {old})
        self.assertTrue(old.is_file())

    def test_unprotected_flush_checks_digest_and_keeps_pending_when_audio_changed(self):
        self.migrate({})
        index = self.acquire()
        published = index.publish_audio("key", self.prepared, {"version": 2}, journal=False)
        published.write_bytes(b"corrupt")
        try:
            with self.assertRaisesRegex(ValueError, "mismatch"):
                index.flush()
            self.assertIsNone(self.committed(index))
            self.assertEqual(index.pending_count, 1)
        finally:
            published.write_bytes(self.audio)
        index.flush()
        self.assertEqual(self.committed(index)["file_name"], published.name)

    def test_unprotected_replacements_retire_all_intermediate_generations_after_commit(self):
        self.migrate({})
        index = self.acquire()
        index.max_pending_operations = 3
        old = index.publish_audio("key", self.prepared, {"version": 0})
        index.flush()
        generations = [old]
        for number in range(1, 14):
            generations.append(index.publish_audio("key", self.prepared, {"version": number}, journal=False))
            self.assertLessEqual(index.pending_count, 3)
            self.assertLessEqual(len(index._unprotected_publications), 3)
        index.flush()
        self.assertEqual(self.retired(index), set(generations[:-1]))
        self.assertTrue(all(path.is_file() for path in generations))
        for path in self.retired(index):
            path.unlink()
            index.acknowledge_retired_audio(path)
        self.assertEqual(self.retired(index), set())
        self.assertEqual(generations[-1].read_bytes(), self.audio)
        self.assertEqual(self.intents(), [])

    def test_unprotected_tracker_discards_large_historical_names_and_keeps_safe_retirements(self):
        historical = {f"key{number}": {"file_name": "../" + "x" * 16384 if number % 2
                                       else {"opaque": "x" * 16384}}
                      for number in range(10)}
        canonical = {"legacy": "a" * 32 + ".ogg",
                     "generation": "b" * 32 + "_" + "c" * 32 + ".ogg"}
        for key, name in canonical.items():
            historical[key] = {"file_name": name}
            (self.cache / "audio" / name).write_bytes(self.audio)
        self.migrate(historical)
        index = self.acquire()
        index.max_pending_bytes = 2048
        for key in historical:
            index.publish_audio(key, self.prepared, {}, journal=False)
        self.assertEqual(index.pending_count, len(historical))
        self.assertLessEqual(index.pending_bytes, index.max_pending_bytes)
        self.assertEqual(len(index._unprotected_publications), len(historical))
        predecessors = {publication["key"]: publication["previous_file_name"]
                        for publication in index._unprotected_publications.values()}
        self.assertEqual(predecessors,
                         {key: canonical.get(key) for key in historical})
        self.assertEqual(sum(len(name.encode("utf-8")) for name in predecessors.values()
                             if name is not None),
                         sum(len(name) for name in canonical.values()))
        index.flush()
        self.assertEqual(self.retired(index),
                         {(self.cache / "audio" / name).resolve() for name in canonical.values()})
        self.assertEqual(index._unprotected_publications, {})
        self.assertEqual(self.intents(), [])

    def test_unprotected_retirement_does_not_collect_another_keys_live_file(self):
        self.migrate({})
        index = self.acquire()
        old = index.publish_audio("key", self.prepared, {"version": 1})
        index.upsert("shared", {"file_name": old.name})
        index.flush()
        index.publish_audio("key", self.prepared, {"version": 2}, journal=False)
        index.flush()
        self.assertEqual(self.retired(index), set())
        self.assertTrue(old.is_file())
        index.delete("shared")
        index.flush()
        self.assertEqual(self.retired(index), {old})

    def test_unprotected_failure_before_store_discards_only_its_unreferenced_generation(self):
        self.migrate({})
        index = self.acquire()
        old = index.publish_audio("key", self.prepared, {"version": 1})
        index.flush()
        before = set((self.cache / "audio").iterdir())
        with mock.patch.object(index, "_store", side_effect=OSError("store failed")):
            with self.assertRaisesRegex(OSError, "store failed") as error:
                index.publish_audio("key", self.owned(), {"version": 2},
                                    take_ownership=True, journal=False)
        self.assertNotIsInstance(error.exception, studio.CachePublicationError)
        self.assertEqual(set((self.cache / "audio").iterdir()), before)
        self.assertEqual(index.get("key")["file_name"], old.name)
        self.assertEqual(self.intents(), [])

    def test_unprotected_store_reply_loss_retains_pending_audio_and_retirement(self):
        self.migrate({})
        index = self.acquire()
        old = index.publish_audio("key", self.prepared, {"version": 1})
        index.flush()
        real_store = index._store

        def store_then_raise(*args, **kwargs):
            real_store(*args, **kwargs)
            raise OSError("store reply lost")

        with mock.patch.object(index, "_store", side_effect=store_then_raise):
            with self.assertRaises(studio.CachePublicationError) as error:
                index.publish_audio("key", self.owned(), {"version": 2},
                                    take_ownership=True, journal=False)
        published = error.exception.published_path
        self.assertEqual(index.get("key")["file_name"], published.name)
        self.assertEqual(published.read_bytes(), self.audio)
        self.assertEqual(index.pending_count, 1)
        self.assertEqual(self.committed(index)["file_name"], old.name)
        self.assertEqual(self.intents(), [])
        index.flush()
        self.assertEqual(self.committed(index)["file_name"], published.name)
        self.assertEqual(self.retired(index), {old})

    def test_unprotected_uncommitted_crash_can_lose_entry_without_adopting_orphan(self):
        self.migrate({})
        index = self.acquire()
        published = index.publish_audio("key", self.owned(), {"version": 2},
                                        take_ownership=True, journal=False)
        restored_dir = self.crash_copy(index)
        restored = self.open_crash(restored_dir)
        self.assertIsNone(restored.get("key"))
        self.assertEqual((restored_dir / "audio" / published.name).read_bytes(), self.audio)
        self.assertEqual(self.intents(restored_dir), [])

    def test_committed_unprotected_publication_survives_crash(self):
        self.migrate({})
        index = self.acquire()
        published = index.publish_audio("key", self.prepared, {"version": 2}, journal=False)
        index.flush()
        restored = self.open_crash(self.crash_copy(index))
        self.assertEqual(restored.get("key")["file_name"], published.name)
        self.assertEqual(restored.get("key")["version"], 2)

    def test_protected_successor_commits_unprotected_predecessor_before_receipt(self):
        self.migrate({})
        index = self.acquire()
        unprotected = index.publish_audio("key", self.prepared, {"version": 1}, journal=False)
        protected = index.publish_audio("key", self.prepared, {"version": 2})
        self.assertEqual(self.committed(index)["file_name"], unprotected.name)
        self.assertEqual(index.pending_count, 1)
        with contextlib.closing(sqlite3.connect(index.path)) as connection:
            version = connection.execute("SELECT value FROM meta WHERE key=?", (index._version_key("key"),)).fetchone()[0]
        self.assertEqual(json.loads(self.intents()[0].read_text())["expected_previous"], version)
        restored = self.open_crash(self.crash_copy(index))
        self.assertEqual(restored.get("key")["file_name"], protected.name)
        self.assertEqual(restored.get("key")["version"], 2)

    def test_failed_predecessor_commit_prevents_protected_successor_from_consuming_input(self):
        self.migrate({})
        index = self.acquire()
        first = index.publish_audio("key", self.prepared, {"version": 1}, journal=False)
        prepared = self.owned()
        with mock.patch.object(index, "_commit_transaction", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(sqlite3.OperationalError):
                index.publish_audio("key", prepared, {"version": 2}, take_ownership=True)
        self.assertTrue(prepared.is_file())
        self.assertEqual(index.get("key")["file_name"], first.name)
        self.assertEqual(index.pending_count, 1)
        self.assertEqual(self.intents(), [])
        index.flush()

    def test_uncommitted_unprotected_successor_keeps_protected_predecessor_recoverable(self):
        self.migrate({})
        index = self.acquire()
        protected = index.publish_audio("key", self.prepared, {"version": 1})
        unprotected = index.publish_audio("key", self.prepared, {"version": 2}, journal=False)
        self.assertEqual(index.get("key")["file_name"], unprotected.name)
        self.assertEqual(len(self.intents()), 1)
        restored = self.open_crash(self.crash_copy(index))
        self.assertEqual(restored.get("key")["file_name"], protected.name)
        self.assertEqual(restored.get("key")["version"], 1)

    def test_committed_unprotected_successor_retires_protected_predecessor(self):
        self.migrate({})
        index = self.acquire()
        protected = index.publish_audio("key", self.prepared, {"version": 1})
        unprotected = index.publish_audio("key", self.prepared, {"version": 2}, journal=False)
        index.flush()
        self.assertEqual(self.intents(), [])
        self.assertEqual(self.retired(index), {protected})
        restored = self.open_crash(self.crash_copy(index))
        self.assertEqual(restored.get("key")["file_name"], unprotected.name)

    def test_unprotected_new_calls_preserve_and_recover_older_receipts(self):
        self.migrate({})
        index = self.acquire()
        protected = index.publish_audio("old", self.prepared, {"version": 1})
        index.publish_audio("new", self.prepared, {"version": 2}, journal=False)
        self.assertEqual(len(self.intents()), 1)
        restored = self.open_crash(self.crash_copy(index))
        self.assertEqual(restored.get("old")["file_name"], protected.name)
        self.assertIsNone(restored.get("new"))
        restored.publish_audio("new", self.prepared, {"version": 3}, journal=False)
        restored.flush()
        self.assertEqual(restored.get("old")["version"], 1)
        self.assertEqual(restored.get("new")["version"], 3)
        self.assertEqual(self.intents(restored.cache_dir), [])

    def test_unprotected_mode_keeps_recovery_block_and_owned_input(self):
        self.migrate({})
        index = self.acquire()
        prepared = self.owned()
        index._blocked_keys["key"] = "unresolved protected publication"
        try:
            with self.assertRaises(studio.CacheRecoveryError):
                index.publish_audio("key", prepared, {}, take_ownership=True, journal=False)
            self.assertEqual(prepared.read_bytes(), self.audio)
            self.assertEqual(self.intents(), [])
        finally:
            index._blocked_keys.clear()


if __name__ == "__main__":
    unittest.main()
