"""Настройки восстановления публикации кэша совместимы и переносимы."""

import unittest
from unittest import mock

import test_close_confirmation as closing


studio = closing.studio


class CachePublicationJournalSettingsTests(unittest.TestCase):
    def test_legacy_default_and_boolean_strings(self):
        self.assertTrue(studio.DEFAULT_CONFIG["cache_publication_journal"])
        self.assertTrue(studio.normalize_config({})["cache_publication_journal"])

        for value in ("false", "0", "no", "off", False, 0):
            with self.subTest(value=value):
                self.assertFalse(
                    studio.normalize_config(
                        {"cache_publication_journal": value}
                    )["cache_publication_journal"]
                )
        for value in ("true", "1", "yes", "on", True, 1):
            with self.subTest(value=value):
                self.assertTrue(
                    studio.normalize_config(
                        {"cache_publication_journal": value}
                    )["cache_publication_journal"]
                )

    def test_cache_profile_export_and_import_round_trip(self):
        self.assertIn(
            "cache_publication_journal",
            studio._config_group_rules_data()["cache"],
        )
        profile = studio.select_config_values(
            {**studio.DEFAULT_CONFIG, "cache_publication_journal": False},
            {"cache"},
        )
        self.assertFalse(profile["cache_publication_journal"])

        restored = studio.merge_config_values(
            {**studio.DEFAULT_CONFIG, "cache_publication_journal": True},
            profile,
            {"cache"},
        )
        self.assertFalse(restored["cache_publication_journal"])

    def test_inline_warning_tracks_new_setting_and_cache_toggle_only(self):
        app = object.__new__(studio.TTSApp)
        app.config = {"use_cache": True}
        app.settings_vars = {
            "use_cache": mock.Mock(get=mock.Mock(return_value=True)),
            "cache_publication_journal": mock.Mock(
                get=mock.Mock(return_value=False)
            ),
        }
        app.lbl_cache_publication_journal_hint = mock.Mock()
        signature = object()
        accepted_policy = object()
        app._cache_warning_policy_signature = signature
        app._cache_warning_accepted_policy = accepted_policy

        app._refresh_cache_publication_journal_hint()

        warning = app.lbl_cache_publication_journal_hint.configure.call_args.kwargs[
            "text"
        ]
        self.assertIn("SQLite", warning)
        self.assertIn("отключения питания", warning)
        self.assertIn("запрос к API может повториться", warning)
        app.lbl_cache_publication_journal_hint.grid.assert_called_once_with()

        app.settings_vars["cache_publication_journal"].get.return_value = True
        app._refresh_cache_publication_journal_hint()
        self.assertEqual(
            app.lbl_cache_publication_journal_hint.configure.call_args.kwargs[
                "text"
            ],
            "",
        )
        app.lbl_cache_publication_journal_hint.grid_remove.assert_called_once_with()

        app.settings_vars["cache_publication_journal"].get.return_value = False
        app.settings_vars["use_cache"].get.return_value = False
        app._refresh_cache_publication_journal_hint()
        self.assertEqual(
            app.lbl_cache_publication_journal_hint.configure.call_args.kwargs[
                "text"
            ],
            "",
        )
        self.assertEqual(
            app.lbl_cache_publication_journal_hint.grid_remove.call_count, 2
        )
        self.assertIs(app._cache_warning_policy_signature, signature)
        self.assertIs(app._cache_warning_accepted_policy, accepted_policy)

    def test_missing_setting_var_uses_legacy_enabled_default(self):
        app = object.__new__(studio.TTSApp)
        app.config = {"use_cache": True}
        app.settings_vars = {
            "use_cache": mock.Mock(get=mock.Mock(return_value=True)),
        }
        app.lbl_cache_publication_journal_hint = mock.Mock()

        app._refresh_cache_publication_journal_hint()

        self.assertEqual(
            app.lbl_cache_publication_journal_hint.configure.call_args.kwargs[
                "text"
            ],
            "",
        )
        app.lbl_cache_publication_journal_hint.grid_remove.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
