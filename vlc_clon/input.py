"""Lectura y decodificación de pulsaciones de teclado (incluidas flechas)."""

from __future__ import annotations

import os
import select
import time

# Secuencias de escape más largas primero para que el emparejamiento sea correcto.
KEY_SEQUENCES: dict[bytes, str] = {
    b"\x1b[1;2A": "shift-up",
    b"\x1b[1;2B": "shift-down",
    b"\x1b[1;2C": "shift-right",
    b"\x1b[1;2D": "shift-left",
    b"\x1b[1;5A": "ctrl-up",
    b"\x1b[1;5B": "ctrl-down",
    b"\x1b[1;5C": "ctrl-right",
    b"\x1b[1;5D": "ctrl-left",
    b"\x1b[5~": "pgup",
    b"\x1b[6~": "pgdn",
    b"\x1b[1~": "home",
    b"\x1b[4~": "end",
    b"\x1b[7~": "home",
    b"\x1b[8~": "end",
    b"\x1b[H": "home",
    b"\x1b[F": "end",
    b"\x1b[A": "up",
    b"\x1b[B": "down",
    b"\x1b[C": "right",
    b"\x1b[D": "left",
    b"\x1bOA": "up",
    b"\x1bOB": "down",
    b"\x1bOC": "right",
    b"\x1bOD": "left",
    b"\x1bOH": "home",
    b"\x1bOF": "end",
    b"\x1b[Z": "shift-tab",
}
_SEQUENCES_BY_LENGTH = sorted(KEY_SEQUENCES, key=len, reverse=True)

SINGLE_BYTES: dict[bytes, str] = {
    b" ": "space",
    b"\r": "enter",
    b"\n": "enter",
    b"\t": "tab",
    b"\x7f": "backspace",
    b"\x08": "backspace",
    b"\x03": "ctrl-c",
    b"\x04": "ctrl-d",
    b"\x1a": "ctrl-z",
}


class KeyReader:
    """Convierte los bytes crudos de stdin en nombres de tecla."""

    def __init__(self, fd: int = 0) -> None:
        self.fd = fd
        self.buf = b""
        self.eof = False

    def poll(self, timeout: float | None = None) -> list[str]:
        """Espera hasta `timeout` segundos (None = indefinido) por teclas.

        Devuelve una lista de nombres de tecla; vacía si expiró el tiempo.
        """
        keys = self._drain()
        if keys or self.eof:
            return keys

        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if deadline is None:
                wait: float | None = None
            else:
                wait = deadline - time.monotonic()
                if wait <= 0:
                    return self._flush_lone_escape()
            try:
                ready, _, _ = select.select([self.fd], [], [], wait)
            except (InterruptedError, OSError):
                continue
            if not ready:
                return self._flush_lone_escape()
            try:
                data = os.read(self.fd, 1024)
            except BlockingIOError:
                continue
            except InterruptedError:
                continue
            except OSError:
                data = b""
            if not data:
                self.eof = True
                return ["eof"]
            self.buf += data
            keys = self._drain()
            if keys:
                return keys
            # Secuencia de escape incompleta: seguimos esperando hasta el deadline.

    def _flush_lone_escape(self) -> list[str]:
        if self.buf == b"\x1b":
            self.buf = b""
            return ["esc"]
        return []

    def _drain(self) -> list[str]:
        keys: list[str] = []
        while self.buf:
            if self.buf in KEY_SEQUENCES:
                keys.append(KEY_SEQUENCES[self.buf])
                self.buf = b""
                break
            matched = False
            for seq in _SEQUENCES_BY_LENGTH:
                if self.buf.startswith(seq):
                    keys.append(KEY_SEQUENCES[seq])
                    self.buf = self.buf[len(seq):]
                    matched = True
                    break
            if matched:
                continue
            # ¿Es el comienzo de una secuencia que aún no ha llegado completa?
            if len(self.buf) < 16 and any(seq.startswith(self.buf) for seq in KEY_SEQUENCES):
                break
            byte = self.buf[:1]
            self.buf = self.buf[1:]
            if byte in SINGLE_BYTES:
                keys.append(SINGLE_BYTES[byte])
            elif byte == b"\x1b":
                keys.append("esc")
            elif 32 <= byte[0] < 127:
                keys.append(chr(byte[0]))
            else:
                keys.append(f"byte-{byte[0]}")
        return keys
