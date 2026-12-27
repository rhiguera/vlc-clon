"""Gestión de la terminal: modo raw, pantalla alternativa y tamaño."""

from __future__ import annotations

import fcntl
import os
import shutil
import signal
import struct
import termios
import tty

ENTER_SEQ = b"\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[2J\x1b[H"
LEAVE_SEQ = b"\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l"


class Terminal:
    """Controla la terminal de entrada/salida mientras se reproduce el video."""

    def __init__(self, in_fd: int = 0, out_fd: int = 1) -> None:
        self.in_fd = in_fd
        self.out_fd = out_fd
        self.cols = 80
        self.rows = 24
        self.resized = False
        self._old_attrs: list | None = None
        self._old_winch = None
        self._active = False

    # -- tamaño ---------------------------------------------------------------
    def _query_size(self) -> tuple[int, int]:
        try:
            packed = fcntl.ioctl(self.out_fd, termios.TIOCGWINSZ, b"\0" * 8)
            rows, cols = struct.unpack("HHHH", packed)[:2]
            if rows > 0 and cols > 0:
                return cols, rows
        except OSError:
            pass
        size = shutil.get_terminal_size(fallback=(80, 24))
        return size.columns, size.lines

    def refresh_size(self) -> tuple[int, int]:
        self.cols, self.rows = self._query_size()
        return self.cols, self.rows

    # -- ciclo de vida --------------------------------------------------------
    def enter(self) -> None:
        if self._active:
            return
        if os.isatty(self.in_fd):
            self._old_attrs = termios.tcgetattr(self.in_fd)
            tty.setraw(self.in_fd, termios.TCSANOW)
        self.refresh_size()
        self._active = True

        # Un redimensionado de ventana solo marca una bandera; el bucle principal
        # la consume y recalcula la geometría.
        try:
            self._old_winch = signal.getsignal(signal.SIGWINCH)
            signal.signal(signal.SIGWINCH, self._on_winch)
            self.resized = True
        except (ValueError, OSError):
            self._old_winch = None
            self.resized = False

        self.write(ENTER_SEQ)

    def leave(self) -> None:
        if not self._active:
            return
        self._active = False
        try:
            self.write(LEAVE_SEQ)
        except OSError:
            pass
        if self._old_winch is not None:
            try:
                signal.signal(signal.SIGWINCH, self._old_winch)
            except (ValueError, OSError):
                pass
            self._old_winch = None
        if self._old_attrs is not None:
            try:
                termios.tcsetattr(self.in_fd, termios.TCSAFLUSH, self._old_attrs)
            except termios.error:
                pass
            self._old_attrs = None

    def __enter__(self) -> "Terminal":
        self.enter()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.leave()

    def _on_winch(self, signum, frame) -> None:  # pragma: no cover - señal
        self.resized = True

    def consume_resized(self) -> bool:
        if self.resized:
            self.resized = False
            return True
        return False

    # -- escritura ------------------------------------------------------------
    def write(self, data: bytes | str) -> None:
        if isinstance(data, str):
            data = data.encode()
        view = memoryview(data)
        written = 0
        while written < len(view):
            try:
                written += os.write(self.out_fd, view[written:])
            except InterruptedError:
                continue
    