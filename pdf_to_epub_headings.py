#!/usr/bin/env python3
r"""
Convierte PDFs de no-ficcion (ensayos, libros de negocios/autoayuda, etc.)
a EPUB, detectando capitulos por TAMANO DE FUENTE en vez de por texto.

Por que un script aparte: pdf_to_epub.py detecta capitulos con un regex
sobre el texto (ej. "Capitulo N"), lo cual funciona bien en novelas pero
falla en libros de no-ficcion que usan listas numeradas dentro del cuerpo
del texto ("1. Senal, 2. Anhelo, 3. Respuesta...") -- esas listas chocan
con el patron de capitulo y generan capitulos falsos. Los titulos reales
casi siempre se imprimen en una fuente notablemente mas grande que el
cuerpo del texto, asi que ese es un indicador mucho mas confiable aqui.

Uso basico:
    python pdf_to_epub_headings.py "mi_libro.pdf"

Ajustar sensibilidad si detecta de mas o de menos:
    python pdf_to_epub_headings.py "mi_libro.pdf" --size-ratio 1.2 --dump-sizes
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

import fitz  # PyMuPDF

from pdf_to_epub import (
    PAGE_NUMBER_RE,
    PUA_RE,
    build_epub,
    detect_boilerplate,
    extract_cover_image,
    pick_pdf_files,
    strip_stub_chapters,
    verify_epub,
)

DEFAULT_SIZE_RATIO = 1.3  # un titulo debe ser al menos 1.3x el tamano del cuerpo


def extract_lines_with_sizes(pdf_path: Path) -> list[list[tuple[str, float]]]:
    """Como extract_pages pero devuelve (texto, tamano_de_fuente) por linea."""
    doc = fitz.open(pdf_path)
    pages = []
    for page in doc:
        d = page.get_text("dict")
        lines: list[tuple[str, float]] = []
        for block in d["blocks"]:
            for line in block.get("lines", []):
                spans = [s for s in line.get("spans", []) if s["text"].strip()]
                if not spans:
                    continue
                text = "".join(s["text"] for s in spans)
                text = PUA_RE.sub("", text).strip()
                if not text or PAGE_NUMBER_RE.match(text):
                    continue
                # tamano maximo de la linea: una letra capital grande al
                # inicio de un titulo no debe hacer que el resto (mas corto
                # que el cuerpo del titulo pero igual mas grande que el
                # cuerpo del texto) quede opacado por el conteo de caracteres
                size = max(s["size"] for s in spans)
                lines.append((text, size))
        pages.append(lines)
    doc.close()
    return pages


def detect_body_size(pages: list[list[tuple[str, float]]]) -> float:
    """Tamano de fuente mas comun (ponderado por caracteres) = texto normal del libro."""
    counter: Counter[float] = Counter()
    for lines in pages:
        for text, size in lines:
            counter[round(size, 1)] += len(text)
    if not counter:
        return 12.0
    return counter.most_common(1)[0][0]


def split_chapters_by_size(
    pages: list[list[tuple[str, float]]],
    boilerplate: set[str],
    body_size: float,
    size_ratio: float,
) -> tuple[list[str], list[tuple[str, list[str]]]]:
    threshold = body_size * size_ratio

    intro_lines: list[str] = []
    chapters: list[tuple[str, list[str]]] = []
    started = False

    # Se arma con un solo paso: cuando aparece una linea de titulo, se junta
    # con las lineas de titulo subsiguientes hasta la primera linea de
    # cuerpo normal, que marca el inicio del contenido de ese capitulo.
    pending_title: list[str] = []
    content: list[str] = []
    title_open = False

    for lines in pages:
        for text, size in lines:
            if text in boilerplate:
                continue
            is_heading = size >= threshold
            if is_heading:
                if title_open:
                    pending_title.append(text)
                else:
                    if started:
                        chapters.append((" ".join(pending_title), content))
                    else:
                        intro_lines.extend(content)
                    pending_title = [text]
                    content = []
                    title_open = True
                    started = True
            else:
                title_open = False
                content.append(text)
                content.append("")  # separador de parrafo simple entre lineas de PDF

    if started:
        chapters.append((" ".join(pending_title), content))
    else:
        intro_lines.extend(content)

    return intro_lines, chapters


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Convierte PDFs de no-ficcion a EPUB detectando capitulos por tamano de fuente.")
    parser.add_argument("pdf", type=Path, nargs="*", default=[], help="Ruta de uno o mas PDF (si se omite, se abre un selector)")
    parser.add_argument("-o", "--output", type=Path, default=None, help="Ruta del EPUB de salida (solo con un unico PDF)")
    parser.add_argument("--title", default=None, help="Titulo del libro (solo con un unico PDF)")
    parser.add_argument("--author", default="Desconocido", help="Autor del libro")
    parser.add_argument("--language", default="es", help="Codigo de idioma (default: es)")
    parser.add_argument("--size-ratio", type=float, default=DEFAULT_SIZE_RATIO, help=f"Cuanto mas grande que el cuerpo debe ser un titulo (default: {DEFAULT_SIZE_RATIO})")
    parser.add_argument("--min-chapter-words", type=int, default=20, help="Palabras minimas para considerar un capitulo real (default: 20)")
    parser.add_argument("--zone", type=int, default=5, help="Lineas de inicio/fin de pagina a revisar por boilerplate (default: 5)")
    parser.add_argument("--threshold", type=float, default=0.5, help="Fraccion de paginas en que una linea debe repetirse para ser boilerplate (default: 0.5)")
    parser.add_argument("--no-cover", action="store_true", help="No usar la imagen de la pagina 1 como portada")
    parser.add_argument("--dump-sizes", action="store_true", help="Muestra los tamanos de fuente detectados y el umbral usado")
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

        print(f"Leyendo {pdf_path} ...")
        pages_sized = extract_lines_with_sizes(pdf_path)
        pages_plain = [[text for text, _ in lines] for lines in pages_sized]
        body_size = detect_body_size(pages_sized)
        threshold = body_size * args.size_ratio
        print(f"  tamano de cuerpo detectado: {body_size}pt -- titulos deben ser >= {threshold:.1f}pt")

        if args.dump_sizes:
            sizes = Counter(round(size, 1) for lines in pages_sized for _, size in lines)
            for size, count in sizes.most_common(15):
                marker = " <- titulo" if size >= threshold else ""
                print(f"    {size}pt: {count} caracteres{marker}")

        boilerplate = detect_boilerplate(pages_plain, zone=args.zone, threshold=args.threshold)
        print(f"  {len(boilerplate)} lineas de encabezado/pie detectadas y eliminadas")

        intro_lines, chapters = split_chapters_by_size(pages_sized, boilerplate, body_size, args.size_ratio)

        raw_count = len(chapters)
        chapters = strip_stub_chapters(chapters, args.min_chapter_words)
        print(f"  {len(chapters)} capitulos detectados ({raw_count - len(chapters)} descartados por muy cortos)")

        cover = None if args.no_cover else extract_cover_image(pdf_path)
        print("  Portada extraida de la pagina 1" if cover else "  No se encontro imagen de portada")

        build_epub(intro_lines, chapters, output_path, title, args.author, args.language, cover=cover)
        print(f"EPUB generado: {output_path}")
        verify_epub(output_path)


if __name__ == "__main__":
    main()
