"""Decodificación de video con ffmpeg a fotogramas RGB24 crudos."""

from __future__ import annotations

import subprocess


class VideoDecoder:
    """Proceso ffmpeg que entrega fotogramas `width x height` en RGB24 por stdout.

    El filtro `fps` fuerza una tasa constante (una salida por cada 1/out_fps s) y
    `scale` ajusta el tamaño exacto que necesita la terminal. `-ss` antes de `-i`
    hace una búsqueda rápida y precisa.
    """

    def __init__(
        self,
        ffmpeg: str,
        path: str,
        fps_arg: str,
        width: int,
        height: int,
    ) -> None:
        self.ffmpeg = ffmpeg
        self.path = path
        self.fps_arg = fps_arg
        self.width = width
        self.height = height
        self.frame_size = width * height * 3
        self.proc: subprocess.Popen | None = None

    def start(self, pos: float) -> None:
        self.stop()
        vf = f"fps={self.fps_arg},scale={self.width}:{self.height}:flags=lanczos"
        cmd = [
            self.ffmpeg,
            "-hide_banner", "-loglevel", "error", "-nostdin",
            "-ss", f"{max(0.0, pos):.3f}",
            "-i", self.path,
            "-an", "-sn", "-dn",
            "-vf", vf,
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "pipe:1",
        ]
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )

    def read_frame(self) -> bytearray | None:
        """Lee el siguiente fotograma completo; None al terminar (EOF)."""
        proc = self.proc
        if proc is None or proc.stdout is None:
            return None
        size = self.frame_size
        buf = bytearray(size)
        view = memoryview(buf)
        read = 0
        while read < size:
            try:
                count = proc.stdout.readinto(view[read:])
            except (InterruptedError, BlockingIOError):
                continue
            except (ValueError, OSError):
                return None
            if not count:
                return None
            read += count
        return buf

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
            except OSError:
                pass
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
