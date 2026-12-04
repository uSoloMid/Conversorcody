"""Comprueba los EPUB junto a cada PDF y detecta titulos sospechosos."""
import argparse
import json
import re
import zipfile
from pathlib import Path
from lxml import etree
from convert_library import check_epub
from pdf_to_epub_ocr import DEFAULT_CHAPTER_REGEX


def inspect(path):
    result = check_epub(path)
    chapters = []
    with zipfile.ZipFile(path) as archive:
        for name in sorted(archive.namelist()):
            if not re.search(r'/chap_\d+\.xhtml$', name):
                continue
            root = etree.fromstring(archive.read(name))
            h1 = root.find('.//{*}h1')
            title = ''.join(h1.itertext()) if h1 is not None else ''
            words = sum(len(' '.join(p.itertext()).split()) for p in root.findall('.//{*}p'))
            chapters.append({'title': title, 'words': words})
    result['chapters'] = chapters
    result['warnings'] = []
    if not chapters:
        result['warnings'].append('Sin capitulos reconocidos; contenido conservado en Inicio.')
    for chapter in chapters:
        if len(chapter['title']) > 200:
            result['warnings'].append('Titulo de mas de 200 caracteres.')
    pattern = re.compile(DEFAULT_CHAPTER_REGEX, re.I)
    def key(title):
        match = pattern.match(title)
        return re.sub(r'\W+', '', match.group(0)).casefold() if match else title.casefold()
    result['refresh'] = bool(chapters and chapters[0]['words'] < 1000 and any(key(chapters[0]['title']) == key(c['title']) for c in chapters[1:]))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    results = []
    for pdf in sorted(args.root.rglob('*.pdf')):
        epub = pdf.with_suffix('.epub')
        row = {'pdf': str(pdf), 'epub': str(epub), 'error': None}
        try:
            row.update(inspect(epub))
        except Exception as exc:
            row['error'] = str(exc)
        results.append(row)
    Path('output/library/final-check.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'books': len(results), 'errors': [r for r in results if r['error']], 'refresh': [Path(r['pdf']).name for r in results if r.get('refresh')], 'warnings': [{'file': Path(r['pdf']).name, 'warnings': r.get('warnings')} for r in results if r.get('warnings')]}, ensure_ascii=True))
