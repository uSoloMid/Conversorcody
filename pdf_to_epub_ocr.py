#!/usr/bin/env python3
r"""
Convierte a EPUB novelas en PDF cuya capa de texto no tiene espacios entre
palabras (bug de generacion de PDF que deja el renderizado visual correcto
pero el texto extraible pegado, ej. "Aunasi,nopuedoaceptarloshechos.").

En vez de leer la capa de texto rota, renderiza cada pagina como imagen y le
aplica OCR (Tesseract, es-idioma "spa") para recuperar el texto con espacios
reales. Las paginas que son una ilustracion de pagina completa (sin texto,
solo una imagen) se detectan aparte y se incrustan como imagen en el EPUB en
vez de intentar leerles texto.

Requiere Tesseract-OCR instalado (ej. `winget install UB-Mannheim.TesseractOCR`)
y el idioma "spa" disponible (`tesseract --list-langs`).

Uso basico:
    python pdf_to_epub_ocr.py "mi_novela.pdf"

Ajustar deteccion de capitulos o calidad de OCR:
    python pdf_to_epub_ocr.py "mi_novela.pdf" --dpi 250 --chapter-regex "..."
"""

from __future__ import annotations

import argparse
import pickle
import re
import sys
from html import escape
from pathlib import Path

import fitz  # PyMuPDF
import pytesseract
from ebooklib import epub
from PIL import Image

from pdf_to_epub import (
    PAGE_NUMBER_RE,
    detect_boilerplate,
    extract_cover_image,
    pick_pdf_files,
    verify_epub,
)

DEFAULT_CHAPTER_REGEX = r"^(Cap[ií]+tulo\s*(?:Issei\s*\.?\s*)?\d+|Episodio\s*\d+|Interludio\s*\d+|Life[.\s]*-?\d+|Pr[oó]logo|Ep[ií]logo)\b"
DEFAULT_DPI = 200
DEFAULT_LANG = "spa"
ILLUSTRATION_MAX_WORDS = 5  # <5 palabras de texto + tiene imagen => pagina de solo-ilustracion


def find_tesseract() -> str | None:
    """Busca tesseract.exe en ubicaciones tipicas de instalacion en Windows."""
    import shutil

    found = shutil.which("tesseract")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def extract_largest_image_on_page(doc: fitz.Document, page: fitz.Page) -> tuple[bytes, str] | None:
    """Conserva la composicion visible, incluidas mascaras, rotacion y texto."""
    if not page.get_image_info():
        return None
    return page.get_pixmap(dpi=160, colorspace=fitz.csRGB, alpha=False).tobytes('jpeg', jpg_quality=90), 'jpg'


def page_to_pil_image(page: fitz.Page, dpi: int) -> Image.Image:
    pix = page.get_pixmap(dpi=dpi)
    return Image.frombytes("RGB", [pix.width, pix.height], pix.samples)


def is_illustration_page(page: fitz.Page, ignored_xrefs: set[int] | None = None) -> bool:
    text = page.get_text().strip()
    images = page.get_image_info(xrefs=bool(ignored_xrefs))
    if ignored_xrefs and len(text.split()) >= ILLUSTRATION_MAX_WORDS:
        images = [i for i in images if i.get('xref') not in ignored_xrefs]
    coverage = sum((fitz.Rect(i['bbox']) & page.rect).get_area() for i in images) / page.rect.get_area()
    # Las paginas mixtas se conservan completas: no perder dibujos ni leyendas.
    return bool(images) and (len(text.split()) < ILLUSTRATION_MAX_WORDS or coverage > .12)


PageRecord = tuple  # ("img", bytes, ext) | ("text", list[str])


def ocr_cache_path(pdf_path: Path, dpi: int, lang: str) -> Path:
    return pdf_path.with_suffix(f".ocr-cache-{lang}-{dpi}dpi.pkl")


