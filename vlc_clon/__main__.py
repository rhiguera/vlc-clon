"""Permite ejecutar el reproductor con `python3 -m vlc_clon`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
