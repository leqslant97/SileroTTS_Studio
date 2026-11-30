"""Synthesis transfers owned Ogg and observes its own publication policy."""

import subprocess
import unittest
from pathlib import Path
from unittest import mock

from tests import test_sqlite_cache_synthesis as synthesis

studio = synthesis.studio


class SynthesisPublicationPolicyTests(unittest.TestCase):
    setUp = synthesis.SQLiteSynthesisTests.setUp
    prepare_active = synthesis.SQLiteSynthesisTests.prepare_active
    processor = synthesis.SQLiteSynthesisTests.processor
    persisted = synthesis.SQLiteSynthesisTests.persisted
    seed = synthesis.SQLiteSynthesisTests.seed

    def test_new_speech_transfers_owned_file_and_keeps_journal_by_default(self):
        processor = self.processor()
        processor.cfg.pop("cache_publication_journal", None)
        copyfile = studio.shutil.copyfile
        with mock.patch.object(processor.cache, "publish_audio", wraps=processor.cache.publish_audio) as publish, \
                mock.patch.object(studio.shutil, "copyfile", wraps=copyfile) as copies:
            result, success = processor.synthesize_sentence("Новый фрагмент.", "Новый фрагмент.")
        self.assertTrue(success)
        self.assertEqual(processor.session.post.call_count, 1)
        self.assertEqual(result.read_bytes(), self.audio)
        self.assertEqual(publish.call_args.kwargs, {"take_ownership": True, "journal": True})
        original = publish.call_args.args[1]
        self.assertFalse(original.exists())
        publication_copies = [call for call in copies.call_args_list
                              if Path(call.args[0]).name.startswith("prepared_")
                              and Path(call.args[1]).name.startswith(".prepared_")]
        self.assertEqual(publication_copies, [])
        self.assertEqual(len(list((processor.cache_dir / "publication_intents").glob("*.json"))), 1)
        processor.flush_cache()
        self.assertEqual(list((processor.cache_dir / "publication_intents").glob("*.json")), [])

    def test_opt_out_keeps_pending_hits_and_flushes_without_new_receipts(self):
        for value in (False, "false"):
            with self.subTest(value=value):
                processor = self.processor(cache_publication_journal=value)
                text = "Без журнала: " + str(value)
                with mock.patch.object(processor.cache, "publish_audio", wraps=processor.cache.publish_audio) as publish:
                    result, success = processor.synthesize_sentence(text, text)
                self.assertTrue(success)
                self.assertEqual(publish.call_args.kwargs, {"take_ownership": True, "journal": False})
                again, hit = processor.synthesize_sentence(text, text)
                self.assertTrue(hit)
                self.assertEqual(again, result)
                self.assertEqual(processor.session.post.call_count, 1)
                self.assertFalse(list((processor.cache_dir / "publication_intents").glob("*.json")))
                self.assertTrue(processor.flush_cache())
                self.assertEqual(self.persisted()[processor.get_hash(text)]["file_name"], result.name)

    def test_local_unprotected_publication_failure_does_not_repeat_http(self):
        processor = self.processor(cache_publication_journal=False, max_retries=3)
        with mock.patch.object(processor.cache, "_store", side_effect=OSError("injected enqueue failure")):
            _path, success = processor.synthesize_sentence("Локальная ошибка.", "Локальная ошибка.")
        self.assertFalse(success)
        self.assertEqual(processor.session.post.call_count, 1)
        self.assertFalse(list((processor.cache_dir / "publication_intents").glob("*.json")))
        self.assertIsNone(processor.cache.get(processor.get_hash("Локальная ошибка.")))

    def test_lazy_vorbis_conversion_transfers_owned_file_in_each_mode(self):
        for journal in (True, False):
            with self.subTest(journal=journal):
                processor = self.processor(cache_publication_journal=journal)
                text = "Старый Vorbis: " + str(journal)
                key, previous, _metadata = self.seed(processor, text, audio_codec="vorbis")
                subprocess.run([
                    studio.get_ffmpeg_path(), "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=0.15:sample_rate=48000", "-ac", "1", "-c:a",
                    "libvorbis", str(previous),
                ], check=True, capture_output=True)
                old_audio = previous.read_bytes()
                with mock.patch.object(processor.cache, "publish_audio", wraps=processor.cache.publish_audio) as publish:
                    result, success = processor.synthesize_sentence(text, text)
                self.assertTrue(success)
                processor.session.post.assert_not_called()
                self.assertEqual(publish.call_args.kwargs, {"take_ownership": True, "journal": journal})
                self.assertFalse(publish.call_args.args[1].exists())
                self.assertNotEqual(result, previous)
                self.assertEqual(previous.read_bytes(), old_audio)
                self.assertEqual(processor.cache.get(key)["file_name"], result.name)
                self.assertEqual(len(list((processor.cache_dir / "publication_intents").glob("*.json"))), int(journal))
                processor.flush_cache()


if __name__ == "__main__":
    unittest.main()
