"""Cálculo de geometría y renderizado de fotogramas a secuencias ANSI."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Layout:
    """Distribución del video dentro de la terminal."""

    cols: int          # columnas totales de la terminal
    rows: int          # filas totales de la terminal
    status: bool       # ¿hay barra de estado en la última fila?
    video_rows: int    # filas disponibles para el video
    x0: int            # columna inicial del contenido
    y0: int            # fila (de celda) inicial del contenido
    w: int             # ancho del contenido en columnas
    hc: int            # alto del contenido en filas de celda
    frame_w: int       # ancho en píxeles del fotograma que entrega ffmpeg
    frame_h: int       # alto en píxeles del fotograma que entrega ffmpeg


def compute_layout(cols: int, rows: int, aspect: float, *, ascii_mode: bool = False) -> Layout:
    """Ajusta (centrado, sin deformar) un video de aspecto `aspect` a la terminal.

    Cada celda de terminal es aproximadamente el doble de alta que de ancha. El
    modo de semicuadras coloca 2 píxeles verticales por celda (píxeles
    cuadrados); el modo ASCII usa 1 carácter por celda, que ocupa lo mismo que
    esos 2 píxeles virtuales.
    """
    cols = max(1, int(cols))
    rows = max(1, int(rows))
    aspect = aspect if aspect > 0 else 16 / 9

    status = rows >= 4
    video_rows = rows - 1 if status else rows

    # Lienzo virtual: `cols` de ancho por `2 * video_rows` de alto (píxeles cuadrados).
    canvas_w = cols
    canvas_h = 2 * video_rows
    if canvas_w / canvas_h >= aspect:
        hc = video_rows
        w = int(2 * aspect * hc + 0.5)
    else:
        w = cols
        hc = int(w / (2 * aspect) + 0.5)
    w = max(1, min(cols, w))
    hc = max(1, min(video_rows, hc))

    x0 = (cols - w) // 2
    y0 = (video_rows - hc) // 2

    frame_w = w
    frame_h = hc if ascii_mode else 2 * hc
    return Layout(cols, rows, status, video_rows, x0, y0, w, hc, frame_w, frame_h)


class BlockRenderer:
    """Dibuja 2 píxeles por celda con '▀' (color de texto = arriba, fondo = abajo)."""

    def __init__(self) -> None:
        self._block = "▀".encode("utf-8")

    def render(self, frame: bytes | bytearray, layout: Layout) -> bytes:
        cols, vrows, x0, y0, w, hc = (
            layout.cols, layout.video_rows, layout.x0, layout.y0, layout.w, layout.hc,
        )
        row_bytes = w * 3
        reset = b"\x1b[0m"
        blank = reset + b" " * cols
        pad_left = (reset + b" " * x0) if x0 else b""
        right = cols - x0 - w
        pad_right = (reset + b" " * right) if right else b""

        fg_cache: dict[int, bytes] = {}
        bg_cache: dict[int, bytes] = {}
        block = self._block
        lines: list[bytes] = []
        for r in range(vrows):
            fr = r - y0
            if fr < 0 or fr >= hc:
                lines.append(blank)
                continue
            top = (2 * fr) * row_bytes
            bottom = top + row_bytes
            parts: list[bytes] = [pad_left] if pad_left else []
            for x in range(w):
                i = top + x * 3
                r1, g1, b1 = frame[i], frame[i + 1], frame[i + 2]
                key = (r1 << 16) | (g1 << 8) | b1
                fg = fg_cache.get(key)
                if fg is None:
                    fg = f"\x1b[38;2;{r1};{g1};{b1}m".encode()
                    fg_cache[key] = fg
                j = bottom + x * 3
                r2, g2, b2 = frame[j], frame[j + 1], frame[j + 2]
                key = (r2 << 16) | (g2 << 8) | b2
                bg = bg_cache.get(key)
                if bg is None:
                    bg = f"\x1b[48;2;{r2};{g2};{b2}m".encode()
                    bg_cache[key] = bg
                parts.extend((fg, bg, block))
            if pad_right:
                parts.append(pad_right)
            lines.append(b"".join(parts))
        return b"\x1b[H" + b"\r\n".join(lines)


_ASCII_RAMP = b" .:-=+*#%@"


class AsciiRenderer:
    """Dibuja un carácter por celda según la luminancia (opcionalmente a color)."""

    def __init__(self, color: bool = False) -> None:
        self.color = color

    def render(self, frame: bytes | bytearray, layout: Layout) -> bytes:
        cols, vrows, x0, y0, w, hc = (
            layout.cols, layout.video_rows, layout.x0, layout.y0, layout.w, layout.hc,
        )
        reset = b"\x1b[0m"
        blank = reset + b" " * cols
        pad_left = (reset + b" " * x0) if x0 else b""
        right = cols - x0 - w
        pad_right = (reset + b" " * right) if right else b""
        ramp = _ASCII_RAMP
        color = self.color

        out = bytearray(b"\x1b[H")
        for r in range(vrows):
            if r:
                out += b"\r\n"
            fr = r - y0
            if fr < 0 or fr >= hc:
                out += blank
                continue
            if pad_left:
                out += pad_left
            base = fr * w * 3
            for x in range(w):
                i = base + x * 3
                red, green, blue = frame[i], frame[i + 1], frame[i + 2]
                luma = (54 * red + 183 * green + 19 * blue) >> 8
                char = ramp[luma * (len(ramp) - 1) // 255]
                if color:
                    out += f"\x1b[38;2;{red};{green};{blue}m".encode()
                out.append(char)
            if pad_right:
                out += pad_right
        return bytes(out)


def make_renderer(*, ascii_mode: bool = False, ascii_color: bool = False):
    if ascii_mode:
        return AsciiRenderer(color=ascii_color)
    return BlockRenderer()


# -- barra de estado -----------------------------------------------------------

def fmt_time(seconds: float) -> str:
    total = int(max(0.0, seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_status(
    *,
    pos: float,
    duration: float | None,
    paused: bool,
    vol_label: str,
    width: int,
) -> str:
    """Texto plano (ASCII) de la barra de estado, de exactamente `width` columnas."""
    width = max(1, int(width))
    state = "PAUSA" if paused else "PLAY "
    current = fmt_time(pos)
    if duration:
        frac = min(1.0, max(0.0, pos / duration))
        total = fmt_time(duration)
    else:
        frac = 0.0
        total = "--:--"
    bar_width = 10
    filled = min(bar_width, int(frac * bar_width + 0.5))
    bar = "#" * filled + "-" * (bar_width - filled)
    percent = min(100, int(frac * 100 + 0.5))
    left = f" {state} {current} / {total} [{bar}] {percent:3d}%  {vol_label}"
    hints = "  |  espacio:pausa  <-/->:+-5s  +/-:vol  q:salir"
    if len(left) >= width:
        text = left[:width]
    elif len(left) + len(hints) <= width:
        text = left + hints
    else:
        text = left + hints[: width - len(left)]
    return text.ljust(width)


STATUS_STYLE = b"\x1b[0m\x1b[48;2;26;28;36m\x1b[38;2;228;230;236m"
