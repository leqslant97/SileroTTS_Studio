"""Адаптивная разрядность доступна числовым полям без нового старта."""

import copy
import unittest

from test_regressions import studio


class TemplateNumericConsistencyTests(unittest.TestCase):
    def context(self):
        return {
            "book": "Книга", "name": "Глава", "group": "Книга",
            "num": 1, "index": 1, "part": 1, "parts": 7,
            "chapter": 1, "chapter_count": 634, "volume_chapter_count": 100,
            "first_index": 1, "last_index": 100, "first": 1, "last": 100,
            "range": "001-100", "_adaptive_totals": {"num": 7, "index": 7},
        }

    def test_total_fields_use_their_own_magnitude_with_every_adaptive_alias(self):
        for renderer in (studio.render_output_file_template,
                         studio.render_m4b_part_template,
                         studio.render_m4b_chapter_title):
            fields = ("parts", "chapter_count", "volume_chapter_count") if renderer == studio.render_m4b_chapter_title else ("parts", "chapter_count")
            for field in fields:
                for alias in ("00d", "auto"):
                    for raw in (0, 1, 9, 10, 100, 634):
                        with self.subTest(renderer=renderer.__name__, field=field, alias=alias, raw=raw):
                            context = self.context()
                            context.update({field: raw, "_adaptive_totals": {field: 10000}})
                            self.assertEqual(renderer("{" + field + ":" + alias + "}", context), str(raw))

    def test_chapter_bounds_pad_to_global_extent_without_becoming_starts(self):
        for renderer in (studio.render_m4b_part_template, studio.render_m4b_album_template):
            for field in ("first_index", "last_index", "first", "last", "chapter"):
                for alias in ("00d", "auto"):
                    with self.subTest(renderer=renderer.__name__, field=field, alias=alias):
                        context = self.context()
                        context[field] = 1
                        self.assertEqual(renderer("{" + field + ":" + alias + "}", context), "001")
        self.assertEqual(studio.render_output_file_template(
            "{first_index:auto}-{last_index:00d}", self.context(),
        ), "001-100")

    def test_endpoint_extent_honors_explicit_totals_and_outlying_raw_values(self):
        context = self.context()
        context["_adaptive_totals"]["first_index"] = 1001
        self.assertEqual(studio.render_m4b_part_template("{first_index:auto}", context), "0001")
        context["first_index"] = 10000
        self.assertEqual(studio.render_m4b_part_template("{first_index:auto}", context), "10000")

    def test_plain_fixed_and_python_width_specs_keep_existing_behavior(self):
        context = self.context()
        for renderer in (studio.render_output_file_template, studio.render_m4b_part_template):
            for field in ("parts", "chapter_count", "first_index", "last_index"):
                for spec in ("", ":03d", ":3"):
                    with self.subTest(renderer=renderer.__name__, field=field, spec=spec):
                        expected = format(context[field], spec.removeprefix(":"))
                        self.assertEqual(renderer("{" + field + spec + "}", context), expected)
        for field in ("parts", "chapter_count", "volume_chapter_count"):
            for spec in ("", ":03d", ":3"):
                with self.subTest(renderer="chapter", field=field, spec=spec):
                    expected = format(context[field], spec.removeprefix(":")).strip()
                    self.assertEqual(studio.render_m4b_chapter_title("{" + field + spec + "}", context), expected)

    def test_width_only_fields_reject_combined_starts_in_both_render_loops(self):
        for renderer, fields in (
            (studio.render_output_file_template, ("parts", "chapter_count", "first_index", "last_index")),
            (studio.render_m4b_part_template, ("parts", "chapter_count", "first_index", "last_index", "first", "last", "chapter")),
            (studio.render_m4b_chapter_title, ("parts", "chapter_count", "volume_chapter_count")),
        ):
            for field in fields:
                for spec in ("10:auto", "10:00d", "10:03d"):
                    with self.subTest(renderer=renderer.__name__, field=field, spec=spec):
                        with self.assertRaisesRegex(studio.TemplateError, "не поддерживает начальный номер"):
                            renderer("{" + field + ":" + spec + "}", self.context())

    def test_helper_tokens_for_all_width_only_fields_render_in_their_context(self):
        context = self.context()
        for kind in ("output_file", "m4b_part", "m4b_album", "source_group", "m4b_tree_split", "m4b_chapter"):
            spec = studio.template_helper_context(kind)
            for field in sorted(spec["width_fields"] - spec["start_fields"]):
                with self.subTest(context=kind, field=field):
                    token = studio.build_template_helper_token(kind, field, adaptive=True)
                    with self.assertRaisesRegex(studio.TemplateError, "не поддерживает начальный номер"):
                        studio.build_template_helper_token(kind, field, start=10, adaptive=True)
                    if kind == "m4b_chapter":
                        actual = studio.render_m4b_chapter_title(token, context)
                    elif kind == "m4b_tree_split":
                        actual = studio.render_export_m4b_tree_group_names(token, [context])[0]
                    elif kind == "output_file":
                        actual = studio.render_output_file_template(token, context)
                    elif kind == "m4b_album":
                        actual = studio.render_m4b_album_template(token, context)
                    else:
                        actual = studio.render_m4b_part_template(token, context)
                    expected = str(context[field]) if field in {"parts", "chapter_count", "volume_chapter_count"} else f"{context[field]:03d}"
                    self.assertEqual(actual, expected)

    def test_album_and_split_previews_accept_adaptive_width_only_tokens(self):
        context = self.context()
        template = "{first_index:auto}-{last_index:auto}/{parts:auto}"
        self.assertEqual(studio.render_m4b_album_template(template, context), "001-100/7")
        self.assertEqual(studio.render_template_helper_preview(
            "m4b_album", template, preview_data={"album_contexts": [context]},
        ), ("001-100/7",))
        template = "{first_index:auto}-{last_index:auto}-{parts:auto}"
        self.assertEqual(studio.render_template_helper_preview(
            "m4b_tree_split", template, preview_data={"contexts": [context]},
        ), ("001-100-7",))

    def test_adaptive_scalar_formatting_preserves_context(self):
        context = self.context()
        before = copy.deepcopy(context)
        for renderer in (studio.render_output_file_template,
                         studio.render_m4b_part_template,
                         studio.render_m4b_chapter_title):
            renderer("{parts:auto}-{chapter_count:auto}", context)
        self.assertEqual(context, before)

    def test_removed_adaptive_spelling_is_rejected_before_rendering(self):
        context = self.context()
        for template in ("{num:adaptive}", "{num:0:adaptive}",
                         "{range:adaptive}", "{range:0:adaptive}",
                         "{parts:adaptive}"):
            for renderer in (studio.render_output_file_template,
                             studio.render_m4b_part_template,
                             studio.render_m4b_album_template):
                with self.subTest(template=template, renderer=renderer.__name__):
                    with self.assertRaisesRegex(studio.TemplateError, "не поддерживается"):
                        renderer(template, context)
            with self.subTest(template=template, preview=True):
                with self.assertRaises(studio.TemplateError):
                    studio.render_template_helper_preview("m4b_part", template)
        with self.assertRaises(studio.TemplateError):
            studio.render_book_import_filename(
                "{num:adaptive}", book_name="Книга", chapter_title="Глава",
            )
        with self.assertRaises(studio.TemplateError):
            studio.render_m4b_chapter_title("{index:adaptive}", context)

    def test_timecodes_keep_their_fixed_width_contract(self):
        for kind in ("timecode_line", "timecode_filename"):
            with self.subTest(context=kind):
                with self.assertRaisesRegex(studio.TemplateError, "фиксированная разрядность"):
                    studio.build_template_helper_token(kind, "index", adaptive=True)
                self.assertEqual(studio.build_template_helper_token(kind, "index", width=3), "{index:03d}")

    def test_explicit_unpadded_tokens_disable_legacy_automatic_padding(self):
        context = self.context()
        for kind, field in (("book_import", "num"), ("book_import", "book_index"), ("group_sequence", "num"),
                            ("output_file", "range"), ("m4b_part", "range"),
                            ("source_group", "range"), ("m4b_album", "range"),
                            ("m4b_tree_split", "range")):
            for start in (None, 0, 10):
                with self.subTest(context=kind, start=start):
                    options = {"explicit_unpadded": True}
                    if start is not None:
                        options["start"] = start
                    token = studio.build_template_helper_token(kind, field, **options)
                    self.assertEqual(token, "{" + field + (":d}" if start is None else f":{start}:d}}"))
                    first = 1 if start is None else start
                    if kind == "book_import":
                        actual = studio.render_book_import_filename(token, book_name="Книга", chapter_title="Глава", chapter_count=634, book_count=634)
                        expected = f"{first}.txt"
                    elif kind == "group_sequence":
                        actual = studio.next_sequence_name(token, [f"{first:03d}", f"{first + 1:03d}"])
                        expected = str(first + 2)
                    elif kind == "m4b_tree_split":
                        actual = studio.render_export_m4b_tree_group_names(token, [context])[0]
                        expected = f"{first}-{first + 99}"
                    else:
                        renderer = (studio.render_output_file_template if kind == "output_file" else
                                    studio.render_m4b_album_template if kind == "m4b_album" else
                                    studio.render_m4b_part_template)
                        actual = renderer(token, context)
                        expected = f"{first}-{first + 99}"
                    self.assertEqual(actual, expected)

    def test_explicit_unpadded_defaults_preserve_plain_builder_contract(self):
        for kind, field in (("book_import", "num"), ("group_sequence", "num"),
                            ("output_file", "range"), ("m4b_part", "range")):
            with self.subTest(context=kind):
                self.assertEqual(studio.build_template_helper_token(kind, field), "{" + field + "}")
                self.assertEqual(studio.build_template_helper_token(kind, field, start=0), "{" + field + ":0}")
        self.assertEqual(studio.build_template_helper_token(
            "output_file", "range", mode="start", value=0, explicit_unpadded=True,
        ), "{range:0:d}")

    def test_explicit_unpadded_validates_conflicts_field_and_start(self):
        for options in ({"adaptive": True}, {"width": 3}, {"mode": "auto"}, {"mode": "width"}):
            with self.subTest(options=options), self.assertRaises(studio.TemplateError):
                studio.build_template_helper_token("output_file", "range", explicit_unpadded=True, **options)
        with self.assertRaisesRegex(studio.TemplateError, "числовой формат"):
            studio.build_template_helper_token("output_file", "name", explicit_unpadded=True)
        for kind in ("output_file", "m4b_part", "m4b_album", "source_group", "m4b_tree_split", "m4b_chapter"):
            spec = studio.template_helper_context(kind)
            for field in spec["width_fields"] - spec["start_fields"]:
                with self.subTest(context=kind, field=field):
                    self.assertEqual(studio.build_template_helper_token(kind, field, explicit_unpadded=True), "{" + field + ":d}")
                    for start in (0, 10):
                        with self.assertRaisesRegex(studio.TemplateError, "не поддерживает начальный номер"):
                            studio.build_template_helper_token(kind, field, start=start, explicit_unpadded=True)
        for start in (-1, "invalid"):
            with self.subTest(start=start), self.assertRaises(studio.TemplateError):
                studio.build_template_helper_token("output_file", "range", start=start, explicit_unpadded=True)


if __name__ == "__main__":
    unittest.main()