def scan_pages_cached(doc: fitz.Document, pdf_path: Path, dpi: int, lang: str, verbose: bool = True) -> list[PageRecord]:
    """
    El OCR de un libro completo tarda varios minutos, asi que el resultado se
    guarda en un .pkl junto al PDF (invalidado por su fecha de modificacion)
    para poder ajustar la deteccion de capitulos/limpieza sin repetir el OCR.
    """
    cache_file = ocr_cache_path(pdf_path, dpi, lang)
    pdf_mtime = pdf_path.stat().st_mtime
    if cache_file.exists():
        with open(cache_file, "rb") as f:
            cached = pickle.load(f)
        if cached.get("pdf_mtime") == pdf_mtime and cached.get("version") == 3:
            print(f"  Usando OCR en cache: {cache_file.name}")
            return cached["records"]

    records = scan_pages(doc, dpi=dpi, lang=lang, verbose=verbose)
    with open(cache_file, "wb") as f:
        pickle.dump({"pdf_mtime": pdf_mtime, "version": 3, "records": records}, f)
    return records


def scan_pages(doc: fitz.Document, dpi: int, lang: str, verbose: bool = True) -> list[PageRecord]:
    """
    Recorre el documento pagina por pagina: las paginas de solo-ilustracion se
    guardan como imagen, las demas se les aplica OCR para recuperar texto con
    espacios reales.
    """
    records: list[PageRecord] = []
    total = doc.page_count
    for i, page in enumerate(doc):
        if is_illustration_page(page):
            img = extract_largest_image_on_page(doc, page)
            if img is not None:
                records.append(("img", img[0], img[1]))
            else:
                records.append(("text", []))
            if verbose:
                print(f"  [{i + 1}/{total}] ilustracion (sin OCR)")
            continue

        pil_img = page_to_pil_image(page, dpi)
        raw_text = pytesseract.image_to_string(pil_img, lang=lang)
        lines = [line.strip() for line in raw_text.split("\n")]
        lines = [line for line in lines if not PAGE_NUMBER_RE.match(line)]
        records.append(("text", lines))
        if verbose:
            print(f"  [{i + 1}/{total}] OCR ({len(raw_text)} caracteres)")

    return records


Block = tuple  # ("p", str) | ("img", bytes, ext)


def records_to_blocks(records: list[PageRecord], zone: int, threshold: float) -> list[Block]:
    """
    Une todas las paginas de texto en un solo stream, quita encabezados/pies
    repetidos (boilerplate) y agrupa lineas en parrafos, preservando las
    imagenes de pagina completa en su posicion original dentro del flujo.
    """
    text_pages = [lines for kind, *rest in records for lines in [rest[0]] if kind == "text"]
    boilerplate = detect_boilerplate(text_pages, zone=zone, threshold=threshold)
    print(f"  {len(boilerplate)} lineas de encabezado/pie detectadas y eliminadas")

    blocks: list[Block] = []
    current: list[str] = []

    def flush():
        nonlocal current
        if current:
            blocks.append(("p", " ".join(current)))
            current = []

    for record in records:
        if record[0] == "img":
            flush()
            blocks.append(("img", record[1], record[2]))
        else:
            for line in record[1]:
                if line in boilerplate:
                    continue
                if line == "":
                    flush()
                else:
                    current.append(line)
    flush()
    return blocks


# El OCR mete ruido tipico en el texto (ej. "EXamen" en vez de "Examen",
# "habiia" en vez de "habia"). Un corrector con diccionario parecia la
# solucion obvia, pero probando con pyspellchecker (es) resulto no ser
# confiable para este uso: palabras espanolas comunes como "estaba", "dijo"
# o "fue" no estan en su diccionario, y pedirle que corrija "habia" (sin
# tilde) sugiere "hacia" -- una palabra real pero de significado distinto.
# Auto-corregir con eso cambiaria silenciosamente el sentido del texto, asi
# que en vez de eso: (1) se normaliza mecanicamente el unico patron de ruido
# que se puede arreglar sin adivinar nada (mayuscula espuria a mitad de
# palabra), y (2) el resto de palabras raras solo se reportan para revision
# manual, nunca se reemplazan solas.
WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
SPURIOUS_CAP_RE = re.compile(r"^[A-ZÁÉÍÓÚÑ][a-záéíóúñ]*[A-ZÁÉÍÓÚÑ][a-záéíóúñ]+$")
DOUBLE_LETTER_RE = re.compile(r"(.)\1")
ALLOWED_DOUBLES = {"rr", "ll", "cc", "nn"}
VOWELLESS_RUN_RE = re.compile(r"[^aeiouáéíóúAEIOUÁÉÍÓÚ]{5,}")
# Artefacto tipico de OCR en este libro: la tilde de la "i" se lee como una
# letra aparte, dejando "i"+"í" pegadas (ej. "habiia"/"habiía" en vez de
# "habia"/"había"). Solo el par i/í: los pares con otras vocales (ej. "eé")
# dieron muchos falsos positivos porque son ortografia real (preterito de
# verbos en "-ear": golpeé, volteé, etc.).
ACCENT_DUP_RE = re.compile("(?:ií|íi)", re.IGNORECASE)


