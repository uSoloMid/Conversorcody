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
