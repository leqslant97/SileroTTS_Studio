"""Выбор темы уведомлений сохраняет совместимость со старыми Tk и другими ОС."""

import unittest
from unittest import mock

from test_regressions import studio


class NotificationAppearanceCompatibilityTests(unittest.TestCase):
    def test_old_tk_without_appearance_attribute_keeps_working(self):
        app = object.__new__(studio.TTSApp)
        app._is_dark_appearance = True
        popup = mock.Mock()
        popup.attributes.side_effect = studio.tk.TclError("unknown option")
        with mock.patch.object(studio.sys, "platform", "darwin"):
            app._sync_task_notification_appearance(popup)
        popup.attributes.assert_called_once_with("-appearance", "darkaqua")

    def test_other_platforms_keep_their_native_window_theme(self):
        app = object.__new__(studio.TTSApp)
        popup = mock.Mock()
        with mock.patch.object(studio.sys, "platform", "linux"):
            app._sync_task_notification_appearance(popup)
        popup.attributes.assert_not_called()


if __name__ == "__main__":
    unittest.main()
