#!/usr/bin/env python3
r"""
Convierte novelas en PDF a EPUB, eliminando encabezados/pies de pagina
repetidos y detectando capitulos automaticamente.

Uso basico:
    python pdf_to_epub.py "mi_novela.pdf"

Sin argumentos, se abre un modal para elegir el PDF:
    python pdf_to_epub.py

Uso con opciones:
    python pdf_to_epub.py "mi_novela.pdf" -o salida.epub \
        --title "Mi Novela" --author "Autor X" \
        --chapter-regex "^Cap[ií]tulo\s+\d+"
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from html import escape
from pathlib import Path

import fitz  # PyMuPDF
from ebooklib import epub

DEFAULT_CHAPTER_REGEX = r"^Cap[ií]tulo\s+\d+(?:[-.]\d+)?\s*[-–—]?\s*"
INDEX_MARKERS = {"indice", "índice", "tabla de contenidos", "contenido", "contenidos"}


def pick_pdf_files() -> list[Path]:
    """Abre un modal nativo para elegir uno o varios PDFs. Devuelve [] si se cancela."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    selected = filedialog.askopenfilenames(
        title="Selecciona una o varias novelas en PDF",
        filetypes=[("Archivos PDF", "*.pdf"), ("Todos los archivos", "*.*")],
    )
    root.destroy()
    return [Path(p) for p in selected]


def extract_cover_image(pdf_path: Path) -> tuple[bytes, str] | None:
    """
    Extrae la imagen mas grande de la primera pagina del PDF, asumiendo que
    es la portada (y no un logo/membrete pequeno repetido en cada pagina).
    Devuelve (bytes, extension) o None si la pagina no tiene imagenes.
    """
    doc = fitz.open(pdf_path)
    try:
        if doc.page_count == 0:
            return None
        page = doc[0]
        images = page.get_images(full=True)
        if not images:
            return None

        best = None
        for img in images:
            xref = img[0]
            info = doc.extract_image(xref)
            area = info["width"] * info["height"]
            if best is None or area > best[0]:
                best = (area, info["image"], info["ext"])

        if best is None:
            return None
        return best[1], best[2]
    finally:
        doc.close()


PUA_RE = re.compile(
    "[" "-" "\U000F0000-\U000FFFFD" "\U00100000-\U0010FFFD" "]"
)
PAGE_NUMBER_RE = re.compile(
    r"^(p[aá]gina|page|pg\.?)\s*\d+\.?$|^-?\s*\d+\s*-?$", re.IGNORECASE
)


def extract_pages(pdf_path: Path) -> list[list[str]]:
    """Devuelve una lista de paginas, cada una como lista de lineas (sin vacias al extremo)."""
    doc = fitz.open(pdf_path)
    pages = []
    for page in doc:
        text = page.get_text()
        text = PUA_RE.sub("", text)
        lines = [line.strip() for line in text.split("\n")]
        lines = [line for line in lines if not PAGE_NUMBER_RE.match(line)]
        pages.append(lines)
    doc.close()
    return pages


def detect_boilerplate(pages: list[list[str]], zone: int, threshold: float) -> set[str]:
    """
    Detecta lineas que se repiten en la zona superior/inferior de la mayoria
    de las paginas (encabezados y pies de pagina).
    """
    counter = Counter()
    for lines in pages:
        non_empty = [l for l in lines if l]
        zone_lines = set(non_empty[:zone]) | set(non_empty[-zone:])
        for line in zone_lines:
            counter[line] += 1

    total = len(pages)
    boilerplate = {
        line for line, count in counter.items()
        if count / total >= threshold and len(line) > 2
    }
    return boilerplate


def clean_and_join(pages: list[list[str]], boilerplate: set[str]) -> list[str]:
    """
    Quita las lineas repetidas (boilerplate) y devuelve un stream continuo de
    lineas para todo el documento, preservando lineas vacias como separadores
    de parrafo.
    """
    stream = []
    for lines in pages:
        for line in lines:
            if line in boilerplate:
                continue
            stream.append(line)
    return stream


def lines_to_paragraphs(lines: list[str]) -> list[str]:
    """Agrupa lineas consecutivas no vacias en parrafos, usando lineas vacias como separador."""
    paragraphs = []
    current: list[str] = []
    for line in lines:
        if line == "":
            if current:
                paragraphs.append(" ".join(current))
                current = []
        else:
            current.append(line)
    if current:
        paragraphs.append(" ".join(current))
    return paragraphs


