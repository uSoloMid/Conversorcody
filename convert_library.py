"""Convierte una carpeta a una salida separada y registra fallos por libro."""
import argparse
import contextlib
import json
import posixpath
import zipfile
import sys
from io import BytesIO
from PIL import Image
from pathlib import Path
from types import SimpleNamespace
from pdf_to_epub_auto import convert_one
from pdf_to_epub_ocr import DEFAULT_CHAPTER_REGEX
from lxml import etree


def check_epub(path):
    with zipfile.ZipFile(path) as archive:
        if archive.read('mimetype') != b'application/epub+zip':
            raise ValueError('Tipo EPUB incorrecto')
        first = archive.infolist()[0]
        if first.filename != 'mimetype' or first.compress_type != zipfile.ZIP_STORED:
            raise ValueError('Cabecera ZIP de EPUB incorrecta')
        names = set(archive.namelist())
        images = 0
        sections = 0
        for name in names:
            if name.endswith(('.xhtml', '.opf', '.ncx')):
                root = etree.fromstring(archive.read(name))
                if name.endswith('.xhtml'):
                    sections += 1
                for element in root.iter():
                    for src in (element.get('src'), element.get('href')):
                        if src and not src.startswith('#') and ':' not in src:
                            target = posixpath.normpath(posixpath.join(posixpath.dirname(name), src.split('#')[0]))
                            if target not in names:
                                raise ValueError(f'Recurso ausente: {target}')
            if name.lower().endswith(('.jpg', '.jpeg', '.png')):
                with Image.open(BytesIO(archive.read(name))) as img:
                    img.verify()
                images += 1
        return {'documents': sections, 'images': images}


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser()
    parser.add_argument('root', type=Path)
    parser.add_argument('--output', type=Path, default=Path('output/library'))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    options = SimpleNamespace(dpi=200, lang='spa', quiet=True, zone=5, threshold=.5,
                              fix_text=[], chapter_regex=DEFAULT_CHAPTER_REGEX,
                              no_cover=False, author='Desconocido', language='es')
    results = []
    for pdf in sorted(args.root.rglob('*.pdf')):
        target = args.output / pdf.relative_to(args.root).with_suffix('.epub')
        target.parent.mkdir(parents=True, exist_ok=True)
        result = {'pdf': str(pdf), 'epub': str(target), 'error': None}
        try:
            with target.with_suffix('.log').open('w', encoding='utf-8') as log:
                with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                    convert_one(pdf, options, target, pdf.stem)
            result['validation'] = check_epub(target)
        except (Exception, SystemExit) as exc:
            result['error'] = str(exc)
        results.append(result)
        (args.output / 'results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
        print(pdf.name, result['error'] or 'OK', flush=True)


if __name__ == '__main__':
    main()
