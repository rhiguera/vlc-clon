"""Reproducción de audio mediante ffplay, sincronizada por el reproductor."""

from __future__ import annotations

import signal
import subprocess
import time


class AudioPlayer:
    """Envuelve un proceso `ffplay -nodisp` (solo audio).

    - start(pos): arranca (o reinicia) la reproducción desde `pos` segundos.
    - pause()/resume(): detiene/reanuda el proceso con SIGSTOP/SIGCONT.
    - set_volume(): cambia el volumen reiniciando ffplay en la posición actual.
    """

    def __init__(self, ffplay: str | None, path: str, enabled: bool = True, volume: int = 100) -> None:
        self.ffplay = ffplay
        self.path = path
        self.enabled = bool(enabled and ffplay)
        self.volume = max(0, min(100, int(volume)))
        self.proc: subprocess.Popen | None = None
        self.paused = False
        self.failed = False
        self._started_at = 0.0

    def start(self, pos: float) -> None:
        self.stop()
        if not self.enabled or not self.ffplay:
            return
        cmd = [
            self.ffplay,
            "-hide_banner", "-loglevel", "quiet",
            "-nodisp", "-autoexit", "-vn",
            "-ss", f"{max(0.0, pos):.3f}",
            "-volume", str(self.volume),
            self.path,
        ]
        try:
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            self.enabled = False
            self.proc = None
            return
        self.paused = False
        self.failed = False
        self._started_at = time.monotonic()

    def pause(self) -> None:
        if self.proc is not None and not self.paused and self.proc.poll() is None:
            try:
                self.proc.send_signal(signal.SIGSTOP)
            except (ProcessLookupError, OSError):
                pass
        self.paused = True

    def resume(self) -> None:
        if self.proc is not None and self.paused and self.proc.poll() is None:
            try:
                self.proc.send_signal(signal.SIGCONT)
            except (ProcessLookupError, OSError):
                pass
        self.paused = False

    def set_volume(self, volume: int, pos: float) -> None:
        volume = max(0, min(100, int(volume)))
        if volume == self.volume:
            return
        self.volume = volume
        if self.proc is None or not self.enabled:
            return
        was_paused = self.paused
        self.start(pos)
        if was_paused:
            self.pause()

    def check(self) -> None:
        """Detecta si ffplay murió justo después de arrancar (p. ej. sin salida de audio)."""
        if (
            self.proc is not None
            and not self.paused
            and self.proc.poll() is not None
            and time.monotonic() - self._started_at < 1.5
        ):
            self.failed = True

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        self.paused = False
        if proc is None:
            return
        if proc.poll() is None:
            try:
                # Si estaba pausado con SIGSTOP hay que reanudarlo antes de terminar.
                proc.send_signal(signal.SIGCONT)
            except (ProcessLookupError, OSError):
                pass
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            except OSError:
                pass