def fix_spurious_capitalization(word: str) -> str:
    """'EXamen' -> 'Examen': una sola mayuscula de mas a mitad de palabra, el
    resto de letras se deja intacto (no se adivina nada, solo se re-normaliza
    a minuscula la letra que no deberia estar en mayuscula)."""
    if SPURIOUS_CAP_RE.match(word):
        return word[0] + word[1:].lower()
    return word


def normalize_ocr_casing(blocks: list[Block]) -> list[Block]:
    def fix_paragraph(text: str) -> str:
        return WORD_RE.sub(lambda m: fix_spurious_capitalization(m.group(0)), text)

    return [
        ("p", fix_paragraph(block[1])) if block[0] == "p" else block
        for block in blocks
    ]


def apply_manual_fixes(blocks: list[Block], fixes: list[str]) -> list[Block]:
    """
    Aplica reemplazos literales tipo --fix-text "textoMalo=>textoBueno" sobre
    todo el texto. Pensado para las pocas erratas de OCR que el reporte de
    palabras sospechosas detecta pero no se pueden corregir solas con
    seguridad (ej. letra duplicada: "habiia" -> "habia").
    """
    pairs = []
    for fix in fixes:
        if "=>" not in fix:
            print(f"  AVISO: --fix-text ignorado (falta '=>'): {fix!r}", file=sys.stderr)
            continue
        old, new = fix.split("=>", 1)
        pairs.append((old, new))

    def fix_paragraph(text: str) -> str:
        for old, new in pairs:
            text = text.replace(old, new)
        return text

    return [
        ("p", fix_paragraph(block[1])) if block[0] == "p" else block
        for block in blocks
    ]


def find_suspicious_words(blocks: list[Block], max_freq: int = 2, min_len: int = 4) -> list[tuple[str, int]]:
    """
    Reporta palabras candidatas a ruido de OCR sin corregir nada: aparecen
    pocas veces en todo el libro (los nombres propios/terminos ficticios se
    repiten mucho, el ruido de OCR casi nunca) y tienen una forma poco
    espanola (letra doble que no es rr/ll/cc/nn, una vocal duplicada junto a
    su version con tilde, o una racha larga sin vocales).
    """
    freq: dict[str, int] = {}
    for block in blocks:
        if block[0] != "p":
            continue
        for word in WORD_RE.findall(block[1].lower()):
            freq[word] = freq.get(word, 0) + 1

    suspicious = []
    for word, count in freq.items():
        if count > max_freq or len(word) < min_len:
            continue
        has_bad_double = any(
            m.group(0) not in ALLOWED_DOUBLES for m in DOUBLE_LETTER_RE.finditer(word)
        )
        if has_bad_double or VOWELLESS_RUN_RE.search(word) or ACCENT_DUP_RE.search(word):
            suspicious.append((word, count))

    return sorted(suspicious, key=lambda item: (-item[1], item[0]))


def split_chapters_blocks(blocks: list[Block], chapter_regex: str) -> tuple[list[Block], list[tuple[str, list[Block]]]]:
    """Como split_chapters en pdf_to_epub.py, pero opera sobre bloques (parrafo/imagen)."""
    pattern = re.compile(chapter_regex, re.IGNORECASE)

    intro_blocks: list[Block] = []
    chapters: list[tuple[str, list[Block]]] = []
    current_title: str | None = None
    current_blocks: list[Block] = []

    for block in blocks:
        if block[0] == "p" and len(block[1]) <= 200 and pattern.match(block[1]) and not re.search(r'\.{3,}', block[1]):
            if current_title is not None:
                chapters.append((current_title, current_blocks))
            current_title = block[1]
            current_blocks = []
            continue

        if current_title is None:
            intro_blocks.append(block)
        else:
            current_blocks.append(block)

    if current_title is not None:
        chapters.append((current_title, current_blocks))

    # Un indice sin puntos guia puede contener los mismos encabezados que
    # los capitulos reales. Conservarlo como texto inicial, sin capitulos falsos.
    def key(title):
        match = pattern.match(title)
        return re.sub(r'\W+', '', match.group(0)).casefold() if match else title.casefold()

    while chapters:
        title, content = chapters[0]
        words = sum(len(b[1].split()) for b in content if b[0] == 'p')
        if words >= 1000 or not any(key(title) == key(t) for t, _ in chapters[1:]):
            break
        intro_blocks.extend([('p', title), *content])
        chapters.pop(0)

    return intro_blocks, chapters


