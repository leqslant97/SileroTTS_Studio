"""Pure regression coverage for repeatable source plans and draft group merges."""

import copy
import unittest

from tests.test_regressions import studio


def split_plan(records, max_files):
    estimates = {
        file_id: 60.0
        for group in records
        for file_id in group["file_ids"]
    }
    parts = studio.split_estimated_source_group_records(
        records, estimates, 0, max_files=max_files,
    )
    overrides = studio.source_group_boundary_overrides(records, parts)
    return tuple(dict(part, **overrides.get(part["file_ids"], {})) for part in parts)


class SourceGroupReplanningTests(unittest.TestCase):
    def test_split_does_not_recopy_original_members_and_keeps_nested_fields_isolated(self):
        copies = []

        class CountedMembers(tuple):
            def __deepcopy__(self, memo):
                copies.append(len(self))
                return self

        members = CountedMembers(f"file-{index}" for index in range(100))
        estimates = dict.fromkeys(members, 60.0)
        group = {
            "name": "Том", "file_ids": members,
            "metadata_overrides": {"artist": "Автор"},
            "estimated_durations": estimates,
            "extra": {"notes": ["Исходное"]},
        }

        parts = studio.split_estimated_source_group_records(
            [group], estimates, 0, max_files=1,
        )

        self.assertEqual(copies, [len(members)])
        self.assertEqual(tuple(file_id for part in parts for file_id in part["file_ids"]), members)
        self.assertTrue(all(part["estimated_duration"] == 60.0 for part in parts))
        self.assertEqual(parts[0]["estimated_durations"], estimates)
        parts[0]["metadata_overrides"]["artist"] = "Изменённый"
        parts[0]["extra"]["notes"].append("Правка")
        parts[0]["estimated_durations"][members[0]] = 1
        self.assertEqual(group["metadata_overrides"], {"artist": "Автор"})
        self.assertEqual(parts[1]["metadata_overrides"], {"artist": "Автор"})
        self.assertEqual(group["extra"], {"notes": ["Исходное"]})
        self.assertEqual(parts[1]["extra"], {"notes": ["Исходное"]})
        self.assertEqual(estimates[members[0]], 60.0)
        self.assertEqual(parts[1]["estimated_durations"][members[0]], 60.0)

    def setUp(self):
        self.volumes = (
            {"id": "dir:one", "name": "Том 01", "physical": True,
             "file_ids": tuple("abcd"), "metadata_overrides": {"artist": "Автор"}},
            {"id": "dir:two", "name": "Том 02", "physical": True,
             "file_ids": tuple("ef"), "metadata_overrides": {"artist": "Другой автор"}},
        )

    def test_repeated_plan_restores_original_volumes_and_names(self):
        first = split_plan(self.volumes, 2)
        snapshot = copy.deepcopy(first)
        restored = studio.source_group_replanning_records(first)
        second = split_plan(restored, 2)

        self.assertEqual([group["name"] for group in restored], ["Том 01", "Том 02"])
        self.assertEqual([group["file_ids"] for group in restored], [tuple("abcd"), tuple("ef")])
        self.assertEqual([group["name"] for group in second], ["Том 01-1", "Том 01-2", "Том 02"])
        self.assertEqual([group["file_ids"] for group in second], [group["file_ids"] for group in first])
        self.assertEqual(first, snapshot)
        self.assertEqual(studio.source_group_replanning_records(restored), restored)

    def test_explicit_current_parts_mode_allows_nested_split(self):
        first = split_plan(self.volumes, 2)
        current = studio.source_group_replanning_records(first, split_current=True)
        nested = split_plan(current, 1)

        self.assertEqual(current, first)
        self.assertEqual(
            [group["name"] for group in nested],
            ["Том 01-1-1", "Том 01-1-2", "Том 01-2-1", "Том 01-2-2", "Том 02-1", "Том 02-2"],
        )
        current[0]["metadata_overrides"]["artist"] = "Правка копии"
        self.assertEqual(first[0]["metadata_overrides"]["artist"], "Автор")

    def test_manual_bases_keep_origin_across_further_splits(self):
        base = ({"id": "plan:manual", "name": "Мой том-2026", "name_template": None,
                 "file_ids": tuple("abcd"), "metadata_overrides": {"album": "Цикл"}},)
        first = split_plan(base, 2)
        origin_id = first[0]["plan_origin_id"]
        self.assertEqual(first[1]["plan_origin_id"], origin_id)
        self.assertEqual(first[0]["plan_origin_name"], "Мой том-2026")
        nested = split_plan(first, 1)
        self.assertTrue(all(group["plan_origin_id"] == origin_id for group in nested))
        restored = studio.source_group_replanning_records(nested)
        self.assertEqual(len(restored), 1)
        self.assertEqual(restored[0]["name"], "Мой том-2026")
        self.assertEqual(restored[0]["file_ids"], tuple("abcd"))
        self.assertEqual(restored[0]["metadata_overrides"], {"album": "Цикл"})

    def test_explicit_manual_bases_without_origin_remain_independent(self):
        groups = (
            {"name": "Том-1", "name_template": None, "file_ids": ("a",)},
            {"name": "Том-2", "name_template": None, "file_ids": ("b",)},
            {"name": "Том-2", "name_template": None, "file_ids": ("c",)},
        )
        self.assertEqual(studio.source_group_replanning_records(groups), groups)

    def test_automatic_parts_with_same_template_reconstruct_flat_book(self):
        groups = (
            {"name": "Книга 1", "name_template": "{book} {part}", "file_ids": ("a", "b")},
            {"name": "Книга 2", "name_template": "{book} {part}", "file_ids": ("c",)},
            {"name": "Другая", "name_template": "{book}-{range}", "file_ids": ("d",)},
        )
        restored = studio.source_group_replanning_records(groups)
        self.assertEqual([group["file_ids"] for group in restored], [tuple("abc"), ("d",)])
        self.assertEqual(restored[0]["name_template"], "{book} {part}")
        self.assertNotIn("plan_origin_id", restored[0])

    def test_same_origin_only_coalesces_adjacent_descendants(self):
        groups = (
            {"name": "Первый-1", "file_ids": ("a",), "plan_origin_id": "one", "plan_origin_name": "Первый"},
            {"name": "Другой", "file_ids": ("b",)},
            {"name": "Первый-2", "file_ids": ("c",), "plan_origin_id": "one", "plan_origin_name": "Первый"},
        )
        restored = studio.source_group_replanning_records(groups)
        self.assertEqual([group["file_ids"] for group in restored], [("a",), ("b",), ("c",)])

    def test_conflicting_descendant_tags_require_explicit_choice(self):
        parts = list(split_plan(self.volumes[:1], 2))
        parts[1]["metadata_overrides"]["artist"] = "Локальный автор"
        with self.assertRaisesRegex(ValueError, "текущих частей"):
            studio.source_group_replanning_records(parts)
        current = studio.source_group_replanning_records(parts, split_current=True)
        self.assertEqual(current[1]["metadata_overrides"]["artist"], "Локальный автор")

    def test_conflict_checks_effective_local_metadata_and_explicit_clear(self):
        parts = list(split_plan(self.volumes[:1], 2))
        parts[0]["source_group"] = {"metadata_overrides": {"artist": "Наследуемый"}}
        studio.source_group_replanning_records(parts)
        parts[1]["metadata_overrides"]["artist"] = ""
        with self.assertRaisesRegex(ValueError, "локальные теги"):
            studio.source_group_replanning_records(parts)

    def test_reconstructed_durations_and_estimates_follow_member_order(self):
        parts = list(split_plan(self.volumes[:1], 2))
        parts[0]["estimated_durations"] = {"a": 20, "b": 40, "irrelevant": 999}
        parts[1]["estimated_durations"] = {"c": 60, "d": 80}
        restored = studio.source_group_replanning_records(parts)[0]
        # Полная карта глав точнее сохранённой суммы группы (120 + 120).
        self.assertEqual(restored["estimated_duration"], 200.0)
        self.assertEqual(restored["estimated_durations"], {"a": 20, "b": 40, "c": 60, "d": 80})

    def test_adaptive_suffix_width_survives_repeat_planning(self):
        base = ({"name": "Том 01", "name_template": None, "file_ids": tuple(str(i) for i in range(10))},)
        first = split_plan(base, 1)
        restored = studio.source_group_replanning_records(first)
        second = split_plan(restored, 1)
        self.assertEqual([group["name"] for group in second], [f"Том 01-{i:02d}" for i in range(1, 11)])

    def test_rebuild_overrides_preserve_physical_and_manual_origin(self):
        groups = (
            {"name": "Том 01-1", "name_template": None, "file_ids": ("a",),
             "physical_group_id": "dir:one", "physical_group_name": "Том 01"},
            {"name": "Ручная-1", "name_template": None, "file_ids": ("b",),
             "plan_origin_id": "manual", "plan_origin_name": "Ручная"},
        )
        overrides = studio.source_group_rebuild_overrides(groups)
        self.assertEqual(overrides[("a",)]["physical_group_id"], "dir:one")
        self.assertEqual(overrides[("a",)]["physical_group_name"], "Том 01")
        self.assertEqual(overrides[("b",)]["plan_origin_id"], "manual")
        self.assertEqual(overrides[("b",)]["plan_origin_name"], "Ручная")


