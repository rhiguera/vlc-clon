"""Interfaz de línea de comandos de vlc-clon."""

from __future__ import annotations

import argparse
import math
import os
import shutil
import signal
import sys

from . import __version__
from .player import DEFAULT_AUDIO_LEAD, Player, PlayerError, PlayerOptions
from .probe import ProbeError, probe


def parse_time(text: str) -> float:
    """Convierte '90', '1:30' o '0:01:30.5' en segundos. Lanza ValueError."""
    text = text.strip()
    if not text or text.startswith("-"):
        raise ValueError("tiempo vacío o negativo")
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError("demasiados componentes")
    total = 0.0
    for part in parts:
        if not part:
            raise ValueError("componente vacío")
        value = float(part)
        if not math.isfinite(value) or value < 0:
            raise ValueError("componente no válido")
        total = total * 60.0 + value
    return total


def _time_arg(value: str) -> float:
    try:
        return parse_time(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"tiempo no válido: {value!r} (usa segundos, mm:ss o hh:mm:ss)"
        ) from exc


def _fps_arg(value: str) -> float:
    try:
        fps = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"FPS no válido: {value!r}") from exc
    if not math.isfinite(fps) or fps <= 0 or fps > 240:
        raise argparse.ArgumentTypeError("los FPS deben estar entre 0 y 240")
    return fps


def _volume_arg(value: str) -> int:
    try:
        volume = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"volumen no válido: {value!r}") from exc
    if not 0 <= volume <= 100:
        raise argparse.ArgumentTypeError("el volumen debe estar entre 0 y 100")
    return volume


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vlc-clon",
        description=(
            "Reproductor de video para la terminal. Renderiza cada fotograma con "
            "half-blocks Unicode (▀) y color de 24 bits (2 píxeles por celda), o "
            "con caracteres ASCII si se indica --ascii. Usa ffmpeg para decodificar "
            "y ffplay para el audio."
        ),
        epilog=(
            "Controles durante la reproducción:\n"
            "  espacio / p        pausar o reanudar\n"
            "  ← / →  (h / l)     retroceder / avanzar 5 s\n"
            "  Mayús+←/→ (H/L)    retroceder / avanzar 30 s   (también RePág/AvPág)\n"
            "  0-9                saltar al 0 %, 10 %, ..., 90 % del video\n"
            "  Inicio / Fin       ir al principio / final\n"
            "  + / -  (↑ / ↓)     subir / bajar volumen\n"
            "  m                  silenciar / reactivar\n"
            "  q / Esc            salir\n"
            "Redimensionar la ventana de la terminal ajusta el video automáticamente."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("archivo", help="archivo de video (mp4, mkv, webm, avi, ...)")
    parser.add_argument(
        "--ascii", action="store_true",
        help="renderizar con caracteres ASCII monocromos en lugar de half-blocks",
    )
    parser.add_argument(
        "--ascii-color", action="store_true",
        help="como --ascii pero coloreando cada carácter con el color original",
    )
    parser.add_argument(
        "--fps", type=_fps_arg, default=30.0, metavar="N",
        help="FPS máximos de renderizado (por defecto 30)",
    )
    parser.add_argument(
        "--no-audio", action="store_true",
        help="reproducir sin sonido",
    )
    parser.add_argument(
        "--volume", type=_volume_arg, default=100, metavar="0-100",
        help="volumen inicial (por defecto 100)",
    )
    parser.add_argument(
        "--start", type=_time_arg, default=0.0, metavar="T",
        help="inicio de la reproducción en segundos o mm:ss / hh:mm:ss",
    )
    parser.add_argument(
        "--loop", action="store_true",
        help="repetir el video al terminar",
    )
    parser.add_argument(
        "--audio-lead", type=_time_arg, default=DEFAULT_AUDIO_LEAD, metavar="SEG",
        help=(
            "margen (s) que se da a ffplay para arrancar antes de mostrar el "
            f"primer fotograma (por defecto {DEFAULT_AUDIO_LEAD})"
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    path = args.archivo
    if not os.path.exists(path):
        print(f"vlc-clon: el archivo no existe: {path}", file=sys.stderr)
        return 1
    if os.path.isdir(path):
        print(f"vlc-clon: la ruta es un directorio, no un video: {path}", file=sys.stderr)
        return 1
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(
            "vlc-clon: se necesita una terminal interactiva (stdin y stdout deben ser un TTY).",
            file=sys.stderr,
        )
        return 2
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        print(
            "vlc-clon: se requieren 'ffmpeg' y 'ffprobe' en el PATH (instala ffmpeg).",
            file=sys.stderr,
        )
        return 2

    try:
        info = probe(path)
    except ProbeError as exc:
        print(f"vlc-clon: {exc}", file=sys.stderr)
        return 1

    ffplay = shutil.which("ffplay")
    if not args.no_audio and info.has_audio and not ffplay:
        print(
            "vlc-clon: aviso: no se encontró 'ffplay'; se reproducirá sin audio.",
            file=sys.stderr,
        )

    options = PlayerOptions(
        ascii=args.ascii,
        ascii_color=args.ascii_color,
        max_fps=args.fps,
        audio=not args.no_audio,
        volume=args.volume,
        start=args.start,
        loop=args.loop,
        audio_lead=args.audio_lead,
    )

    def _on_sigterm(signum, frame):  # pragma: no cover - señal
        raise KeyboardInterrupt

    previous_handlers: dict[int, object] = {}
    for sig in (signal.SIGTERM, signal.SIGHUP):
        try:
            previous_handlers[sig] = signal.signal(sig, _on_sigterm)
        except (ValueError, OSError):  # pragma: no cover
            pass

    try:
        player = Player(info, options, ffplay=ffplay)
        player.run()
    except PlayerError as exc:
        print(f"vlc-clon: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0
    except OSError as exc:
        print(f"vlc-clon: error de terminal: {exc}", file=sys.stderr)
        return 1
    finally:
        for sig, handler in previous_handlers.items():
            try:
                signal.signal(sig, handler)  # type: ignore[arg-type]
            except (ValueError, OSError):  # pragma: no cover
                pass
    return 0
