"""Pruebas de vlc-clon: unitarias y de integración (con pseudo-terminal).

Ejecutar con:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import fcntl
import io
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vlc_clon.audio import AudioPlayer  # noqa: E402
from vlc_clon.cli import main, parse_time  # noqa: E402
from vlc_clon.input import KeyReader  # noqa: E402
from vlc_clon.probe import ProbeError, probe  # noqa: E402
from vlc_clon.render import (  # noqa: E402
    AsciiRenderer,
    BlockRenderer,
    Layout,
    compute_layout,
    fmt_time,
    format_status,
)

PLAYER = str(ROOT / "vlc-clon")
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
BLOCK = "▀".encode()
LEAVE_SEQ = b"\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l"
SGR_RE = re.compile(rb"\x1b\[[0-9;]*m")


# --------------------------------------------------------------------------- #
# Utilidades de prueba
# --------------------------------------------------------------------------- #
def run_pty(
    args: list[str],
    *,
    size: tuple[int, int] = (80, 24),
    script: tuple[tuple[float, object], ...] = (),
    timeout: float = 15.0,
) -> tuple[int, bytes, float]:
    """Ejecuta vlc-clon dentro de un pseudo-terminal y le envía eventos.

    Cada evento de `script` es (segundos_desde_el_inicio, accion) donde accion
    puede ser bytes (se escriben en la terminal), ("resize", cols, rows) o
    ("signal", signum).
    """
    master, slave = pty.openpty()

    def set_size(cols: int, rows: int) -> None:
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def make_controlling_tty() -> None:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    set_size(*size)
    env = os.environ.copy()
    env["TERM"] = "xterm-256color"
    proc = subprocess.Popen(
        [PLAYER, *args],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        close_fds=True,
        env=env,
        start_new_session=True,
        preexec_fn=make_controlling_tty,
    )
    os.close(slave)

    out = bytearray()
    events = sorted(script, key=lambda item: item[0])
    index = 0
    started = time.monotonic()
    try:
        while True:
            now = time.monotonic() - started
            while index < len(events) and now >= events[index][0]:
                event = events[index][1]
                if isinstance(event, tuple) and event[0] == "resize":
                    set_size(event[1], event[2])
                elif isinstance(event, tuple) and event[0] == "signal":
                    proc.send_signal(event[1])
                else:
                    os.write(master, event)  # type: ignore[arg-type]
                index += 1
            ready, _, _ = select.select([master], [], [], 0.01)
            if ready:
                try:
                    data = os.read(master, 65536)
                except OSError:
                    data = b""
                out += data
            if now > timeout:
                proc.kill()
                break
            if proc.poll() is not None:
                # Vaciar lo que quede pendiente en el maestro.
                drained_until = time.monotonic() + 0.2
                while time.monotonic() < drained_until:
                    ready, _, _ = select.select([master], [], [], 0.03)
                    if not ready:
                        break
                    try:
                        data = os.read(master, 65536)
                    except OSError:
                        break
                    if not data:
                        break
                    out += data
                break
    finally:
        try:
            os.close(master)
        except OSError:
            pass
    rc = proc.wait()
    return rc, bytes(out), time.monotonic() - started


STATUS_PREFIX = b"\x1b[0m\x1b[48;2;26;28;36m\x1b[38;2;228;230;236m"


def status_texts(out: bytes, rows: int = 24) -> list[str]:
    """Textos de la barra de estado en el orden en que se mostraron."""
    pattern = re.compile(
        rb"\x1b\[" + str(rows).encode() + rb";1H" + re.escape(STATUS_PREFIX) + rb"([^\x1b]*)"
    )
    return [m.group(1).decode("ascii") for m in pattern.finditer(out)]


def frame_count(out: bytes) -> int:
    """Número de fotogramas de video dibujados (cada uno empieza en \x1b[H)."""
    return out.count(b"\x1b[H")


TOKEN_RE = re.compile(rb"(\x1b\[([0-9;]*)m)|(" + re.escape(BLOCK) + rb")|( )")


def decode_block_frame(rendered: bytes, layout: Layout) -> list[list[tuple | None]]:
    """Reconstruye la rejilla de celdas (fg, bg) a partir de la salida ANSI."""
    assert rendered.startswith(b"\x1b[H")
    lines = rendered[3:].split(b"\r\n")
    assert len(lines) == layout.video_rows, (len(lines), layout.video_rows)
    grid: list[list[tuple | None]] = []
    for line in lines:
        fg = bg = None
        cells: list[tuple | None] = []
        for match in TOKEN_RE.finditer(line):
            if match.group(1):
                params = match.group(2).split(b";")
                i = 0
                while i < len(params):
                    p = params[i]
                    if p == b"0":
                        fg = bg = None
                        i += 1
                    elif p in (b"38", b"48"):
                        _, _, rr, gg, bb = params[i:i + 5]
                        value = (int(rr), int(gg), int(bb))
                        if p == b"38":
                            fg = value
                        else:
                            bg = value
                        i += 5
                    else:
                        i += 1
            elif match.group(3):
                cells.append((fg, bg))
            else:
                cells.append(None)
        assert len(cells) == layout.cols, (len(cells), layout.cols)
        grid.append(cells)
    return grid


# --------------------------------------------------------------------------- #
# Pruebas unitarias
# --------------------------------------------------------------------------- #
class CliHelpersTest(unittest.TestCase):
    def test_parse_time(self) -> None:
        self.assertEqual(parse_time("90"), 90.0)
        self.assertEqual(parse_time("1:30"), 90.0)
        self.assertEqual(parse_time("0:01:30.5"), 90.5)
        self.assertEqual(parse_time(" 2:00 "), 120.0)
        for bad in ("", "-1", "1:xx", "1:2:3:4", "::", "nan", "inf"):
            with self.assertRaises(ValueError, msg=bad):
                parse_time(bad)

    def test_fmt_time(self) -> None:
        self.assertEqual(fmt_time(0), "00:00")
        self.assertEqual(fmt_time(-5), "00:00")
        self.assertEqual(fmt_time(59.9), "00:59")
        self.assertEqual(fmt_time(3599), "59:59")
        self.assertEqual(fmt_time(3600), "1:00:00")
        self.assertEqual(fmt_time(3661), "1:01:01")

    def test_format_status(self) -> None:
        text = format_status(pos=30, duration=120, paused=False, vol_label="vol 100%", width=80)
        self.assertEqual(len(text), 80)
        self.assertIn("PLAY ", text)
        self.assertIn("00:30 / 02:00", text)
        self.assertIn("vol 100%", text)
        self.assertIn("25%", text)

        paused = format_status(pos=60, duration=None, paused=True, vol_label="mute", width=50)
        self.assertEqual(len(paused), 50)
        self.assertIn("PAUSA", paused)
        self.assertIn("mute", paused)
        self.assertIn("--:--", paused)

        narrow = format_status(pos=0, duration=10, paused=False, vol_label="sin audio", width=12)
        self.assertEqual(len(narrow), 12)
        self.assertEqual(format_status(pos=0, duration=10, paused=False, vol_label="x", width=1), " ")

    def test_cli_missing_file_and_bad_args(self) -> None:
        completed = subprocess.run(
            [PLAYER, "/ruta/que/no/existe.mp4"], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(completed.returncode, 1)
        self.assertIn("no existe", completed.stderr)

        completed = subprocess.run(
            [PLAYER, "x.mp4", "--fps", "0"], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(completed.returncode, 2)
        self.assertIn("FPS", completed.stderr)

        completed = subprocess.run(
            [PLAYER, "--version"], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(completed.returncode, 0)
        self.assertIn("vlc-clon", completed.stdout)

    def test_main_returns_2_when_not_tty(self) -> None:
        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
            with mock.patch("sys.stdin.isatty", return_value=False), \
                 mock.patch("sys.stdout.isatty", return_value=False), \
                 mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertEqual(main([tmp.name]), 2)
            self.assertIn("terminal interactiva", err.getvalue())


class KeyReaderTest(unittest.TestCase):
    def _reader(self) -> tuple[KeyReader, int]:
        read_fd, write_fd = os.pipe()

        def safe_close(fd: int) -> None:
            try:
                os.close(fd)
            except OSError:
                pass

        self.addCleanup(safe_close, read_fd)
        self.addCleanup(safe_close, write_fd)
        return KeyReader(read_fd), write_fd

    def test_single_keys_and_sequences(self) -> None:
        reader, writer = self._reader()
        os.write(writer, b"q l\r\x03\x1b[C\x1b[D\x1b[A\x1b[B\x1b[1;2C\x1b[5~")
        keys = reader.poll(0.2)
        self.assertEqual(
            keys,
            ["q", "space", "l", "enter", "ctrl-c", "right", "left", "up", "down",
             "shift-right", "pgup"],
        )

    def test_split_escape_sequence(self) -> None:
        reader, writer = self._reader()
        os.write(writer, b"\x1b[")
        self.assertEqual(reader.poll(0.02), [])  # secuencia incompleta: ni tecla ni 'esc'
        os.write(writer, b"C")
        self.assertEqual(reader.poll(0.1), ["right"])

    def test_lone_escape(self) -> None:
        reader, writer = self._reader()
        os.write(writer, b"\x1b")
        self.assertEqual(reader.poll(0.05), ["esc"])

    def test_eof(self) -> None:
        reader, writer = self._reader()
        os.close(writer)
        self.assertEqual(reader.poll(0.1), ["eof"])


class LayoutTest(unittest.TestCase):
    def test_layout_invariants(self) -> None:
        sizes = [(80, 24), (120, 40), (40, 12), (10, 3), (100, 30), (1, 1), (200, 60)]
        aspects = [16 / 9, 4 / 3, 1.0, 9 / 16, 21 / 9, 2.39]
        for cols, rows in sizes:
            for aspect in aspects:
                for ascii_mode in (False, True):
                    lay = compute_layout(cols, rows, aspect, ascii_mode=ascii_mode)
                    self.assertEqual(lay.status, rows >= 4)
                    self.assertEqual(lay.video_rows, rows - 1 if rows >= 4 else rows)
                    self.assertGreaterEqual(lay.w, 1)
                    self.assertLessEqual(lay.w, cols)
                    self.assertGreaterEqual(lay.hc, 1)
                    self.assertLessEqual(lay.hc, lay.video_rows)
                    self.assertEqual(lay.x0, (cols - lay.w) // 2)
                    self.assertEqual(lay.y0, (lay.video_rows - lay.hc) // 2)
                    self.assertEqual(lay.frame_w, lay.w)
                    self.assertEqual(lay.frame_h, lay.hc if ascii_mode else 2 * lay.hc)
                    if cols >= 8 and rows >= 5:
                        # El aspecto renderizado no debe desviarse más de ~1 celda.
                        rendered = lay.w / (2 * lay.hc)
                        tolerance = 0.35 if ascii_mode else 0.35
                        self.assertAlmostEqual(rendered, aspect, delta=tolerance * max(1.0, aspect))

    def test_known_layouts(self) -> None:
        lay = compute_layout(80, 24, 4 / 3)
        self.assertTrue(lay.status)
        self.assertEqual(lay.video_rows, 23)
        self.assertEqual(lay.w, 61)
        self.assertEqual(lay.hc, 23)
        self.assertEqual((lay.x0, lay.y0), (9, 0))

        # Muy apaisado: manda el ancho y se centra verticalmente.
        wide = compute_layout(80, 40, 3.0)
        self.assertEqual(wide.w, 80)
        self.assertEqual(wide.x0, 0)
        self.assertGreater(wide.y0, 0)

        # Muy vertical: manda el alto y se centra horizontalmente.
        tall = compute_layout(80, 40, 0.3)
        self.assertEqual(tall.hc, 39)
        self.assertGreater(tall.x0, 0)


class RendererTest(unittest.TestCase):
    # 4x2 píxeles colocados en una terminal de 6x4 (3 filas de video) en (1,1).
    LAYOUT = Layout(cols=6, rows=4, status=True, video_rows=3, x0=1, y0=1,
                    w=4, hc=1, frame_w=4, frame_h=2)
    FRAME = bytes([
        255, 0, 0,    0, 255, 0,    0, 0, 255,    255, 255, 255,   # fila superior
        0, 0, 0,      255, 255, 0,  0, 255, 255,  255, 0, 255,     # fila inferior
    ])

    def test_block_renderer_roundtrip(self) -> None:
        rendered = BlockRenderer().render(self.FRAME, self.LAYOUT)
        grid = decode_block_frame(rendered, self.LAYOUT)
        blank = b"\x1b[0m" + b" " * 6
        lines = rendered[3:].split(b"\r\n")
        self.assertEqual(lines[0], blank)
        self.assertEqual(lines[2], blank)
        self.assertEqual(SGR_RE.sub(b"", lines[1]), b" " + BLOCK * 4 + b" ")
        expected_top = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)]
        expected_bottom = [(0, 0, 0), (255, 255, 0), (0, 255, 255), (255, 0, 255)]
        for col in range(6):
            cell = grid[1][col]
            if 1 <= col <= 4:
                x = col - 1
                self.assertEqual(cell, (expected_top[x], expected_bottom[x]))
            else:
                self.assertIsNone(cell)
        self.assertTrue(all(cell is None for cell in grid[0]))
        self.assertTrue(all(cell is None for cell in grid[2]))

    def test_block_renderer_exact_sgr(self) -> None:
        rendered = BlockRenderer().render(self.FRAME, self.LAYOUT)
        self.assertIn(b"\x1b[38;2;255;0;0m\x1b[48;2;0;0;0m" + BLOCK, rendered)
        self.assertIn(b"\x1b[38;2;0;255;0m\x1b[48;2;255;255;0m" + BLOCK, rendered)
        self.assertIn(b"\x1b[38;2;255;255;255m\x1b[48;2;255;0;255m" + BLOCK, rendered)

    def test_ascii_renderer(self) -> None:
        layout = Layout(cols=6, rows=4, status=True, video_rows=3, x0=1, y0=1,
                        w=4, hc=1, frame_w=4, frame_h=1)
        frame = bytes([0, 0, 0, 255, 255, 255, 128, 128, 128, 64, 64, 64])
        rendered = AsciiRenderer().render(frame, layout)
        lines = rendered[3:].split(b"\r\n")
        # ' ' (0) '@' (255) '=' (128) ':' (64), con relleno a ambos lados.
        self.assertEqual(lines, [b"\x1b[0m      ", b"\x1b[0m  @=:\x1b[0m ", b"\x1b[0m      "])

        colored = AsciiRenderer(color=True).render(frame, layout)
        colored_lines = colored[3:].split(b"\r\n")
        self.assertEqual([SGR_RE.sub(b"", l) for l in colored_lines],
                         [SGR_RE.sub(b"", l) for l in lines])
        self.assertIn(b"\x1b[38;2;255;255;255m@", colored)
        self.assertIn(b"\x1b[38;2;64;64;64m:", colored)


class AudioPlayerTest(unittest.TestCase):
    def test_disabled_player_does_nothing(self) -> None:
        player = AudioPlayer(None, "x.mp4", enabled=False)
        player.start(0.0)
        player.pause()
        player.resume()
        player.set_volume(50, 0.0)
        player.check()
        player.stop()
        self.assertFalse(player.enabled)
        self.assertIsNone(player.proc)

    def test_failed_ffplay_is_detected(self) -> None:
        false_bin = shutil.which("false")
        if not false_bin:
            self.skipTest("no se encontró el binario 'false'")
        player = AudioPlayer(false_bin, "x.mp4", enabled=True)
        player.start(0.0)
        time.sleep(0.15)
        player.check()
        self.assertTrue(player.failed)
        player.stop()

    def test_pause_resume_volume_and_stop(self) -> None:
        tmpdir = tempfile.mkdtemp(prefix="vlc-clon-fake-ffplay-")
        self.addCleanup(shutil.rmtree, tmpdir, True)
        fake = os.path.join(tmpdir, "fake_ffplay")
        with open(fake, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\nexec sleep 30\n")
        os.chmod(fake, 0o755)

        def proc_state(pid: int) -> str | None:
            try:
                with open(f"/proc/{pid}/stat", encoding="ascii") as handle:
                    return handle.read().rsplit(")", 1)[1].split()[0]
            except OSError:
                return None

        player = AudioPlayer(fake, "x.mp4", enabled=True, volume=80)
        player.start(1.0)
        self.assertIsNotNone(player.proc)
        time.sleep(0.15)
        self.assertIsNone(player.proc.poll())

        player.pause()
        self.assertTrue(player.paused)
        time.sleep(0.1)
        state = proc_state(player.proc.pid)
        if state is not None:
            self.assertEqual(state, "T")  # detenido con SIGSTOP

        player.resume()
        self.assertFalse(player.paused)
        time.sleep(0.1)
        state = proc_state(player.proc.pid)
        if state is not None:
            self.assertNotEqual(state, "T")

        old_proc = player.proc
        player.set_volume(50, 2.0)  # reinicia ffplay en la nueva posición
        self.assertEqual(player.volume, 50)
        self.assertIsNot(player.proc, old_proc)
        self.assertIsNotNone(old_proc.poll())  # el proceso anterior fue terminado

        player.stop()
        self.assertIsNone(player.proc)


@unittest.skipUnless(HAVE_FFMPEG, "requiere ffmpeg y ffprobe")
class ProbeTest(unittest.TestCase):
    tmpdir = ""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmpdir = tempfile.mkdtemp(prefix="vlc-clon-probe-")
        cls.clip = os.path.join(cls.tmpdir, "clip.mp4")
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=1",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
             "-c:a", "aac", "-shortest", cls.clip],
            check=True, capture_output=True, timeout=60,
        )
        cls.silent = os.path.join(cls.tmpdir, "silent.mp4")
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=24000/1001:duration=1",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", cls.silent],
            check=True, capture_output=True, timeout=60,
        )
        cls.audio_only = os.path.join(cls.tmpdir, "audio.m4a")
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
             "-c:a", "aac", cls.audio_only],
            check=True, capture_output=True, timeout=60,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def test_probe_clip(self) -> None:
        info = probe(self.clip)
        self.assertEqual((info.width, info.height), (160, 120))
        self.assertAlmostEqual(info.display_aspect, 4 / 3, places=3)
        self.assertEqual(info.fps, 25.0)
        self.assertEqual(info.fps_fraction, "25/1")
        self.assertTrue(info.has_audio)
        self.assertTrue(info.has_video)
        self.assertIsNotNone(info.duration)
        self.assertAlmostEqual(info.duration or 0, 1.0, delta=0.1)

    def test_probe_fractional_fps_without_audio(self) -> None:
        info = probe(self.silent)
        self.assertFalse(info.has_audio)
        self.assertEqual(info.fps_fraction, "24000/1001")
        self.assertAlmostEqual(info.fps, 23.976023976, places=5)

    def test_probe_rejects_invalid_inputs(self) -> None:
        with self.assertRaises(ProbeError):
            probe(self.audio_only)
        bogus = os.path.join(self.tmpdir, "bogus.mp4")
        with open(bogus, "wb") as handle:
            handle.write(b"esto no es un video")
        with self.assertRaises(ProbeError):
            probe(bogus)
        with self.assertRaises(ProbeError):
            probe(os.path.join(self.tmpdir, "no-existe.mp4"))


@unittest.skipUnless(HAVE_FFMPEG, "requiere ffmpeg y ffprobe")
class IntegrationTest(unittest.TestCase):
    """Pruebas de extremo a extremo con pseudo-terminal."""

    tmpdir = ""
    clip = ""
    long_clip = ""
    audio_only = ""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmpdir = tempfile.mkdtemp(prefix="vlc-clon-test-")
        cls.clip = os.path.join(cls.tmpdir, "clip.mp4")       # 3 s, 25 fps, 160x120, con audio
        cls.long_clip = os.path.join(cls.tmpdir, "long.mp4")  # 8 s, 15 fps, sin audio
        cls.audio_only = os.path.join(cls.tmpdir, "audio.m4a")
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=3",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
             "-c:a", "aac", "-shortest", cls.clip],
            check=True, capture_output=True, timeout=60,
        )
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=15:duration=8",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", cls.long_clip],
            check=True, capture_output=True, timeout=60,
        )
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
             "-c:a", "aac", cls.audio_only],
            check=True, capture_output=True, timeout=60,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    # -- utilidades -----------------------------------------------------------
    def _assert_clean_exit(self, rc: int, out: bytes) -> None:
        self.assertEqual(rc, 0)
        self.assertIn(b"\x1b[?1049h", out)   # entró en pantalla alternativa
        self.assertIn(b"\x1b[?25l", out)     # ocultó el cursor
        self.assertTrue(out.endswith(LEAVE_SEQ), out[-40:])

    # -- pruebas --------------------------------------------------------------
    def test_play_and_quit(self) -> None:
        rc, out, elapsed = run_pty([self.clip, "--no-audio"], script=((0.7, b"q"),))
        self._assert_clean_exit(rc, out)
        self.assertLess(elapsed, 5.0)
        self.assertGreaterEqual(frame_count(out), 4)
        self.assertIn(BLOCK, out)
        self.assertIn(b"\x1b[38;2;", out)          # color verdadero
        self.assertGreater(out.count(b"\x1b[48;2;"), 10)
        statuses = status_texts(out)
        self.assertTrue(statuses)
        self.assertTrue(all(len(s) == 80 for s in statuses))
        self.assertTrue(any("PLAY " in s and "00:03" in s for s in statuses))
        self.assertIn("sin audio", statuses[0])

    def test_plays_until_end(self) -> None:
        # clip dura 3 s; empezando en 2.0 quedan ~1 s de reproducción.
        rc, out, elapsed = run_pty([self.clip, "--no-audio", "--start", "2.0"], script=())
        self._assert_clean_exit(rc, out)
        self.assertGreater(elapsed, 0.9)
        self.assertLess(elapsed, 4.0)
        frames = frame_count(out)
        self.assertGreaterEqual(frames, 20)   # ~25 fps durante 1 s
        self.assertLessEqual(frames, 40)

    def test_pause_freezes_playback_until_resumed(self) -> None:
        # clip de 3 s: pausa en 0.5 y reanudación en 1.4 -> termina ~0.9 s más tarde.
        rc, out, elapsed = run_pty(
            [self.clip, "--no-audio", "--start", "0.5"],
            script=((0.4, b" "), (1.3, b" ")),
        )
        self._assert_clean_exit(rc, out)
        self.assertIn(b"PAUSA", out)
        # 2.5 s de video + 0.9 s de pausa + arranque
        self.assertGreater(elapsed, 3.0)
        self.assertLess(elapsed, 6.0)
        statuses = status_texts(out)
        paused = [i for i, s in enumerate(statuses) if s.startswith(" PAUSA")]
        self.assertTrue(paused)
        resumed = next(
            (i for i, s in enumerate(statuses) if i > paused[0] and s.startswith(" PLAY ")), None
        )
        self.assertIsNotNone(resumed)  # se reanudó
        # Mientras está en pausa el tiempo mostrado no debe avanzar.
        frozen = statuses[paused[0]].split()[1]
        self.assertTrue(
            all(s.split()[1] == frozen for s in statuses[paused[0]:resumed]),
            statuses[paused[0]:resumed],
        )

    def test_seek_keys(self) -> None:
        # long.mp4 dura 8 s a 15 fps: '5' -> 4 s, flecha izq (-5 s) -> 0 s, '7' -> 5.6 s
        rc, out, elapsed = run_pty(
            [self.long_clip, "--no-audio"],
            script=((0.5, b"5"), (1.0, b"\x1b[D"), (1.5, b"7"), (2.1, b"q")),
        )
        self._assert_clean_exit(rc, out)
        statuses = status_texts(out)
        i1 = next((i for i, s in enumerate(statuses) if re.search(r"PLAY  00:0[45] / 00:08", s)), None)
        self.assertIsNotNone(i1, statuses[:10])
        i2 = next((i for i, s in enumerate(statuses) if i > i1 and "PLAY  00:00 / 00:08" in s), None)
        self.assertIsNotNone(i2, statuses)
        i3 = next((i for i, s in enumerate(statuses) if i > i2 and re.search(r"PLAY  00:0[56] / 00:08", s)), None)
        self.assertIsNotNone(i3, statuses)
        # La barra de progreso acompaña al salto: 4 s -> ~50 %, 5.6 s -> ~70 %.
        for index, low, high in ((i1, 50, 60), (i3, 68, 79)):
            match = re.search(r"\[(#+)(-+)]\s+(\d+)%", statuses[index])
            self.assertIsNotNone(match, statuses[index])
            assert match is not None
            percent = int(match.group(3))
            self.assertGreaterEqual(percent, low)
            self.assertLessEqual(percent, high)
            self.assertEqual(len(match.group(1)) + len(match.group(2)), 10)
            self.assertLessEqual(abs(len(match.group(1)) - percent / 10), 0.6)

    def test_ascii_mode(self) -> None:
        rc, out, elapsed = run_pty(
            [self.clip, "--no-audio", "--ascii", "--start", "1.0"],
            script=((0.6, b"q"),),
        )
        self._assert_clean_exit(rc, out)
        self.assertNotIn(BLOCK, out)
        # La barra de estado contiene ':' y '%', así que miramos caracteres de la
        # rampa ASCII que no aparecen en ella.
        self.assertTrue(any(ch in out for ch in (b"#", b"@", b"*", b"=", b"+")))
        statuses = status_texts(out)
        self.assertTrue(statuses)
        self.assertTrue(all(len(s) == 80 for s in statuses))

    def test_ascii_color_mode(self) -> None:
        rc, out, _ = run_pty(
            [self.clip, "--no-audio", "--ascii-color", "--start", "1.0"],
            script=((0.5, b"q"),),
        )
        self._assert_clean_exit(rc, out)
        self.assertNotIn(BLOCK, out)
        # Además del estilo de la barra de estado, cada carácter lleva su color.
        self.assertGreater(out.count(b"\x1b[38;2;"), 100)

    def test_loop_restarts_playback(self) -> None:
        # clip de 3 s; al empezar en 2.6 s termina en ~0.4 s, pero --loop reinicia.
        rc, out, elapsed = run_pty(
            [self.clip, "--no-audio", "--loop", "--start", "2.6"],
            script=((1.8, b"q"),),
        )
        self._assert_clean_exit(rc, out)
        self.assertGreater(elapsed, 1.6)   # sin --loop habría salido en ~0.6 s
        statuses = status_texts(out)
        late = next((i for i, s in enumerate(statuses) if "PLAY  00:02 / 00:03" in s), None)
        self.assertIsNotNone(late, statuses[:10])
        restarted = next(
            (i for i, s in enumerate(statuses) if i > late and re.search(r"PLAY  00:0[01] / 00:03", s)),
            None,
        )
        self.assertIsNotNone(restarted, statuses)

    def test_resize_updates_geometry_and_status(self) -> None:
        rc, out, _ = run_pty(
            [self.clip, "--no-audio"],
            size=(80, 24),
            script=((0.4, ("resize", 60, 18)), (0.9, b"q")),
        )
        self._assert_clean_exit(rc, out)
        # La barra de estado pasa a dibujarse en la fila 18 con 60 columnas.
        self.assertIn(b"\x1b[18;1H", out)
        statuses_18 = status_texts(out, rows=18)
        self.assertTrue(statuses_18)
        self.assertTrue(all(len(s) == 60 for s in statuses_18))
        # Tras el cambio de tamaño ya no se dibuja la barra en la fila 24.
        first_18 = out.find(b"\x1b[18;1H")
        last_24 = out.rfind(b"\x1b[24;1H")
        self.assertGreaterEqual(first_18, 0)
        self.assertLess(last_24, first_18)

    def test_resize_while_paused_and_resume(self) -> None:
        rc, out, _ = run_pty(
            [self.clip, "--no-audio"],
            script=((0.4, b" "), (0.7, ("resize", 70, 20)), (1.1, b" "), (1.5, b"q")),
        )
        self._assert_clean_exit(rc, out)
        statuses = status_texts(out, rows=20)
        self.assertTrue(any(s.startswith(" PAUSA") for s in statuses))
        self.assertTrue(any(s.startswith(" PLAY ") for s in statuses))
        self.assertTrue(all(len(s) == 70 for s in statuses))

    def test_terminal_restored_on_sigterm_and_sigint(self) -> None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            rc, out, _ = run_pty(
                [self.clip, "--no-audio"],
                script=((0.5, ("signal", sig)),),
            )
            self._assert_clean_exit(rc, out)

    def test_ctrl_c_key_quits(self) -> None:
        rc, out, _ = run_pty([self.clip, "--no-audio"], script=((0.5, b"\x03"),))
        self._assert_clean_exit(rc, out)

    def test_tiny_terminal_does_not_crash(self) -> None:
        for cols, rows in ((10, 3), (5, 2), (1, 1)):
            rc, out, _ = run_pty(
                [self.clip, "--no-audio"],
                size=(cols, rows),
                script=((0.4, b"q"),),
                timeout=10.0,
            )
            self._assert_clean_exit(rc, out)

    def test_audio_only_file_reports_error(self) -> None:
        rc, out, _ = run_pty([self.audio_only], script=())
        self.assertEqual(rc, 1)
        self.assertIn("no contiene ninguna pista de video".encode(), out)
        self.assertNotIn(b"\x1b[?1049h", out)   # ni siquiera entró en pantalla alternativa


if __name__ == "__main__":
    unittest.main()
