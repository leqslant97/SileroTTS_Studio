"""Проверки предварительной оценки текста и явных пауз синтеза."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_regressions import studio


class SourcePauseEstimateTests(unittest.TestCase):
    def context(self, *, mode="sentence", prepared=False):
        return studio.TTSProcessor.normalization_context({
            "normalizer_enabled": False,
            "glossary_enabled": False,
            "text_is_prepared": prepared,
            "synthesis_mode": mode,
            "separator_symbols": "---",
            "pause_file_start": 101,
            "pause_file_end": 103,
            "pause_sentence": 11,
            "pause_paragraph": 19,
            "pause_speech": 23,
            "pause_colon": 29,
            "pause_separator": 47,
        })

    def collecting_context(self, *, mode="sentence", prepared=False):
        context = self.context(mode=mode, prepared=prepared)
        directory = tempfile.mkdtemp(prefix="silero-pause-estimate-")
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        root = Path(directory)
        context.is_stopped = False
        context.cfg["output_dir"] = str(root)
        context._save_cache = mock.Mock()
        context.synthesize_sentence = mock.Mock(
            return_value=(root / "speech.ogg", True)
        )
        context._get_silence_file = mock.Mock(
            side_effect=lambda milliseconds: root / f"pause-{milliseconds}.ogg"
        )
        return context

    def assert_runtime_matches_estimate(self, context, raw_text):
        tasks = context._build_synthesis_tasks(raw_text)
        statistics = context.estimate_duration_statistics(raw_text)
        result = context.process_raw_text(
            raw_text,
            "chapter.mp3",
            save_to_disk=False,
            return_audio_files=True,
        )

        self.assertEqual(result["status"], "success")
        self.assertEqual(statistics["task_count"], len(tasks))
        self.assertEqual(
            statistics["speech_characters"],
            sum(len(str(task[0])) for task in tasks if task[0] != "__SILENCE__"),
        )
        self.assertEqual(
            statistics["characters"], studio.source_text_character_count(raw_text)
        )
        runtime_pause_seconds = sum(
            int(call.args[0])
            for call in context._get_silence_file.call_args_list
        ) / 1000.0
        self.assertAlmostEqual(
            statistics["pause_seconds"], runtime_pause_seconds, places=9
        )
        return tasks, statistics, context._get_silence_file.call_args_list

    def test_sentence_mode_counts_sentence_boundary_and_file_edges(self):
        context = self.collecting_context(mode="sentence")

        tasks, statistics, pauses = self.assert_runtime_matches_estimate(
            context, "Первое. Второе.\nТретье."
        )

        self.assertEqual([call.args[0] for call in pauses], [101, 11, 19, 103])
        self.assertEqual(statistics["task_count"], 3)
        self.assertEqual(
            [task[2] for task in tasks if task[0] != "__SILENCE__"],
            [0, 11, 19],
        )

    def test_paragraph_mode_does_not_add_sentence_pause(self):
        context = self.collecting_context(mode="paragraph")

        _tasks, statistics, pauses = self.assert_runtime_matches_estimate(
            context, "Первое. Второе.\n— Реплика."
        )

        self.assertEqual([call.args[0] for call in pauses], [101, 23, 103])
        self.assertAlmostEqual(statistics["pause_seconds"], 0.227)

    def test_full_mode_keeps_model_internal_boundaries_without_fake_pauses(self):
        context = self.collecting_context(mode="full")

        tasks, statistics, pauses = self.assert_runtime_matches_estimate(
            context, "Автор сказал:\n«Ответ»."
        )

        self.assertEqual(len(tasks), 1)
        self.assertEqual([call.args[0] for call in pauses], [101, 103])
        self.assertAlmostEqual(statistics["pause_seconds"], 0.204)

    def test_full_safe_limit_adds_boundary_pause_once(self):
        context = self.collecting_context(mode="full")
        context.cfg["pause_colon"] = 900

        with mock.patch.object(studio, "SAFE_LIMIT", 18):
            tasks, statistics, pauses = self.assert_runtime_matches_estimate(
                context, "Автор сказал:\n«Ответ»."
            )

        self.assertGreater(len(tasks), 1)
        self.assertEqual([call.args[0] for call in pauses], [101, 900, 103])
        self.assertAlmostEqual(statistics["pause_seconds"], 1.104)

    def test_full_technical_split_of_one_sentence_has_no_added_pause(self):
        context = self.collecting_context(mode="full")
        raw_text = ("Слово " * 12).strip() + "."

        with mock.patch.object(studio, "SAFE_LIMIT", 18):
            tasks, statistics, pauses = self.assert_runtime_matches_estimate(
                context, raw_text
            )

        self.assertGreater(len(tasks), 1)
        self.assertEqual([call.args[0] for call in pauses], [101, 103])
        self.assertAlmostEqual(statistics["pause_seconds"], 0.204)

    def test_separator_and_boundary_pause_use_one_maximum(self):
        context = self.collecting_context(mode="sentence")

        _tasks, statistics, pauses = self.assert_runtime_matches_estimate(
            context, "Авторский текст.\n---\n— Реплика."
        )

        self.assertEqual([call.args[0] for call in pauses], [101, 47, 103])
        self.assertAlmostEqual(statistics["pause_seconds"], 0.251)

        context = self.collecting_context(mode="sentence")
        context.cfg["pause_separator"] = 17
        _tasks, statistics, pauses = self.assert_runtime_matches_estimate(
            context, "Авторский текст.\n---\n— Реплика."
        )
        self.assertEqual([call.args[0] for call in pauses], [101, 23, 103])
        self.assertAlmostEqual(statistics["pause_seconds"], 0.227)

    def test_consecutive_separators_keep_two_pauses(self):
        context = self.collecting_context(mode="sentence")

        _tasks, statistics, pauses = self.assert_runtime_matches_estimate(
            context, "Авторский текст.\n---\n---\nПродолжение."
        )

        self.assertEqual([call.args[0] for call in pauses], [101, 47, 47, 103])
        self.assertAlmostEqual(statistics["pause_seconds"], 0.298)

    def test_empty_and_fully_skipped_text_have_no_file_edge_pauses(self):
        for raw_text in (".", "(王)"):
            with self.subTest(raw_text=raw_text):
                context = self.collecting_context(mode="sentence")
                tasks = context._build_synthesis_tasks(raw_text)
                statistics = context.estimate_duration_statistics(raw_text)
                result = context.process_raw_text(
                    raw_text,
                    "chapter.mp3",
                    save_to_disk=False,
                    return_audio_files=True,
                )
                self.assertEqual(result["status"], "empty")
                self.assertEqual(tasks, [])
                self.assertEqual(statistics["task_count"], 0)
                self.assertEqual(statistics["speech_characters"], 0)
                self.assertEqual(statistics["pause_seconds"], 0.0)
                self.assertEqual(context._get_silence_file.call_args_list, [])

    def test_separator_only_text_keeps_intentional_pause_and_edges(self):
        context = self.collecting_context(mode="sentence")

        tasks, statistics, pauses = self.assert_runtime_matches_estimate(
            context, "---"
        )

        self.assertEqual(tasks, [("__SILENCE__", 47, 0)])
        self.assertEqual([call.args[0] for call in pauses], [101, 47, 103])
        self.assertEqual(statistics["speech_characters"], 0)
        self.assertAlmostEqual(statistics["pause_seconds"], 0.251)

    def test_skipped_paragraph_does_not_carry_colon_pause_forward(self):
        context = self.collecting_context(mode="paragraph")
        context.cfg["pause_colon"] = 900

        _tasks, statistics, pauses = self.assert_runtime_matches_estimate(
            context, "Автор сказал:\n(王)\nПродолжение."
        )

        self.assertEqual([call.args[0] for call in pauses], [101, 19, 103])
        self.assertAlmostEqual(statistics["pause_seconds"], 0.223)

    def test_glossary_regex_changes_structure_and_prepared_text_bypasses_it(self):
        raw_text = "Глава 1. Заголовок"
        base = self.collecting_context(mode="sentence")
        _base_tasks, base_statistics, _base_pauses = self.assert_runtime_matches_estimate(
            base, raw_text
        )

        transformed = self.collecting_context(mode="sentence")
        transformed.cfg["glossary_enabled"] = True
        transformed.load_glossary_data({
            "regex_rules": [{
                "pattern": r"^(Глава\s+\d+\.)\s*(.+)$",
                "repl": r"\1\n- \2\n---",
            }]
        })
        transformed_tasks, transformed_statistics, transformed_pauses = (
            self.assert_runtime_matches_estimate(transformed, raw_text)
        )
        self.assertGreater(len(transformed_tasks), 1)
        self.assertGreater(
            transformed_statistics["pause_seconds"], base_statistics["pause_seconds"]
        )
        self.assertIn(47, [call.args[0] for call in transformed_pauses])

        prepared = self.collecting_context(mode="sentence", prepared=True)
        prepared.cfg["glossary_enabled"] = True
        prepared.load_glossary_data({
            "regex_rules": [{
                "pattern": r"^(Глава\s+\d+\.)\s*(.+)$",
                "repl": r"\1\n- \2\n---",
            }]
        })
        prepared_tasks, prepared_statistics, _prepared_pauses = (
            self.assert_runtime_matches_estimate(prepared, raw_text)
        )
        self.assertEqual(
            [task[2] for task in prepared_tasks],
            [task[2] for task in base._build_synthesis_tasks(raw_text)],
        )
        self.assertEqual(
            prepared_statistics["pause_seconds"], base_statistics["pause_seconds"]
        )
        self.assertEqual(prepared_statistics["task_count"], base_statistics["task_count"])

    def test_cancellation_stops_builder_and_estimator_before_work(self):
        context = self.collecting_context(mode="sentence")
        cancelled = mock.Mock(return_value=True)

        with self.assertRaises(InterruptedError):
            context._build_synthesis_tasks("Первое. Второе.", cancelled=cancelled)
        with self.assertRaises(InterruptedError):
            context.estimate_duration_statistics("Первое. Второе.", cancelled=cancelled)
        self.assertGreaterEqual(cancelled.call_count, 2)

    def test_estimation_signature_tracks_rules_but_ignores_rate_and_prepared_rules(self):
        config = {
            "normalizer_enabled": True,
            "normalizer_mode": "tts",
            "normalizer_options": {"enable_math_normalization": True},
            "glossary_enabled": True,
            "auto_plus": True,
            "auto_abbreviations": True,
            "auto_short_words": True,
            "synthesis_mode": "sentence",
            "pause_sentence": 11,
        }
        glossary = studio.empty_glossary_data()
        glossary["regex_rules"] = [{"pattern": "API", "repl": "эй пи ай"}]
        base = studio.source_duration_estimation_signature(config, glossary)

        changed_glossary = dict(glossary)
        changed_glossary["regex_rules"] = [{"pattern": "API", "repl": "а пи ай"}]
        self.assertNotEqual(
            base,
            studio.source_duration_estimation_signature(config, changed_glossary),
        )
        changed_mode = dict(config, synthesis_mode="paragraph")
        self.assertNotEqual(base, studio.source_duration_estimation_signature(changed_mode, glossary))
        changed_pause = dict(config, pause_sentence=17)
        self.assertNotEqual(base, studio.source_duration_estimation_signature(changed_pause, glossary))
        changed_rate = dict(config, chars_per_minute=1200)
        self.assertEqual(base, studio.source_duration_estimation_signature(changed_rate, glossary))

        prepared = dict(config, text_is_prepared=True)
        prepared_base = studio.source_duration_estimation_signature(prepared, glossary)
        prepared_changed_glossary = dict(glossary)
        prepared_changed_glossary["regex_rules"] = [{"pattern": "API", "repl": "а пи ай"}]
        self.assertEqual(
            prepared_base,
            studio.source_duration_estimation_signature(
                dict(prepared, normalizer_options={"enable_math_normalization": False}),
                prepared_changed_glossary,
            ),
        )


if __name__ == "__main__":
    unittest.main()
