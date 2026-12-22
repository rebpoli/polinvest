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
def yahoo_off_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """O Yahoo é ligado por padrão no app, mas os testes não usam a rede."""
    from polinvest.settings import Settings

    original = Settings.__init__

    def init(self: Settings, *args: object, **kwargs: object) -> None:
        kwargs.setdefault("enable_yahoo", False)
        original(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Settings, "__init__", init)


@pytest.fixture(autouse=True)
def no_auto_regulation(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tela Fundos busca na CVM o regulamento do fundo aberto: nos testes, nunca."""
    from polinvest.gui import funds

    monkeypatch.setattr(funds, "AUTO_REGULATION", False)


@pytest.fixture(autouse=True)
def no_prebuilt_base_download(monkeypatch: pytest.MonkeyPatch) -> None:
    """A base pronta vem do GitHub: nos testes, "indisponível" (quem precisa passa a sua)."""
    from polinvest.gui import main_window

    def unavailable(_store: object, _say: object) -> object:
        raise RuntimeError("base pronta indisponível nos testes")

    monkeypatch.setattr(main_window, "_default_seeder", unavailable)


@pytest.fixture(autouse=True)
def no_leftover_jobs() -> Iterator[None]:
    """Tarefas em segundo plano de um teste (calibração do Perfil, universo do Simulador…)
    não podem continuar rodando no teste seguinte nem no fim da sessão."""
    yield
    from polinvest.gui import workers

    assert workers.wait_all(30_000), "tarefa em segundo plano não terminou em 30 s"
