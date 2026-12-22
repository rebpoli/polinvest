"""Ponto de entrada do executável de linha de comando (PyInstaller): polinvest data …"""

import sys

from polinvest.cli import main

if __name__ == "__main__":
    sys.exit(main())
