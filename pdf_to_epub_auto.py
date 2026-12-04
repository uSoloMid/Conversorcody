#!/usr/bin/env python3
r"""
Punto de entrada unico para convertir un PDF de novela a EPUB: detecta solo
automaticamente si la capa de texto del PDF viene rota (paginas que se ven
bien pero cuyo texto extraible sale con las palabras pegadas, ver
pdf_to_epub_ocr.py) y usa el metodo que corresponda -- extraccion directa
(rapida, sin dependencias externas) o OCR con Tesseract (lento, solo cuando
hace falta). En ambos casos las paginas que son una ilustracion de pagina
completa se detectan aparte y se incrustan como imagen en el EPUB.

Uso basico (si se omite el PDF, se abre un selector de archivos):
    python pdf_to_epub_auto.py "mi_novela.pdf"

El resto de las opciones (--fix-text, --chapter-regex, --dpi, etc.) son las
mismas que en pdf_to_epub_ocr.py.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

import fitz  # PyMuPDF

from pdf_to_epub import PAGE_NUMBER_RE, PUA_RE, extract_cover_image, pick_pdf_files, verify_epub
from pdf_to_epub_ocr import (
    DEFAULT_CHAPTER_REGEX,
    DEFAULT_DPI,
    DEFAULT_LANG,
    PageRecord,
    apply_manual_fixes,
    build_epub_mixed,
    extract_largest_image_on_page,
    find_suspicious_words,
    find_tesseract,
    is_illustration_page,
    normalize_ocr_casing,
    records_to_blocks,
    scan_pages_cached,
    split_chapters_blocks,
)

# Un PDF con capa de texto sana tiene "palabras" de ~4-8 caracteres (prosa
# normal). Cuando el texto viene pegado, PyMuPDF no encuentra espacios y cada
# "palabra" que devuelve get_text("words") es en realidad una frase entera
# sin cortes (30-100+ caracteres). El umbral queda con margen amplio de
# sobra entre ambos casos.
BROKEN_TEXT_AVG_WORD_LEN = 15.0


def text_needs_ocr(text: str) -> bool:
    words = [word for word in text.split() if any(c.isalpha() for c in word)]
    return '\ufffd' in text or (len(words) >= 5 and sum(sum(c.isalpha() for c in w) for w in words) / len(words) > BROKEN_TEXT_AVG_WORD_LEN)


def find_background_images(doc: fitz.Document) -> set[int]:
    counts = Counter()
    for page in doc:
        counts.update({i['xref'] for i in page.get_image_info(xrefs=True) if i.get('xref')})
    return {xref for xref, count in counts.items() if count >= 3 and count / max(1, doc.page_count) > .5}


def is_index_text(text: str) -> bool:
    marker = re.search(r'^\s*(?:[íi]ndice|(?:tabla de )?contenidos?)\s*$', text, re.I | re.M)
    headings = re.findall(DEFAULT_CHAPTER_REGEX, text, re.I | re.M)
    return bool(marker and (re.search(r'\.{3,}', text) or len(headings) >= 3))


def extract_direct_lines(page: fitz.Page, chapter_regex: str = DEFAULT_CHAPTER_REGEX) -> list[str]:
    rows = []
    sizes = Counter()
    for block in page.get_text('dict', sort=True, flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)['blocks']:
        if block['type'] != 0:
            continue
        for line in block['lines']:
            spans = [s for s in line['spans'] if s['text'].strip()]
            if not spans:
                continue
            main = max(spans, key=lambda s: len(s['text']))
            text = PUA_RE.sub('', ''.join(s['text'] for s in line['spans'])).strip()
            rows.append((text, main['size'], main['font'], line['bbox'], False))
            sizes[round(main['size'], 1)] += len(text)
        if rows:
            rows[-1] = (*rows[-1][:4], True)
    body_size = sizes.most_common(1)[0][0] if sizes else 12
    lines = []
    i = 0
    while i < len(rows):
        text, size, font, bbox, end = rows[i]
        if re.match(chapter_regex, text, re.I) and len(text) <= 200:
            title = text
            while i + 1 < len(rows) and size > body_size * 1.15:
                next_text, next_size, next_font, next_bbox, next_end = rows[i + 1]
                if abs(next_size - size) > .5 or next_font != font or next_bbox[1] - bbox[3] > size or re.match(chapter_regex, next_text, re.I) or len(title + next_text) > 200:
                    break
                title += ' ' + next_text
                bbox, end = next_bbox, next_end
                i += 1
            lines.extend(['', title, ''])
        else:
            lines.append(text)
            if end:
                lines.append('')
        i += 1
    return lines


def detect_broken_text_layer(doc: fitz.Document, sample_pages: int = 8) -> bool:
    """Revisa unas pocas paginas con texto real y estima si el PDF tiene el
    bug de palabras pegadas (ver pdf_to_epub_ocr.py)."""
    averages = []
    checked = 0
    for page in doc:
        if checked >= sample_pages:
            break
        words = page.get_text("words")
        if len(words) < 5:
            continue
        checked += 1
        lexical = [w[4] for w in words if any(c.isalpha() for c in w[4])]
        if lexical:
            averages.append(sum(sum(c.isalpha() for c in w) for w in lexical) / len(lexical))
    if not averages:
        return False
    return (sum(averages) / len(averages)) > BROKEN_TEXT_AVG_WORD_LEN


def scan_pages_fast(doc: fitz.Document, verbose: bool = True, dpi: int = DEFAULT_DPI, lang: str = DEFAULT_LANG, chapter_regex: str = DEFAULT_CHAPTER_REGEX) -> list[PageRecord]:
    """Extraccion directa de texto (sin OCR), para PDFs con capa de texto sana."""
    records: list[PageRecord] = []
    total = doc.page_count
    # Un fondo repetido no convierte todas las paginas de prosa en ilustraciones.
    backgrounds = find_background_images(doc)
    for i, page in enumerate(doc):
        fitz.TOOLS.mupdf_warnings(reset=True)
        if is_illustration_page(page, backgrounds):
            img = extract_largest_image_on_page(doc, page)
            records.append(("img", img[0], img[1]) if img is not None else ("text", []))
            if verbose:
                print(f"  [{i + 1}/{total}] ilustracion")
            continue

        text = page.get_text()
        warnings = fitz.TOOLS.mupdf_warnings(reset=True)
        if 'syntax error' in warnings or 'zlib error' in warnings:
            # Si la capa PDF esta mal formada, conservar lo que se ve en vez
            # de publicar solo el texto que el parser alcanzo a recuperar.
            pix = page.get_pixmap(dpi=160, colorspace=fitz.csRGB, alpha=False)
            records.append(('img', pix.tobytes('jpeg', jpg_quality=90), 'jpg'))
            print(f'  AVISO: pagina {i + 1} con errores internos del PDF; conservada como imagen. Revisar el original.')
            continue
        if is_index_text(text):
            records.append(('text', ['Contenido: ' + ' '.join(text.split()), '']))
            continue
        if text_needs_ocr(text):
            tess_path = find_tesseract()
            if not tess_path:
                raise RuntimeError(f'La pagina {i + 1} necesita OCR. Instala Tesseract con el idioma spa.')
            import pytesseract
            from pdf_to_epub_ocr import page_to_pil_image
            pytesseract.pytesseract.tesseract_cmd = tess_path
            text = pytesseract.image_to_string(page_to_pil_image(page, dpi), lang=lang)
            lines = [line.strip() for line in text.split('\n')]
        else:
            # Los bloques del PDF aportan separadores que get_text() omite.
            lines = extract_direct_lines(page, chapter_regex)
        lines = [line for line in lines if not PAGE_NUMBER_RE.match(line)]
        records.append(("text", lines))
        if verbose:
            print(f"  [{i + 1}/{total}] texto directo")

    return records


def convert_one(pdf_path: Path, args, output_path: Path, title: str) -> None:
    print(f"Leyendo {pdf_path} ...")
    doc = fitz.open(pdf_path)
    print(f"  {doc.page_count} paginas")

    broken = detect_broken_text_layer(doc)
    if broken:
        print("  Capa de texto: ROTA (palabras pegadas) -> usando OCR con Tesseract")
        tess_path = find_tesseract()
        if not tess_path:
            print(
                "ERROR: este PDF necesita OCR pero no se encontro tesseract.exe. "
                "Instala Tesseract-OCR (ej. `winget install UB-Mannheim.TesseractOCR`) e intenta de nuevo.",
                file=sys.stderr,
            )
            sys.exit(1)
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = tess_path
        records = scan_pages_cached(doc, pdf_path, dpi=args.dpi, lang=args.lang, verbose=not args.quiet)
    else:
        print("  Capa de texto: sana -> extraccion directa (sin OCR)")
        records = scan_pages_fast(doc, verbose=not args.quiet, dpi=args.dpi, lang=args.lang, chapter_regex=args.chapter_regex)

    blocks = records_to_blocks(records, zone=args.zone, threshold=args.threshold)
    if broken:
        blocks = normalize_ocr_casing(blocks)
    if args.fix_text:
        blocks = apply_manual_fixes(blocks, args.fix_text)

    suspicious = find_suspicious_words(blocks)
    if suspicious:
        print(f"  {len(suspicious)} palabra(s) sospechosa(s) de ruido OCR (revisar manualmente):")
        for word, count in suspicious[:30]:
            print(f"    - {word!r} (x{count})")

    intro_blocks, chapters = split_chapters_blocks(blocks, args.chapter_regex)

    print(f"  {len(chapters)} capitulos detectados")
    if not chapters:
        print("  AVISO: no se detecto ningun capitulo con el regex actual.", file=sys.stderr)

    cover = None
    if not args.no_cover:
        cover = extract_cover_image(pdf_path)
        print("  Portada extraida de la pagina 1" if cover else "  No se encontro imagen de portada en la pagina 1")
        if cover is not None:
            intro_blocks = [b for b in intro_blocks if not (b[0] == "img" and b[1] == cover[0])]

    doc.close()

    build_epub_mixed(intro_blocks, chapters, output_path, title, args.author, args.language, cover=cover)
    print(f"EPUB generado: {output_path}")

    verify_epub(output_path)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Convierte PDF a EPUB detectando automaticamente si hace falta OCR."
    )
    parser.add_argument("pdf", type=Path, nargs="*", default=[], help="Ruta de uno o mas PDF (si se omite, se abre un selector)")
    parser.add_argument("-o", "--output", type=Path, default=None, help="Ruta del EPUB de salida (solo con un unico PDF)")
    parser.add_argument("--title", default=None, help="Titulo del libro (solo con un unico PDF)")
    parser.add_argument("--author", default="Desconocido", help="Autor del libro")
    parser.add_argument("--language", default="es", help="Codigo de idioma del libro (default: es)")
    parser.add_argument("--lang", default=DEFAULT_LANG, help="Idioma para Tesseract OCR si hace falta (default: spa)")
    parser.add_argument("--dpi", type=int, default=DEFAULT_DPI, help=f"Resolucion de renderizado si hace falta OCR (default: {DEFAULT_DPI})")
    parser.add_argument("--chapter-regex", default=DEFAULT_CHAPTER_REGEX, help="Regex que detecta el inicio de un capitulo")
    parser.add_argument("--zone", type=int, default=5, help="Lineas de inicio/fin de pagina a revisar por boilerplate (default: 5)")
    parser.add_argument("--threshold", type=float, default=0.5, help="Fraccion de paginas en que una linea debe repetirse para ser boilerplate (default: 0.5)")
    parser.add_argument("--no-cover", action="store_true", help="No extraer/usar la imagen de la pagina 1 como portada")
    parser.add_argument(
        "--fix-text",
        action="append",
        default=[],
        metavar="VIEJO=>NUEVO",
        help="Reemplazo literal para una errata puntual de OCR (repetible). Ej: --fix-text \"habiia=>habia\"",
    )
    parser.add_argument("--quiet", action="store_true", help="No mostrar progreso pagina por pagina")
    args = parser.parse_args()

    pdfs = args.pdf or pick_pdf_files()
    if not pdfs:
        print("No se selecciono ningun archivo.", file=sys.stderr)
        sys.exit(1)

    missing = [p for p in pdfs if not p.exists()]
    if missing:
        for p in missing:
            print(f"No se encontro el archivo: {p}", file=sys.stderr)
        sys.exit(1)

    if len(pdfs) > 1 and (args.output or args.title):
        print("AVISO: --output/--title se ignoran con varios PDFs a la vez.", file=sys.stderr)

    failed = []
    for pdf_path in pdfs:
        if len(pdfs) == 1:
            output_path = args.output or pdf_path.with_suffix(".epub")
            title = args.title or pdf_path.stem
        else:
            output_path = pdf_path.with_suffix(".epub")
            title = pdf_path.stem
        try:
            convert_one(pdf_path, args, output_path, title)
        except Exception as exc:
            print(f'ERROR: {pdf_path.name}: {exc}', file=sys.stderr)
            failed.append(pdf_path)
    if failed:
        print(f'{len(failed)} conversion(es) fallidas.', file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    if getattr(sys, "frozen", False):
        # Ejecutado como .exe con doble clic: dejar la ventana abierta al final
        # para que se pueda leer el resultado o el error.
        try:
            main()
        except SystemExit:
            pass
        except Exception:
            import traceback
            traceback.print_exc()
        input("\nPresiona Enter para cerrar...")
    else:
        main()
