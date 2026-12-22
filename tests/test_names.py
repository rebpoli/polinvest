from __future__ import annotations

import pytest

from polinvest.gui.optimizer_page import describe
from polinvest.market.names import fund_nickname


@pytest.mark.parametrize(
    ("name", "nick"),
    [
        ("TREND PÓS-FIXADO XP SEGUROS PREV FUNDO DE INVESTIMENTO EM COTAS RENDA FIXA "
         "RESPONSABILIDADE LIMITADA", "TREND PÓS-FIXADO"),
        ("TREND IBOVESPA 100 XP SEGUROS PREV FIC DE FI FINANCEIRO EM AÇÕES", "TREND IBOVESPA 100"),
        ("KINEA PREV XP SEGUROS IPCA FUNDO DE INVESTIMENTO EM COTAS RENDA FIXA", "KINEA IPCA"),
        ("TREND PÓS II XP SEGUROS PREVIDENCIÁRIO FC MULT…", "TREND PÓS II"),  # rótulo já cortado
        ("FUNDO DE INVESTIMENTO RENDA FIXA", "FUNDO DE INVESTIMENTO RENDA FIXA"),  # nada sobra
        ("", ""),
    ],
)  # fmt: skip
def test_fund_nickname(name: str, nick: str) -> None:
    assert fund_nickname(name) == nick
    assert len(fund_nickname(name * 3)) <= 32


def test_describe_uses_nicknames_for_funds() -> None:
    labels = {"FI:123": "TREND B50 PREV XP SEGUROS FUNDO DE INVESTIMENTO EM COTAS"}
    assert describe({"FI:123": 0.6, "CDI": 0.4}, labels) == "60% TREND B50 · 40% CDI"
    assert describe({"FI:999": 1.0}) == "100% FI:999"  # sem nome: fica a chave


def test_pie_html_groups_small_slices(qapp: object) -> None:
    from polinvest.gui.pie import pie_html

    out = pie_html([(f"A{i}", 0.1) for i in range(10)], max_slices=4)
    assert out.count("data:image/png;base64,") == 1
    assert "Outros" in out and "70%" in out
    assert pie_html([]) == ""


def test_volcharts_windows() -> None:
    import pandas as pd

    from polinvest.gui.volcharts import windows

    lv = pd.Series([1.0 * 1.01**i for i in range(30)])
    w = windows(lv, 1, 12)
    assert w.shape == (13, 30 - 12) and abs(w.iloc[-1, 0] - 1.01**12) < 1e-12
    assert windows(lv, 3, 12).empty
