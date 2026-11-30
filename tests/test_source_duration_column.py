"""Оценка длительности в дереве источников не скрывает неизвестные главы."""

import unittest

from tests.test_regressions import studio
from test_source_session import MemoryTree


class SourceDurationColumnTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(studio.TTSApp)
        self.app.tree = MemoryTree()
        self.app.tree.insert("", "end", iid="volume", values=("Группа", "legacy"))
        self.app.tree.insert("volume", "end", iid="nested", values=("Группа", "nested"))
        self.app.tree.insert("nested", "end", iid="a", values=("Очередь", "a"))
        self.app.tree.insert("volume", "end", iid="b", values=("Очередь", "b"))
        self.app.tree.insert("", "end", iid="empty", values=("Группа", "empty"))
        self.app._source_path_by_id = {"a": "a.txt", "b": "b.txt"}
        self.app._source_group_ids = {"volume", "nested", "empty"}

    def test_nested_groups_sum_estimates_and_status_updates_preserve_them(self):
        self.app._source_plan_estimates = {"a": 3600.0, "b": 7200.0}
        self.app._refresh_source_duration_column()
        self.assertEqual(self.app.tree.item("volume", "values"), ("Группа", "legacy", "≈ 03:00:00"))
        self.assertEqual(self.app.tree.item("nested", "values")[2], "≈ 01:00:00")
        self.assertEqual(self.app.tree.item("b", "values")[2], "≈ 02:00:00")
        self.assertEqual(self.app.tree.item("empty", "values")[2], "")
        for item in ("volume", "a"):
            before = self.app.tree.item(item, "values")[1:]
            self.app.update_file_status(item, "success")
            self.assertEqual(self.app.tree.item(item, "values")[1:], before)
            self.assertEqual(self.app.tree.item(item, "tags"), ("success",))

    def test_unknown_chapter_hides_partial_group_sum_and_removes_old_labels(self):
        self.app._source_plan_estimates = {"a": 3600.0, "b": 7200.0}
        self.app._refresh_source_duration_column()
        del self.app._source_plan_estimates["b"]
        self.app._refresh_source_duration_column()
        self.assertEqual(self.app.tree.item("volume", "values")[2], "")
        self.assertEqual(self.app.tree.item("b", "values")[2], "")
        self.assertEqual(self.app.tree.item("nested", "values")[2], "≈ 01:00:00")

    def test_known_zero_is_distinct_from_unknown(self):
        self.app._source_plan_estimates = {"a": 0.0, "b": 0.0}
        self.app._refresh_source_duration_column()
        self.assertEqual(self.app.tree.item("volume", "values")[2], "≈ 00:00")
        self.assertEqual(self.app.tree.item("a", "values")[2], "≈ 00:00")


if __name__ == "__main__":
    unittest.main()