def split_chapters(lines: list[str], chapter_regex: str):
    """
    Divide el stream de lineas en (intro_lines, [(titulo, [lineas_parrafo]), ...])
    usando chapter_regex para detectar el inicio de cada capitulo.
    """
    pattern = re.compile(chapter_regex, re.IGNORECASE)

    intro_lines: list[str] = []
    chapters: list[tuple[str, list[str]]] = []
    current_title = None
    current_lines: list[str] = []
    skipping_index = False

    for line in lines:
        stripped = line.strip().lower()

        if pattern.match(line):
            if current_title is not None:
                chapters.append((current_title, current_lines))
            current_title = line.strip()
            current_lines = []
            skipping_index = False
            continue

        if current_title is None:
            # Todavia en portada / frontmatter.
            if stripped in INDEX_MARKERS:
                skipping_index = True
                continue
            if skipping_index:
                # Las lineas del indice suelen listar capitulos; se descartan
                # hasta encontrar el primer capitulo real (arriba) o una linea
                # vacia larga que marque el fin del bloque.
                continue
            intro_lines.append(line)
        else:
            current_lines.append(line)

    if current_title is not None:
        chapters.append((current_title, current_lines))

    return intro_lines, chapters


def strip_stub_chapters(chapters: list[tuple[str, list[str]]], min_words: int) -> list[tuple[str, list[str]]]:
    """
    Elimina "capitulos" fantasma generados por listas de indice.

    Ocurre cuando la pagina de indice/tabla de contenidos del PDF lista los
    capitulos con el mismo formato que los encabezados reales (ej. "Capitulo
    5: Titulo"), asi que cada linea del indice se detecta como el inicio de
    un capitulo real, pero sin contenido detras (el siguiente "capitulo"
    empieza de inmediato). Se descarta cualquier racha inicial de capitulos
    por debajo de min_words: un capitulo real de una novela nunca tiene tan
    pocas palabras, una entrada de indice si.
    """
    real_start = len(chapters)
    for i, (_, lines) in enumerate(chapters):
        word_count = sum(len(line.split()) for line in lines)
        if word_count >= min_words:
            real_start = i
            break
    return chapters[real_start:]


def build_epub(
    intro_lines: list[str],
    chapters: list[tuple[str, list[str]]],
    output_path: Path,
    title: str,
    author: str,
    language: str,
    cover: tuple[bytes, str] | None = None,
):
    book = epub.EpubBook()
    book.set_identifier(f"pdf2epub-{title.lower().replace(' ', '-')}")
    book.set_title(title)
    book.set_language(language)
    book.add_author(author)

    css = epub.EpubItem(
        uid="style",
        file_name="style.css",
        media_type="text/css",
        content=(
            "body {"
            "  font-family: Georgia, 'Palatino Linotype', 'Book Antiqua', serif;"
            "  line-height: 1.6;"
            "  margin: 0;"
            "  padding: 1.4em 1.3em;"
            "}"
            "h1 {"
            "  font-size: 1.4em;"
            "  line-height: 1.3;"
            "  margin: 0.4em 0 1.6em 0;"
            "}"
            "p {"
            "  margin: 0 0 1.1em 0;"
            "  text-indent: 1.4em;"
            "  text-align: justify;"
            "  -webkit-hyphens: auto;"
            "  -ms-hyphens: auto;"
            "  hyphens: auto;"
            "}"
            "h1 + p { text-indent: 0; }"
            "nav, li { text-align: left; hyphens: none; }"
            "nav ol { margin: 0; padding-left: 1.3em; }"
            "nav li { margin: 0.5em 0; line-height: 1.4; text-indent: 0; }"
            "img { width: 100%; height: auto; }"
        ),
    )
    book.add_item(css)

    # "nav" no va en el spine: el documento de navegacion se referencia via
    # manifest (properties="nav"), no necesita estar en el orden de lectura
    # lineal. Si se agrega marcado linear="no", epubcheck exige que algo lo
    # enlace explicitamente (OPF-096) — mas simple omitirlo del spine.
    spine = []
    toc = []

    if cover is not None:
        cover_bytes, cover_ext = cover
        book.set_cover(f"cover.{cover_ext}", cover_bytes)
        cover_page = book.get_item_with_id("cover")
        cover_page.add_link(href="style.css", rel="stylesheet", type="text/css")
        cover_page.is_linear = True
        spine.append(cover_page)

    intro_paragraphs = lines_to_paragraphs(intro_lines)
    if intro_paragraphs:
        intro_html = f"<h1>{escape(title)}</h1>\n"
        intro_html += "\n".join(f"<p>{escape(p)}</p>" for p in intro_paragraphs)
        intro_chapter = epub.EpubHtml(title="Sinopsis", file_name="intro.xhtml", lang=language)
        intro_chapter.content = intro_html
        intro_chapter.add_link(href="style.css", rel="stylesheet", type="text/css")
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

    for (chapter_title, chapter_lines), file_name in zip(chapters, chapter_file_names):
        paragraphs = lines_to_paragraphs(chapter_lines)
        html = f"<h1>{escape(chapter_title)}</h1>\n"
        html += "\n".join(f"<p>{escape(p)}</p>" for p in paragraphs)

        chapter = epub.EpubHtml(title=chapter_title, file_name=file_name, lang=language)
        chapter.content = html
        chapter.add_link(href="style.css", rel="stylesheet", type="text/css")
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


