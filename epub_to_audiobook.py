#!/usr/bin/env python3
r"""
Convierte un EPUB (generado por pdf_to_epub.py u otro) en un audiolibro
.m4b con capitulos navegables, usando Coqui XTTS v2 (voz neuronal, no
robotica). Requiere GPU para tiempos razonables en libros largos -- en CPU
puede tardar horas/dias por libro.

Uso basico:
    python epub_to_audiobook.py "mi_novela.epub"

Elegir voz (usa --list-speakers para ver las 58 disponibles):
    python epub_to_audiobook.py "mi_novela.epub" --speaker "Ana Florence"

Si se interrumpe a la mitad, correr el mismo comando de nuevo continua
donde se quedo (no vuelve a sintetizar capitulos ya hechos).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

DEFAULT_SPEAKER = "Ana Florence"
SILENCE_BETWEEN_PARAGRAPHS = 0.4  # segundos
SILENCE_BETWEEN_CHAPTERS = 1.2  # segundos
MAX_CHARS_PER_TTS_CALL = 200  # XTTS trunca audio en español por encima de ~239 caracteres


def load_chapters_from_epub(epub_path: Path) -> list[tuple[str, str]]:
    """Devuelve [(titulo, texto_plano), ...] en orden de lectura, solo capitulos reales."""
    with zipfile.ZipFile(epub_path) as z:
        names = [n for n in z.namelist() if re.match(r".*chap_\d+\.xhtml$", n)]
        names.sort()
        chapters = []
        for name in names:
            html = z.read(name).decode("utf-8")
            body = html.split("<body>", 1)[1] if "<body>" in html else html
            title_match = re.search(r"<h1[^>]*>(.*?)</h1>", body, re.DOTALL)
            title = re.sub(r"<[^>]+>", "", title_match.group(1)).strip() if title_match else name
            text = re.sub(r"<[^>]+>", "\n", body)
            text = re.sub(r"[ \t]+", " ", text)
            text = "\n".join(line.strip() for line in text.split("\n") if line.strip())
            chapters.append((title, text))
    return chapters


def split_into_chunks(text: str, max_chars: int) -> list[str]:
    """Parte el texto en trozos cortos (por oracion) para no saturar a XTTS."""
    sentences = re.split(r"(?<=[.!?…])\s+", text)
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        if not sentence.strip():
            continue
        if len(current) + len(sentence) + 1 <= max_chars:
            current = f"{current} {sentence}".strip()
        else:
            if current:
                chunks.append(current)
            current = sentence
    if current:
        chunks.append(current)
    return chunks


def synth_chapter(tts, title: str, text: str, out_wav: Path, speaker: str, language: str) -> float:
    """Sintetiza un capitulo completo (parrafo por parrafo) a un unico wav. Devuelve duracion en segundos."""
    import numpy as np
    import soundfile as sf

    sample_rate = tts.synthesizer.output_sample_rate
    silence = np.zeros(int(SILENCE_BETWEEN_PARAGRAPHS * sample_rate), dtype=np.float32)

    pieces = [np.zeros(int(0.3 * sample_rate), dtype=np.float32)]
    for chunk in split_into_chunks(f"{title}. {text}", MAX_CHARS_PER_TTS_CALL):
        wav = tts.tts(text=chunk, speaker=speaker, language=language)
        pieces.append(np.array(wav, dtype=np.float32))
        pieces.append(silence)

    audio = np.concatenate(pieces) if pieces else np.zeros(1, dtype=np.float32)
    sf.write(out_wav, audio, sample_rate)
    return len(audio) / sample_rate


def build_m4b(chapter_wavs: list[tuple[str, Path, float]], output_path: Path, cover_path: Path | None) -> None:
    """Concatena los wav de capitulo en un .m4b con marcadores de capitulo via ffmpeg."""
    work_dir = output_path.parent
    concat_list = work_dir / "_concat_list.txt"
    metadata_file = work_dir / "_ffmetadata.txt"

    with open(concat_list, "w", encoding="utf-8") as f:
        for _, wav_path, _ in chapter_wavs:
            f.write(f"file '{wav_path.resolve().as_posix()}'\n")

    lines = [";FFMETADATA1"]
    cursor_ms = 0
    for title, _, duration in chapter_wavs:
        start_ms = cursor_ms
        end_ms = cursor_ms + int(duration * 1000)
        safe_title = title.replace("=", "-").replace(";", ",").replace("#", "-")
        lines.append("[CHAPTER]")
        lines.append("TIMEBASE=1/1000")
        lines.append(f"START={start_ms}")
        lines.append(f"END={end_ms}")
        lines.append(f"title={safe_title}")
        cursor_ms = end_ms + int(SILENCE_BETWEEN_CHAPTERS * 1000)
    metadata_file.write_text("\n".join(lines), encoding="utf-8")

    # ffmpeg exige que todos los -i vayan juntos antes de las opciones de
    # salida (-map, -map_metadata, codecs) -- intercalarlos causa el error
    # "input option applied to output file or vice versa".
    cmd = [
        "ffmpeg", "-y",
        "-f", "concat", "-safe", "0", "-i", str(concat_list),
        "-i", str(metadata_file),
    ]
    if cover_path is not None:
        cmd += ["-i", str(cover_path)]

    cmd += ["-map_metadata", "1", "-map", "0:a"]
    if cover_path is not None:
        cmd += ["-map", "2:v", "-c:v", "copy", "-disposition:v", "attached_pic"]
    cmd += ["-c:a", "aac", "-b:a", "64k", str(output_path)]

    subprocess.run(cmd, check=True)
    concat_list.unlink(missing_ok=True)
    metadata_file.unlink(missing_ok=True)


def extract_cover(epub_path: Path, dest: Path) -> Path | None:
    with zipfile.ZipFile(epub_path) as z:
        cover_names = [n for n in z.namelist() if re.search(r"cover\.(jpe?g|png)$", n, re.IGNORECASE)]
        if not cover_names:
            return None
        dest.write_bytes(z.read(cover_names[0]))
        return dest


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Convierte un EPUB a audiolibro .m4b con Coqui XTTS v2.")
    parser.add_argument("epub", type=Path, nargs="?", default=None, help="Ruta del EPUB de entrada")
    parser.add_argument("-o", "--output", type=Path, default=None, help="Ruta del .m4b de salida (default: mismo nombre)")
    parser.add_argument("--speaker", default=DEFAULT_SPEAKER, help=f"Voz predefinida de XTTS (default: {DEFAULT_SPEAKER})")
    parser.add_argument("--language", default="es", help="Codigo de idioma (default: es)")
    parser.add_argument("--device", default=None, help="cuda o cpu (default: cuda si esta disponible)")
    parser.add_argument("--keep-wavs", action="store_true", help="No borrar los wav intermedios por capitulo")
    parser.add_argument("--max-chapters", type=int, default=None, help="Solo procesa los primeros N capitulos (para probar antes de correr el libro completo)")
    parser.add_argument("--list-speakers", action="store_true", help="Lista las voces disponibles y termina")
    args = parser.parse_args()

    if args.list_speakers:
        from TTS.api import TTS
        tts = TTS("tts_models/multilingual/multi-dataset/xtts_v2", progress_bar=False)
        for s in tts.speakers:
            print(s)
        return

    if args.epub is None:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected = filedialog.askopenfilename(title="Selecciona el EPUB", filetypes=[("EPUB", "*.epub")])
        root.destroy()
        if not selected:
            print("No se selecciono ningun archivo.", file=sys.stderr)
            sys.exit(1)
        args.epub = Path(selected)

    if not args.epub.exists():
        print(f"No se encontro el archivo: {args.epub}", file=sys.stderr)
        sys.exit(1)

    output_path = args.output or args.epub.with_suffix(".m4b")
    work_dir = args.epub.parent / f"_audio_{args.epub.stem}"
    work_dir.mkdir(exist_ok=True)

    print(f"Leyendo capitulos de {args.epub} ...")
    chapters = load_chapters_from_epub(args.epub)
    print(f"  {len(chapters)} capitulos encontrados")
    if args.max_chapters:
        chapters = chapters[: args.max_chapters]
        print(f"  (limitado a los primeros {len(chapters)} por --max-chapters)")
    if not chapters:
        print("No se encontraron capitulos (se esperan archivos chap_NNN.xhtml).", file=sys.stderr)
        sys.exit(1)

    import torch
    from TTS.api import TTS

    device = args.device or ("cuda" if torch.cuda.is_available() else "cpu")
    print(f"Cargando XTTS v2 en {device} ...")
    tts = TTS("tts_models/multilingual/multi-dataset/xtts_v2", progress_bar=False).to(device)

    import time

    chapter_wavs: list[tuple[str, Path, float]] = []
    elapsed_so_far = 0.0
    for i, (title, text) in enumerate(chapters, start=1):
        wav_path = work_dir / f"chap_{i:03d}.wav"
        meta_path = work_dir / f"chap_{i:03d}.json"

        if wav_path.exists() and meta_path.exists():
            duration = json.loads(meta_path.read_text(encoding="utf-8"))["duration"]
            print(f"  [{i}/{len(chapters)}] ya existe, se omite: {title[:60]}")
        else:
            t0 = time.time()
            duration = synth_chapter(tts, title, text, wav_path, args.speaker, args.language)
            chapter_time = time.time() - t0
            elapsed_so_far += chapter_time
            avg_per_chapter = elapsed_so_far / max(1, sum(1 for _ in chapter_wavs) + 1)
            remaining = avg_per_chapter * (len(chapters) - i)
            rtf = chapter_time / duration if duration else 0
            print(
                f"  [{i}/{len(chapters)}] {title[:50]}: "
                f"{chapter_time/60:.1f} min para {duration/60:.1f} min de audio "
                f"(factor {rtf:.2f}x) -- quedan ~{remaining/3600:.1f} h"
            )
            meta_path.write_text(json.dumps({"duration": duration}), encoding="utf-8")

        chapter_wavs.append((title, wav_path, duration))

    cover_path = extract_cover(args.epub, work_dir / "cover.jpg")

    print("Combinando capitulos en el .m4b final ...")
    build_m4b(chapter_wavs, output_path, cover_path)
    print(f"Audiolibro generado: {output_path}")

    if not args.keep_wavs:
        for _, wav_path, _ in chapter_wavs:
            wav_path.unlink(missing_ok=True)
        for meta_path in work_dir.glob("*.json"):
            meta_path.unlink(missing_ok=True)
        if cover_path:
            cover_path.unlink(missing_ok=True)
        try:
            work_dir.rmdir()
        except OSError:
            pass


if __name__ == "__main__":
    try:
        main()
    finally:
        if getattr(sys, "frozen", False):
            input("\nPresiona Enter para salir...")
