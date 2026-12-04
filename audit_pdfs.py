"""Inventario de calidad de todas las paginas, sin modificar los originales."""
import argparse
import json
import sys
from pathlib import Path
import fitz
from pdf_to_epub_auto import text_needs_ocr


def audit(root, output, only_new=False):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    output.mkdir(parents=True, exist_ok=True)
    previous = output / 'audit.json'
    results = json.loads(previous.read_text(encoding='utf-8')) if only_new and previous.exists() else []
    existing = {r['file'] for r in results if r['error'] is None and r['pages']}
    for path in sorted(root.rglob('*.pdf')):
        if str(path) in existing:
            continue
        print('Abriendo:', path, flush=True)
        result = {'file': str(path), 'pages': [], 'error': None}
        try:
            with fitz.open(path) as doc:
                for page in doc:
                    fitz.TOOLS.mupdf_warnings(reset=True)
                    text = page.get_text()
                    words = text.split()
                    images = page.get_image_info()
                    area = page.rect.get_area()
                    coverage = sum((fitz.Rect(i['bbox']) & page.rect).get_area() for i in images) / area
                    avg = sum(map(len, words)) / max(1, len(words))
                    flags = []
                    if not words and coverage > .5:
                        flags.append('imagen_sin_texto_revisar')
                    if text_needs_ocr(text):
                        flags.append('texto_roto')
                    if len(words) >= 5 and coverage > .12:
                        flags.append('texto_e_imagen')
                    warnings = fitz.TOOLS.mupdf_warnings(reset=True)
                    if warnings:
                        flags.append('advertencia_pdf_interno')
                    result['pages'].append({'page': page.number + 1, 'words': len(words), 'average_word': round(avg, 2), 'images': len(images), 'coverage': round(coverage, 3), 'flags': flags, 'warnings': warnings})
        except Exception as exc:
            result['error'] = str(exc)
        results.append(result)
        (output / 'audit.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
        print(path.name, len(result['pages']), result['error'] or 'OK', flush=True)
    (output / 'audit.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# Revision de PDF', '', 'Se reviso la extraccion de todas las paginas. Las alertas necesitan revision visual; no certifican errores.', '']
    for result in results:
        counts = {}
        for page in result['pages']:
            for flag in page['flags']:
                counts.setdefault(flag, []).append(str(page['page']))
        lines.extend([f"## {Path(result['file']).name}", f"Ruta: {result['file']}", f"Paginas: {len(result['pages'])}"])
        if result['error']:
            lines.append('ERROR: ' + result['error'])
        for flag, pages in counts.items():
            lines.append(f"- {flag}: {', '.join(pages)}")
        lines.append('')
    (output / 'revision.md').write_text('\n'.join(lines), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('root', type=Path)
    parser.add_argument('--output', type=Path, default=Path('output/audit'))
    parser.add_argument('--only-new', action='store_true', help='Conserva el analisis previo y revisa solo archivos nuevos')
    args = parser.parse_args()
    audit(args.root, args.output, args.only_new)
