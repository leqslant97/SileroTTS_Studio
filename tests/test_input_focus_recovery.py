"""Восстановление ввода не заменяет новое поле и не возвращает скрытую вкладку."""

import unittest
from unittest import mock

from test_regressions import studio


class InputFocusRecoveryTests(unittest.TestCase):
    def make_app(self):
        app = object.__new__(studio.TTSApp)
        app.root = mock.Mock()
        app.root.winfo_exists.return_value = True
        app.root.state.return_value = "normal"
        app.root.focus_get.return_value = None
        app.root.grab_current.return_value = None
        app._mac_window_active = True
        app._is_closing = False
        app._is_dark_appearance = False
        app._detect_dark_appearance = mock.Mock(return_value=False)
        app._sync_task_notification_appearance = mock.Mock()
        app._register_palette_widget = mock.Mock()
        app.get_status_color = mock.Mock(return_value="black")
        return app

    def entry(self, app, *, viewable=True):
        entry = mock.Mock(spec=studio.ttk.Entry)
        entry.winfo_exists.return_value = True
        entry.winfo_viewable.return_value = viewable
        entry.winfo_toplevel.return_value = app.root
        entry.cget.return_value = "normal"
        entry.instate.return_value = False
        return entry

    def close_notification(self, app, previous):
        app.root.focus_get.return_value = previous
        popup = mock.Mock()
        popup.winfo_screenwidth.return_value = 1600
        popup.winfo_screenheight.return_value = 1000
        app.root.winfo_width.return_value = 900
        app.root.winfo_height.return_value = 600
        app.root.winfo_rootx.return_value = 0
        app.root.winfo_rooty.return_value = 0
        with mock.patch.object(studio.tk, "Toplevel", return_value=popup), \
                mock.patch.object(studio.tk, "Text"), \
                mock.patch.object(studio.ttk, "Frame"), \
                mock.patch.object(studio.ttk, "Label"), \
                mock.patch.object(studio.ttk, "Scrollbar"), \
                mock.patch.object(studio.ttk, "Button") as button:
            app._create_task_notification("warning", "Остановлено", "Синтез прерван")
        focused = mock.Mock()
        focused.winfo_toplevel.return_value = popup
        app.root.focus_get.return_value = focused
        popup.destroy.side_effect = lambda: setattr(app.root.focus_get, "return_value", None)
        button.call_args.kwargs["command"]()
        return app.root.after_idle.call_args.args[0]

    def test_notification_keeps_input_selected_after_close_before_idle(self):
        for previous_state in ("visible", "hidden", "destroyed"):
            with self.subTest(previous_state=previous_state):
                app = self.make_app()
                previous = self.entry(app, viewable=previous_state != "hidden")
                previous.winfo_exists.return_value = previous_state != "destroyed"
                restore = self.close_notification(app, previous)
                current = self.entry(app)
                app.root.focus_get.return_value = current
                restore()
                previous.focus_set.assert_not_called()
                app.root.focus_set.assert_not_called()

    def test_notification_does_not_restore_input_on_hidden_notebook_page(self):
        app = self.make_app()
        previous = self.entry(app, viewable=False)
        restore = self.close_notification(app, previous)
        restore()
        previous.focus_set.assert_not_called()
        app.root.focus_set.assert_called_once_with()

    def test_messagebox_keeps_later_field_and_editor_grab(self):
        for editor in (False, True):
            with self.subTest(editor=editor):
                app = self.make_app()
                previous = self.entry(app)
                app._schedule_focus_after_messagebox(previous)
                current = self.entry(app)
                if editor:
                    owner = mock.Mock()
                    current.winfo_toplevel.return_value = owner
                    owner.winfo_toplevel.return_value = owner
                    app.root.grab_current.return_value = owner
                app.root.focus_get.return_value = current
                app.root.after_idle.call_args.args[0]()
                previous.focus_set.assert_not_called()
                app.root.focus_set.assert_not_called()

    def test_messagebox_does_not_restore_hidden_input(self):
        app = self.make_app()
        previous = self.entry(app, viewable=False)
        app._schedule_focus_after_messagebox(previous)
        app.root.after_idle.call_args.args[0]()
        previous.focus_set.assert_not_called()
        app.root.focus_set.assert_called_once_with()

    def test_click_chooses_enabled_input_over_stale_root_or_hidden_focus(self):
        for old in ("root", "hidden", "other_input"):
            with self.subTest(old=old):
                app = self.make_app()
                current = app.root if old == "root" else self.entry(app, viewable=old != "hidden")
                app.root.winfo_toplevel.return_value = app.root
                app.root.focus_get.return_value = current
                clicked = self.entry(app)
                app._restore_focus_on_app_click(mock.Mock(widget=clicked))
                app.root.after_idle.call_args.args[0]()
                clicked.focus_set.assert_called_once_with()
                current.focus_set.assert_not_called()
                app.root.focus_force.assert_not_called()

    def test_queued_click_keeps_new_editor_focus_and_grab(self):
        app = self.make_app()
        clicked = self.entry(app)
        app._restore_focus_on_app_click(mock.Mock(widget=clicked))
        editor = mock.Mock()
        editor.winfo_toplevel.return_value = editor
        app.root.focus_get.return_value = editor
        app.root.grab_current.return_value = editor
        app.root.after_idle.call_args.args[0]()
        clicked.focus_set.assert_not_called()
        editor.grab_release.assert_not_called()

    def test_queued_click_preserves_a_later_field_in_the_same_window(self):
        app = self.make_app()
        previous = self.entry(app)
        app.root.focus_get.return_value = previous
        clicked = self.entry(app)
        app._restore_focus_on_app_click(mock.Mock(widget=clicked))
        later = self.entry(app)
        app.root.focus_get.return_value = later
        app.root.after_idle.call_args.args[0]()
        clicked.focus_set.assert_not_called()
        later.focus_set.assert_called_once_with()

    def test_click_does_not_enable_a_disabled_field(self):
        app = self.make_app()
        current = self.entry(app)
        app.root.focus_get.return_value = current
        clicked = self.entry(app)
        clicked.cget.return_value = "disabled"
        app._restore_focus_on_app_click(mock.Mock(widget=clicked))
        app.root.after_idle.call_args.args[0]()
        clicked.focus_set.assert_not_called()
        clicked.configure.assert_not_called()


if __name__ == "__main__":
    unittest.main()
