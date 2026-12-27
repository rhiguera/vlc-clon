"""Inspección de archivos multimedia mediante ffprobe."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from dataclasses import dataclass


class ProbeError(RuntimeError):
    """No se pudo inspeccionar el archivo."""


@dataclass(frozen=True)
class MediaInfo:
    path: str
    duration: float | None       # segundos, o None si se desconoce
    width: int                   # dimensiones codificadas (sin rotación)
    height: int
    display_aspect: float        # relación de aspecto mostrada (ancho/alto)
    fps: float                   # fps medios de la pista de video
    fps_fraction: str | None     # p. ej. "24000/1001" si se conoce la fracción
    has_video: bool
    has_audio: bool


def _parse_fraction(value: object) -> tuple[int, int] | None:
    """Convierte '30000/1001' en (30000, 1001); None si no es válido."""
    if not isinstance(value, str) or "/" not in value:
        return None
    num_s, _, den_s = value.partition("/")
    try:
        num, den = int(num_s), int(den_s)
    except ValueError:
        return None
    if num <= 0 or den <= 0:
        return None
    return num, den


def _positive_float(value: object) -> float | None:
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(result) or result <= 0:
        return None
    return result


def _rotation(stream: dict) -> int:
    """Rotación (en grados) de la pista de video, si está declarada."""
    for side_data in stream.get("side_data_list") or []:
        if isinstance(side_data, dict) and "rotation" in side_data:
            try:
                return int(round(float(side_data["rotation"])))
            except (TypeError, ValueError):
                pass
    tags = stream.get("tags") or {}
    try:
        return int(round(float(tags.get("rotate", 0))))
    except (TypeError, ValueError):
        return 0


def probe(path: str, ffprobe: str | None = None) -> MediaInfo:
    """Ejecuta ffprobe y devuelve la información relevante del archivo."""
    ffprobe = ffprobe or shutil.which("ffprobe")
    if not ffprobe:
        raise ProbeError("no se encontró 'ffprobe' en el PATH (instala ffmpeg).")

    cmd = [
        ffprobe, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", path,
    ]
    try:
        completed = subprocess.run(cmd, capture_output=True, text=True)
    except OSError as exc:
        raise ProbeError(f"no se pudo ejecutar ffprobe: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip().splitlines()
        raise ProbeError(detail[-1] if detail else "ffprobe falló al abrir el archivo.")
    try:
        data = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise ProbeError(f"salida de ffprobe ilegible: {exc}") from exc

    streams = data.get("streams") or []
    fmt = data.get("format") or {}

    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    # Preferimos la pista de video principal (descartamos portadas de audio incrustadas).
    video = next(
        (s for s in video_streams if not (s.get("disposition") or {}).get("attached_pic")),
        None,
    )
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    if video is None:
        raise ProbeError("el archivo no contiene ninguna pista de video.")

    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if width <= 0 or height <= 0:
        raise ProbeError("no se pudieron determinar las dimensiones del video.")

    # Relación de aspecto de píxel (SAR): un video anamórfico se muestra más ancho.
    sar = 1.0
    sar_fraction = _parse_fraction(video.get("sample_aspect_ratio"))
    if sar_fraction and sar_fraction[0] > 0 and sar_fraction[1] > 0 and sar_fraction != (1, 1):
        sar = sar_fraction[0] / sar_fraction[1]
    if sar <= 0 or not math.isfinite(sar):
        sar = 1.0

    display_aspect = (width * sar) / height
    if abs(_rotation(video)) % 180 == 90:
        # ffmpeg autorrota el video, así que el alto y el ancho se intercambian.
        display_aspect = 1.0 / display_aspect

    fps_fraction: str | None = None
    fps: float | None = None
    for key in ("avg_frame_rate", "r_frame_rate"):
        parsed = _parse_fraction(video.get(key))
        if parsed:
            fps_fraction = f"{parsed[0]}/{parsed[1]}"
            fps = parsed[0] / parsed[1]
            break
    if fps is None:
        fps = 25.0

    duration: float | None = None
    for candidate in (fmt.get("duration"), video.get("duration")):
        parsed_duration = _positive_float(candidate)
        if parsed_duration is not None:
            duration = parsed_duration
            break

    return MediaInfo(
        path=path,
        duration=duration,
        width=width,
        height=height,
        display_aspect=display_aspect,
        fps=fps,
        fps_fraction=fps_fraction,
        has_video=True,
        has_audio=has_audio,
    )
