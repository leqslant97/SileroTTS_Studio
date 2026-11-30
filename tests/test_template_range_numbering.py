"""Диапазоны глав используют общий старт и разрядность обоих концов."""

import copy
import tempfile
import unittest
from pathlib import Path

from test_regressions import studio


class TemplateRangeNumberingTests(unittest.TestCase):
    def context(self, first=1, last=100, total=634):
        return {
            "book": "Книга", "group": "Книга", "name": "Книга",
            "first_index": first, "last_index": last,
            "range": studio.format_chapter_range(first, last, total_count=total),
            "chapter_count": total, "part": 1, "parts": 7,
        }

    def test_plain_range_preserves_existing_string_exactly(self):
        for raw in ("001-100", "1", "001-001", "произвольная метка", " 1 – 10 "):
            for renderer in (studio.render_output_file_template,
                             studio.render_m4b_part_template,
                             studio.render_m4b_album_template):
                with self.subTest(raw=raw, renderer=renderer.__name__):
                    context = self.context()
                    context["range"] = raw
                    result = renderer("{range}", context)
                    expected = raw.strip() if renderer == studio.render_m4b_album_template else raw
                    self.assertEqual(result, expected)

    def test_zero_start_formats_every_range_endpoint(self):
        cases = {
            "{range:0}": ("0-99", "100-199", "600-633"),
            "{range:0:03d}": ("000-099", "100-199", "600-633"),
            "{range:0:auto}": ("000-099", "100-199", "600-633"),
            "{range:0:00d}": ("000-099", "100-199", "600-633"),
            "{range:03d}": ("001-100", "101-200", "601-634"),
            "{range:auto}": ("001-100", "101-200", "601-634"),
            "{range:10}": ("10-109", "110-209", "610-643"),
            "{range:10:04d}": ("0010-0109", "0110-0209", "0610-0643"),
        }
        contexts = [self.context(first, last)
                    for first, last in ((1, 100), (101, 200), (601, 634))]
        for template, expected in cases.items():
            for renderer in (studio.render_output_file_template,
                             studio.render_m4b_part_template,
                             studio.render_m4b_album_template):
                with self.subTest(template=template, renderer=renderer.__name__):
                    self.assertEqual(tuple(renderer(template, context)
                                           for context in contexts), expected)

    def test_adaptive_range_width_uses_shifted_global_chapter_extent(self):
        for total, expected in ((10, "0-9"), (100, "00-99"), (101, "000-100")):
            with self.subTest(total=total):
                self.assertEqual(studio.render_m4b_part_template(
                    "{range:0:auto}", self.context(last=total, total=total),
                ), expected)
        context = self.context()
        context["_adaptive_totals"] = {"num": 7, "index": 7, "range": 1001}
        self.assertEqual(studio.render_m4b_part_template("{range:0:auto}", context),
                         "0000-0099")

    def test_arbitrary_starts_keep_width_at_decimal_boundaries(self):
        cases = (
            (99, 1, 2, 2, "099-100"),
            (900, 1, 100, 634, "0900-0999"),
            (900, 101, 200, 634, "1000-1099"),
            (900, 601, 634, 634, "1500-1533"),
            (9999, 1, 2, 2, "09999-10000"),
        )
        for start, first, last, total, expected in cases:
            with self.subTest(start=start, first=first, total=total):
                self.assertEqual(studio.render_m4b_part_template(
                    "{range:" + str(start) + ":auto}",
                    self.context(first=first, last=last, total=total),
                ), expected)

    def test_single_file_range_stays_one_number(self):
        for template, expected in (("{range:0}", "0"),
                                   ("{range:0:auto}", "000"),
                                   ("{range:0:04d}", "0000"),
                                   ("{range:10}", "10")):
            with self.subTest(template=template):
                context = dict(self.context(last=1), range="1")
                self.assertEqual(studio.render_output_file_template(template, context), expected)

    def test_numeric_raw_range_is_fallback_without_exact_bounds(self):
        for raw, expected in (("101-200", "100-199"), ("001", "000")):
            with self.subTest(raw=raw):
                context = {"range": raw, "chapter_count": 634}
                before = copy.deepcopy(context)
                self.assertEqual(studio.render_output_file_template(
                    "{range:0:auto}", context,
                ), expected)
                self.assertEqual(context, before)
        context = dict(self.context(first=101, last=200), range="001-100")
        self.assertEqual(studio.render_output_file_template("{range:0}", context),
                         "100-199")
        for context in (
            {"range": "101-200", "first_index": 101, "chapter_count": 634},
            {"range": "101-200", "last_index": 200, "chapter_count": 634},
            {"range": "101-200", "first_index": None, "last_index": None, "chapter_count": 634},
        ):
            with self.subTest(context=context):
                self.assertEqual(studio.render_output_file_template("{range:0:auto}", context),
                                 "100-199")

    def test_range_formatting_preserves_input_and_handles_escaped_braces(self):
        context = self.context()
        before = copy.deepcopy(context)
        self.assertEqual(studio.render_m4b_part_template(
            "{{range:0}} {range:0:03d} / {range:10} / {part:10:02d}", context,
        ), "{range:0} 000-099 / 10-109 / 10")
        self.assertEqual(context, before)

    def test_invalid_explicit_range_formats_raise_template_error(self):
        for template in ("{range:-1}", "{range:foo}", "{range:0:03x}",
                         "{range:{part}}", "{range:0:auto:03d}"):
            with self.subTest(template=template), self.assertRaises(studio.TemplateError):
                studio.render_output_file_template(template, self.context())
        for raw in ("главы 1-10", "10-1", "1-2-3", "", "1.5"):
            with self.subTest(raw=raw), self.assertRaises(studio.TemplateError):
                studio.render_output_file_template("{range:0}", {"range": raw})

    def test_helper_exposes_range_start_fixed_and_adaptive_width(self):
        for kind in ("output_file", "m4b_part", "m4b_album", "source_group", "m4b_tree_split"):
            with self.subTest(context=kind):
                spec = studio.template_helper_context(kind)
                self.assertIn("range", spec["start_fields"])
                self.assertIn("range", spec["width_fields"])
                for options, expected in (
                    ({"start": 0}, "{range:0}"),
                    ({"start": 0, "width": 3}, "{range:0:03d}"),
                    ({"start": 0, "adaptive": True}, "{range:0:00d}"),
                    ({"mode": "adaptive"}, "{range:00d}"),
                ):
                    self.assertEqual(studio.build_template_helper_token(kind, "range", **options), expected)
        for kind in ("book_import", "m4b_chapter"):
            with self.subTest(context=kind), self.assertRaises(studio.TemplateError):
                studio.build_template_helper_token(kind, "range", start=0)

    def test_short_preview_uses_raw_only_range_without_synthetic_bounds(self):
        cases = (("101-200", "100-199"), ("1", "000"))
        for kind in ("output_file", "m4b_part", "source_group", "m4b_album"):
            for raw, expected in cases:
                with self.subTest(context=kind, raw=raw):
                    supplied = {"range": raw, "chapter_count": 634}
                    key = ("file_contexts" if kind == "output_file" else
                           "album_contexts" if kind == "m4b_album" else "contexts")
                    suffix = ".mp3" if kind == "output_file" else ".m4b" if kind == "m4b_part" else ""
                    self.assertEqual(studio.render_template_helper_preview(
                        kind, "{range:0:auto}", preview_data={key: [supplied]},
                    ), (expected + suffix,))
                    first, last = raw.split("-") if "-" in raw else (raw, raw)
                    self.assertEqual(studio.render_template_helper_preview(
                        kind, "{range:0:auto}_{first_index}-{last_index}",
                        preview_data={key: [supplied]},
                    ), (expected + f"_{first}-{last}" + suffix,))

    def source_arguments(self, root, template):
        sources = [root / "texts" / f"{index:03d}.txt" for index in range(1, 635)]
        groups = [{"id": f"g{index}", "name": f"Том {index}",
                   "file_ids": sources[start:start + 100]}
                  for index, start in enumerate(range(0, 634, 100), 1)]
        return {
            "source_root": root / "texts", "output_root": root / "audio",
            "files": sources, "source_m4b_groups": groups,
            "book_name": "Книга", "targets": [{"format": "m4b", "filename_template": template}],
        }

    def test_real_source_part_paths_and_both_previews_share_zero_range(self):
        template = "{book} {range:0:auto}"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            arguments = self.source_arguments(root, template)
            before = copy.deepcopy(arguments)
            records = studio.plan_source_synthesis_target_paths(**arguments)
            expected = [f"Книга {first:03d}-{min(first + 99, 633):03d}.m4b"
                        for first in range(0, 634, 100)]
            self.assertEqual([record["path"].name for record in records], expected)
            data = {"source_plan": arguments}
            self.assertEqual(studio.render_template_helper_preview(
                "m4b_part", template, preview_data=data,
            ), tuple(expected[:3]))
            full = studio.template_helper_full_preview_rows("m4b_part", template, data)
            self.assertEqual([row["result"] for row in full], expected)
            contexts = [record["template_context"] for record in records]
            for kind, key in (("source_group", "contexts"), ("m4b_album", "album_contexts")):
                names = [name.removesuffix(".m4b") for name in expected]
                self.assertEqual(studio.render_template_helper_preview(
                    kind, template, preview_data={key: contexts},
                ), tuple(names[:3]))
                rows = studio.template_helper_full_preview_rows(kind, template, {key: contexts})
                self.assertEqual([row["result"] for row in rows], names)
            self.assertEqual(arguments, before)
            self.assertFalse((root / "audio").exists())

    def test_real_source_single_files_keep_range_as_one_number(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            arguments = self.source_arguments(root, "{range:0:auto}")
            arguments["targets"][0].update(format="mp3", assembly_mode="files")
            records = studio.plan_source_synthesis_target_paths(**arguments)
            self.assertEqual([record["path"].name for record in records],
                             [f"{index:03d}.mp3" for index in range(634)])
            rows = studio.template_helper_full_preview_rows(
                "output_file", "{range:0:auto}", {"source_plan": arguments},
            )
            self.assertEqual([row["result"] for row in rows],
                             [record["path"].name for record in records])

    def export_arguments(self, root):
        children = [f"file{index}" for index in range(1, 635)]
        files = {file_id: {"path": str(root / (file_id + ".wav")),
                           "title": file_id, "duration": 1}
                 for file_id in children}
        return {
            "items": ("book",), "group_children": {"book": children},
            "export_groups": {"book": {"name": "Книга", "merge": True}},
            "export_files": files, "targets": [{"format": "m4b", "max_chapters": 100}],
            "base_dir": root / "audio",
        }

    def test_real_export_paths_and_split_group_names_share_zero_range(self):
        template = "{group} {range:0:auto}"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            arguments = self.export_arguments(root)
            arguments["targets"][0]["filename_template"] = template
            expected = tuple(f"Книга {first:03d}-{min(first + 99, 633):03d}"
                             for first in range(0, 634, 100))
            records = studio.plan_export_target_paths(**arguments)
            self.assertEqual(tuple(record["path"].stem for record in records), expected)
            data = {"export_plan": arguments}
            self.assertEqual(studio.render_template_helper_preview(
                "output_file", template, preview_data=data,
            ), tuple(name + ".m4b" for name in expected[:3]))
            rows = studio.template_helper_full_preview_rows("output_file", template, data)
            self.assertEqual(tuple(row["path"] for row in rows),
                             tuple(str(record["path"]) for record in records))
            plan = studio.plan_export_m4b_tree_split(
                arguments["items"], arguments["group_children"], arguments["export_groups"],
                arguments["export_files"], arguments["targets"][0],
            )
            contexts = studio.build_export_m4b_tree_split_contexts(
                plan, arguments["export_groups"], arguments["export_files"],
            )
            self.assertTrue(all(context["chapter_count"] == 634 for context in contexts))
            self.assertEqual(studio.render_export_m4b_tree_group_names(template, contexts), expected)
            split_data = {"contexts": contexts}
            self.assertEqual(studio.render_template_helper_preview(
                "m4b_tree_split", template, preview_data=split_data,
            ), expected[:3])
            rows = studio.template_helper_full_preview_rows("m4b_tree_split", template, split_data)
            self.assertEqual(tuple(row["result"] for row in rows), expected)


if __name__ == "__main__":
    unittest.main()
