"""Ponto de entrada do executável do app (PyInstaller)."""

import sys

from polinvest.gui.app import main

if __name__ == "__main__":
    sys.exit(main())
