"""Carteira dos fundos (CDA CVM): leitura, abertura de fundos investidos e eixo Crédito."""

from __future__ import annotations

import io
import zipfile

import pandas as pd

from polinvest.data.sources import cvm
from polinvest.market import fund_portfolio as fp

HEAD = (
    "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;DENOM_SOCIAL;DT_COMPTC;TP_APLIC;TP_ATIVO;VL_MERC_POS_FINAL"
)


def _zip() -> bytes:
    blc1 = [HEAD + ";TP_TITPUB;DT_VENC",
            "C;22.222.222/0001-22;MASTER;2026-08-31;Títulos Públicos;Título público federal;900;LETRAS FINANCEIRAS DO TESOURO;2029-03-01",
            "C;22.222.222/0001-22;MASTER;2026-08-31;Operações Compromissadas;Título público federal;100;;"]  # fmt: skip
    blc2 = [HEAD + ";CNPJ_FUNDO_CLASSE_COTA;NM_FUNDO_CLASSE_SUBCLASSE_COTA",
            "C;11.111.111/0001-11;FIC;2026-08-31;Cotas de Fundos;Fundo;980;22.222.222/0001-22;MASTER",
            "C;33.333.333/0001-33;CRED;2026-08-31;Cotas de Fundos;Fundo;300;44.444.444/0001-44;ABC FIDC"]  # fmt: skip
    blc6 = [HEAD + ";EMISSOR",
            "C;33.333.333/0001-33;CRED;2026-08-31;Debêntures;Debênture simples;500;EMPRESA X",
            "C;33.333.333/0001-33;CRED;2026-08-31;Debêntures;Debênture simples;-5;EMPRESA Y"]  # fmt: skip
    blc5 = [HEAD + ";EMISSOR",
            "C;33.333.333/0001-33;CRED;2026-08-31;Depósitos a prazo e outros títulos de IF;CDB;200;BANCO Z"]  # fmt: skip
    blc8 = [HEAD + ";DS_ATIVO",
            "C;11.111.111/0001-11;FIC;2026-08-31;Disponibilidades;Outros;20;Disponibilidade",
            "C;11.111.111/0001-11;FIC;2026-08-31;Valores a pagar;Outros;50;Taxa"]  # fmt: skip
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, lines in (
            ("BLC_1", blc1),
            ("BLC_2", blc2),
            ("BLC_5", blc5),
            ("BLC_6", blc6),
            ("BLC_8", blc8),
        ):
            zf.writestr(f"cda_fi_{name}_202608.csv", "\r\n".join(lines).encode("latin-1"))
        zf.writestr("cda_fi_PL_202608.csv", "x;y\n1;2")
    return buf.getvalue()


def test_parse_cda_buckets_and_skips() -> None:
    pos = cvm.parse_cda(_zip())
    by = pos.groupby(["fund_id", "bucket"])["value"].sum()
    assert by[("22222222000122", "SOB")] == 1000  # título público + compromissada lastreada
    assert by[("11111111000111", "FUNDO")] == 980 and by[("11111111000111", "CAIXA")] == 20
    assert ("11111111000111", "OUTRO") not in by  # valores a pagar ficam de fora
    assert by[("33333333000133", "CRED")] == 500  # valor negativo é descartado
    assert "LFT 2029" in set(pos["label"])
    fidc = pos[pos["child"] == "44444444000144"].iloc[0]
    assert bool(fidc["fidc_like"])


def test_look_through_and_credit_axis() -> None:
    summary, top = fp.summarize(fp.latest_positions([cvm.parse_cda(_zip())]))
    s = summary.set_index("fund_id")
    fic = s.loc["11111111000111"]  # FIC herda a carteira do master: 98% títulos públicos + 2% caixa
    assert abs(fic["SOB"] - 0.98) < 1e-9 and fic["levels"] == 1 and fic["credito"] == "Soberano"
    cred = s.loc["33333333000133"]  # debêntures + FIDC (sem carteira, pelo nome) = crédito
    assert cred["credito"] == "Crédito privado" and abs(cred["CRED"] - 0.8) < 1e-9
    assert set(top[top["fund_id"] == "11111111000111"]["label"]) >= {"LFT 2029"}


def test_latest_month_per_fund() -> None:
    a = pd.DataFrame({"fund_id": ["1", "2"], "date": [pd.Timestamp("2026-08-31").date()] * 2,
                      "bucket": "SOB", "label": "x", "child": "", "fidc_like": False, "value": 1.0})  # fmt: skip
    b = a.iloc[:1].assign(date=pd.Timestamp("2026-10-31").date(), bucket="CRED")
    out = fp.latest_positions([a, b])
    assert set(zip(out["fund_id"], out["bucket"], strict=True)) == {("1", "CRED"), ("2", "SOB")}


def test_credit_from_anbima_when_no_portfolio() -> None:
    from polinvest.market.fund_rating import guess_credit

    assert guess_credit(None, None, None, "Renda Fixa Duração Baixa Soberano")[0] == "Soberano"
    assert (
        guess_credit(None, None, None, "Renda Fixa Duração Livre Crédito Livre")[0]
        == "Crédito privado"
    )
    assert (
        guess_credit("Misto", "da renda fixa: ...", None, "Soberano")[0] == "Misto"
    )  # carteira manda


def test_type_follows_portfolio() -> None:
    from datetime import date

    from polinvest.market.fund_rating import by_portfolio

    d = date(2026, 10, 31)
    code, why = by_portfolio("RF-CP", "classe oficial: renda fixa crédito livre", "Soberano", d,
                             "FUNDO X RF CRÉDITO PRIVADO", "DI de um dia", 0.0005)  # fmt: skip
    assert code == "RF-DI" and "carteira CVM (10/2026)" in why and "títulos públicos" in why
    assert by_portfolio("RF-CP", "", "Bancário", d, "X IPCA", "", 0.03)[0] == "RF-IPCA"
    assert by_portfolio("RF-CP", "", "Soberano", d, "X", "", 0.03)[0] == "RF-LP"
    assert by_portfolio("RF-DI", "", "Crédito privado", d, "X", "", 0.001)[0] == "RF-CP"
    assert by_portfolio("RF-CP", "", "Misto", d, "X", "", 0.001)[0] == "RF-CP"  # misto continua
    assert by_portfolio("RF-CP", "", None, None, "X", "", 0.001)[0] == "RF-CP"  # sem carteira
