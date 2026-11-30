"""Manual group lineage survives target planning and duration-based M4B reflow."""

import copy
from pathlib import Path
import tempfile
import unittest

from test_regressions import studio


class SourceGroupLineageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "texts"
        self.source.mkdir()
        self.output = self.root / "audio"
        self.manual = {
            "id": "manual:first", "name": "Особый том-2026", "name_template": None,
            "file_ids": tuple("abcd"),
            "metadata_overrides": {"artist": "Автор", "album": "Цикл"},
        }

    @staticmethod
    def draft(bases, max_files):
        estimates = {
            file_id: 1.0
            for group in bases
            for file_id in group["file_ids"]
        }
        parts = studio.split_estimated_source_group_records(
            bases, estimates, 0, max_files=max_files,
        )
        overrides = studio.source_group_boundary_overrides(bases, parts)
        return tuple(dict(part, **overrides.get(part["file_ids"], {})) for part in parts)

    def plan(self, groups, *, selected=None, target=None):
        file_ids = (
            tuple(selected) if selected is not None
            else tuple(file_id for group in groups for file_id in group["file_ids"])
        )
        files = [
            {"id": file_id, "path": self.source / f"{file_id}.txt"}
            for file_id in file_ids
        ]
        return studio.plan_source_synthesis_target_paths(
            self.source, self.output, files,
            targets=[target or {"format": "m4b", "max_duration_seconds": 1.5}],
            source_m4b_groups=groups, book_name="Книга",
        )

    def reflow(self, records, *, explicit=True, durations=None):
        known = {
            file_id: 1.0
            for record in records
            for file_id in record["file_ids"]
        }
        if durations is not None:
            known.update(durations)
        return studio.reflow_source_m4b_target_records(
            records, {}, {"source_m4b_reflow_actual_duration": explicit},
            source_root=self.source, output_root=self.output,
            source_path_by_id={
                file_id: self.source / f"{file_id}.txt" for file_id in known
            },
            chapter_duration_overrides=known,
        )

    def test_target_plan_preserves_manual_origin_and_local_tags(self):
        draft = self.draft((self.manual,), 3)
        original = copy.deepcopy(draft)
        records = self.plan(draft)

        self.assertEqual([record["group_name"] for record in records], ["Особый том-2026-1", "Особый том-2026-2"])
        self.assertEqual([record["file_ids"] for record in records], [tuple("abc"), ("d",)])
        for record in records:
            self.assertEqual(record["plan_origin_id"], draft[0]["plan_origin_id"])
            self.assertEqual(record["plan_origin_name"], "Особый том-2026")
            self.assertEqual(record["metadata_overrides"], self.manual["metadata_overrides"])
            self.assertNotIn("physical_group_id", record)
        self.assertEqual(draft, original)
        self.assertFalse(self.output.exists())

    def test_actual_reflow_keeps_origin_and_repeat_plan_restores_stable_names(self):
        draft = self.draft((self.manual,), 3)
        initial = self.plan(draft)
        original = copy.deepcopy(initial)

        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                result = self.reflow(initial, explicit=explicit)
                self.assertTrue(result["changed"])
                records = result["records"]
                self.assertEqual([record["file_ids"] for record in records], [(file_id,) for file_id in "abcd"])
                self.assertEqual([record["group_name"] for record in records], [f"Особый том-2026-{index}" for index in range(1, 5)])
                self.assertEqual([record["path"].stem for record in records], [record["group_name"] for record in records])
                for record in records:
                    self.assertEqual(record["plan_origin_id"], draft[0]["plan_origin_id"])
                    self.assertEqual(record["plan_origin_name"], "Особый том-2026")
                restored = studio.source_group_replanning_records(records)
                self.assertEqual(len(restored), 1)
                self.assertEqual(restored[0]["name"], "Особый том-2026")
                self.assertEqual(restored[0]["file_ids"], tuple("abcd"))
                repeated = self.plan(self.draft(restored, 3))
                self.assertEqual([record["path"] for record in repeated], [record["path"] for record in initial])
                self.assertEqual([record["group_name"] for record in repeated], [record["group_name"] for record in initial])
                self.assertEqual(initial, original)

    def test_changed_part_count_uses_adaptive_suffixes_and_keeps_exact_survivor_origin(self):
        manual = dict(self.manual, file_ids=tuple(f"chapter-{index}" for index in range(10)))
        draft = self.draft((manual,), 9)
        initial = self.plan(draft)
        unchanged_members = initial[-1]["file_ids"]
        result = self.reflow(initial)
        records = result["records"]

        self.assertTrue(result["changed"])
        self.assertEqual([record["group_name"] for record in records], [f"Особый том-2026-{index:02d}" for index in range(1, 11)])
        self.assertEqual(records[-1]["file_ids"], unchanged_members)
        self.assertEqual(records[-1]["plan_origin_id"], draft[-1]["plan_origin_id"])
        restored = studio.source_group_replanning_records(records)
        self.assertEqual(restored[0]["file_ids"], manual["file_ids"])
        self.assertEqual(restored[0]["name"], manual["name"])
        self.assertEqual(
            [record["path"] for record in self.plan(self.draft(restored, 9))],
            [record["path"] for record in initial],
        )

    def test_unchanged_actual_boundaries_keep_origin_without_rewriting_records(self):
        draft = self.draft((self.manual,), 2)
        initial = self.plan(draft)
        original = copy.deepcopy(initial)
        result = self.reflow(initial, explicit=False, durations=dict.fromkeys("abcd", 0.5))

        self.assertFalse(result["changed"])
        self.assertEqual(result["records"], initial)
        self.assertEqual(initial, original)
        restored = studio.source_group_replanning_records(result["records"])
        self.assertEqual(restored[0]["file_ids"], tuple("abcd"))
        self.assertEqual(restored[0]["name"], self.manual["name"])

    def test_protective_reflow_keeps_distinct_manual_origins_and_tags(self):
        second = {
            "id": "manual:second", "name": "Другой том", "name_template": None,
            "file_ids": tuple("efg"), "metadata_overrides": {"artist": "Другой автор"},
        }
        draft = self.draft((self.manual, second), 3)
        initial = self.plan(draft)
        result = self.reflow(initial, explicit=False)
        restored = studio.source_group_replanning_records(result["records"])

        self.assertTrue(result["changed"])
        self.assertEqual([group["name"] for group in restored], [self.manual["name"], second["name"]])
        self.assertEqual([group["file_ids"] for group in restored], [tuple("abcd"), tuple("efg")])
        self.assertEqual([group["metadata_overrides"] for group in restored], [self.manual["metadata_overrides"], second["metadata_overrides"]])
        self.assertNotEqual(restored[0]["plan_origin_id"], restored[1]["plan_origin_id"])

    def test_mixed_manual_origins_are_not_assigned_to_one_source_base(self):
        first = dict(self.manual, file_ids=("a",))
        second = {
            "id": "manual:second", "name": "Другой том", "name_template": None,
            "file_ids": tuple("bcd"), "metadata_overrides": self.manual["metadata_overrides"],
        }
        draft = self.draft((first, second), 10)
        initial = self.plan(draft, target={"format": "m4b", "max_duration_seconds": 3})
        result = self.reflow(initial)
        records = result["records"]

        self.assertTrue(result["changed"])
        self.assertEqual([record["file_ids"] for record in records], [tuple("abc"), ("d",)])
        self.assertNotIn("plan_origin_id", records[0])
        self.assertNotIn("plan_origin_name", records[0])
        self.assertEqual(records[1]["plan_origin_id"], draft[1]["plan_origin_id"])
        self.assertEqual(records[1]["plan_origin_name"], second["name"])
        restored = studio.source_group_replanning_records(records)
        self.assertEqual([group["file_ids"] for group in restored], [tuple("abc"), ("d",)])

    def test_partial_selected_group_drops_full_volume_origin_before_actual_reflow(self):
        draft = self.draft((self.manual,), 10)
        initial = self.plan(draft, selected=tuple("bc"))
        self.assertEqual(initial[0]["file_ids"], tuple("bc"))
        self.assertNotIn("plan_origin_id", initial[0])
        self.assertNotIn("plan_origin_name", initial[0])
        result = self.reflow(initial)

        self.assertTrue(result["changed"])
        self.assertEqual([record["file_ids"] for record in result["records"]], [("b",), ("c",)])
        for record in result["records"]:
            self.assertNotIn("plan_origin_id", record)
            self.assertNotIn("plan_origin_name", record)
            self.assertNotEqual(record["path"].stem, self.manual["name"])

    def test_actual_reflow_preserves_tag_conflict_for_explicit_replanning_choice(self):
        draft = list(self.draft((self.manual,), 3))
        draft[-1]["metadata_overrides"] = {"artist": "Локальный автор"}
        initial = self.plan(draft)
        result = self.reflow(initial, explicit=False)
        records = result["records"]

        self.assertEqual(records[-1]["metadata_overrides"], {"artist": "Локальный автор"})
        self.assertTrue(all(record["plan_origin_id"] == draft[0]["plan_origin_id"] for record in records))
        with self.assertRaisesRegex(ValueError, "локальные теги"):
            studio.source_group_replanning_records(records)
        current = studio.source_group_replanning_records(records, split_current=True)
        self.assertEqual(current[-1]["metadata_overrides"], {"artist": "Локальный автор"})

    def test_lineage_only_changes_do_not_rebuild_completed_audio(self):
        for fmt, assembly in (("mp3", "files"), ("opus", "merge"), ("m4b", "merge")):
            with self.subTest(format=fmt, assembly=assembly):
                groups = self.draft((self.manual,), 10)
                records = self.plan(groups, target={"format": fmt, "assembly_mode": assembly})
                previous = copy.deepcopy(records)
                for record in previous:
                    record.pop("plan_origin_id", None)
                    record.pop("plan_origin_name", None)
                app = object.__new__(studio.TTSApp)
                app._source_plan_dirty = True
                app._source_runtime_m4b_records = None
                app._source_completed_regular_targets = {
                    str(record["path"]): record for record in previous if record["kind"] != "m4b"
                }
                app._source_completed_m4b_targets = {
                    str(record["path"]): record for record in previous if record["kind"] == "m4b"
                }
                current = copy.deepcopy(records)
                for record in current:
                    record["plan_origin_id"] = "restored-origin"
                    record["plan_origin_name"] = "Служебное исходное имя"
                rebuild = app._source_m4b_rebuild_paths if fmt == "m4b" else app._source_regular_rebuild_paths
                self.assertEqual(rebuild(current), ())
                self.assertEqual(app._source_unrelated_target_paths(current), ())
                for before, after in zip(previous, current):
                    self.assertEqual(
                        app._source_output_record_identity(before),
                        app._source_output_record_identity(after),
                    )
                current[0]["metadata_overrides"] = {"artist": "Изменённый автор"}
                self.assertEqual(rebuild(current), (str(current[0]["path"]),))
                self.assertNotEqual(
                    app._source_output_record_identity(previous[0]),
                    app._source_output_record_identity(current[0]),
                )


if __name__ == "__main__":
    unittest.main()
