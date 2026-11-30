"""Импорт EPUB сохраняет текст вне оглавления и порядок чтения книги."""

import importlib.util
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock


MODULE_NAME = "silero_tts_studio_under_test"
if MODULE_NAME not in sys.modules:
    spec = importlib.util.spec_from_file_location(
        MODULE_NAME, Path(__file__).resolve().parents[1] / "SileroTTS_Studio.py"
    )
    studio = importlib.util.module_from_spec(spec)
    sys.modules[MODULE_NAME] = studio
    spec.loader.exec_module(studio)
else:
    studio = sys.modules[MODULE_NAME]


class EpubReadingOrderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.book = studio.epub.EpubBook()
        self.book.set_identifier("epub-reading-order")
        self.book.set_title("Проверочная книга")
        self.book.set_language("ru")
        self.book.add_item(studio.epub.EpubNcx())
        self.book.add_item(studio.epub.EpubNav())

    def add_document(self, name, title, text):
        item = studio.epub.EpubHtml(
            uid=name, title=title, file_name=f"{name}.xhtml", lang="ru"
        )
        item.content = f"<h1>{title}</h1><p>{text}</p>"
        self.book.add_item(item)
        return item

    def extract(self):
        path = self.directory / "book.epub"
        studio.epub.write_epub(path, self.book)
        return studio.BookExtractor.extract_epub(path)[0]

    def test_partial_toc_keeps_intro_and_spine_reading_order(self):
        intro = self.add_document("intro", "Предисловие", "Текст предисловия.")
        first = self.add_document("first", "Первый раздел", "Текст первой главы.")
        last = self.add_document("last", "Последний раздел", "Текст последней главы.")
        self.book.spine = [intro, first, last]
        self.book.toc = (
            studio.epub.Link("last.xhtml", "Глава вторая", "last"),
            studio.epub.Link("first.xhtml#one", "Глава первая", "first"),
            studio.epub.Link("./first.xhtml#two", "Повтор ссылки", "first-two"),
        )
        chapters = self.extract()
        self.assertEqual([title for title, _text in chapters], [
            "Глава", "Глава первая", "Глава вторая",
        ])
        self.assertEqual([text for _title, text in chapters], [
            "Предисловие\nТекст предисловия.",
            "Первый раздел\nТекст первой главы.",
            "Последний раздел\nТекст последней главы.",
        ])

    def test_partial_toc_excludes_navigation_and_explicit_cover(self):
        cover = self.add_document("cover", "Обложка", "Текст страницы обложки.")
        intro = self.add_document("intro", "Предисловие", "Неозаглавленный в TOC текст.")
        chapter = self.add_document("chapter", "Основной раздел", "Основной текст.")
        self.book.spine = ["nav", cover, intro, chapter]
        self.book.toc = (
            studio.epub.Link("cover.xhtml", "Обложка", "cover"),
            studio.epub.Link("chapter.xhtml", "Основная глава", "chapter"),
        )
        chapters = self.extract()
        self.assertEqual(chapters, [
            ("Глава", "Предисловие\nНеозаглавленный в TOC текст."),
            ("Основная глава", "Основной раздел\nОсновной текст."),
        ])

    def test_toc_document_outside_spine_does_not_displace_reading_order(self):
        first = self.add_document("first", "Основной текст", "Текст книги.")
        extra = self.add_document("extra", "Дополнение", "Текст приложения.")
        self.book.spine = [first]
        self.book.toc = (
            studio.epub.Link(extra.file_name, "Приложение", extra.id),
            studio.epub.Link(first.file_name, "Первая глава", first.id),
        )
        chapters = self.extract()
        self.assertEqual(chapters, [
            ("Первая глава", "Основной текст\nТекст книги."),
            ("Приложение", "Дополнение\nТекст приложения."),
        ])


class BookTextIntegrityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def write_raw_epub(self, body):
        book = studio.epub.EpubBook()
        book.set_identifier("raw-text-integrity")
        book.set_title("Проверочная книга")
        book.set_language("ru")
        book.add_item(studio.epub.EpubNcx())
        book.add_item(studio.epub.EpubNav())
        item = studio.epub.EpubHtml(uid="chapter", file_name="chapter.xhtml")
        item.content = "<p>Текст для манифеста.</p>"
        book.add_item(item)
        book.spine = [item]
        book.toc = (studio.epub.Link(item.file_name, "Глава", item.id),)
        path = self.directory / "book.epub"
        studio.epub.write_epub(path, book)
        # EbookLib writer сам теряет body.text. Записываем точный исходный
        # XHTML в ZIP, чтобы проверять импорт содержимого пользовательской книги.
        content = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml">'
            '<head><title>Служебный заголовок</title></head>'
            f'<body>{body}</body></html>'
        ).encode("utf-8")
        with zipfile.ZipFile(path) as archive:
            entries = [(info, archive.read(info)) for info in archive.infolist()]
        with zipfile.ZipFile(path, "w") as archive:
            for info, value in entries:
                archive.writestr(
                    info, content if info.filename.endswith("/chapter.xhtml") else value,
                )
        return path

    def test_epub_import_preserves_words_split_by_nested_inline_tags(self):
        book = studio.epub.EpubBook()
        book.set_identifier("inline-text")
        book.set_title("Проверочная книга")
        book.set_language("ru")
        book.add_item(studio.epub.EpubNcx())
        book.add_item(studio.epub.EpubNav())
        item = studio.epub.EpubHtml(uid="chapter", file_name="chapter.xhtml")
        item.content = (
            "<p>Он по<em>шёл</em> домой. Это <strong><em>сло</em>во</strong>.</p>"
            "<p><em>Два</em> <strong>слова</strong>\nвместе.</p>"
            "<table><tr><th>Начало</th><th>Конец</th></tr>"
            "<tr><td>Один</td><td>Два</td></tr></table>"
            "<dl><dt>Термин</dt><dd>Определение.</dd></dl>"
        )
        book.add_item(item)
        book.spine = [item]
        book.toc = (studio.epub.Link(item.file_name, "Глава", item.id),)
        path = self.directory / "inline.epub"
        studio.epub.write_epub(path, book)

        result = studio.BookExtractor.import_files(
            [path], self.directory / "output", "{num}",
        )

        self.assertIsNone(result[0]["error"])
        saved = self.directory / "output" / result[0]["saved_files"][0]
        self.assertEqual(saved.read_text(encoding="utf-8"), (
            "Он пошёл домой. Это слово.\nДва слова вместе.\n"
            "Начало\nКонец\nОдин\nДва\nТермин\nОпределение."
        ))

    def test_fb2_body_preface_sections_and_tail_remain_in_reading_order(self):
        path = self.directory / "preface.fb2"
        path.write_text('''<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description><title-info><author><first-name>Имя</first-name>
    <last-name>Автора</last-name></author></title-info></description>
  <body>
    <title><p>Название книги</p></title>
    <epigraph><p>Эпиграф пе<emphasis>ред</emphasis> главами.</p></epigraph>
    <section><title><p>Первая глава</p></title><p>Первый текст.</p>
      <section><title><p>Вложенная часть</p></title><p>Вложенный текст.</p></section>
    </section>
    <section><title><p>Вторая глава</p></title><p>Последний текст.</p></section>
    <p>Послесловие.</p>
  </body>
  <body name="notes"><section><p>Текст отдельного тела примечаний.</p></section></body>
</FictionBook>''', encoding="utf-8")

        chapters, author = studio.BookExtractor.extract_file(path)

        self.assertEqual(author, "Имя Автора")
        self.assertEqual([text for _title, text in chapters], [
            "Название книги\nЭпиграф перед главами.",
            "Первая глава\nПервый текст.\nВложенная часть\nВложенный текст.",
            "Вторая глава\nПоследний текст.",
            "Послесловие.",
        ])
        combined, _author = studio.BookExtractor.extract_file(path, single_file=True)
        self.assertEqual(combined, [("Книга", "\n\n".join(text for _title, text in chapters))])

    def test_epub_mixed_text_and_html_blocks_keep_structural_boundaries(self):
        path = self.write_raw_epub(
            "Вступление<section>Первый блок</section>"
            "<section>Он по<em>шёл</em> домой.</section>"
            "<article><header>Заголовок</header>Текст <strong>статьи</strong>."
            "<footer>Подпись</footer></article>"
            "<pre>Третий\nблок</pre>"
            "<figure>Рисунок<figcaption>Подпись к рисунку</figcaption></figure>"
            "<aside>Вставка</aside><main>Главный текст</main>"
            "<nav>Навигация</nav><address>Адрес</address>"
            "<details><summary>Кратко</summary>Подробности</details>"
            "<dl><dt>Термин</dt><dd>Определение</dd></dl>"
            "<table><caption>Таблица</caption><thead><tr><th>Колонка</th></tr></thead>"
            "<tbody><tr><td>Значение</td></tr></tbody></table>"
            "<ol><li>Пункт</li></ol>Заключение"
        )

        chapters, _author = studio.BookExtractor.extract_file(path)

        self.assertEqual(chapters, [("Глава", "\n".join([
            "Вступление", "Первый блок", "Он пошёл домой.", "Заголовок",
            "Текст статьи.", "Подпись", "Третий блок", "Рисунок",
            "Подпись к рисунку", "Вставка", "Главный текст", "Навигация",
            "Адрес", "Кратко", "Подробности", "Термин", "Определение",
            "Таблица", "Колонка", "Значение", "Пункт", "Заключение",
        ]))])

    def test_epub_without_child_elements_keeps_body_text(self):
        path = self.write_raw_epub("Весь текст книги без дочерних элементов.")
        self.assertEqual(studio.BookExtractor.extract_file(path), (
            [("Глава", "Весь текст книги без дочерних элементов.")], "",
        ))

    def test_epub_accepts_raw_bytes_strings_and_legacy_content_getter(self):
        html = "<html><head><title>Служебное</title></head><body>Начало<p>Текст.</p></body></html>"

        class LegacyDocument:
            id = "chapter"
            file_name = "chapter.xhtml"

            def get_type(self):
                return studio.ebooklib.ITEM_DOCUMENT

            def get_content(self):
                return html

        for mode in ("bytes", "str", "str_without_body", "legacy"):
            with self.subTest(mode=mode):
                if mode == "legacy":
                    item = LegacyDocument()
                else:
                    item = studio.epub.EpubHtml(uid="chapter", file_name="chapter.xhtml")
                    item.content = html.encode("utf-8") if mode == "bytes" else html
                    if mode == "str_without_body":
                        item.content = html.replace("<body>", "").replace("</body>", "")
                book = mock.Mock()
                book.toc = (studio.epub.Link(item.file_name, "Глава", item.id),)
                book.spine = [(item.id, "yes")]
                book.get_items.return_value = [item]
                book.get_metadata.return_value = []
                with mock.patch.object(studio.epub, "read_epub", return_value=book):
                    self.assertEqual(studio.BookExtractor.extract_epub("fixture.epub"), (
                        [("Глава", "Начало\nТекст.")], "",
                    ))

    def test_fb2_without_sections_keeps_title_and_body_text(self):
        path = self.directory / "whole.fb2"
        path.write_text(
            '<FictionBook><body><title><p>Книга</p></title>'
            '<p>Простой текст.</p></body></FictionBook>', encoding="utf-8",
        )
        self.assertEqual(studio.BookExtractor.extract_file(path), (
            [("Книга", "Книга\nПростой текст.")], "",
        ))

    def test_fb2_titles_keep_inline_spaces_split_words_and_separate_paragraphs(self):
        path = self.directory / "titles.fb2"
        path.write_text(
            '<FictionBook><body><section><title><p>Глава <emphasis>первая</emphasis>'
            ' и вторая</p><p>Часть <emphasis>большая</emphasis></p></title>'
            '<p>Первый текст.</p></section><section><title><p>По<emphasis>след</emphasis>'
            'няя глава</p></title><p>Последний текст.</p></section></body></FictionBook>',
            encoding="utf-8",
        )

        chapters, _author = studio.BookExtractor.extract_file(path)

        self.assertEqual(chapters, [
            ("Глава первая и вторая Часть большая",
             "Глава первая и вторая\nЧасть большая\nПервый текст."),
            ("Последняя глава", "Последняя глава\nПоследний текст."),
        ])


if __name__ == "__main__":
    unittest.main()