def render_blocks_html(blocks: list[Block], book: epub.EpubBook, image_prefix: str) -> tuple[str, list[epub.EpubItem]]:
    """Genera el HTML para una lista de bloques y los EpubItem de imagen a registrar."""
    html_parts = []
    items = []
    for idx, block in enumerate(blocks):
        if block[0] == "p":
            html_parts.append(f"<p>{escape(block[1])}</p>")
        else:
            _, img_bytes, ext = block
            file_name = f"images/{image_prefix}_{idx:03d}.{ext}"
            item = epub.EpubItem(
                uid=f"{image_prefix}_{idx:03d}",
                file_name=file_name,
                media_type=f"image/{'jpeg' if ext in ('jpg', 'jpeg') else ext}",
                content=img_bytes,
            )
            items.append(item)
            html_parts.append(f'<div class="illustration"><img src="{file_name}" alt=""/></div>')
    return "\n".join(html_parts), items


def build_epub_mixed(
    intro_blocks: list[Block],
    chapters: list[tuple[str, list[Block]]],
    output_path: Path,
    title: str,
    author: str,
    language: str,
    cover: tuple[bytes, str] | None,
) -> None:
    book = epub.EpubBook()
    book.set_identifier(f"pdf2epub-ocr-{title.lower().replace(' ', '-')}")
    book.set_title(title)
    book.set_language(language)
    book.add_author(author)

    css = epub.EpubItem(
        uid="style",
        file_name="style.css",
        media_type="text/css",
        content=(
            "body { font-family: Georgia, 'Palatino Linotype', 'Book Antiqua', serif; "
            "line-height: 1.6; margin: 0; padding: 1.4em 1.3em; }"
            "h1 { font-size: 1.4em; line-height: 1.3; margin: 0.4em 0 1.6em 0; }"
            "p { margin: 0 0 1.1em 0; text-indent: 1.4em; text-align: justify; "
            "-webkit-hyphens: auto; -ms-hyphens: auto; hyphens: auto; }"
            "h1 + p { text-indent: 0; }"
            "nav, li { text-align: left; hyphens: none; }"
            "nav ol { margin: 0; padding-left: 1.3em; }"
            "nav li { margin: 0.5em 0; line-height: 1.4; text-indent: 0; }"
            "img { width: 100%; height: auto; }"
            ".illustration { margin: 0 0 1.1em 0; text-align: center; }"
        ),
    )
    book.add_item(css)

    spine = []
    toc = []

    if cover is not None:
        cover_bytes, cover_ext = cover
        book.set_cover(f"cover.{cover_ext}", cover_bytes)
        cover_page = book.get_item_with_id("cover")
        cover_page.add_link(href="style.css", rel="stylesheet", type="text/css")
        cover_page.is_linear = True
        spine.append(cover_page)

    if intro_blocks:
        html, img_items = render_blocks_html(intro_blocks, book, "intro")
        intro_chapter = epub.EpubHtml(title="Inicio" if chapters else "Contenido", file_name="intro.xhtml", lang=language)
        intro_chapter.content = f"<h1>{escape(title)}</h1>\n{html}"
        intro_chapter.add_link(href="style.css", rel="stylesheet", type="text/css")
        for item in img_items:
            book.add_item(item)
        book.add_item(intro_chapter)
        spine.append(intro_chapter)
        toc.append(intro_chapter)

    chapter_file_names = [f"chap_{idx:03d}.xhtml" for idx in range(1, len(chapters) + 1)]

    if chapters:
        index_html = "<h1>Índice</h1>\n<ol>\n"
        index_html += "\n".join(
            f'<li><a href="{fn}">{escape(chapter_title)}</a></li>'
            for (chapter_title, _), fn in zip(chapters, chapter_file_names)
        )
        index_html += "\n</ol>"
        index_page = epub.EpubHtml(title="Índice", file_name="indice.xhtml", lang=language)
        index_page.content = index_html
        index_page.add_link(href="style.css", rel="stylesheet", type="text/css")
        book.add_item(index_page)
        spine.append(index_page)
        toc.append(index_page)

    for chap_idx, ((chapter_title, chapter_blocks), file_name) in enumerate(zip(chapters, chapter_file_names), start=1):
        html, img_items = render_blocks_html(chapter_blocks, book, f"ch{chap_idx:03d}")
        chapter = epub.EpubHtml(title=chapter_title, file_name=file_name, lang=language)
        chapter.content = f"<h1>{escape(chapter_title)}</h1>\n{html}"
        chapter.add_link(href="style.css", rel="stylesheet", type="text/css")
        for item in img_items:
            book.add_item(item)
        book.add_item(chapter)
        spine.append(chapter)
        toc.append(chapter)

    book.toc = toc
    book.add_item(epub.EpubNcx())
    nav = epub.EpubNav()
    nav.add_link(href="style.css", rel="stylesheet", type="text/css")
    book.add_item(nav)
    book.spine = spine

    epub.write_epub(str(output_path), book)


