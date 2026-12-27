"""Bucle de reproducción: reloj, sincronización, teclado y redimensionado."""

from __future__ import annotations

import shutil
import time
from dataclasses import dataclass
from fractions import Fraction

from .audio import AudioPlayer
from .decoder import VideoDecoder
from .input import KeyReader
from .probe import MediaInfo
from .render import STATUS_STYLE, Layout, compute_layout, format_status, make_renderer
from .terminal import Terminal

DEFAULT_AUDIO_LEAD = 0.15


class PlayerError(RuntimeError):
    """Error de configuración o de arranque del reproductor."""


@dataclass
class PlayerOptions:
    ascii: bool = False
    ascii_color: bool = False
    max_fps: float = 30.0
    audio: bool = True
    volume: int = 100
    start: float = 0.0
    loop: bool = False
    seek_step: float = 5.0
    big_seek_step: float = 30.0
    audio_lead: float = DEFAULT_AUDIO_LEAD
    volume_step: int = 5


class Player:
    def __init__(
        self,
        info: MediaInfo,
        options: PlayerOptions,
        *,
        ffmpeg: str | None = None,
        ffplay: str | None = None,
        terminal: Terminal | None = None,
        keys: KeyReader | None = None,
    ) -> None:
        self.info = info
        self.opts = options

        self.ffmpeg = ffmpeg or shutil.which("ffmpeg")
        if not self.ffmpeg:
            raise PlayerError("no se encontró 'ffmpeg' en el PATH (instala ffmpeg).")

        self.terminal = terminal or Terminal()
        self.keys = keys or KeyReader(self.terminal.in_fd)

        self.ascii_mode = bool(options.ascii or options.ascii_color)
        self.renderer = make_renderer(
            ascii_mode=self.ascii_mode, ascii_color=options.ascii_color
        )
        self.fps, self.fps_arg = self._choose_fps()

        self.volume = max(0, min(100, int(options.volume)))
        self.muted = False
        self.audio = AudioPlayer(
            ffplay, info.path, enabled=bool(options.audio and info.has_audio), volume=self.volume
        )

        self.layout: Layout | None = None
        self.decoder: VideoDecoder | None = None

        # Estado del reloj de reproducción.
        self.running = True
        self.paused = False
        self.pos_base = self._clamp_pos(options.start)
        self.elapsed_base = 0.0          # tiempo congelado mientras está en pausa
        self.t0 = 0.0                    # instante monotónico que corresponde a pos_base
        self.frame_index = 0
        self.next_frame: bytearray | None = None
        self.audio_needs_restart = False
        self._last_status: bytes | None = None

    # -- configuración --------------------------------------------------------
    def _choose_fps(self) -> tuple[float, str]:
        """FPS de salida (la fuente, limitada a `max_fps`) como fracción exacta."""
        cap = float(self.opts.max_fps)
        src = self.info.fps
        if src and 0 < src <= cap:
            try:
                fraction = (
                    Fraction(self.info.fps_fraction)
                    if self.info.fps_fraction
                    else Fraction(src).limit_denominator(1001)
                )
            except (ValueError, ZeroDivisionError):
                fraction = Fraction(src).limit_denominator(1001)
        else:
            fraction = Fraction(cap).limit_denominator(1001)
        if fraction <= 0:
            fraction = Fraction(30)
        return float(fraction), f"{fraction.numerator}/{fraction.denominator}"

    def _clamp_pos(self, pos: float) -> float:
        pos = max(0.0, float(pos))
        if self.info.duration is not None:
            pos = min(pos, max(0.0, self.info.duration - 0.05))
        return pos

    def current_pos(self) -> float:
        if self.paused:
            pos = self.pos_base + self.elapsed_base
        else:
            elapsed = time.monotonic() - self.t0
            pos = self.pos_base + max(0.0, elapsed)
        if self.info.duration is not None:
            pos = min(pos, self.info.duration)
        return pos

    # -- arranque / parada ----------------------------------------------------
    def run(self) -> None:
        with self.terminal:
            try:
                self._make_layout()
                self.terminal.consume_resized()
                self._begin_from(self.pos_base, restart_audio=True)
                if self.next_frame is None:
                    raise PlayerError(
                        "no se pudo decodificar ningún fotograma "
                        "(¿códec no soportado, archivo dañado o tiempo de inicio fuera de rango?)."
                    )
                self._present(self.next_frame)
                self._update_status(force=True)
                self._loop()
            except KeyboardInterrupt:
                pass
            finally:
                self._shutdown()

    def _shutdown(self) -> None:
        self.audio.stop()
        if self.decoder is not None:
            self.decoder.stop()
            self.decoder = None

    # -- operaciones de estado ------------------------------------------------
    def _make_layout(self) -> None:
        cols, rows = self.terminal.refresh_size()
        self.layout = compute_layout(
            cols, rows, self.info.display_aspect, ascii_mode=self.ascii_mode
        )

    def _begin_from(self, pos: float, *, restart_audio: bool) -> None:
        """(Re)inicia el decodificador de video (y opcionalmente el audio) en `pos`."""
        assert self.layout is not None
        pos = self._clamp_pos(pos)
        lay = self.layout
        self.pos_base = pos
        self.elapsed_base = 0.0
        self.frame_index = 0
        self.audio_needs_restart = False

        decoder = VideoDecoder(
            self.ffmpeg, self.info.path, self.fps_arg, lay.frame_w, lay.frame_h
        )
        self.decoder = decoder
        decoder.start(pos)
        # Leer el primer fotograma antes de arrancar el reloj: el tiempo de
        # arranque de ffmpeg no debe contar como retraso de reproducción.
        self.next_frame = decoder.read_frame()

        lead = 0.0
        if restart_audio and self.audio.enabled:
            self.audio.start(pos)
            lead = max(0.0, self.opts.audio_lead)
        self.t0 = time.monotonic() + lead

    # -- presentación ---------------------------------------------------------
    def _status_bytes(self) -> bytes:
        assert self.layout is not None
        self.audio.check()
        if not self.audio.enabled:
            vol_label = "sin audio"
        elif self.audio.failed:
            vol_label = "audio no disp."
        elif self.muted:
            vol_label = "mute"
        else:
            vol_label = f"vol {self.audio.volume}%"
        text = format_status(
            pos=self.current_pos(),
            duration=self.info.duration,
            paused=self.paused,
            vol_label=vol_label,
            width=self.layout.cols,
        )
        return STATUS_STYLE + text.encode() + b"\x1b[0m"

    def _present(self, frame: bytearray | None) -> None:
        """Dibuja un fotograma completo (video + barra de estado) de una vez."""
        if frame is None or self.layout is None:
            return
        out = bytearray(self.renderer.render(frame, self.layout))
        if self.layout.status:
            status = self._status_bytes()
            out += f"\x1b[{self.layout.rows};1H".encode()
            out += status
            self._last_status = status
        self.terminal.write(out)

    def _update_status(self, *, force: bool = False) -> None:
        if self.layout is None or not self.layout.status:
            return
        status = self._status_bytes()
        if not force and status == self._last_status:
            return
        self._last_status = status
        self.terminal.write(f"\x1b[{self.layout.rows};1H".encode() + status)

    # -- bucle principal ------------------------------------------------------
    def _loop(self) -> None:
        while self.running:
            if self.terminal.consume_resized():
                self._on_resize()
                continue
            if self.paused:
                keys = self.keys.poll(0.1)
                if keys:
                    self._handle_keys(keys)
                continue

            now = time.monotonic()
            due = self.t0 + self.frame_index / self.fps

            if self.next_frame is None:
                if now < due:
                    self._wait_until(due)
                    continue
                self._on_eof()
                continue

            if now < due:
                self._wait_until(due)
                continue

            # Si vamos con más de un fotograma de retraso, lo descartamos para
            # no acumular desfase respecto al audio.
            if now - due > 1.1 / self.fps:
                self.frame_index += 1
                self.next_frame = self.decoder.read_frame() if self.decoder else None
                continue

            self._present(self.next_frame)
            self.frame_index += 1
            self.next_frame = self.decoder.read_frame() if self.decoder else None

    def _wait_until(self, deadline: float) -> None:
        """Duerme hasta `deadline` atendiendo teclado y redimensionados."""
        while self.running:
            if self.terminal.consume_resized():
                self._on_resize()
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            keys = self.keys.poll(min(remaining, 0.05))
            if keys:
                self._handle_keys(keys)
                return

    def _on_eof(self) -> None:
        if self.opts.loop and (self.frame_index > 0 or self.pos_base > 0):
            self._begin_from(0.0, restart_audio=True)
            if self.paused:
                self._present(self.next_frame)
            return
        self.running = False

    def _on_resize(self) -> None:
        # Pequeña pausa para agrupar varios SIGWINCH seguidos (arrastrar el borde).
        time.sleep(0.05)
        self.terminal.consume_resized()
        cols, rows = self.terminal.refresh_size()
        if (
            self.layout is not None
            and (cols, rows) == (self.layout.cols, self.layout.rows)
        ):
            return

        pos = self.current_pos()
        self._make_layout()
        self._last_status = None
        if self.paused:
            self.elapsed_base = 0.0
            self.audio.stop()
            self.audio_needs_restart = self.audio.enabled
            self._begin_from(pos, restart_audio=False)
            self._present(self.next_frame)
        else:
            self._begin_from(pos, restart_audio=True)

    # -- teclado --------------------------------------------------------------
    def _handle_keys(self, keys: list[str]) -> None:
        for key in keys:
            if not self.running:
                break
            if key in ("q", "Q", "esc", "ctrl-c", "ctrl-d", "ctrl-z", "eof"):
                self.running = False
            elif key in ("space", "p", "P"):
                self._toggle_pause()
            elif key in ("left", "h"):
                self._seek_to(self.current_pos() - self.opts.seek_step)
            elif key in ("right", "l"):
                self._seek_to(self.current_pos() + self.opts.seek_step)
            elif key in ("shift-left", "H", "pgup", "ctrl-left"):
                self._seek_to(self.current_pos() - self.opts.big_seek_step)
            elif key in ("shift-right", "L", "pgdn", "ctrl-right"):
                self._seek_to(self.current_pos() + self.opts.big_seek_step)
            elif key == "home":
                self._seek_to(0.0)
            elif key == "end":
                if self.info.duration is not None:
                    self._seek_to(self.info.duration)
            elif key in ("+", "=", "up"):
                self._change_volume(+self.opts.volume_step)
            elif key in ("-", "_", "down"):
                self._change_volume(-self.opts.volume_step)
            elif key in ("m", "M"):
                self._toggle_mute()
            elif len(key) == 1 and key.isdigit():
                self._seek_fraction(int(key) / 10.0)
        self._update_status(force=True)

    def _toggle_pause(self) -> None:
        if not self.paused:
            self.elapsed_base = max(0.0, time.monotonic() - self.t0)
            self.paused = True
            self.audio.pause()
            return
        self.paused = False
        paused_pos = self.pos_base + self.elapsed_base
        if self.audio.enabled and self.audio_needs_restart:
            self.audio.start(paused_pos)
            self.audio_needs_restart = False
            self.t0 = time.monotonic() + max(0.0, self.opts.audio_lead)
        else:
            self.t0 = time.monotonic() - self.elapsed_base
            self.audio.resume()

    def _seek_to(self, pos: float) -> None:
        pos = self._clamp_pos(pos)
        if self.paused:
            self.audio.stop()
            self.audio_needs_restart = self.audio.enabled
            self._begin_from(pos, restart_audio=False)
            self._present(self.next_frame)
        else:
            self._begin_from(pos, restart_audio=True)
        self._update_status(force=True)

    def _seek_fraction(self, fraction: float) -> None:
        fraction = min(1.0, max(0.0, fraction))
        if self.info.duration is not None:
            self._seek_to(self.info.duration * fraction)
        elif fraction == 0.0:
            self._seek_to(0.0)

    def _change_volume(self, delta: int) -> None:
        if not self.audio.enabled:
            return
        self.muted = False
        self.volume = max(0, min(100, self.volume + delta))
        self.audio.set_volume(self.volume, self.current_pos())

    def _toggle_mute(self) -> None:
        if not self.audio.enabled:
            return
        self.muted = not self.muted
        self.audio.set_volume(0 if self.muted else self.volume, self.current_pos())
