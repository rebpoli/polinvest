"""Escolha do backend gráfico do Qt (gui.app._pick_platform)."""

from pathlib import Path

import pytest

from polinvest.gui import app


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