class SourceGroupMergeTests(unittest.TestCase):
    def setUp(self):
        self.groups = (
            {"name": "Пролог", "file_ids": ("a",), "metadata_overrides": {"album": "До"}},
            {"name": "Первая", "name_template": "{book} {part}", "file_ids": ("b", "c"),
             "metadata_overrides": {"artist": "Первый", "album": "Цикл"},
             "estimated_duration": 90, "estimated_durations": {"b": 30, "c": 60}},
            {"name": "Вторая", "name_template": "{book} {part}", "file_ids": ("d",),
             "metadata_overrides": {"artist": "Второй", "album": ""},
             "estimated_duration": 30, "estimated_durations": {"d": 30}},
            {"name": "Эпилог", "file_ids": ("e",), "metadata_overrides": {"album": "После"}},
        )

    def test_default_name_and_tags_follow_tree_order_and_inputs_stay_independent(self):
        original = copy.deepcopy(self.groups)
        result = studio.merge_source_group_records(self.groups, [2, 1])
        self.assertEqual([group["file_ids"] for group in result], [("a",), tuple("bcd"), ("e",)])
        self.assertEqual(result[1]["name"], "Первая")
        self.assertIsNone(result[1]["name_template"])
        self.assertEqual(result[1]["metadata_overrides"], {"artist": "Первый", "album": "Цикл"})
        self.assertEqual(result[1]["estimated_duration"], 120.0)
        self.assertEqual(result[1]["estimated_durations"], {"b": 30, "c": 60, "d": 30})
        self.assertEqual(result[0], self.groups[0])
        self.assertEqual(result[2], self.groups[3])
        result[0]["metadata_overrides"]["album"] = "В копии"
        result[1]["metadata_overrides"]["artist"] = "В копии"
        self.assertEqual(self.groups, original)

    def test_custom_name_and_selected_metadata_become_stable_manual_base(self):
        result = studio.merge_source_group_records(self.groups, [1, 2], name="  Финал  ", metadata_index=2)
        merged = result[1]
        self.assertEqual(merged["name"], "Финал")
        self.assertEqual(merged["metadata_overrides"], {"artist": "Второй", "album": ""})
        self.assertEqual(merged["plan_origin_name"], "Финал")
        parts = split_plan((merged,), 1)
        restored = studio.source_group_replanning_records(parts)
        self.assertEqual(restored[0]["name"], "Финал")
        self.assertEqual(restored[0]["file_ids"], tuple("bcd"))
        self.assertEqual(restored[0]["metadata_overrides"], merged["metadata_overrides"])

    def test_metadata_owner_must_belong_to_selection(self):
        for owner in (0, 3, "bad"):
            with self.subTest(owner=owner), self.assertRaises(ValueError):
                studio.merge_source_group_records(self.groups, [1, 2], metadata_index=owner)

    def test_selection_reuses_adjacent_group_validation(self):
        for selected in ([1], [0, 2], [-1, 0], [3, 4]):
            with self.subTest(selected=selected), self.assertRaises(ValueError):
                studio.merge_source_group_records(self.groups, selected)

    def test_explicit_empty_name_is_rejected(self):
        with self.assertRaises(ValueError):
            studio.merge_source_group_records(self.groups, [1, 2], name="  ")

    def test_merge_retains_common_physical_lineage(self):
        base = ({"id": "dir:one", "name": "Том 01", "physical": True, "file_ids": tuple("abcd")},)
        parts = split_plan(base, 1)
        result = studio.merge_source_group_records(parts, [2, 3], name="Хвост")
        self.assertEqual(result[-1]["physical_group_id"], "dir:one")
        self.assertEqual(result[-1]["physical_group_name"], "Том 01")
        self.assertNotIn("plan_origin_id", result[-1])
        restored = studio.source_group_replanning_records(result)
        self.assertEqual(len(restored), 1)
        self.assertEqual(restored[0]["name"], "Том 01")

    def test_merge_different_volumes_removes_physical_marker(self):
        groups = (
            {"name": "Том 01", "physical": True, "id": "dir:one", "file_ids": tuple("ab"),
             "physical_group_id": "dir:one", "physical_group_name": "Том 01"},
            {"name": "Том 02", "physical": True, "id": "dir:two", "file_ids": tuple("cd"),
             "physical_group_id": "dir:two", "physical_group_name": "Том 02"},
        )
        merged = studio.merge_source_group_records(groups, [0, 1], name="Общий")[0]
        for marker in ("physical", "physical_group_id", "physical_group_name"):
            self.assertNotIn(marker, merged)
        self.assertEqual(merged["plan_origin_name"], "Общий")
        self.assertEqual(studio.source_group_replanning_records(split_plan((merged,), 2))[0]["name"], "Общий")

    def test_merge_retains_common_manual_origin(self):
        base = ({"name": "Ручной том", "name_template": None, "file_ids": tuple("abcd")},)
        parts = split_plan(base, 1)
        merged = studio.merge_source_group_records(parts, [2, 3])[-1]
        self.assertEqual(merged["plan_origin_id"], parts[0]["plan_origin_id"])
        self.assertEqual(merged["plan_origin_name"], "Ручной том")

    def test_chosen_metadata_does_not_inherit_discarded_owner_tags(self):
        groups = (
            {"name": "Первая", "file_ids": ("a",), "source_group": {"metadata_overrides": {"album": "Чужой"}}},
            {"name": "Вторая", "file_ids": ("b",), "metadata_overrides": {"artist": "Автор"}},
        )
        merged = studio.merge_source_group_records(groups, [0, 1], metadata_index=1)[0]
        self.assertEqual(merged["metadata_overrides"], {"artist": "Автор"})
        overrides = studio.source_group_boundary_overrides((merged,), (("a",), ("b",)))
        self.assertTrue(all(item["metadata_overrides"] == {"artist": "Автор"} for item in overrides.values()))

    def test_duration_uses_known_estimates_when_group_total_is_missing(self):
        groups = (
            {"name": "Первая", "file_ids": ("a",), "estimated_duration": 20},
            {"name": "Вторая", "file_ids": ("b", "c"), "estimated_durations": {"b": 30, "c": 40}},
            {"name": "Третья", "file_ids": ("d",)},
        )
        merged = studio.merge_source_group_records(groups, [0, 1, 2])[0]
        self.assertEqual(merged["estimated_duration"], 90)
        self.assertEqual(merged["estimated_durations"], {"b": 30, "c": 40})


if __name__ == "__main__":
    unittest.main()
