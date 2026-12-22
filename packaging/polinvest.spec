# -*- mode: python ; coding: utf-8 -*-
# Empacotamento com PyInstaller (modo pasta): `pyinstaller packaging/polinvest.spec`.
# Gera dist/Polinvest/ com o app (Polinvest, sem console) e o comando de terminal (polinvest).
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
WIN = sys.platform == "win32"

# pyqtgraph: sem os exemplos (abrem janelas ao importar: num build sem tela derrubam o
# PyInstaller), o OpenGL e o Jupyter, que o app não usa
_SKIP = (".examples", ".opengl", ".jupyter")
hidden = collect_submodules("polinvest") + collect_submodules(
    "pyqtgraph", filter=lambda name: not any(s in name for s in _SKIP)
)
datas = collect_data_files("pyqtgraph") + [
    (str(ROOT / "LICENSE"), "."),
    (str(ROOT / "DISCLAIMER.md"), "."),
    (str(ROOT / "README.md"), "."),
    (str(ROOT / "PRIVACY.md"), "."),
    (str(ROOT / "CODE_SIGNING_POLICY.md"), "."),
]
# o pyqtgraph tenta outros bindings do Qt; só usamos o PySide6
excludes = ["PyQt5", "PyQt6", "PySide2", "tkinter", "matplotlib", "IPython", "pytest",
            "pyqtgraph.examples", "pyqtgraph.opengl", "pyqtgraph.jupyter"]


def analysis(script):
    return Analysis(
        [str(ROOT / "packaging" / script)],
        pathex=[str(ROOT / "src")],
        hiddenimports=hidden,
        datas=datas,
        excludes=excludes,
        noarchive=False,
    )


gui_a = analysis("polinvest_gui.py")
cli_a = analysis("polinvest_cli.py")
MERGE((gui_a, "polinvest_gui", "Polinvest"), (cli_a, "polinvest_cli", "polinvest"))

gui_exe = EXE(
    PYZ(gui_a.pure),
    gui_a.scripts,
    [],
    exclude_binaries=True,
    name="Polinvest",
    console=False,
    upx=False,
)
cli_exe = EXE(
    PYZ(cli_a.pure),
    cli_a.scripts,
    [],
    exclude_binaries=True,
    name="polinvest" if not WIN else "polinvest-cli",
    console=True,
    upx=False,
)
COLLECT(
    gui_exe,
    gui_a.binaries,
    gui_a.datas,
    cli_exe,
    cli_a.binaries,
    cli_a.datas,
    name="Polinvest",
    upx=False,
)
