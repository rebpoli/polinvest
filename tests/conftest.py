import os
from collections.abc import Iterator
from pathlib import Path

import pytest

# GUI sem tela (CI e testes locais)
os.environ["QT_QPA_PLATFORM"] = "offscreen"


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Nenhum teste toca a base real do usuário."""
    path = tmp_path / "polinvest-data"
    monkeypatch.setenv("POLINVEST_DATA_DIR", str(path))
    yield path


@pytest.fixture(autouse=True)
def no_leftover_jobs() -> Iterator[None]:
    """Tarefas em segundo plano de um teste (calibração do Perfil, universo do Simulador…)
    não podem continuar rodando no teste seguinte nem no fim da sessão."""
    yield
    from polinvest.gui import workers

    assert workers.wait_all(30_000), "tarefa em segundo plano não terminou em 30 s"
