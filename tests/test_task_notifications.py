"""Уведомления результата не захватывают ввод и не останавливают очередь UI."""

import unittest
from unittest import mock

from test_regressions import studio


class TaskNotificationSchedulingTests(unittest.TestCase):
    def make_app(self):
        app = object.__new__(studio.TTSApp)
        app.root = mock.Mock()
        app.root.winfo_exists.return_value = True
        app.root.grab_current.return_value = None
        app.root.after_idle.return_value = "idle-notice"
        app.root.after.return_value = "retry-notice"
        app._create_task_notification = mock.Mock()
        return app

    def test_closing_application_suppresses_late_task_results(self):
        app = self.make_app()
        app._is_closing = True
        app._show_task_notification("error", "Ошибка", "Поздний результат")
        app.root.after_idle.assert_not_called()
        app._create_task_notification.assert_not_called()

    def test_results_wait_for_current_callback_and_keep_their_order(self):
        app = self.make_app()
        for kind in ("info", "warning", "error"):
            app._show_task_notification(kind, kind, f"result-{kind}")
        app._create_task_notification.assert_not_called()
        app.root.after_idle.assert_called_once_with(app._drain_task_notifications)
        for _ in range(3):
            app._drain_task_notifications()
        self.assertEqual(app._create_task_notification.call_args_list, [
            mock.call(kind, kind, f"result-{kind}") for kind in ("info", "warning", "error")
        ])
        self.assertFalse(app._task_notifications)
        self.assertIsNone(app._task_notification_after_id)

    def test_editor_and_confirmation_postpone_results_without_losing_them(self):
        for blocker in ("editor", "confirmation"):
            with self.subTest(blocker=blocker):
                app = self.make_app()
                if blocker == "editor":
                    app.root.grab_current.return_value = object()
                else:
                    app._messagebox_depth = 1
                app._show_task_notification("info", "Готово", "Результат")
                app._drain_task_notifications()
                app._create_task_notification.assert_not_called()
                self.assertEqual(len(app._task_notifications), 1)
                app.root.after.assert_called_once_with(100, app._drain_task_notifications)
                app.root.grab_current.return_value = None
                app._messagebox_depth = 0
                app._drain_task_notifications()
                app._create_task_notification.assert_called_once_with("info", "Готово", "Результат")

    def test_confirmation_keeps_its_answer_and_depth_is_restored_after_failure(self):
        app = self.make_app()
        app._schedule_focus_after_messagebox = mock.Mock()

        def confirm(*_args, **_kwargs):
            self.assertEqual(app._messagebox_depth, 1)
            return False

        self.assertFalse(app._run_messagebox(confirm, "Подтверждение", "Продолжить?"))
        self.assertEqual(app._messagebox_depth, 0)
        with self.assertRaises(studio.tk.TclError):
            app._run_messagebox(mock.Mock(side_effect=studio.tk.TclError("closed")), "Ошибка", "Текст")
        self.assertEqual(app._messagebox_depth, 0)


class TaskNotificationFocusTests(unittest.TestCase):
    def make_notice(self):
        app = object.__new__(studio.TTSApp)
        app.root = root = mock.Mock()
        root.winfo_exists.return_value = True
        root.winfo_width.return_value = 900
        root.winfo_height.return_value = 600
        root.winfo_rootx.return_value = 0
        root.winfo_rooty.return_value = 0
        root.grab_current.return_value = None
        previous = mock.Mock()
        previous.winfo_exists.return_value = True
        root.focus_get.return_value = previous
        idle = []
        root.after_idle.side_effect = idle.append
        app._is_dark_appearance = False
        app._detect_dark_appearance = mock.Mock(return_value=False)
        app._sync_task_notification_appearance = mock.Mock()
        app._register_palette_widget = mock.Mock()
        app.get_status_color = mock.Mock(return_value="black")
        popup = mock.Mock()
        popup.winfo_screenwidth.return_value = 1600
        popup.winfo_screenheight.return_value = 1000
        with mock.patch.object(studio.tk, "Toplevel", return_value=popup), \
                mock.patch.object(studio.tk, "Text"), \
                mock.patch.object(studio.ttk, "Frame"), \
                mock.patch.object(studio.ttk, "Label"), \
                mock.patch.object(studio.ttk, "Scrollbar"), \
                mock.patch.object(studio.ttk, "Button") as button:
            app._create_task_notification("warning", "Остановлено", "Сборка прервана")
        close = button.call_args.kwargs["command"]
        focused = mock.Mock()
        focused.winfo_toplevel.return_value = popup
        root.focus_get.return_value = focused
        popup.destroy.side_effect = lambda: setattr(root.focus_get, "return_value", None)
        return app, previous, popup, close, idle

    def test_closing_result_recovers_input_when_window_manager_leaves_no_focus(self):
        app, previous, _popup, close, idle = self.make_notice()
        close()
        for callback in idle:
            callback()
        previous.focus_set.assert_called_once_with()
        app.root.grab_set.assert_not_called()

    def test_closing_background_result_keeps_the_current_input(self):
        app, previous, _popup, close, idle = self.make_notice()
        current = mock.Mock()
        current.winfo_toplevel.return_value = app.root
        app.root.focus_get.return_value = current
        close()
        for callback in idle:
            callback()
        previous.focus_set.assert_not_called()

    def test_deferred_restore_preserves_new_editor_and_handles_closed_owner(self):
        for state in ("editor", "closed_owner", "closing"):
            with self.subTest(state=state):
                app, previous, _popup, close, idle = self.make_notice()
                close()
                if state == "editor":
                    editor = mock.Mock()
                    editor.winfo_toplevel.return_value = editor
                    app.root.grab_current.return_value = editor
                elif state == "closed_owner":
                    app.root.winfo_exists.return_value = False
                else:
                    app._is_closing = True
                for callback in idle:
                    callback()
                previous.focus_set.assert_not_called()


if __name__ == "__main__":
    unittest.main()
