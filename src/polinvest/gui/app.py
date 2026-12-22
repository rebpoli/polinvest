"""Ponto de entrada da GUI: `polinvest-gui`."""

from __future__ import annotations

import ctypes.util
import os
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from polinvest.gui import workers
from polinvest.gui.main_window import MainWindow
from polinvest.gui.theme import STYLESHEET
from polinvest.settings import Settings

WSLG_RUNTIME = Path("/mnt/wslg/runtime-dir")


def _wayland_socket() -> Path | None:
    """Localiza o socket Wayland. No WSL o XDG_RUNTIME_DIR às vezes não aponta para o
    diretório do WSLg; nesse caso usa o caminho absoluto do socket."""
    name = os.environ.get("WAYLAND_DISPLAY")
    if not name:
        return None
    if os.path.isabs(name):
        return Path(name) if Path(name).exists() else None
    for base in (os.environ.get("XDG_RUNTIME_DIR"), str(WSLG_RUNTIME)):
        if base and (Path(base) / name).exists():
            return Path(base) / name
    return None


def _pick_platform() -> None:
    """Escolhe o backend gráfico do Qt, respeitando escolhas explícitas diferentes de 'xcb'.

    O plugin xcb do Qt 6 exige libxcb-cursor0; sem ela, usa Wayland (WSLg) quando houver."""
    if not sys.platform.startswith("linux"):
        return  # Windows/macOS: o Qt escolhe sozinho
    current = os.environ.get("QT_QPA_PLATFORM", "")
    if current not in ("", "xcb"):
        return
    socket = _wayland_socket()
    if socket is None:
        return
    os.environ["WAYLAND_DISPLAY"] = str(socket)
    has_xcb_cursor = ctypes.util.find_library("xcb-cursor") is not None
    os.environ["QT_QPA_PLATFORM"] = "xcb;wayland" if has_xcb_cursor else "wayland;xcb"


def main() -> int:
    _pick_platform()
    from polinvest.data.maintenance import AppLock
    from polinvest.data.store import default_db_path

    app_lock = AppLock(default_db_path().parent)  # avisa a limpeza que o app está aberto
    app_lock.acquire()
    app = QApplication(sys.argv)
    app.setApplicationName("Polinvest")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLESHEET)
    window = MainWindow(Settings.load())
    window.show()
    code = app.exec()
    # tarefa ainda rodando quando o interpretador finaliza pode travar a saída
    workers.wait_all(5000)
    if window.restart_requested:
        restart()
    return code


def restart() -> None:
    """Reabre o app no mesmo processo (exec): conexões com a base já foram fechadas pelo Qt."""
    args = [sys.executable, "-m", "polinvest.gui.app", *sys.argv[1:]]
    os.execv(sys.executable, args)


if __name__ == "__main__":
    sys.exit(main())
