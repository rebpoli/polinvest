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


def test_style_analysis_and_benchmark() -> None:
    import numpy as np

    from polinvest.market import fund_style as fs

    weeks = pd.date_range("2024-01-05", periods=120, freq="W-FRI")
    rng = np.random.default_rng(1)
    rets = {k: rng.normal(0.001, 0.01 if k != "CDI" else 0.0001, len(weeks)) for k in fs.FACTORS}
    rets["CDI"] = np.full(len(weeks), 0.0025)
    idx = pd.DataFrame({k: 100 * np.exp(np.cumsum(v)) for k, v in rets.items()}, index=weeks)
    idx["IMAB"] = idx["IMAB5"]
    di = 100 * np.exp(np.cumsum(rets["CDI"] + rng.normal(0, 0.0001, len(weeks))))
    mix = 100 * np.exp(
        np.cumsum(0.6 * rets["IMAB5"] + 0.4 * rets["IBOV"] + rng.normal(0, 0.0005, len(weeks)))
    )
    funds = pd.DataFrame(
        {"DI": di, "MIX": mix, "NOVO": np.r_[np.full(100, np.nan), di[:20]]}, index=weeks
    )
    out = fs.analyze(
        fs.StyleInputs(funds, idx, {"DI": "DI de um dia", "MIX": "Ibovespa"})
    ).set_index("fund_id")
    assert out.loc["DI", "bench"] == "CDI" and not out.loc["DI", "bench_diverge"]
    assert abs(out.loc["MIX", "w_IMAB5"] - 0.6) < 0.1 and abs(out.loc["MIX", "w_IBOV"] - 0.4) < 0.1
    assert out.loc["MIX", "bench"] == "IBOV"  # declarado e confirmado (40% em ações)
    assert pd.isna(out.loc["NOVO"].get("bench"))  # menos de 1 ano: sem índice
    assert fs.declared_benchmark("Índice de Mercado Andima todas NTN-B") == "IMAB"
    assert (
        fs.declared_benchmark("IMA-B 5") == "IMAB5"
        and fs.declared_benchmark("DI de um dia") == "CDI"
    )


def test_fee_history_from_registry_archive() -> None:
    import io
    import zipfile

    from polinvest.data.sources import cvm

    adm = (
        "CNPJ_FUNDO;DT_REG;TAXA_ADM;INF_TAXA_ADM;DT_INI_TAXA_ADM\n"
        "11.111.111/0001-11;2010-01-01;2.000000000000;;2015-01-01\n"
        "11.111.111/0001-11;2010-01-01;1.000000000000;;2021-05-01\n"  # a mais recente vale
        "22.222.222/0001-22;2010-01-01;;mínimo de R$ 20.000,00 por ano: 0,40% a.a;2019-03-01\n"
        "33.333.333/0001-33;2010-01-01;;R$ 5.000,00 por mês;2019-03-01\n"  # só reais: descarta
    )
    perf = "CNPJ_FUNDO;DT_REG;VL_TAXA_PERFM;DS_TAXA_PERFM;DT_INI_TAXA_PERFM\n11.111.111/0001-11;x;20;;2021-05-01\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("cad_fi_hist_taxa_adm.csv", adm.encode("latin-1"))
        zf.writestr("cad_fi_hist_taxa_perfm.csv", perf.encode("latin-1"))
    out = cvm.parse_fee_history(buf.getvalue()).set_index("fund_id")
    assert (
        out.loc["11111111000111", "taxa_adm"] == 1.0
        and out.loc["11111111000111", "taxa_perf"] == 20
    )
    assert str(out.loc["11111111000111", "desde"]) == "2021-05-01"
    assert out.loc["22222222000122", "taxa_adm"] == 0.4 and out.loc["22222222000122", "taxa_texto"]
    assert "33333333000133" not in out.index


def test_prefers_month_without_confidential_positions() -> None:
    from datetime import date

    from polinvest.market.fund_portfolio import latest_positions, open_positions, summarize

    def month(d: date, rows: list[tuple[str, str, str, float]]) -> pd.DataFrame:
        return pd.DataFrame(
            [{"fund_id": f, "date": d, "bucket": b, "label": lab, "child": "", "fidc_like": False, "value": v}
             for f, b, lab, v in rows]
        )  # fmt: skip

    aug = month(date(2026, 8, 31), [("M", "SOB", "NTN-B 2050", 80.0), ("M", "SOB", "LFT 2029", 20.0),
                                    ("A", "SOB", "LFT 2027", 10.0)])  # fmt: skip
    nov = month(date(2026, 11, 30), [("M", "SOB", "Posição confidencial (Títulos Públicos)", 80.0),
                                     ("M", "SOB", "LFT 2029", 20.0), ("A", "SOB", "LFT 2028", 10.0),
                                     ("C", "CONF", "Posição confidencial (Ações)", 5.0)])  # fmt: skip
    pos = open_positions([aug, nov])
    picked = pos.drop_duplicates("fund_id").set_index("fund_id")["date"]
    assert picked["M"] == date(2026, 8, 31)  # novembro 80% sigiloso: usa agosto, já liberado
    assert picked["A"] == date(2026, 11, 30)  # aberto: o mais recente
    assert picked["C"] == date(2026, 11, 30)  # sem mês aberto: o mais recente mesmo assim
    # resumo pelo mês mais recente (novembro), maiores posições pela última carteira aberta
    summary, top = summarize(latest_positions([aug, nov]), pos)
    m = summary.set_index("fund_id").loc["M"]
    assert m["date"] == date(2026, 11, 30) and m["detail_date"] == date(2026, 8, 31)
    assert abs(m["sigilo"] - 0.8) < 1e-9 and abs(m["SOB"] - 1.0) < 1e-9
    assert top[top.fund_id == "M"].iloc[0]["label"] == "NTN-B 2050"  # detalhe sem "confidencial"
