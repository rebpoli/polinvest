"""Leitura de regulamentos da CVM: execução do pdftotext."""

import pytest

from polinvest.data.sources import cvm_docs


def test_pdftotext_runs_without_console_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """No Windows, o pdftotext não pode abrir janela de terminal a cada PDF (o app é gráfico)."""
    seen: dict[str, object] = {}

    def fake_run(cmd: list[str], **kw: object) -> object:
        seen.update(kw)
        return type("R", (), {"stdout": b"texto"})()

    monkeypatch.setattr(cvm_docs, "pdftotext_available", lambda: True)
    monkeypatch.setattr(cvm_docs.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(cvm_docs.subprocess, "run", fake_run)
    assert cvm_docs.to_text(b"%PDF-1.4 ...") == "texto"
    assert seen["creationflags"] == 0x08000000
