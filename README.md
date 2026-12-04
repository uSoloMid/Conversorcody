# Conversorcody

Convierte novelas en PDF a EPUB y, opcionalmente, EPUB a audiolibro.

## Descargar (la forma fácil)

**[⬇️ Descargar ConvertidorPDFaEPUB.exe (última versión)](https://github.com/uSoloMid/Conversorcody/releases/latest/download/ConvertidorPDFaEPUB.exe)**

Este enlace siempre baja la versión más reciente.

1. Descarga el `.exe` y haz doble clic.
2. Elige uno o varios PDF en la ventana que se abre.
3. El EPUB se guarda en la misma carpeta que el PDF.

> Windows puede mostrar un aviso de "SmartScreen" porque el exe no está firmado:
> haz clic en **Más información → Ejecutar de todas formas**.

### PDFs que necesitan OCR

Algunos PDF tienen el texto "roto" (palabras pegadas). El programa lo detecta
solo y usa OCR, pero para eso necesitas instalar
[Tesseract-OCR para Windows](https://github.com/UB-Mannheim/tesseract/wiki)
con el idioma **Spanish** marcado durante la instalación.
Si el PDF no lo necesita, no hace falta instalar nada.

## Usar el código fuente (Python)

Para revisar todas las páginas de una carpeta y sus subcarpetas sin modificar
los PDF originales:

```bash
python audit_pdfs.py "I:\Mi unidad\JUAN ARCHIVOS"
```

El informe se guarda en `output/audit/revision.md` y el detalle por página en
`output/audit/audit.json`. Las alertas señalan páginas que requieren revisión;
no sustituyen una lectura visual del libro completo.

El convertidor automático conserva las páginas ilustradas o mixtas como JPEG
de la página completa, para mantener imágenes, leyendas y transparencias.
En esas páginas el texto queda dentro de la imagen y no se puede redistribuir.
Las páginas de prosa mantienen texto adaptable y separadores de párrafo.

Para convertir toda la carpeta a una salida separada (sin escribir en Drive):

```bash
python convert_library.py "I:\Mi unidad\JUAN ARCHIVOS"
python validate_conversion.py
```

Los EPUB, registros de revisión y `results.json` quedan en `output/library`.
Un error en un libro no interrumpe los restantes. Revisa los avisos de los
registros antes de considerar terminada la revisión editorial.

Para dejar copias verificadas junto a cada PDF, después de terminar el lote:

```bash
python publish_library.py "I:\Mi unidad\JUAN ARCHIVOS"
```

La publicación conserva los EPUB que ya existían y no pertenecen a este
proceso. El registro queda en `output/library/published-results.json`.
Los fondos repetidos de las páginas de prosa se omiten para conservar texto
adaptable. Las páginas ilustradas conservan su composición completa.

[Descargar el código en ZIP](https://github.com/uSoloMid/Conversorcody/archive/refs/heads/main.zip)

```bash
pip install -r requirements.txt
python pdf_to_epub_auto.py "mi_novela.pdf"
```

| Script | Para qué sirve |
| --- | --- |
| `pdf_to_epub_auto.py` | Punto de entrada recomendado: detecta si hace falta OCR |
| `pdf_to_epub.py` | Extracción directa de texto |
| `pdf_to_epub_ocr.py` | Conversión con OCR (Tesseract) |
| `pdf_to_epub_headings.py` | Libros de no ficción: capítulos por tamaño de fuente |
| `epub_to_audiobook.py` | EPUB a audiolibro `.m4b` (requiere Coqui TTS, PyTorch y ffmpeg) |
