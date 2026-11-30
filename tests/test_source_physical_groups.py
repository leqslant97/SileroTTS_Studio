"""Regression coverage for physical source folders and M4B reflow boundaries."""

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tests.test_regressions import studio


class MemoryTree:
    """Small Treeview stand-in containing only the methods the plan reads."""

    def __init__(self, groups):
        self.nodes = {}
        self.children = {"": []}
        for root_id, name, file_ids in groups:
            self.children[""].append(root_id)
            self.nodes[root_id] = {"text": name}
            self.children[root_id] = list(file_ids)
            for file_id in file_ids:
                self.nodes[file_id] = {"text": file_id}

    def get_children(self, item=""):
        return tuple(self.children.get(item, ()))

    def item(self, item, option=None):
        node = self.nodes[item]
        return node.get(option) if option else node


class SourcePhysicalGroupTests(unittest.TestCase):
    def test_physical_group_setting_defaults_on_and_round_trips_in_profile(self):
        key = "synthesis_m4b_preserve_physical_groups"
        self.assertTrue(studio.normalize_config({})[key])
        self.assertFalse(studio.normalize_config({key: "false"})[key])
        profile = studio.select_config_values(
            {**studio.DEFAULT_CONFIG, key: False}, {"tags"},
        )
        self.assertIs(profile[key], False)
        restored = studio.merge_config_values(
            {**studio.DEFAULT_CONFIG, key: True}, profile, {"tags"},
        )
        self.assertIs(restored[key], False)

    def test_new_default_setting_preserves_legacy_completed_output_signature(self):
        key = "synthesis_m4b_preserve_physical_groups"
        app = object.__new__(studio.TTSApp)
        app.config = dict(studio.DEFAULT_CONFIG, glossary_enabled=False)
        signature = app._source_session_settings_signature()
        old_defaults = {name: value for name, value in studio.DEFAULT_CONFIG.items() if name != key}
        with mock.patch.dict(studio.DEFAULT_CONFIG, old_defaults, clear=True):
            self.assertEqual(app._source_session_settings_signature(), signature)
        app.config[key] = False
        self.assertNotEqual(app._source_session_settings_signature(), signature)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "texts"
        self.output = self.root / "audio"
        self.tom_01 = tuple(f"tom01-{index}.txt" for index in range(1, 5))
        self.tom_02 = tuple(f"tom02-{index}.txt" for index in range(1, 3))
        self.ordered = self.tom_01 + self.tom_02
        self.paths = {
            file_id: self.source / folder / file_id
            for folder, ids in (("Том 01", self.tom_01), ("Том 02", self.tom_02))
            for file_id in ids
        }

    def app(self, *, preserve_physical=True, virtual_groups=False):
        if virtual_groups:
            group_specs = (
                ("plan:tom01", "Том 01", self.tom_01),
                ("plan:tom02", "Том 02", self.tom_02),
            )
        else:
            group_specs = (
                ("dir:Том 01", "Том 01", self.tom_01),
                ("dir:Том 02", "Том 02", self.tom_02),
            )
        app = object.__new__(studio.TTSApp)
        app.tree = MemoryTree(group_specs)
        app._source_path_by_id = dict(self.paths)
        app._source_plan_groups = {}
        if virtual_groups:
            app._source_plan_groups = {
                "plan:tom01": {
                    "name": "Том 01",
                    "name_template": None,
                    "file_ids": self.tom_01,
                    "metadata_overrides": {"artist": "Автор первого тома", "album": "Цикл"},
                },
                "plan:tom02": {
                    "name": "Том 02",
                    "name_template": None,
                    "file_ids": self.tom_02,
                    "metadata_overrides": {"artist": "Автор второго тома", "album": "Цикл"},
                },
            }
        app.include_subdirs_var = mock.Mock()
        app.include_subdirs_var.get.return_value = True
        app.config = {
            "include_subdirs": True,
            "synthesis_m4b_preserve_physical_groups": preserve_physical,
        }
        return app

    def test_physical_groups_follow_setting_and_keep_unequal_folder_lengths(self):
        app = self.app(preserve_physical=True)

        physical = app._source_physical_group_records()
        planned = app._source_planning_group_records()
        self.assertEqual([record["name"] for record in physical], ["Том 01", "Том 02"])
        self.assertEqual([len(record["file_ids"]) for record in physical], [4, 2])
        self.assertTrue(all(record["physical"] for record in physical))
        self.assertEqual(app._current_source_m4b_groups(), (self.tom_01, self.tom_02))
        self.assertEqual(tuple(record["file_ids"] for record in planned), (self.tom_01, self.tom_02))

        app.config["synthesis_m4b_preserve_physical_groups"] = False
        flattened = app._source_planning_group_records()
        self.assertEqual(flattened, ())
        self.assertEqual(app._current_source_m4b_groups(), (self.ordered,))

    def test_manual_split_of_half_first_volume_keeps_siblings_and_inherits_tags(self):
        app = self.app(virtual_groups=True)
        current = app._current_source_m4b_groups()
        groups = studio.group_selected_source_file_ids(
            self.ordered,
            current,
            self.tom_01[:2],
        )
        self.assertEqual(groups, (self.tom_01[:2], self.tom_01[2:], self.tom_02))

        app._source_plan_estimates = {}
        app._current_source_m4b_template = lambda: "{book} {range}"
        app._finish_m4b_source_plan = mock.Mock()
        app._apply_manual_source_m4b_groups(groups)

        call = app._finish_m4b_source_plan.call_args
        self.assertEqual(call.args[0], groups)
        overrides = call.kwargs["group_overrides"]
        expected = (
            (self.tom_01[:2], "Том 01-1", "Автор первого тома"),
            (self.tom_01[2:], "Том 01-2", "Автор первого тома"),
            (self.tom_02, "Том 02", "Автор второго тома"),
        )
        for file_ids, name, artist in expected:
            with self.subTest(name=name):
                self.assertEqual(overrides[file_ids]["name"], name)
                self.assertEqual(
                    overrides[file_ids]["metadata_overrides"],
                    {"artist": artist, "album": "Цикл"},
                )

    def test_estimated_preview_split_keeps_physical_names_and_tags_local(self):
        app = self.app(preserve_physical=True)
        base_groups = [dict(group) for group in app._source_physical_group_records()]
        for group, artist in zip(base_groups, ("Автор первого тома", "Автор второго тома")):
            group["metadata_overrides"] = {"artist": artist}

        estimated = studio.split_estimated_source_group_records(
            base_groups,
            {file_id: 60 for file_id in self.ordered},
            120,
        )
        overrides = studio.source_group_boundary_overrides(
            base_groups,
            estimated,
        )

        self.assertEqual(
            [group["file_ids"] for group in estimated],
            [self.tom_01[:2], self.tom_01[2:], self.tom_02],
        )
        self.assertEqual(
            [overrides[group["file_ids"]]["name"] for group in estimated],
            ["Том 01-1", "Том 01-2", "Том 02"],
        )
        self.assertEqual(
            [
                overrides[group["file_ids"]]["metadata_overrides"]["artist"]
                for group in estimated
            ],
            ["Автор первого тома", "Автор первого тома", "Автор второго тома"],
        )

    def test_automatic_duration_reflow_splits_named_volume_locally(self):
        records = []
        durations = {}
        for index, (name, file_ids, duration) in enumerate(
            (
                ("Том 01", self.tom_01, 1.0),
                ("Том 02", self.tom_02, 0.2),
            ),
            1,
        ):
            records.append({
                "kind": "m4b",
                "target_index": 0,
                "target": {"format": "m4b", "max_duration_seconds": 2.5},
                "path": self.output / f"old-{index}.m4b",
                "item_id": f"old-{index}",
                "group_name": name,
                "book": "Книга",
                "file_ids": file_ids,
                "source_paths": tuple(self.paths[file_id] for file_id in file_ids),
                "metadata_overrides": {"artist": f"Автор {index}"},
            })
            durations.update({file_id: duration for file_id in file_ids})

        result = studio.reflow_source_m4b_target_records(
            records,
            {},
            {"source_m4b_reflow_actual_duration": False},
            source_root=self.source,
            output_root=self.output,
            source_path_by_id=self.paths,
            chapter_duration_overrides=durations,
        )

        rows = result["records"]
        self.assertTrue(result["changed"])
        self.assertEqual(
            [row["file_ids"] for row in rows],
            [self.tom_01[:2], self.tom_01[2:], self.tom_02],
        )
        self.assertEqual(
            [row["group_name"] for row in rows],
            ["Том 01-1", "Том 01-2", "Том 02"],
        )
        self.assertEqual(
            [row["metadata_overrides"]["artist"] for row in rows],
            ["Автор 1", "Автор 1", "Автор 2"],
        )
        self.assertEqual(
            tuple(path for row in rows for path in row["source_paths"]),
            tuple(self.paths[file_id] for file_id in self.ordered),
        )
        self.assertEqual(records[0]["group_name"], "Том 01")

    def test_explicit_reflow_without_physical_provenance_keeps_global_packing(self):
        records = []
        durations = {}
        for index, file_ids in enumerate((self.tom_01[:2], self.tom_01[2:]), 1):
            records.append({
                "kind": "m4b",
                "target_index": 0,
                "target": {"format": "m4b", "max_duration_seconds": 3},
                "path": self.output / f"explicit-{index}.m4b",
                "item_id": f"explicit-{index}",
                "group_name": f"Часть {index}",
                "book": "Книга",
                "file_ids": file_ids,
                "source_paths": tuple(self.paths[file_id] for file_id in file_ids),
                "metadata_overrides": {},
            })
            durations.update({file_id: 1.0 for file_id in file_ids})

        result = studio.reflow_source_m4b_target_records(
            records,
            {},
            {"source_m4b_reflow_actual_duration": True},
            source_root=self.source,
            output_root=self.output,
            source_path_by_id=self.paths,
            chapter_duration_overrides=durations,
        )

        self.assertEqual(
            [row["file_ids"] for row in result["records"]],
            [(self.tom_01[0], self.tom_01[1], self.tom_01[2]), (self.tom_01[3],)],
        )

    def test_explicit_reflow_preserves_physical_volume_only_when_enabled(self):
        files = [{"id": file_id, "path": path} for file_id, path in self.paths.items()]
        bases = self.app()._source_physical_group_records()
        records = studio.plan_source_synthesis_target_paths(
            self.source, self.output, files,
            targets=[{"format": "m4b", "max_duration_seconds": 2.5}],
            source_m4b_groups=bases, book_name="Книга",
        )
        durations = {
            file_id: 1.0 if file_id in self.tom_01 else 0.2
            for file_id in self.ordered
        }
        for preserve in (True, False):
            with self.subTest(preserve=preserve):
                result = studio.reflow_source_m4b_target_records(
                    records, {}, {
                        "source_m4b_reflow_actual_duration": True,
                        "synthesis_m4b_preserve_physical_groups": preserve,
                    },
                    source_root=self.source, output_root=self.output,
                    source_path_by_id=self.paths,
                    chapter_duration_overrides=durations,
                )
                expected = (
                    [self.tom_01[:2], self.tom_01[2:], self.tom_02]
                    if preserve else [self.tom_01[:2], self.tom_01[2:] + self.tom_02]
                )
                self.assertEqual([row["file_ids"] for row in result["records"]], expected)
                if preserve:
                    self.assertEqual(
                        [row["group_name"] for row in result["records"]],
                        ["Том 01-1", "Том 01-2", "Том 02"],
                    )

    def test_draft_preview_names_match_split_overrides_and_include_estimates(self):
        bases = self.app()._source_physical_group_records()
        estimates = {file_id: 60.0 for file_id in self.ordered}
        parts = studio.split_estimated_source_group_records(bases, estimates, 120)
        groups = tuple(part["file_ids"] for part in parts)
        overrides = studio.source_group_boundary_overrides(bases, groups)
        data = studio.source_group_plan_preview_data(
            groups, self.paths, estimates, book_name="Книга", group_overrides=overrides,
        )
        rows = studio.template_helper_full_preview_rows("source_group", "{book} {range}", data)
        self.assertEqual([row["result"] for row in rows], ["Том 01-1", "Том 01-2", "Том 02"])
        self.assertTrue(all("Оценочная длительность: 2.0 мин" in row["detail"] for row in rows))
        self.assertTrue(all("TXT в части: 2" in row["detail"] for row in rows))
        self.assertEqual(tuple(file_id for group in groups for file_id in group), self.ordered)

    def test_physical_reflow_updates_local_suffix_when_part_count_changes(self):
        groups = (
            {"id": "plan:1", "name": "Том 01-1", "file_ids": self.tom_01[:3],
             "physical_group_id": "dir:Том 01", "physical_group_name": "Том 01"},
            {"id": "plan:2", "name": "Том 01-2", "file_ids": self.tom_01[3:],
             "physical_group_id": "dir:Том 01", "physical_group_name": "Том 01"},
            {"id": "plan:3", "name": "Том 02", "file_ids": self.tom_02,
             "physical_group_id": "dir:Том 02", "physical_group_name": "Том 02"},
        )
        files = [{"id": file_id, "path": path} for file_id, path in self.paths.items()]
        records = studio.plan_source_synthesis_target_paths(
            self.source, self.output, files,
            targets=[{"format": "m4b", "max_duration_seconds": 1.5}],
            source_m4b_groups=groups, book_name="Книга",
        )
        result = studio.reflow_source_m4b_target_records(
            records, {}, {"source_m4b_reflow_actual_duration": True},
            source_root=self.source, output_root=self.output,
            source_path_by_id=self.paths,
            chapter_duration_overrides={
                file_id: 1.0 if file_id in self.tom_01 else 0.2
                for file_id in self.ordered
            },
        )
        expected = [f"Том 01-{index}" for index in range(1, 5)] + ["Том 02"]
        self.assertEqual([row["group_name"] for row in result["records"]], expected)
        self.assertEqual([row["path"].stem for row in result["records"]], expected)

        renamed_records = [
            dict(row, group_name="Финал")
            if row["file_ids"] == self.tom_01[3:] else row
            for row in records
        ]
        renamed_result = studio.reflow_source_m4b_target_records(
            renamed_records, {}, {"source_m4b_reflow_actual_duration": True},
            source_root=self.source, output_root=self.output,
            source_path_by_id=self.paths,
            chapter_duration_overrides={
                file_id: 1.0 if file_id in self.tom_01 else 0.2
                for file_id in self.ordered
            },
        )
        self.assertEqual(
            [row["group_name"] for row in renamed_result["records"]],
            ["Том 01-1", "Том 01-2", "Том 01-3", "Финал", "Том 02"],
        )

    def test_adaptive_local_suffixes_match_preview_targets_and_actual_reflow(self):
        for part_count in (9, 10, 100):
            with self.subTest(parts=part_count):
                first_ids = tuple(f"first-{index}" for index in range(part_count))
                second_ids = ("second-1", "second-2")
                paths = {
                    file_id: self.source / folder / f"{file_id}.txt"
                    for folder, ids in (("Том 01", first_ids), ("Том 02", second_ids))
                    for file_id in ids
                }
                bases = (
                    {"id": "dir:first", "name": "Том 01", "physical": True, "file_ids": first_ids},
                    {"id": "dir:second", "name": "Том 02", "physical": True, "file_ids": second_ids},
                )
                durations = {file_id: 1.0 for file_id in paths}
                parts = studio.split_estimated_source_group_records(bases, durations, 1.5)
                groups = tuple(part["file_ids"] for part in parts)
                overrides = studio.source_group_boundary_overrides(bases, groups)
                expected = [
                    f"Том 01-{index:0{len(str(part_count))}d}"
                    for index in range(1, part_count + 1)
                ] + ["Том 02-1", "Том 02-2"]
                self.assertEqual([part["name"] for part in parts], expected)
                data = studio.source_group_plan_preview_data(
                    groups, paths, durations, book_name="Книга", group_overrides=overrides,
                )
                preview = studio.template_helper_full_preview_rows("source_group", "{book}", data)
                self.assertEqual([row["result"] for row in preview], expected)

                files = [{"id": file_id, "path": path} for file_id, path in paths.items()]
                target_records = studio.plan_source_synthesis_target_paths(
                    self.source, self.output, files, targets=[{"format": "m4b", "max_chapters": 1}],
                    source_m4b_groups=bases, book_name="Книга",
                )
                self.assertEqual([row["path"].stem for row in target_records], expected)
                initial = studio.plan_source_synthesis_target_paths(
                    self.source, self.output, files,
                    targets=[{"format": "m4b", "max_duration_seconds": 1.5}],
                    source_m4b_groups=bases, book_name="Книга",
                )
                actual = studio.reflow_source_m4b_target_records(
                    initial, {}, {"source_m4b_reflow_actual_duration": True},
                    source_root=self.source, output_root=self.output,
                    source_path_by_id=paths, chapter_duration_overrides=durations,
                )
                self.assertEqual([row["path"].stem for row in actual["records"]], expected)


if __name__ == "__main__":
    unittest.main()