def convert_one(pdf_path: Path, args, output_path: Path, title: str) -> None:
    print(f"Leyendo {pdf_path} ...")
    doc = fitz.open(pdf_path)
    print(f"  {doc.page_count} paginas, aplicando OCR (esto puede tardar varios minutos)...")

    records = scan_pages_cached(doc, pdf_path, dpi=args.dpi, lang=args.lang, verbose=not args.quiet)
    blocks = records_to_blocks(records, zone=args.zone, threshold=args.threshold)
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
            # La pagina 1 tambien queda detectada como pagina-ilustracion en
            # scan_pages(), asi que sin este filtro la portada se repetiria
            # como la primera imagen de la seccion de introduccion.
            intro_blocks = [b for b in intro_blocks if not (b[0] == "img" and b[1] == cover[0])]

    doc.close()

    build_epub_mixed(intro_blocks, chapters, output_path, title, args.author, args.language, cover=cover)
    print(f"EPUB generado: {output_path}")

    verify_epub(output_path)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    tess_path = find_tesseract()
    if tess_path:
        pytesseract.pytesseract.tesseract_cmd = tess_path
    else:
        print(
            "ERROR: no se encontro tesseract.exe. Instala Tesseract-OCR "
            "(ej. `winget install UB-Mannheim.TesseractOCR`) e intenta de nuevo.",
            file=sys.stderr,
        )
        sys.exit(1)

    parser = argparse.ArgumentParser(
        description="Convierte a EPUB PDFs cuya capa de texto no tiene espacios, usando OCR."
    )
    parser.add_argument("pdf", type=Path, nargs="*", default=[], help="Ruta de uno o mas PDF (si se omite, se abre un selector)")
    parser.add_argument("-o", "--output", type=Path, default=None, help="Ruta del EPUB de salida (solo con un unico PDF)")
    parser.add_argument("--title", default=None, help="Titulo del libro (solo con un unico PDF)")
    parser.add_argument("--author", default="Desconocido", help="Autor del libro")
    parser.add_argument("--language", default="es", help="Codigo de idioma del libro (default: es)")
    parser.add_argument("--lang", default=DEFAULT_LANG, help="Idioma para Tesseract OCR (default: spa)")
    parser.add_argument("--dpi", type=int, default=DEFAULT_DPI, help=f"Resolucion de renderizado para OCR (default: {DEFAULT_DPI})")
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

    for pdf_path in pdfs:
        if len(pdfs) == 1:
            output_path = args.output or pdf_path.with_suffix(".epub")
            title = args.title or pdf_path.stem
        else:
            output_path = pdf_path.with_suffix(".epub")
            title = pdf_path.stem
        convert_one(pdf_path, args, output_path, title)


if __name__ == "__main__":
    main()
