"""Escolha do backend gráfico do Qt (gui.app._pick_platform)."""

import sys
from pathlib import Path

import pytest

from polinvest.gui import app

# o ajuste de Wayland/xcb só existe no Linux (no Windows o Qt escolhe sozinho)
linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="só no Linux")


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for var in ("QT_QPA_PLATFORM", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(app, "WSLG_RUNTIME", tmp_path / "wslg")
    return tmp_path


def test_respects_explicit_platform(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    app._pick_platform()
    assert app.os.environ["QT_QPA_PLATFORM"] == "offscreen"


@linux_only
def test_finds_wslg_socket_outside_xdg_runtime(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (env / "wslg").mkdir()
    (env / "wslg" / "wayland-0").touch()
    (env / "xdg").mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(env / "xdg"))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(app.ctypes.util, "find_library", lambda _: None)
    app._pick_platform()
    assert app.os.environ["WAYLAND_DISPLAY"] == str(env / "wslg" / "wayland-0")
    assert app.os.environ["QT_QPA_PLATFORM"] == "wayland;xcb"


@linux_only
def test_prefers_xcb_when_cursor_lib_present(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (env / "xdg").mkdir()
    (env / "xdg" / "wayland-0").touch()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(env / "xdg"))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("QT_QPA_PLATFORM", "xcb")
    monkeypatch.setattr(app.ctypes.util, "find_library", lambda _: "libxcb-cursor.so.0")
    app._pick_platform()
    assert app.os.environ["QT_QPA_PLATFORM"] == "xcb;wayland"


def test_no_wayland_leaves_env_untouched(env: Path) -> None:
    app._pick_platform()
    assert "QT_QPA_PLATFORM" not in app.os.environ


def test_not_linux_leaves_env_untouched(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app.sys, "platform", "win32")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    app._pick_platform()
    assert "QT_QPA_PLATFORM" not in app.os.environ
