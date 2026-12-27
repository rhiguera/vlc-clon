# vlc-clon

Reproductor de video para la **línea de comandos / terminal**. Reproduce formatos
estándar (mp4, mkv, webm, avi, mov, …) dibujando cada fotograma dentro de la
terminal, con audio sincronizado y controles interactivos.

Está escrito en Python 3 (solo biblioteca estándar) y delega la decodificación en
`ffmpeg`/`ffprobe` y el sonido en `ffplay`.

## Renderizado

- **Por defecto: half-blocks Unicode con color de 24 bits.** Cada celda de la
  terminal muestra dos píxeles verticales usando el carácter `▀`: el color de
  texto es el píxel superior y el color de fondo el inferior. Así se obtiene el
  doble de resolución vertical que con un carácter por píxel y píxeles
  prácticamente cuadrados (una celda de terminal es ~2 veces más alta que ancha).
  El tamaño se adapta a la ventana manteniendo la relación de aspecto (con
  bandas vacías si hace falta; nunca se deforma la imagen).
- **`--ascii`**: un carácter por celda según la luminancia (` .:-=+*#%@`),
  monocromo. **`--ascii-color`** colorea cada carácter con su color original.
  Útil en terminales sin color verdadero o para un aspecto más "retro".

La salida se escribe en la *pantalla alternativa* de la terminal, con el cursor
oculto y sin ajuste de línea, de modo que al salir se restaura el contenido
previo de la terminal.

## Requisitos

- Python 3.9 o superior (probado con 3.12).
- `ffmpeg` y `ffprobe` en el `PATH` (imprescindibles).
- `ffplay` en el `PATH` para el audio (suele venir con ffmpeg). Sin él se
  reproduce en silencio.
- Una terminal con soporte de color de 24 bits para el modo por defecto
  (xterm, kitty, alacritty, GNOME Terminal, Konsole, WezTerm, iTerm2, Windows
  Terminal, etc.). Si no lo tiene, usa `--ascii`.

En Debian/Ubuntu: `sudo apt install ffmpeg`.

## Uso

```bash
./vlc-clon video.mp4
./vlc-clon --ascii video.mp4
./vlc-clon --start 1:30 --volume 70 --loop serie.mkv
./vlc-clon --no-audio --fps 24 pelicula.webm
```

También funciona como módulo (desde el directorio del proyecto):
`python3 -m vlc_clon video.mp4`.

Para invocarlo desde cualquier directorio, crea un enlace simbólico:

```bash
mkdir -p ~/.local/bin
ln -s "$PWD/vlc-clon" ~/.local/bin/vlc-clon
```

Si el nombre del archivo empieza por `-`, sepáralo con `--`:
`./vlc-clon -- -video-raro.mp4`.

## Controles

| Tecla | Acción |
| --- | --- |
| `espacio` / `p` | Pausar / reanudar |
| `←` / `→` (o `h` / `l`) | Retroceder / avanzar 5 s |
| `Mayús+←` / `Mayús+→` (o `H` / `L`, `RePág` / `AvPág`) | Retroceder / avanzar 30 s |
| `0`–`9` | Saltar al 0 %, 10 %, …, 90 % del video |
| `Inicio` / `Fin` | Ir al principio / final |
| `+` / `-` (o `↑` / `↓`) | Subir / bajar volumen (de 5 en 5) |
| `m` | Silenciar / reactivar |
| `q` / `Esc` / `Ctrl+C` | Salir |

La última fila muestra una barra de estado con el estado (`PLAY`/`PAUSA`), el
tiempo actual y total, una barra de progreso, el porcentaje, el volumen y una
ayuda breve de teclas. Al redimensionar la ventana, el video se reajusta y la
reproducción continúa desde donde estaba.

La terminal siempre se restaura al salir (también con `Ctrl+C`, `SIGTERM` o si
el archivo termina).

## Opciones

```
uso: vlc-clon [-h] [--ascii] [--ascii-color] [--fps N] [--no-audio]
              [--volume 0-100] [--start T] [--loop] [--audio-lead SEG]
              [--version] archivo
```

| Opción | Descripción |
| --- | --- |
| `archivo` | Archivo de video a reproducir |
| `--ascii` | Renderizado ASCII monocromo en lugar de half-blocks |
| `--ascii-color` | Renderizado ASCII coloreado con el color original |
| `--fps N` | FPS máximos de renderizado (por defecto 30). Si el video tiene más, se muestrea; si tiene menos, se respeta su tasa |
| `--no-audio` | Reproducir sin sonido |
| `--volume 0-100` | Volumen inicial (por defecto 100) |
| `--start T` | Inicio en segundos (`90`), `mm:ss` (`1:30`) o `hh:mm:ss` (`0:01:30.5`) |
| `--loop` | Repetir el video al terminar |
| `--audio-lead SEG` | Margen de arranque para `ffplay` (por defecto 0.15 s); ajústalo si el audio se adelanta o retrasa |
| `--version` | Mostrar versión |

