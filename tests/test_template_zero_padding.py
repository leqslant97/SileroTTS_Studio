"""Нулевой старт сохраняет одну разрядность во всей серии имён."""

import copy
import tempfile
import unittest
from pathlib import Path

from test_regressions import studio


class TemplateZeroPaddingTests(unittest.TestCase):
    def test_source_plan_and_both_previews_pad_all_634_files_from_zero(self):
        template = "Десятитысячекратный кэшбэк {num:0:auto}"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            arguments = {
                "source_root": root / "texts",
                "output_root": root / "audio",
                "files": [root / "texts" / f"{index:03d}.txt"
                          for index in range(1, 635)],
                "targets": [{"format": "mp3", "assembly_mode": "files"}],
            }
            snapshot = {"source_plan": arguments, "edited_target_index": 0}
            planned_arguments = copy.deepcopy(arguments)
            planned_arguments["targets"][0]["filename_template"] = template
            records = studio.plan_source_synthesis_target_paths(**planned_arguments)
            expected = [f"Десятитысячекратный кэшбэк {index:03d}.mp3"
                        for index in range(634)]
            self.assertEqual([record["path"].name for record in records], expected)

            short = studio.render_template_helper_preview(
                "output_file", template,
                preview_data={"file_contexts": [record["template_context"]
                                                for record in records]},
            )
            self.assertEqual(list(short), expected[:3])
            full = studio.template_helper_full_preview_rows(
                "output_file", template, snapshot,
            )
            self.assertEqual([row["result"] for row in full], expected)
            self.assertEqual([row["path"] for row in full],
                             [str(record["path"]) for record in records])
            self.assertFalse((root / "audio").exists())

    def test_num_and_index_aliases_use_file_count_for_every_adaptive_syntax(self):
        for alias in ("num", "index"):
            for number_format in ("auto", "00d"):
                with self.subTest(alias=alias, number_format=number_format):
                    template = "{" + alias + ":0:" + number_format + "}"
                    rendered = [studio.render_output_file_template(template, {
                        "num": index, "index": index,
                        "part": 1, "parts": 1, "chapter_count": 634,
                    }) for index in range(1, 4)]
                    self.assertEqual(rendered, ["000", "001", "002"])

    def test_zero_start_and_explicit_padding_keep_existing_semantics(self):
        cases = (
            ("{num:0}", ["0", "1", "2"]),
            ("{num:0:03d}", ["000", "001", "002"]),
            ("{num:03d}", ["001", "002", "003"]),
        )
        for template, expected in cases:
            with self.subTest(template=template):
                self.assertEqual([
                    studio.render_output_file_template(template, {
                        "num": index, "part": 1, "parts": 1,
                        "chapter_count": 634,
                    }) for index in range(1, 4)
                ], expected)

    def test_adaptive_width_follows_the_range_after_applying_start(self):
        cases = (
            (0, 1, "0", "0"),
            (0, 10, "0", "9"),
            (0, 11, "00", "10"),
            (0, 100, "00", "99"),
            (0, 101, "000", "100"),
            (1, 10, "01", "10"),
            (10, 100, "010", "109"),
        )
        for start, total, first, last in cases:
            with self.subTest(start=start, total=total):
                template = "{num:" + str(start) + ":auto}"
                rendered = [studio.render_output_file_template(template, {
                    "num": index, "part": 1, "parts": 1,
                    "chapter_count": total,
                }) for index in (1, total)]
                self.assertEqual(rendered, [first, last])

    def test_m4b_chapter_aliases_keep_chapter_width_when_index_equals_part(self):
        chapters = [{"title": f"Глава {index}", "duration": 1}
                    for index in range(1, 13)]
        rendered = studio.render_m4b_chapter_titles(
            chapters, "{num:0:auto}/{index:0:auto}", book="Книга",
        )
        self.assertEqual([chapter["title"] for chapter in rendered],
                         [f"{index:02d}/{index:02d}" for index in range(12)])

    def test_m4b_part_aliases_use_part_count_instead_of_chapter_count(self):
        template = "{num:0:auto}/{index:0:auto}/{part:0:auto}"
        rendered = [studio.render_m4b_part_template(template, {
            "num": part, "index": part, "part": part,
            "parts": 12, "chapter_count": 634,
        }) for part in range(1, 13)]
        self.assertEqual(rendered,
                         [f"{index:02d}/{index:02d}/{index:02d}"
                          for index in range(12)])

    def test_grouped_source_context_keeps_alias_width_when_rendered_again(self):
        template = "{num:0:auto}-{index:0:auto}"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = [root / "texts" / f"{index:02d}.txt"
                       for index in range(1, 13)]
            groups = [{"id": f"g{index}", "name": f"Группа {index}",
                       "file_ids": sources[(index - 1) * 6:index * 6]}
                      for index in (1, 2)]
            for fmt in ("mp3", "m4b"):
                with self.subTest(format=fmt):
                    records = studio.plan_source_synthesis_target_paths(
                        root / "texts", root / "audio", sources,
                        targets=[{"format": fmt, "assembly_mode": "merge",
                                  "filename_template": template}],
                        source_m4b_groups=groups,
                    )
                    self.assertEqual([record["path"].name for record in records],
                                     [f"0-0.{fmt}", f"1-1.{fmt}"])
                    self.assertEqual([
                        studio.render_output_file_template(
                            template, record["template_context"],
                        ) for record in records
                    ], ["0-0", "1-1"])

    def test_merged_export_aliases_use_group_count_for_paths_and_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            groups = {f"g{index}": {"name": f"Группа {index}", "merge": True}
                      for index in range(1, 13)}
            children = {group: [f"{group}-f{index}"
                                for index in range(1, 102 if group == "g1" else 2)]
                        for group in groups}
            files = {file_id: {"path": str(root / (file_id + ".wav")),
                               "title": file_id, "duration": 1}
                     for members in children.values() for file_id in members}
            template = "{num:0:auto}-{index:0:auto}"
            arguments = {
                "items": tuple(groups), "group_children": children,
                "export_groups": groups, "export_files": files,
                "targets": [{"format": "mp3", "filename_template": template}],
                "base_dir": root / "audio",
            }
            records = studio.plan_export_target_paths(**arguments)
            expected = [f"{index:02d}-{index:02d}.mp3" for index in range(12)]
            self.assertEqual([record["path"].name for record in records], expected)
            rows = studio.template_helper_full_preview_rows(
                "output_file", template, {"export_plan": arguments},
            )
            self.assertEqual([row["result"] for row in rows], expected)

    def test_explicit_adaptive_totals_remain_authoritative(self):
        context = {
            "num": 1, "index": 1, "part": 1, "parts": 12,
            "chapter_count": 634, "_adaptive_totals": {"num": 1001, "index": 1001},
        }
        before = copy.deepcopy(context)
        for renderer in (studio.render_output_file_template,
                         studio.render_m4b_part_template):
            with self.subTest(renderer=renderer.__name__):
                self.assertEqual(renderer("{num:0:auto}/{index:0:auto}", context),
                                 "0000/0000")
        self.assertEqual(context, before)

    def test_book_import_keeps_shared_zero_start_parser(self):
        for number_format in ("auto", "00d"):
            with self.subTest(number_format=number_format):
                template = "{num:0:" + number_format + "}"
                rendered = [studio.render_book_import_filename(
                    template, book_name="Книга", chapter_title="Глава",
                    chapter_position=index, chapter_count=634,
                ) for index in range(1, 4)]
                self.assertEqual(rendered, ["000.txt", "001.txt", "002.txt"])


if __name__ == "__main__":
    unittest.main()
