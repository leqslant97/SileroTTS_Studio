"""Regressions found while rechecking the 1.7 release UI."""

import copy
import queue
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.test_regressions import studio


class ClosingProcessorRaceTests(unittest.TestCase):
    def test_startup_cleanup_and_failed_retention_preserve_each_other(self):
        for first_actor in ("startup", "retainer"):
            with self.subTest(first_actor=first_actor):
                app = object.__new__(studio.TTSApp)
                app._ui_queue = queue.Queue()
                previous = mock.Mock()
                failed = mock.Mock(_persistence_failed=True)
                processor = mock.Mock(_pending_previous_cache_processors=(previous,))
                callback = mock.Mock()
                first_snapshot = threading.Event()
                second_attempt = threading.Event()
                release_first = threading.Event()
                retainer_uses_lock = threading.Event()
                done = {actor: threading.Event() for actor in ("startup", "retainer")}
                errors = []
                test_case = self

                class ObservedLock:
                    def __init__(self):
                        self.lock = threading.RLock()

                    def __enter__(self):
                        actor = threading.current_thread().name
                        if actor == "retainer":
                            retainer_uses_lock.set()
                        if actor != first_actor:
                            second_attempt.set()
                        self.lock.acquire()
                        return self

                    def __exit__(self, *_args):
                        self.lock.release()

                class RetainedSnapshot(tuple):
                    def __iter__(self):
                        if threading.current_thread().name == first_actor:
                            first_snapshot.set()
                            test_case.assertTrue(release_first.wait(3), "snapshot was not released")
                        else:
                            second_attempt.set()
                        return super().__iter__()

                app._closing_processors_lock = ObservedLock()
                app._closing_processors = RetainedSnapshot((previous,))

                def run(actor):
                    try:
                        if actor == "startup":
                            app._run_synthesis_with_cache(processor, callback, (), "batch")
                        else:
                            app._retain_unsaved_synthesis_processor(failed)
                    except Exception as exc:
                        errors.append(exc)
                    finally:
                        done[actor].set()

                second_actor = "retainer" if first_actor == "startup" else "startup"
                workers = {
                    actor: threading.Thread(target=run, args=(actor,), name=actor)
                    for actor in (first_actor, second_actor)
                }
                try:
                    workers[first_actor].start()
                    self.assertTrue(first_snapshot.wait(3))
                    workers[second_actor].start()
                    self.assertTrue(second_attempt.wait(3))
                    if not retainer_uses_lock.is_set():
                        self.assertTrue(done[second_actor].wait(3))
                finally:
                    release_first.set()
                    for worker in workers.values():
                        if worker.ident is not None:
                            worker.join(3)
                            self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
                callback.assert_called_once_with()
                previous.close_cache.assert_called_once_with()
                self.assertEqual(app._closing_processors, (failed,))

    def test_processor_bookkeeping_never_holds_or_waits_for_cache_io_lock(self):
        app = object.__new__(studio.TTSApp)
        app._ui_queue = queue.Queue()
        previous, failed = mock.Mock(), mock.Mock()
        processor = mock.Mock(_pending_previous_cache_processors=(previous,))
        callback = mock.Mock()

        class BookkeepingLock:
            active = False

            def __enter__(self):
                self.active = True

            def __exit__(self, *_args):
                self.active = False

        app._closing_processors_lock = BookkeepingLock()
        app._shared_cache_lock = mock.MagicMock()
        app._shared_cache_lock.__enter__.side_effect = AssertionError("cache I/O lock must not be acquired")
        app._closing_processors = (previous,)

        def io_operation():
            self.assertFalse(app._closing_processors_lock.active)
            return True

        for operation in (previous.flush_cache, previous._save_processing_statuses,
                          previous.close_cache, processor._open_sqlite_cache):
            operation.side_effect = io_operation
        app._retain_unsaved_synthesis_processor(failed)
        app._run_synthesis_with_cache(processor, callback, (), "batch")
        callback.assert_called_once_with()
        app._shared_cache_lock.__enter__.assert_not_called()
        self.assertEqual(app._closing_processors, (failed,))
        self.assertEqual(processor._pending_previous_cache_processors, ())
        self.assertTrue(app._ui_queue.empty())


class DialogMousewheelTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(studio.TTSApp)
        self.app._register_scrollable_canvas = mock.Mock()
        self.top = mock.Mock()
        self.top_bindings = {}
        self.top.bind.side_effect = lambda sequence, callback, **_kwargs: self.top_bindings.setdefault(sequence, callback)
        self.canvas = mock.Mock(master=self.top)
        self.canvas.winfo_exists.return_value = True
        self.canvas.winfo_height.return_value = 100
        self.inner = mock.Mock(master=self.canvas)
        self.inner.winfo_reqheight.return_value = 400
        self.canvas.winfo_children.return_value = [self.inner]
        self.fields = [mock.Mock(spec=kind) for kind in (studio.ttk.Combobox, studio.ttk.Spinbox)]
        self.field_bindings = []
        for field in self.fields:
            field.master = self.inner
            field.winfo_children.return_value = []
            bindings = {}
            field.bind.side_effect = lambda sequence, callback, _bindings=bindings, **_kwargs: _bindings.setdefault(sequence, callback)
            self.field_bindings.append(bindings)
        self.inner.winfo_children.return_value = self.fields
        self.app._bind_dialog_canvas_mousewheel(self.top, self.canvas, self.inner)

    def test_wheel_over_existing_fields_stops_the_class_value_change(self):
        for field, bindings in zip(self.fields, self.field_bindings):
            with self.subTest(field=field.__class__.__name__):
                result = bindings["<MouseWheel>"](types.SimpleNamespace(widget=field, delta=-1))
                self.assertEqual(result, "break")
                self.canvas.yview_scroll.assert_called_with(1, "units")

    def test_fields_created_after_dialog_binding_receive_the_same_handler(self):
        field = mock.Mock(spec=studio.ttk.Combobox)
        field.master = self.inner
        self.top_bindings["<Map>"](types.SimpleNamespace(widget=field))
        self.assertEqual(field.bind.call_count, 3)
        self.top_bindings["<Map>"](types.SimpleNamespace(widget=field))
        self.assertEqual(field.bind.call_count, 3)
        unrelated = mock.Mock(spec=studio.ttk.Combobox)
        unrelated.master = self.top
        self.top_bindings["<Map>"](types.SimpleNamespace(widget=unrelated))
        unrelated.bind.assert_not_called()

    def test_fitting_content_preserves_the_field_class_binding(self):
        self.inner.winfo_reqheight.return_value = 80
        field = self.fields[0]
        result = self.field_bindings[0]["<MouseWheel>"](types.SimpleNamespace(widget=field, delta=-1))
        self.assertIsNone(result)
        self.canvas.yview_scroll.assert_not_called()

    def test_platform_wheel_steps_and_unrelated_widgets(self):
        handler = self.top_bindings["<MouseWheel>"]
        for delta, number, expected in ((-1, None, 1), (1, None, -1), (-240, None, 2), (0, 4, -3), (0, 5, 3)):
            with self.subTest(delta=delta, number=number):
                result = handler(types.SimpleNamespace(widget=self.inner, delta=delta, num=number))
                self.assertEqual(result, "break")
                self.canvas.yview_scroll.assert_called_with(expected, "units")
        self.canvas.yview_scroll.reset_mock()
        self.assertIsNone(handler(types.SimpleNamespace(widget=self.top, delta=-1)))
        self.canvas.yview_scroll.assert_not_called()


class ExportNumericVariableTests(unittest.TestCase):
    @staticmethod
    def make_app(interpreter, source):
        app = object.__new__(studio.TTSApp)
        app.config = copy.deepcopy(studio.DEFAULT_CONFIG)
        app.export_groups = {}
        app.export_files = {"chapter": {"path": str(source)}}
        app.export_targets = []
        app.export_tree = mock.Mock()
        app.export_tree.get_children.return_value = ("chapter",)
        app.export_tags_only_var = studio.tk.BooleanVar(interpreter, False)
        app.export_apply_fx_var = studio.tk.BooleanVar(interpreter, True)
        app.export_outdir_var = studio.tk.StringVar(interpreter, str(source.parent))
        app.exp_speed_var = studio.tk.DoubleVar(interpreter, 1.0)
        app.exp_pitch_var = studio.tk.DoubleVar(interpreter, 1.0)
        app.exp_echo_var = studio.tk.BooleanVar(interpreter, False)
        app.exp_delay_var = studio.tk.IntVar(interpreter, 300)
        app.exp_decay_var = studio.tk.DoubleVar(interpreter, 0.3)
        app._show_error = mock.Mock()
        app._show_warning = mock.Mock()
        return app

    def test_invalid_tk_effect_values_show_validation_error(self):
        interpreter = studio.tk.Tcl()
        with tempfile.TemporaryDirectory(prefix="silero_export_input_") as directory:
            source = Path(directory) / "chapter.wav"
            source.write_bytes(b"source")
            for name, variable_type in (
                ("exp_speed_var", studio.tk.DoubleVar),
                ("exp_pitch_var", studio.tk.DoubleVar),
                ("exp_delay_var", studio.tk.IntVar),
                ("exp_decay_var", studio.tk.DoubleVar),
            ):
                for invalid in ("", "unfinished"):
                    with self.subTest(field=name, invalid=invalid):
                        app = self.make_app(interpreter, source)
                        field = getattr(app, name)
                        self.assertIsInstance(field, variable_type)
                        field.set(invalid)
                        app.start_export_process()
                        app._show_error.assert_called_once()
                        self.assertEqual(app._show_error.call_args.args[0], "Некорректные эффекты")
                        self.assertFalse(getattr(app, "_export_running", False))

    def test_explicit_targets_reach_planning_with_incomplete_quick_effects(self):
        interpreter = studio.tk.Tcl()
        with tempfile.TemporaryDirectory(prefix="silero_export_targets_") as directory:
            source = Path(directory) / "chapter.wav"
            source.write_bytes(b"source")
            app = self.make_app(interpreter, source)
            app.export_targets = [studio.normalize_output_target({"format": "mp3"})]
            for name, value in (
                ("export_fmt_var", "mp3"), ("export_bitrate_var", "auto"),
                ("export_sample_rate_var", "auto"), ("export_channels_var", "auto"),
                ("export_m4b_template_var", "{book}"),
                ("export_m4b_hours_var", "0"), ("export_m4b_chapters_var", "0"),
                ("export_m4b_bitrate_var", "64k"),
            ):
                setattr(app, name, studio.tk.StringVar(interpreter, value))
            app.exp_speed_var.set("")
            with mock.patch.object(studio, "plan_export_target_paths", return_value=()) as plan:
                app.start_export_process()
            plan.assert_called_once()
            app._show_error.assert_not_called()
            self.assertEqual(app._show_warning.call_args.args[0], "Пустой набор")


if __name__ == "__main__":
    unittest.main()
