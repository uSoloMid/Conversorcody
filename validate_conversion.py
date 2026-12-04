"""Pruebas de regresion de conservacion de contenido y EPUB."""
from pathlib import Path
import tempfile
import unittest
import zipfile
from lxml import etree
import fitz
from pdf_to_epub import detect_boilerplate, extract_cover_image
from pdf_to_epub_auto import scan_pages_fast, text_needs_ocr, extract_direct_lines, is_index_text
from pdf_to_epub_ocr import records_to_blocks, build_epub_mixed, split_chapters_blocks, DEFAULT_CHAPTER_REGEX
from convert_library import check_epub


class ConversionTests(unittest.TestCase):
    def test_index_is_preserved_without_duplicate_chapters(self):
        intro, chapters = split_chapters_blocks([('p', 'Life 0.'), ('p', 'Life 1. Inicio'), ('p', 'Life 0.'), ('p', 'historia ' * 1200), ('p', 'Life 1. Inicio'), ('p', 'Otra historia.')], DEFAULT_CHAPTER_REGEX)
        self.assertEqual(len(chapters), 2)
        self.assertEqual(intro, [('p', 'Life 0.'), ('p', 'Life 1. Inicio')])

    def test_heading_stops_before_prose_and_joins_title_lines(self):
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((50, 80), 'Capitulo 2: La Unidad Mas', fontsize=22)
        page.insert_text((50, 106), 'Debil.', fontsize=22)
        page.insert_text((50, 140), 'Calendario Imperial. Este texto es parte de la historia.', fontsize=12)
        lines = extract_direct_lines(page)
        self.assertIn('Capitulo 2: La Unidad Mas Debil.', lines)
        self.assertIn('Calendario Imperial. Este texto es parte de la historia.', lines)
        self.assertTrue(is_index_text('Contenido\nPrologo.\nCapitulo 1: Uno.\nCapitulo 2: Dos.\nEpilogo.'))
        doc.close()

    def test_index_dots_do_not_require_ocr(self):
        self.assertFalse(text_needs_ocr('Contenido LIFE 1. Un capitulo ' + '.' * 180 + ' 28'))
        self.assertTrue(text_needs_ocr(('Estafrasenotieneespaciosentresuspalabras ' * 8)))

    def test_repeated_background_keeps_prose_as_text(self):
        doc = fitz.open()
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
        pix.clear_with(240)
        xref = 0
        for _ in range(3):
            page = doc.new_page()
            xref = page.insert_image(fitz.Rect(20, 20, 500, 700), stream=pix.tobytes('png'), xref=xref)
            page.insert_text((50, 70), 'Texto de una novela sobre un fondo repetido.')
        records = scan_pages_fast(doc, verbose=False)
        self.assertTrue(all(record[0] == 'text' for record in records))
        doc.close()

    def test_short_book_does_not_lose_text(self):
        self.assertEqual(detect_boilerplate([['Texto unico']], 5, .5), set())

    def test_mixed_page_and_paragraphs(self):
        with tempfile.TemporaryDirectory(dir='.') as folder:
            path = Path(folder)
            doc = fitz.open()
            page = doc.new_page()
            page.insert_text((50, 70), 'Primer parrafo con palabras separadas.')
            page.insert_text((50, 150), 'Segundo parrafo de la novela.')
            page = doc.new_page()
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 100, 100), False)
            pix.clear_with(180)
            page.insert_image(fitz.Rect(20, 20, 500, 600), stream=pix.tobytes('png'))
            page.insert_text((50, 700), 'Leyenda que debe conservarse junto a la imagen.')
            pdf = path / 'sample.pdf'
            doc.save(pdf)
            records = scan_pages_fast(doc, verbose=False)
            self.assertEqual(records[1][0], 'img')
            blocks = records_to_blocks(records, 5, .5)
            self.assertEqual(sum(b[0] == 'p' for b in blocks), 2)
            self.assertIsNone(extract_cover_image(pdf))
            output = path / 'sample.epub'
            build_epub_mixed(blocks, [], output, 'Prueba', 'Autor', 'es', None)
            self.assertEqual(check_epub(output)['images'], 1)
            with zipfile.ZipFile(output) as archive:
                self.assertEqual(archive.read('mimetype'), b'application/epub+zip')
                for name in archive.namelist():
                    if name.endswith(('.xhtml', '.opf', '.ncx')):
                        etree.fromstring(archive.read(name))
                images = [n for n in archive.namelist() if n.endswith(('.png', '.jpg'))]
                self.assertEqual(len(images), 1)
            doc.close()


if __name__ == '__main__':
    unittest.main()
