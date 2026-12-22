"""Robô de regulamentos: ritmo adaptativo, pedidos poupados e progresso (sem rede)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from polinvest.data import update
from polinvest.data.sources import cvm_docs
from polinvest.data.sources.cvm_docs import CvmDocsClient, Pacer, fetch_docs

ANNEX_OK = "Taxas\nTaxa de Administração   0,10% a.a.\nTOTAL (Taxa Global)   1,00% a.a.\n"
ANNEX_PARTIAL = "Remuneração\nA taxa máxima de gestão é de 2,00% ao ano.\n"
REG_TEXT = "Taxas\nTaxa de Administração   0,50% a.a.\n"


@pytest.fixture
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr("polinvest.data.sources.cvm_docs.time.sleep", slept.append)
    return slept


def test_pacer_adapts_within_bounds(no_sleep: list[float]) -> None:
    p = Pacer()
    assert p.interval == cvm_docs.PACE_MIN  # começa no limite medido da CVM (2 pedidos/s)
    p.busy(1)
    p.busy(1)  # o mesmo episódio (outro pedido em voo): não freia de novo
    assert p.interval == pytest.approx(cvm_docs.PACE_MIN * cvm_docs.PACE_BRAKE)
    assert p.busy_count == 2
    for _ in range(30):  # volta ao mínimo em poucas respostas boas, e não passa dele
        p.ok(0.2)
    assert p.interval == cvm_docs.PACE_MIN
    p._braked = -1e9
    p.busy(1, overload=True)  # 5xx/queda freia mais
    assert p.interval == pytest.approx(cvm_docs.PACE_MIN * cvm_docs.OVERLOAD_BRAKE)
    for _ in range(50):
        p._braked = -1e9
        p.busy(1)
    assert p.interval == cvm_docs.PACE_MAX
    p.interval = 1.0
    p.ok(cvm_docs.SLOW_S + 1)  # resposta lenta também freia
    assert p.interval > 1.0


def test_pacer_spaces_requests(no_sleep: list[float]) -> None:
    p = Pacer(interval=0.5)
    for _ in range(3):
        with p.slot():
            pass
    # o 1º sai na hora; os seguintes esperam ~0,5 s e ~1,0 s (contados do mesmo início)
    assert len(no_sleep) == 2
    assert no_sleep[0] == pytest.approx(0.5, abs=0.05)
    assert no_sleep[1] == pytest.approx(1.0, abs=0.05)
    assert p.requests == 3


def test_post_retries_busy_and_slows_down(no_sleep: list[float]) -> None:
    codes = iter([429, 503, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(codes), json=[{"id": 1}])

    pacer = Pacer()
    c = CvmDocsClient(httpx.Client(transport=httpx.MockTransport(handler)), pacer)
    assert c.find_class("1") == {"id": 1}
    assert pacer.busy_count == 2
    assert pacer.interval > cvm_docs.PACE_MIN  # ficou mais lento depois dos avisos
    # esperou antes de tentar de novo: pouco depois do 429, bem mais depois do 503
    assert no_sleep[0] == pytest.approx(cvm_docs.COOLDOWN, abs=0.05)
    assert no_sleep[1] == pytest.approx(2 * cvm_docs.OVERLOAD_WAIT, abs=0.05)


def test_post_retries_transport_errors(no_sleep: list[float]) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("lento", request=request)
        return httpx.Response(200, json=[])

    c = CvmDocsClient(httpx.Client(transport=httpx.MockTransport(handler)), Pacer())
    assert c.find_fund("1") is None
    assert calls["n"] == 2


class FakeClient:
    """Responde como a CVM, sem rede; anota os pedidos feitos."""

    def __init__(self, annex: str | None, annex_text: str, reg: str | None) -> None:
        self.annex, self.annex_text, self.reg = annex, annex_text, reg
        self.calls: list[str] = []

    def find_class(self, cnpj: str) -> dict[str, Any] | None:
        self.calls.append("class")
        return {"id": 1, "cnpjFundo": "F" + cnpj}

    def class_annexes(self, cls: dict[str, Any]) -> list[dict[str, Any]]:
        self.calls.append("annexes")
        return [{"nomeArquivoAnexo": self.annex, "ativo": True}] if self.annex else []

    def download_annex(self, cls: dict[str, Any], name: str) -> bytes:
        self.calls.append("get_annex")
        return self.annex_text.encode()

    def find_fund(self, cnpj: str) -> dict[str, Any] | None:
        self.calls.append("fund")
        return {"id": 2}

    def regulations(self, fund: dict[str, Any]) -> list[dict[str, Any]]:
        self.calls.append("regs")
        return [{"nomeArquivoRegulamento": self.reg, "ativo": True}] if self.reg else []

    def download_regulation(self, fund: dict[str, Any], name: str) -> bytes:
        self.calls.append("get_reg")
        return REG_TEXT.encode()


@pytest.fixture(autouse=True)
def plain_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cvm_docs, "to_text", lambda b: b.decode())


def _fetch(fake: FakeClient, known: set[str] | None = None) -> cvm_docs.FundDocs:
    return fetch_docs(fake, "123", known)  # type: ignore[arg-type]


def test_annex_with_fees_skips_regulation() -> None:
    fake = FakeClient("anexo.pdf", ANNEX_OK, "reg.pdf")
    docs = _fetch(fake)
    assert fake.calls == ["class", "annexes", "get_annex"]
    assert [n for _k, n, _v in docs.docs] == ["anexo.pdf"] and docs.texts == [ANNEX_OK]


def test_partial_annex_reads_regulation_too() -> None:
    fake = FakeClient("anexo.pdf", ANNEX_PARTIAL, "reg.pdf")
    docs = _fetch(fake)
    assert fake.calls[-3:] == ["fund", "regs", "get_reg"]
    assert docs.texts == [ANNEX_PARTIAL, REG_TEXT]  # anexo primeiro (tem prioridade)


def test_recheck_unchanged_annex_alone() -> None:
    fake = FakeClient("anexo.pdf", ANNEX_OK, "reg.pdf")
    docs = _fetch(fake, {"anexo.pdf"})
    assert fake.calls == ["class", "annexes"]  # só 2 pedidos numa revisão sem mudança
    r = update.read_regulation(fake, "123", {"anexo.pdf"})  # type: ignore[arg-type]
    assert r.status == "igual" and not docs.texts


def test_changed_regulation_rereads_annex_for_merge() -> None:
    fake = FakeClient("anexo.pdf", ANNEX_PARTIAL, "reg-novo.pdf")
    docs = _fetch(fake, {"anexo.pdf", "reg.pdf"})
    assert "get_reg" in fake.calls and "get_annex" in fake.calls
    assert docs.texts == [ANNEX_PARTIAL, REG_TEXT]


def test_unchanged_both_is_equal() -> None:
    fake = FakeClient("anexo.pdf", ANNEX_PARTIAL, "reg.pdf")
    r = update.read_regulation(fake, "123", {"anexo.pdf", "reg.pdf"})  # type: ignore[arg-type]
    assert r.status == "igual"
    assert "get_annex" not in fake.calls and "get_reg" not in fake.calls


def test_progress_head_rate_and_eta() -> None:
    assert update._reg_head(10, 18045, 2, 10.0) == (
        "Regulamentos na CVM: 10 de ~18.045 fundos consultados"
    )
    head = update._reg_head(1000, 18045, 60, 120.0)  # 30 fundos/min
    assert "≈ 30 fundos/min" in head and "faltam ~9 h" in head
    assert update._fmt_eta(30) == "30 min" and update._fmt_eta(3 * 1440) == "3 dias"


def test_download_404_is_empty_not_error(no_sleep: list[float]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    c = CvmDocsClient(httpx.Client(transport=httpx.MockTransport(handler)), Pacer())
    assert c.download_regulation({"id": 1}, "x.pdf") == b""


def test_candidates_prefer_user_funds(tmp_path: Path) -> None:
    from datetime import date

    from polinvest.data.store import DataStore
    from polinvest.market.portfolios import Holding, PortfolioLibrary, SavedPortfolio, Universe

    with DataStore(tmp_path / "polinvest.duckdb") as st:
        for fid, pl in (("111", 9e9), ("222", 5e9), ("333", 1e6)):
            st.con.execute(
                "INSERT INTO fund_stats (fund_id, first_date, last_date, pl) VALUES (?, ?, ?, ?)",
                [fid, date(2025, 1, 2), date(2026, 12, 1), pl],
            )
        assert st.regdoc_candidates(10) == ["111", "222", "333"]  # maior PL primeiro
        assert st.regdoc_candidates(10, prefer={"333"}) == ["333", "111", "222"]
        # só os de interesse (aceita o id com sufixo de classe)
        assert st.regdoc_candidates(10, only=["222-X", "333"]) == ["222", "333"]
        assert st.regdoc_candidates(10, only=[]) == []

    lib = PortfolioLibrary(tmp_path / "carteiras.json")
    lib.put(SavedPortfolio("Minha", [Holding("FI:333", 0.5), Holding("CDI", 0.5)]))
    lib.put_universe(Universe("U", [Holding("FI:222-1", 0.0)]))
    assert lib.fund_ids() == {"333", "222"}
    assert update._user_funds(tmp_path) == {"333", "222"}
    assert update._user_funds(tmp_path / "nada") == set()
