"""Publica copias verificadas junto al PDF, conservando EPUB previos ajenos."""
import argparse
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
import fitz
from convert_library import check_epub
from pdf_to_epub_auto import convert_one, find_background_images, is_index_text
from pdf_to_epub_ocr import DEFAULT_CHAPTER_REGEX, is_illustration_page


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser()
    parser.add_argument('root', type=Path)
    parser.add_argument('--refresh', action='store_true')
    parser.add_argument('--only', nargs='*', default=[])
    args = parser.parse_args()
    output = Path('output/library')
    manifest = output / 'published.json'
    published = json.loads(manifest.read_text(encoding='utf-8')) if manifest.exists() else {}
    options = SimpleNamespace(dpi=200, lang='spa', quiet=True, zone=5, threshold=.5,
                              fix_text=[], chapter_regex=DEFAULT_CHAPTER_REGEX,
                              no_cover=False, author='Desconocido', language='es')
    results = []
    for pdf in sorted(args.root.rglob('*.pdf')):
        if args.only and pdf.name not in args.only:
            continue
        source = output / pdf.relative_to(args.root).with_suffix('.epub')
        destination = pdf.with_suffix('.epub')
        item = {'pdf': str(pdf), 'epub': str(destination), 'error': None}
        try:
            with fitz.open(pdf) as doc:
                backgrounds = find_background_images(doc)
                changed = bool(backgrounds) and any(is_illustration_page(p) != is_illustration_page(p, backgrounds) for p in doc)
                changed = changed or any(is_index_text(p.get_text()) for p in doc)
            if args.refresh or changed or not source.exists():
                source.parent.mkdir(parents=True, exist_ok=True)
                import contextlib
                with source.with_suffix('.log').open('w', encoding='utf-8') as log:
                    with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                        convert_one(pdf, options, source, pdf.stem)
            item['validation'] = check_epub(source)
            if destination.exists() and str(destination) not in published:
                raise FileExistsError('Ya existe un EPUB ajeno a este proceso; se conserva sin sobrescribir.')
            shutil.copy2(source, destination)
            published[str(destination)] = {'source': str(pdf), 'size': destination.stat().st_size}
            manifest.write_text(json.dumps(published, ensure_ascii=False, indent=2), encoding='utf-8')
        except (Exception, SystemExit) as exc:
            item['error'] = str(exc)
        results.append(item)
        (output / 'published-results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
        print(pdf.name, item['error'] or 'PUBLICADO', flush=True)


if __name__ == '__main__':
    main()
