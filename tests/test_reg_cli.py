from __future__ import annotations

from pathlib import Path

import pytest

from polinvest import cli
from polinvest.data import update


def test_reg_lock_is_exclusive(tmp_path: Path) -> None:
    a, b = update.RegLock(tmp_path), update.RegLock(tmp_path)
    assert a.acquire()
    assert not b.acquire() and b.held_elsewhere()
    a.release()
    assert not b.held_elsewhere() and b.acquire()
    b.release()


def test_cli_regulamentos_runs_once_and_respects_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("POLINVEST_DATA_DIR", str(tmp_path))
    calls: list[object] = []

    def fake_loop(db: object, say: object, **_kw: object) -> dict[str, int]:
        calls.append(db)
        return {"ok": 3, "parcial": 1}

    monkeypatch.setattr(update, "run_regulation_loop", fake_loop)
    assert cli.main(["data", "regulamentos"]) == 0
    assert len(calls) == 1
    assert "4 fundos consultados, 3 com taxa lida" in capsys.readouterr().out
    held = update.RegLock(tmp_path)
    assert held.acquire()
    try:
        assert cli.main(["data", "regulamentos"]) == 1  # outro robô rodando
        assert "já está rodando" in capsys.readouterr().out
    finally:
        held.release()