TAG_RE = re.compile(r"<[^>]+>")


def verify_epub(epub_path: Path) -> None:
    """
    Lee un EPUB ya generado e imprime un resumen por capitulo (titulo +
    numero de palabras) junto con avisos si algo luce mal:
    - capitulos sospechosamente cortos (posible corte mal hecho)
    - "Sinopsis" sospechosamente larga (posible boilerplate/indice sin limpiar)
    - muy pocos capitulos en total (el regex no encontro casi nada)
    """
    import ebooklib
    from ebooklib import epub as epub_reader

    non_chapter_files = {"nav.xhtml", "cover.xhtml", "indice.xhtml"}
    book = epub_reader.read_epub(str(epub_path))
    items = [
        item for item in book.get_items_of_type(ebooklib.ITEM_DOCUMENT)
        if item.file_name not in non_chapter_files
    ]

    print(f"\nVerificacion de {epub_path.name}:")
    print(f"  Titulo: {book.get_metadata('DC', 'title')[0][0]}")
    print(f"  {len(items)} secciones\n")

    warnings = []
    for item in items:
        text = TAG_RE.sub(" ", item.get_content().decode("utf-8"))
        words = len(text.split())
        title_match = re.search(r"<h1[^>]*>(.*?)</h1>", item.get_content().decode("utf-8"))
        display_title = title_match.group(1) if title_match else item.file_name
        display_title = display_title[:70]

        flag = ""
        if item.file_name == "intro.xhtml" and words > 400:
            flag = "  <- revisa: la sinopsis parece muy larga (¿quedo texto de indice?)"
            warnings.append(item.file_name)
        elif item.file_name != "intro.xhtml" and words < 30:
            flag = "  <- revisa: capitulo muy corto (¿el corte de capitulo fallo?)"
            warnings.append(item.file_name)

        print(f"  {item.file_name:16s} {words:6d} palabras  {display_title}{flag}")

    if len(items) <= 2:
        warnings.append("total_chapters")
        print("\n  AVISO: se detectaron muy pocos capitulos. Prueba con --chapter-regex distinto.")

    if warnings:
        print(f"\n  {len(warnings)} aviso(s) arriba, marcados con '<-'. Abre esas secciones para confirmar.")
    else:
        print("\n  Sin avisos. Igual conviene abrirlo una vez en un lector de EPUB para confirmar a ojo.")


def convert_one(pdf_path: Path, args, output_path: Path, title: str) -> None:
    """Convierte un solo PDF a EPUB usando las opciones ya resueltas en args."""
    print(f"Leyendo {pdf_path} ...")
    pages = extract_pages(pdf_path)
    print(f"  {len(pages)} paginas extraidas")

    boilerplate = detect_boilerplate(pages, zone=args.zone, threshold=args.threshold)
    print(f"  {len(boilerplate)} lineas de encabezado/pie detectadas y eliminadas")
    if args.dump_boilerplate:
        for line in sorted(boilerplate):
            print(f"    - {line!r}")

    stream = clean_and_join(pages, boilerplate)
    intro_lines, chapters = split_chapters(stream, args.chapter_regex)

    raw_chapter_count = len(chapters)
    chapters = strip_stub_chapters(chapters, args.min_chapter_words)
    stubs_dropped = raw_chapter_count - len(chapters)

    print(f"  {len(chapters)} capitulos detectados")
    if stubs_dropped:
        print(f"  {stubs_dropped} entradas de indice descartadas (parecian capitulos pero sin contenido real)")
    if not chapters:
        print("  AVISO: no se detecto ningun capitulo con el regex actual.", file=sys.stderr)
        print("  Prueba con --chapter-regex o revisa --dump-boilerplate.", file=sys.stderr)

    cover = None
    if not args.no_cover:
        cover = extract_cover_image(pdf_path)
        print("  Portada extraida de la pagina 1" if cover else "  No se encontro imagen de portada en la pagina 1")

    build_epub(intro_lines, chapters, output_path, title, args.author, args.language, cover=cover)
    print(f"EPUB generado: {output_path}")

    verify_epub(output_path)


