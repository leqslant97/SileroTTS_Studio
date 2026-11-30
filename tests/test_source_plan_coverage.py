"""Source plans cover the visible queue and reject invalid partitions atomically."""

import copy
import unittest

from test_regressions import studio
import test_source_session as session_helpers


class SourcePlanCoverageTests(unittest.TestCase):
    def setUp(self):
        self.session = session_helpers.SourceSessionTests()
        self.session.setUp()
        self.addCleanup(self.session.doCleanups)

    def add_files(self, *names):
        for name in names:
            (self.session.source / name).write_text("Новая глава " + name, encoding="utf-8")

    def assert_covers_visible_queue(self, app, records):
        flattened = tuple(file_id for record in records for file_id in record["file_ids"])
        self.assertEqual(flattened, tuple(app._source_tree_file_ids()))
        self.assertEqual(len(flattened), len(set(flattened)))
        return flattened

    def insert_manual_group(self, app, group_id, name, members, metadata):
        app.tree.insert("", "end", iid=group_id, text=name, values=("📁 Группа", ""))
        for file_id in members:
            app.tree.move(file_id, group_id, "end")
            app._source_parent_by_id[file_id] = group_id
        app._source_group_ids.add(group_id)
        app._source_parent_by_id[group_id] = ""
        app._source_plan_groups[group_id] = {
            "name": name, "name_template": None, "file_ids": tuple(members),
            "metadata_overrides": copy.deepcopy(metadata),
        }

    def test_new_root_txt_after_saved_plan_is_included_once_without_losing_manual_fields(self):
        app = self.session.app()
        metadata = {"artist": "Автор", "album": "Цикл"}
        self.session.group_all_files(app, name="Сохранённый том", metadata=metadata)
        group_id = next(iter(app._source_plan_groups))
        app._source_plan_groups[group_id]["name_template"] = None
        app._save_source_session()
        self.add_files("04.txt")
        app.load_files()

        records = app._source_planning_group_records(preserve_physical=True)
        flattened = self.assert_covers_visible_queue(app, records)

        self.assertEqual(flattened.count("04.txt"), 1)
        self.assertEqual(flattened, ("01.txt", "02.txt", "03.txt", "04.txt"))
        saved = next(record for record in records if record["file_ids"] == ("01.txt", "02.txt", "03.txt"))
        self.assertEqual(saved["name"], "Сохранённый том")
        self.assertIsNone(saved["name_template"])
        self.assertEqual(saved["metadata_overrides"], metadata)
        new = next(record for record in records if "04.txt" in record["file_ids"])
        self.assertEqual(new["file_ids"], ("04.txt",))
        self.assertFalse(new.get("name"))
        self.assertFalse(new.get("plan_origin_id"))
        bases = studio.source_group_replanning_records(records)
        self.assert_covers_visible_queue(app, bases)

    def test_unplanned_root_txt_before_between_and_after_saved_groups_keeps_tree_order(self):
        self.add_files("04.txt", "05.txt")
        app = self.session.app()
        self.insert_manual_group(app, "m4b_plan:first", "Первый том", ("02.txt",), {"artist": "Первый"})
        self.insert_manual_group(app, "m4b_plan:second", "Второй том", ("04.txt",), {"artist": "Второй"})
        app.tree.children[""] = ["01.txt", "m4b_plan:first", "03.txt", "m4b_plan:second", "05.txt"]

        records = app._source_planning_group_records(preserve_physical=True)

        self.assertEqual(self.assert_covers_visible_queue(app, records), tuple(f"{index:02d}.txt" for index in range(1, 6)))
        self.assertEqual([record["file_ids"] for record in records], [(f"{index:02d}.txt",) for index in range(1, 6)])
        self.assertEqual(records[1]["name"], "Первый том")
        self.assertEqual(records[1]["metadata_overrides"], {"artist": "Первый"})
        self.assertEqual(records[3]["name"], "Второй том")
        self.assertEqual(records[3]["metadata_overrides"], {"artist": "Второй"})
        records[1]["metadata_overrides"]["artist"] = "Правка копии"
        self.assertEqual(app._source_plan_groups["m4b_plan:first"]["metadata_overrides"], {"artist": "Первый"})

    def test_unplanned_physical_root_uses_folder_base_beside_named_virtual_group(self):
        self.add_files("04.txt", "05.txt")
        app = self.session.app()
        app.include_subdirs_var.get.return_value = True
        app.config["include_subdirs"] = True
        self.insert_manual_group(app, "m4b_plan:saved", "Ручной том", ("02.txt", "03.txt"), {"album": "Ручные теги"})
        app.tree.insert("", "end", iid="dir:new", text="Новый физический том", values=("📁 Группа", ""))
        app._source_group_ids.add("dir:new")
        app._source_parent_by_id["dir:new"] = ""
        for file_id in ("04.txt", "05.txt"):
            app.tree.move(file_id, "dir:new", "end")
            app._source_parent_by_id[file_id] = "dir:new"
        app.tree.children[""] = ["01.txt", "m4b_plan:saved", "dir:new"]

        records = app._source_planning_group_records(preserve_physical=True)

        self.assert_covers_visible_queue(app, records)
        self.assertEqual(records[1]["name"], "Ручной том")
        self.assertEqual(records[1]["metadata_overrides"], {"album": "Ручные теги"})
        self.assertFalse(records[1].get("physical"))
        self.assertEqual(records[2]["file_ids"], ("04.txt", "05.txt"))
        self.assertEqual(records[2]["name"], "Новый физический том")
        self.assertTrue(records[2]["physical"])

    @staticmethod
    def mutable_plan_snapshot(app):
        return copy.deepcopy({
            "nodes": app.tree.nodes, "children": app.tree.children,
            "paths": app._source_path_by_id, "parents": app._source_parent_by_id,
            "group_ids": app._source_group_ids, "groups": app._source_plan_groups,
            "estimates": app._source_plan_estimates, "config": app.config,
            "template": app._source_plan_template,
            "album_template": app._source_plan_album_template,
            "revision": app._source_plan_revision,
            "dirty": app._source_plan_dirty,
            "runtime": app._source_runtime_m4b_records,
            "completed_regular": getattr(app, "_source_completed_regular_targets", {}),
            "completed_m4b": getattr(app, "_source_completed_m4b_targets", {}),
        })

    def test_finish_rejects_invalid_partition_before_tree_or_settings_changes(self):
        for invalid in ("incomplete", "duplicate", "reordered", "empty_group"):
            with self.subTest(invalid=invalid):
                app = self.session.app()
                app._finish_m4b_source_plan(
                    (("01.txt", "02.txt"), ("03.txt",)),
                    {"01.txt": 30, "02.txt": 60, "03.txt": 90},
                    template="Сохранённый том {part}",
                    group_overrides={("01.txt", "02.txt"): {"metadata_overrides": {"artist": "Автор"}}},
                )
                ordered = tuple(app._source_tree_file_ids())
                partitions = {
                    "incomplete": (ordered[:-1],),
                    "duplicate": (ordered[:2], ordered[1:]),
                    "reordered": ((ordered[1], ordered[0]), ordered[2:]),
                    "empty_group": (ordered[:2], (), ordered[2:]),
                }
                before = self.mutable_plan_snapshot(app)
                app.save_settings.reset_mock()
                app._show_task_notification.reset_mock()
                app._source_plan_running = True

                app._finish_m4b_source_plan(
                    partitions[invalid], dict.fromkeys(ordered, 900),
                    template="Новое имя {part}", album_template="Новый альбом",
                    reflow_minutes=99, preserve_physical_groups=False,
                )

                self.assertEqual(self.mutable_plan_snapshot(app), before)
                app.save_settings.assert_not_called()
                app._show_task_notification.assert_called_once()
                self.assertFalse(app._source_plan_running)

    def test_merge_after_deleted_chapter_uses_remaining_per_file_estimates(self):
        app = self.session.app()
        app._finish_m4b_source_plan(
            (("01.txt", "02.txt"), ("03.txt",)),
            dict.fromkeys(("01.txt", "02.txt", "03.txt"), 60),
            template="Том {part}",
            group_overrides={
                ("01.txt", "02.txt"): {"metadata_overrides": {"artist": "Первый автор"}},
                ("03.txt",): {"metadata_overrides": {"artist": "Второй автор"}},
            },
        )
        (self.session.source / "02.txt").unlink()
        app.load_files()
        records = app._source_planning_group_records(preserve_physical=True)
        self.assertEqual([record["file_ids"] for record in records], [("01.txt",), ("03.txt",)])
        self.assertEqual([record["estimated_durations"] for record in records], [{"01.txt": 60}, {"03.txt": 60}])

        merged = studio.merge_source_group_records(records, (0, 1))[0]

        self.assertEqual(merged["file_ids"], ("01.txt", "03.txt"))
        self.assertEqual(merged["estimated_duration"], 120)
        self.assertEqual(merged["estimated_durations"], {"01.txt": 60, "03.txt": 60})
        self.assertEqual(merged["metadata_overrides"], {"artist": "Первый автор"})


if __name__ == "__main__":
    unittest.main()
