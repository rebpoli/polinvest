"""Robô de regulamentos (leitura das taxas) e taxa total com fundos investidos."""

from __future__ import annotations

import pandas as pd

from polinvest.data.sources.cvm_docs import merge, parse_fees
from polinvest.market.fund_fees import consolidate

BB_TABLE = """
      Artigo 1º - A ADMINISTRADORA, a GESTORA e o(s) distribuidor(es)
      receberão, pela prestação de seus serviços, remuneração anual, conforme tabela abaixo:

                    Taxa de Administração                        0,0800% a.a.

                        Taxa de Gestão                           0,3631% a.a.

                 Taxa Máxima de Distribuição                     0,8069% a.a.

                     TOTAL (Taxa Global)                         1,25% a.a.

      Não há taxa de performance.
"""
ITAU_SENTENCE = """
Taxas e Encargos
A taxa de administração é de 0,04% ao ano sobre o patrimônio líquido da classe.
A taxa de gestão é de 0,13% ao ano. As taxas máximas já incluídas as taxas de administração
e gestão das classes investidas.
"""
CAIXA_ZERO = """
TAXAS
Não serão cobradas taxa de administração, taxa de gestão, nem taxa máxima de distribuição.
"""
XP_GLOBAL = """
TAXAS
A taxa global é de 0,11% ao ano. A taxa global máxima é de 0,20% ao ano.
Não há taxa de performance.
"""
SPX_SAME = """
TAXAS
A taxa global da SUBCLASSE, bem como a taxa máxima global, é de 1,30% ao ano, e compreende as
taxas das classes investidas.
"""


def test_reads_fee_table() -> None:
    f = parse_fees(BB_TABLE)
    assert (f.adm, f.gestao, f.distrib_max, f.global_) == (0.08, 0.3631, 0.8069, 1.25)
    assert f.status == "ok" and f.total() == 1.25 and f.performance == "não há"


def test_reads_sentences_and_nested_clause() -> None:
    f = parse_fees(ITAU_SENTENCE)
    assert (f.adm, f.gestao, f.nested_included) == (0.04, 0.13, True)
    assert f.total() == 0.17


def test_zero_fees_and_global_with_max() -> None:
    assert parse_fees(CAIXA_ZERO).total() == 0.0
    xp = parse_fees(XP_GLOBAL)
    assert (xp.global_, xp.global_max, xp.total(), xp.total_max()) == (0.11, 0.2, 0.11, 0.2)
    spx = parse_fees(SPX_SAME)
    assert (spx.global_, spx.global_max, spx.nested_included) == (1.3, 1.3, True)


def test_annex_wins_over_regulation_and_unknown_text_fails() -> None:
    m = merge([parse_fees(XP_GLOBAL), parse_fees("Regulamento sem nenhuma taxa citada.")])
    assert m.global_ == 0.11 and m.status == "ok"
    assert parse_fees("Texto qualquer").status == "falhou"


def test_total_fee_adds_invested_funds_in_cascade() -> None:
    own = pd.DataFrame({
        "fund_id": ["FIC", "MASTER", "INCL", "LEAF"],
        "taxa": [0.5, 0.2, 1.0, 0.3], "src": ["lâmina"] * 4,
        "incluida": [False, False, True, False],
    })  # fmt: skip
    edges = pd.DataFrame({
        "fund_id": ["FIC", "FIC", "MASTER", "INCL"],
        "child": ["MASTER", "SEMTAXA", "LEAF", "MASTER"],
        "w": [0.8, 0.2, 1.0, 1.0],
    })  # fmt: skip
    out = consolidate(own, edges).set_index("fund_id")
    assert round(out.loc["MASTER", "taxa_total"], 4) == 0.5  # 0,2 + 0,3 do fundo que ele compra
    assert round(out.loc["FIC", "taxa_total"], 4) == 0.9  # 0,5 + 0,8 × 0,5 (cascata)
    assert round(out.loc["FIC", "cobertura"], 2) == 0.8  # 20% num fundo sem taxa conhecida
    assert "sem taxa conhecida em 20%" in out.loc["FIC", "aviso"]
    assert out.loc["INCL", "taxa_total"] == 1.0  # regulamento diz que a máxima já inclui
    assert "já inclui" in out.loc["INCL", "aviso"]
    assert out.loc["LEAF", "aviso"] == ""