def main():
    # La consola de Windows suele usar cp1252, que no soporta muchos
    # caracteres presentes en PDFs con fuentes rotas (bullets, CJK, etc.).
    # Sin esto, imprimir esos caracteres tira UnicodeEncodeError.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Convierte novelas PDF a EPUB limpiando encabezados/pies de pagina.")
    parser.add_argument("pdf", type=Path, nargs="*", default=[], help="Ruta de uno o mas PDF de entrada (si se omite, se abre un selector de archivos)")
    parser.add_argument("-o", "--output", type=Path, default=None, help="Ruta del EPUB de salida (solo valido con un unico PDF; por defecto: mismo nombre .epub)")
    parser.add_argument("--title", default=None, help="Titulo del libro (solo valido con un unico PDF; por defecto: nombre del archivo)")
    parser.add_argument("--author", default="Desconocido", help="Autor del libro")
    parser.add_argument("--language", default="es", help="Codigo de idioma (default: es)")
    parser.add_argument("--chapter-regex", default=DEFAULT_CHAPTER_REGEX, help="Regex que detecta el inicio de un capitulo")
    parser.add_argument("--zone", type=int, default=5, help="Cuantas lineas del inicio/fin de cada pagina revisar en busca de boilerplate (default: 5)")
    parser.add_argument("--threshold", type=float, default=0.5, help="Fraccion de paginas en que una linea debe repetirse para considerarse boilerplate (default: 0.5)")
    parser.add_argument("--dump-boilerplate", action="store_true", help="Muestra las lineas detectadas como encabezado/pie antes de convertir")
    parser.add_argument("--min-chapter-words", type=int, default=20, help="Palabras minimas para que un capitulo detectado se considere real y no una entrada de indice (default: 20)")
    parser.add_argument("--no-cover", action="store_true", help="No extraer/usar la imagen de la pagina 1 como portada")
    parser.add_argument("--verify", type=Path, default=None, metavar="EPUB", help="No convierte nada: solo revisa un .epub ya generado")

    args = parser.parse_args()

    if args.verify is not None:
        if not args.verify.exists():
            print(f"No se encontro el archivo: {args.verify}", file=sys.stderr)
            sys.exit(1)
        verify_epub(args.verify)
        return

    pdfs = args.pdf
    if not pdfs:
        pdfs = pick_pdf_files()
        if not pdfs:
            print("No se selecciono ningun archivo. Cancelado.", file=sys.stderr)
            sys.exit(1)

    missing = [p for p in pdfs if not p.exists()]
    if missing:
        for p in missing:
            print(f"No se encontro el archivo: {p}", file=sys.stderr)
        sys.exit(1)

    if len(pdfs) > 1 and (args.output or args.title):
        print("AVISO: --output/--title se ignoran cuando se convierten varios PDFs a la vez (cada uno usa su propio nombre).", file=sys.stderr)

    failed = []
    for i, pdf_path in enumerate(pdfs, start=1):
        if len(pdfs) > 1:
            print(f"\n=== [{i}/{len(pdfs)}] {pdf_path.name} ===")
            output_path = pdf_path.with_suffix(".epub")
            title = pdf_path.stem
        else:
            output_path = args.output or pdf_path.with_suffix(".epub")
            title = args.title or pdf_path.stem

        try:
            convert_one(pdf_path, args, output_path, title)
        except Exception as exc:
            print(f"  ERROR convirtiendo {pdf_path.name}: {exc}", file=sys.stderr)
            failed.append(pdf_path.name)

    if len(pdfs) > 1:
        ok = len(pdfs) - len(failed)
        print(f"\n{ok}/{len(pdfs)} libros convertidos correctamente.")
        if failed:
            print("Fallaron: " + ", ".join(failed), file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    finally:
        # Al correr como .exe empaquetado (doble clic), la consola se cierra
        # sola al terminar si no se pausa aqui.
        if getattr(sys, "frozen", False):
            input("\nPresiona Enter para salir...")