## Cómo funciona

```
ffprobe ──► MediaInfo (duración, fps, aspecto, rotación, pistas)
                │
                ▼
ffmpeg -ss T -i archivo -vf "fps=N,scale=W:H" -f rawvideo -pix_fmt rgb24
                │  fotogramas RGB24 por una tubería
                ▼
render.py ──► secuencias ANSI (▀ + SGR 24 bits) ──► terminal (pantalla alternativa)
                ▲
ffplay -nodisp -ss T (solo audio) ◄── reloj monotónico + teclado + SIGWINCH
```

- **Geometría** (`render.py`): se calcula el mayor rectángulo centrado de la
  relación de aspecto del video que cabe en `columnas × (2 × filas_disponibles)`
  píxeles virtuales. `ffmpeg` escala exactamente a ese tamaño y el renderizador
  lo coloca en su posición; el resto de la pantalla queda vacío.
- **Temporización** (`player.py`): el reloj es `time.monotonic()`. El fotograma
  `i` se presenta en `t0 + i / fps`. Si la terminal es demasiado lenta y un
  fotograma llega con más de un periodo de retraso, se descarta para no acumular
  desfase respecto al audio.
- **Reserva**: al arrancar (y al buscar) se lee el primer fotograma antes de
  poner en marcha el reloj, para que el tiempo de arranque de `ffmpeg` no cuente
  como retraso. `--audio-lead` da a `ffplay` ese margen para inicializar su
  salida de audio antes de que empiece el reloj de video.
- **Pausa**: congela el reloj y detiene `ffplay` con `SIGSTOP`; al reanudar se
  envía `SIGCONT` y se recoloca `t0` para continuar exactamente donde estaba.
  Se puede buscar y cambiar el volumen estando en pausa (se muestra el
  fotograma del nuevo punto).
- **Búsqueda**: `-ss` antes de `-i` en `ffmpeg`/`ffplay` (búsqueda rápida y
  precisa), reiniciando ambos procesos en la nueva posición.
- **Redimensionado**: se maneja `SIGWINCH`, se recalcula la geometría y se
  reinicia el decodificador en la posición actual.
- **Rotación y SAR**: `ffprobe` informa de la relación de aspecto de píxel y de
  la rotación (video de móvil); `ffmpeg` autorrota y la geometría usa el aspecto
  mostrado.

## Limitaciones

- La resolución está acotada por el tamaño de la terminal: cada celda son dos
  píxeles. En una terminal de 80×24 se ve aproximadamente un video de 61×46
  píxeles en 4:3.
- No se muestran subtítulos ni menús de DVD/Blu-ray.
- Solo se reproduce la primera pista de video y la primera de audio que elija
  `ffmpeg`/`ffplay`.
- El audio depende de que `ffplay` pueda abrir el dispositivo de sonido. Si no
  puede, el video sigue reproduciéndose y la barra muestra `audio no disp.`.
- La sincronía audio/video se basa en relojes de pared; el margen
  `--audio-lead` es una aproximación al tiempo de arranque de `ffplay`. Si notas
  desfase constante, súbelo o bájalo.
- No usa protocolos gráficos (Sixel, Kitty graphics): apuesta por half-blocks
  con ANSI estándar, compatible con casi cualquier terminal moderno.

## Pruebas

```bash
python3 -m unittest discover -s tests -v
```

- `tests/test_vlc_clon.py` incluye pruebas unitarias (tiempos, geometría,
  renderizadores con reconstrucción exacta de píxeles, lector de teclas) y de
  integración en un pseudo-terminal real: reproducción, fin de video, pausa,
  búsqueda, bucle, ASCII, redimensionado, terminales diminutas, `SIGTERM` y
  errores de CLI. Las de integración generan videos de prueba con `ffmpeg`.

## Estructura

```
vlc-clon                 lanzador ejecutable
vlc_clon/
├── cli.py               argumentos y punto de entrada
├── probe.py             inspección con ffprobe
├── decoder.py           proceso ffmpeg → fotogramas RGB24
├── audio.py             proceso ffplay (volumen, pausa, parada)
├── render.py            geometría, half-blocks, ASCII y barra de estado
├── terminal.py          modo raw, pantalla alternativa, tamaño, SIGWINCH
├── input.py             teclado y secuencias de escape
└── player.py            reloj, sincronización, teclas y bucle principal
tests/test_vlc_clon.py   pruebas unitarias y de integración
```
