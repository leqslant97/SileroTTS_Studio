"""Явный шаблон цели M4B переживает нормализацию и сохраняется при сборке."""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_regressions import studio


class M4BTargetTemplatePriorityTests(unittest.TestCase):
    def export_app(self, root, group_names=("Книга",)):
        app = object.__new__(studio.TTSApp)
        app.config = studio.normalize_config({
            "export_dir": str(root / "output"),
            "export_m4b_template": "{book} Главы {range}",
        })
        app.export_groups = {
            f"group{index}": {"name": name, "merge": True}
            for index, name in enumerate(group_names, 1)
        }
        children = {
            group_id: tuple(f"{group_id}-{index}" for index in (1, 2))
            for group_id in app.export_groups
        }
        app.export_files = {
            file_id: {"path": str(root / f"{file_id}.mp3"), "title": file_id, "duration": 10}
            for members in children.values() for file_id in members
        }
        app.export_tree = mock.Mock()
        app.export_tree.get_children.side_effect = lambda item="": (
            tuple(app.export_groups) if not item else children.get(item, ())
        )
        return app, children

    def assert_export_names(self, app, children, target, expected, *, workers=1):
        before = copy.deepcopy((target, app.config, app.export_groups, app.export_files))
        data = app._template_helper_export_preview_data("m4b", target=target)
        planned = studio.plan_export_target_paths(**dict(data["export_plan"], targets=(target,)))
        self.assertEqual([record["path"].name for record in planned], expected)
        template = target.get("filename_template", "")
        self.assertEqual(studio.render_template_helper_preview(
            "m4b_part", template, preview_data=data), tuple(expected[:3]))
        self.assertEqual([row["result"] for row in studio.template_helper_full_preview_rows(
            "m4b_part", template, data)], expected)
        with mock.patch.object(studio, "_export_m4b_ffmpeg") as encode:
            app._run_output_target_set(
                tuple(app.export_groups), children, app.export_groups, app.export_files,
                (target,), app.config["export_dir"], max_workers=workers,
            )
        self.assertCountEqual([Path(call.args[1]).name for call in encode.call_args_list], expected)
        self.assertEqual((target, app.config, app.export_groups, app.export_files), before)

    def test_empty_target_uses_group_name_despite_saved_global_range(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("Книга", "Книга Главы 10-20"):
                for template in ("", "  "):
                    for workers in (1, 2):
                        with self.subTest(name=name, template=template, workers=workers):
                            app, children = self.export_app(Path(directory), (name,))
                            target = studio.normalize_output_target({
                                "format": "m4b", "filename_template": template,
                            })
                            self.assert_export_names(app, children, target, [name + ".m4b"],
                                                     workers=workers)

    def test_empty_target_preserves_split_suffixes_and_name_collisions(self):
        with tempfile.TemporaryDirectory() as directory:
            app, children = self.export_app(Path(directory))
            self.assert_export_names(app, children, {
                "format": "m4b", "filename_template": "", "max_chapters": 1,
            }, ["Книга Часть 1.m4b", "Книга Часть 2.m4b"])
            app, children = self.export_app(Path(directory), ("Книга", "Книга"))
            self.assert_export_names(app, children, {
                "format": "m4b", "filename_template": "",
            }, ["Книга.m4b", "Книга Часть 2.m4b"], workers=2)

    def test_empty_target_worker_fallback_ignores_saved_global_range(self):
        with tempfile.TemporaryDirectory() as directory:
            app, children = self.export_app(Path(directory))
            with mock.patch.object(studio, "plan_export_target_paths", return_value=()), \
                 mock.patch.object(studio, "_export_m4b_ffmpeg") as encode:
                app._run_output_target_set(
                    tuple(app.export_groups), children, app.export_groups, app.export_files,
                    ({"format": "m4b", "filename_template": "", "max_chapters": 1},),
                    app.config["export_dir"],
                )
            self.assertEqual([Path(call.args[1]).name for call in encode.call_args_list],
                             ["Книга Часть 1.m4b", "Книга Часть 2.m4b"])

    def test_compact_target_snapshots_global_template(self):
        for template in ("", "{book} Главы {range}"):
            with self.subTest(template=template), tempfile.TemporaryDirectory() as directory:
                app, children = self.export_app(Path(directory))
                target = studio.compact_export_output_target(
                    output_format="m4b", m4b_template=template,
                )
                self.assertEqual(target["filename_template"], template)
                expected = ["Книга Главы 1-2.m4b" if template else "Книга.m4b"]
                self.assert_export_names(app, children, target, expected)

    def test_global_preview_without_target_set_still_uses_global_template(self):
        with tempfile.TemporaryDirectory() as directory:
            app, children = self.export_app(Path(directory))
            data = app._template_helper_export_preview_data("m4b")
            for template, expected in (("", "Книга.m4b"),
                                       ("{book} Главы {range}", "Книга Главы 1-2.m4b")):
                with self.subTest(template=template):
                    self.assertEqual(studio.render_template_helper_preview(
                        "m4b_part", template, preview_data=data), (expected,))
                    self.assertEqual([row["result"] for row in studio.template_helper_full_preview_rows(
                        "m4b_part", template, data)], [expected])

    def test_global_field_edits_leave_saved_target_names_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            app, children = self.export_app(Path(directory))
            app.export_targets = [
                studio.normalize_output_target({
                    "format": "m4b", "filename_template": "", "bitrate": "64k",
                }),
                studio.normalize_output_target({
                    "format": "m4b", "filename_template": "Свое {book} {range}", "bitrate": "96k",
                }),
            ]
            app.export_m4b_template_var = mock.Mock()
            saved_targets = copy.deepcopy(app.export_targets)
            for global_template in ("", "{book} Главы {range}", "Новое {book} {part}"):
                with self.subTest(global_template=global_template):
                    app.export_m4b_template_var.get.return_value = global_template
                    data = app._template_helper_export_preview_data("m4b")
                    self.assertEqual(data["export_plan"]["m4b_template"], global_template)
                    expected = ["Книга.m4b", "Свое Книга 1-2.m4b"]
                    self.assertEqual([record["path"].name for record in
                                      studio.plan_export_target_paths(**data["export_plan"])], expected)
                    self.assertEqual(studio.render_template_helper_preview(
                        "m4b_part", global_template, preview_data=data), tuple(expected))
                    self.assertEqual([row["result"] for row in studio.template_helper_full_preview_rows(
                        "m4b_part", global_template, data)], expected)
                    with mock.patch.object(studio, "_export_m4b_ffmpeg") as encode:
                        app._run_output_target_set(
                            tuple(app.export_groups), children, app.export_groups, app.export_files,
                            app.export_targets, app.config["export_dir"], max_workers=2,
                            settings_snapshot=dict(app.config, export_m4b_template=global_template),
                        )
                    self.assertCountEqual([Path(call.args[1]).name for call in encode.call_args_list], expected)
            self.assertEqual(app.export_targets, saved_targets)

    def test_missing_legacy_target_field_inherits_global_before_normalization(self):
        with tempfile.TemporaryDirectory() as directory:
            app, children = self.export_app(Path(directory))
            for target in ({"format": "m4b"}, {"format": "m4b", "filename_template": None},
                           studio.OutputTarget(format="m4b", filename_template=None)):
                with self.subTest(target=target):
                    planned = studio.plan_export_target_paths(
                        tuple(app.export_groups), children, app.export_groups, app.export_files,
                        (target,), app.config["export_dir"],
                        m4b_template=app.config["export_m4b_template"],
                    )
                    self.assertEqual([record["path"].name for record in planned], ["Книга Главы 1-2.m4b"])
                    with mock.patch.object(studio, "_export_m4b_ffmpeg") as encode:
                        app._run_output_target_set(
                            tuple(app.export_groups), children, app.export_groups, app.export_files,
                            (target,), app.config["export_dir"],
                        )
                    self.assertEqual([Path(call.args[1]).name for call in encode.call_args_list],
                                     ["Книга Главы 1-2.m4b"])

    def legacy_config(self):
        return {
            "export_m4b_template": "{book} Главы {range}",
            "export_targets": [
                {"format": "m4b"},
                {"format": "m4b", "filename_template": None},
                studio.OutputTarget(format="m4b", filename_template="").to_dict(),
                {"format": "m4b", "filename_template": "  "},
                {"format": "m4b", "filename_template": "Свое {book} {range}"},
                {"format": "mp3"},
            ],
            "synthesis_targets": [{"format": "m4b"}],
        }

    def assert_loaded_templates(self, config):
        self.assertEqual([target["filename_template"] for target in config["export_targets"]],
                         ["{book} Главы {range}", "{book} Главы {range}", "", "", "Свое {book} {range}", ""])
        self.assertEqual(config["synthesis_targets"][0]["filename_template"], "")

    def test_legacy_settings_load_and_roundtrip_preserve_missing_and_empty_names(self):
        with tempfile.TemporaryDirectory() as directory:
            app, children = self.export_app(Path(directory))
            raw = dict(self.legacy_config(), export_dir=app.config["export_dir"])
            before = copy.deepcopy(raw)
            path = Path(directory) / "settings.json"
            path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(studio, "ensure_config_directories"):
                loaded = app.load_settings(path)
                self.assert_loaded_templates(loaded)
                app._write_json_atomic(path, loaded)
                restored = app.load_settings(path)
            self.assert_loaded_templates(restored)
            self.assertEqual(restored["export_targets"], loaded["export_targets"])
            self.assertEqual(raw, before)
            planned = studio.plan_export_target_paths(
                tuple(app.export_groups), children, app.export_groups, app.export_files,
                restored["export_targets"], restored["export_dir"],
                m4b_template="Изменённое общее имя",
            )
            self.assertEqual([record["path"].name for record in planned[:5]],
                             ["Книга Главы 1-2.m4b", "Книга Главы 1-2.m4b", "Книга.m4b", "Книга.m4b",
                              "Свое Книга 1-2.m4b"])

    def test_full_profile_import_preserves_legacy_names_and_roundtrips(self):
        groups = tuple(studio._config_group_rules_data())
        raw = self.legacy_config()
        before = copy.deepcopy(raw)
        profile = json.loads(json.dumps(studio.select_config_values(raw, groups)))
        current = studio.normalize_config({"export_m4b_template": "Текущее {book}"})
        imported = studio.normalize_config(studio.merge_config_values(current, profile, groups))
        self.assert_loaded_templates(imported)
        exported = json.loads(json.dumps(studio.select_config_values(imported, groups)))
        restored = studio.normalize_config(studio.merge_config_values(current, exported, groups))
        self.assert_loaded_templates(restored)
        self.assertEqual(restored["export_targets"], imported["export_targets"])
        self.assertEqual(raw, before)

    def test_unused_invalid_global_template_does_not_break_explicit_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            app, children = self.export_app(Path(directory))
            app.config["export_m4b_template"] = "{unknown}"
            for target in (studio.OutputTarget(format="m4b"),
                           {"format": "m4b", "filename_template": ""},
                           {"format": "m4b", "filename_template": "{name}"}):
                with self.subTest(target=target):
                    normalized = studio.normalize_config(dict(app.config, export_targets=[target]))
                    self.assertEqual(len(normalized["export_targets"]), 1)
                    self.assert_export_names(app, children, normalized["export_targets"][0], ["Книга.m4b"])
            with self.assertRaises(studio.TemplateError):
                studio.plan_export_target_paths(
                    tuple(app.export_groups), children, app.export_groups, app.export_files,
                    ({"format": "m4b"},), app.config["export_dir"], m4b_template="{unknown}",
                )

    def test_source_empty_target_uses_physical_group_and_without_groups_plan_template(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "Название книги"
            source.mkdir()
            for layout, preserve_physical in (("physical", True), ("root", True), ("physical", False)):
                with self.subTest(layout=layout, preserve_physical=preserve_physical):
                    app = object.__new__(studio.TTSApp)
                    app.config = studio.normalize_config({
                        "input_dir": str(source), "output_dir": str(Path(directory) / "source-output"),
                        "include_subdirs": True,
                        "synthesis_m4b_preserve_physical_groups": preserve_physical,
                    })
                    app._source_plan_groups = {}
                    parents = ("Том 1", "Том 2") if layout == "physical" else ("", "")
                    app._source_path_by_id = {
                        file_id: source / folder / f"{file_id}.txt"
                        for file_id, folder in zip(("first", "last"), parents)
                    }
                    children = ({"": ("dir:Том 1", "dir:Том 2"),
                                 "dir:Том 1": ("first",), "dir:Том 2": ("last",)}
                                if layout == "physical" else {"": ("first", "last")})
                    app.tree = mock.Mock()
                    app.tree.get_children.side_effect = lambda item="": children.get(item, ())
                    app.tree.item.side_effect = lambda item, option=None: item.split(":", 1)[-1]
                    target = {"format": "m4b", "filename_template": ""}
                    data = app._template_helper_source_preview_data(target=target)
                    expected = (["Том 1.m4b", "Том 2.m4b"]
                                if layout == "physical" and preserve_physical
                                else ["Название книги Главы 1-2.m4b"])
                    self.assertEqual([record["path"].name for record in
                                      studio.plan_source_synthesis_target_paths(**data["source_plan"])], expected)
                    self.assertEqual(studio.render_template_helper_preview(
                        "m4b_part", "", preview_data=data), tuple(expected))
                    self.assertEqual([row["result"] for row in studio.template_helper_full_preview_rows(
                        "m4b_part", "", data)], expected)

    def test_explicit_default_template_survives_normalization_planning_and_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            groups = {"group": {"name": "Книга", "merge": True}}
            children = {"group": ("first", "last")}
            files = {}
            for file_id in children["group"]:
                path = root / f"{file_id}.mp3"
                path.write_bytes(b"audio")
                files[file_id] = {"path": str(path), "title": file_id, "duration": 10}
            for global_template in ("", "{book}", "Глобальный {book}"):
                for workers in (1, 2):
                    with self.subTest(global_template=global_template, workers=workers):
                        config = studio.normalize_config({
                            "export_m4b_template": global_template,
                            "export_targets": [{
                                "format": "m4b", "output_dir": str(root / "output"),
                                "filename_template": studio.DEFAULT_SOURCE_M4B_TEMPLATE,
                                "max_chapters": 1,
                            }],
                        })
                        target = config["export_targets"][0]
                        self.assertEqual(target["filename_template"], studio.DEFAULT_SOURCE_M4B_TEMPLATE)
                        restored = studio.normalize_config(copy.deepcopy(config))
                        self.assertEqual(restored["export_targets"][0]["filename_template"],
                                         studio.DEFAULT_SOURCE_M4B_TEMPLATE)
                        planned = studio.plan_export_target_paths(
                            ("group",), children, groups, files, (target,), root,
                            m4b_template=config["export_m4b_template"],
                        )
                        expected = ["Книга Главы 1-1.m4b", "Книга Главы 2-2.m4b"]
                        self.assertEqual([record["path"].name for record in planned], expected)
                        app = object.__new__(studio.TTSApp)
                        app.config = config
                        with mock.patch.object(studio, "_export_m4b_ffmpeg") as encode:
                            app._run_output_target_set(
                                ("group",), children, groups, files, (target,), root,
                                max_workers=workers,
                            )
                        self.assertCountEqual([Path(call.args[1]).name for call in encode.call_args_list],
                                              expected)


if __name__ == "__main__":
    unittest.main()
