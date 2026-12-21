"""Fundos (CVM): leitura dos dois formatos do informe diário, cadastro, lâmina, estatísticas e tela."""

from __future__ import annotations

import io
import re
import zipfile
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from polinvest.data.sources import cvm
from polinvest.data.store import DataStore


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text.encode("latin-1"))
    return buf.getvalue()


NEW_HEAD = "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;ID_SUBCLASSE;DT_COMPTC;VL_TOTAL;VL_QUOTA;VL_PATRIM_LIQ;CAPTC_DIA;RESG_DIA;NR_COTST"
OLD_HEAD = (
    "TP_FUNDO;CNPJ_FUNDO;DT_COMPTC;VL_TOTAL;VL_QUOTA;VL_PATRIM_LIQ;CAPTC_DIA;RESG_DIA;NR_COTST"
)


def test_parse_daily_both_formats_and_drops_exclusive() -> None:
    new = "\n".join([
        NEW_HEAD,
        "CLASSES - FIF;11.111.111/0001-11;;2026-12-01;1;10.5;1000000;0;0;150",
        "CLASSES - FIF;11.111.111/0001-11;SUB1;2026-12-01;1;2.5;5000;0;0;3",
        "CLASSES - FIF;22.222.222/0001-22;;2026-12-01;1;7.0;9000;0;0;1",  # exclusivo
    ])  # fmt: skip
    df = cvm.parse_daily(_zip({"inf_diario_fi_202612.csv": new}))
    assert set(df["fund_id"]) == {"11111111000111", "11111111000111-SUB1"}
    old = "\n".join([OLD_HEAD, "FI;33.333.333/0001-33;2021-01-04;1;27.5;1095773.57;0;0;12"])
    kept = cvm.parse_daily(_zip({"inf_diario_fi_202612.csv": new}), keep={"22222222000122"})
    assert "22222222000122" in set(kept["fund_id"])  # previdência: seguradora é a única cotista
    df2 = cvm.parse_daily(_zip({"inf_diario_fi_202101.csv": old}))
    assert df2.iloc[0]["fund_id"] == "33333333000133" and df2.iloc[0]["quota"] == pytest.approx(
        27.5
    )
    assert df2.iloc[0]["date"] == date(2021, 1, 4) or pd.Timestamp(
        df2.iloc[0]["date"]
    ).date() == date(2021, 1, 4)


def test_parse_lamina_keeps_fees_and_risk() -> None:
    cols = ["TP_FUNDO_CLASSE", "CNPJ_FUNDO_CLASSE", "ID_SUBCLASSE", "DENOM_SOCIAL", "DT_COMPTC", "NM_FANTASIA",
            "ENDER_ELETRONICO", "OBJETIVO", "CLASSE_RISCO_ADMIN", "TAXA_ADM", "INVEST_INICIAL_MIN",
            "QT_DIA_CONVERSAO_COTA_RESGATE", "QT_DIA_PAGTO_RESGATE"]  # fmt: skip
    row = ["CLASSES - FIF", "11.111.111/0001-11", "", "FUNDO X", "2026-11-30", "Fundo X", "www.x.com.br",
           "Superar o CDI", "2", "0.5", "1000", "1", "1"]  # fmt: skip
    lam = cvm.parse_lamina(_zip({"lamina_fi_202611.csv": ";".join(cols) + "\n" + ";".join(row)}))
    r = lam.iloc[0]
    assert (
        r["fund_id"] == "11111111000111" and r["risco"] == 2 and r["taxa_adm"] == pytest.approx(0.5)
    )
    assert r["dias_cotizacao"] == 1 and r["objetivo"] == "Superar o CDI"


def _seed_store(store: DataStore) -> None:
    days = pd.bdate_range("2021-01-01", "2026-12-18")
    growth = np.cumprod(np.full(len(days), 1.0004))  # ~10,6% a.a.
    frame = pd.DataFrame({"fund_id": "11111111000111", "date": days.date, "quota": growth * 10, "pl": 5e8,
                          "holders": 1000, "inflow": 0.0, "outflow": 0.0})  # fmt: skip
    store.ingest_funds_daily("CVM_TESTE", frame)
    reg = pd.DataFrame([{
        "fund_id": "11111111000111", "name": "FUNDO TESTE RF", "kind": "FIF", "classe": "Renda Fixa",
        "classe_anbima": "Renda Fixa Duração Baixa", "benchmark": "CDI", "publico": "Público Geral",
        "exclusivo": False, "condominio": "Aberto", "situacao": "Em Funcionamento Normal", "gestor": "GESTORA X",
        "administrador": "ADM Y", "inicio": date(2021, 1, 1), "pl": 5e8, "taxa_adm": 0.5, "taxa_perf": None,
        "source": "teste",
    }])  # fmt: skip
    store.replace_fund_registry(reg)


def test_fund_stats_and_item(tmp_path: Path) -> None:
    from polinvest.market.items import load_item

    with DataStore(tmp_path / "f.duckdb") as store:
        _seed_store(store)
        assert store.compute_fund_stats() == 1
        df = store.funds_table()
        r = df.iloc[0]
        expected = 1.0004 ** len(pd.bdate_range(date(2025, 12, 19), date(2026, 12, 18))) - 1
        assert r["ret_12m"] == pytest.approx(expected, rel=0.02)
        assert r["vol_12m"] == pytest.approx(0.0, abs=1e-6) and r["max_dd_36m"] == pytest.approx(
            0.0, abs=1e-9
        )
        item = load_item("FI:11111111000111", store)
        assert item.label == "FUNDO TESTE RF" and not item.is_rate and len(item.close) > 1000


def test_funds_filter_and_page(qtbot: QtBot, tmp_path: Path) -> None:
    from polinvest.gui.funds import FundsPage, filter_funds
    from polinvest.gui.info_dock import describe_fund

    db = tmp_path / "f.duckdb"
    with DataStore(db) as store:
        _seed_store(store)
        store.compute_fund_stats()
        table = store.funds_table()
    assert len(filter_funds(table, "gestora x")) == 1
    assert len(filter_funds(table, "11111111")) == 1
    assert len(filter_funds(table, min_pl=1e9)) == 0
    page = FundsPage(db)
    qtbot.addWidget(page)
    added: list[str] = []
    page.add_to_chart.connect(added.append)
    page.ensure_loaded()
    qtbot.waitUntil(lambda: page.model.rowCount() == 1, timeout=3000)
    page._clicked(page.model.index(0, 0))  # coluna +
    assert added == ["FI:11111111000111"]
    page.set_active({"FI:11111111000111"})
    assert page.model.data(page.model.index(0, 0)) == "−"
    html = describe_fund("11111111000111", db)
    assert "FUNDO TESTE RF" in html and "GESTORA X" in html and "0,50 % a.a." in html


def test_months_between() -> None:
    assert cvm.months_between(date(2025, 11, 5), date(2026, 2, 1)) == [
        (2025, 11),
        (2025, 12),
        (2026, 1),
        (2026, 2),
    ]
    assert cvm.daily_url(2019).endswith("HIST/inf_diario_fi_2019.zip")
    assert cvm.daily_url(2026, 3).endswith("DADOS/inf_diario_fi_202603.zip")
    _ = timedelta


def test_funds_page_requests_scoped_update(qtbot: QtBot, tmp_path: Path) -> None:
    from polinvest.data.update import UpdateResult
    from polinvest.gui.main_window import MainWindow
    from polinvest.settings import Settings

    calls: list[list[str] | None] = []

    def updater(
        store: DataStore, progress: object, ids: list[str] | None = None
    ) -> list[UpdateResult]:
        calls.append(ids)
        return []

    w = MainWindow(Settings(), persist=False, auto_refresh=False, fetcher=lambda k, y: [],
                   db_path=tmp_path / "db.duckdb", updater=updater)  # fmt: skip
    qtbot.addWidget(w)
    w.funds.update_btn.click()
    qtbot.waitUntil(lambda: w.funds.update_btn.isEnabled() and bool(calls), timeout=5000)
    assert calls == [["FUNDOS"]]
    w.data_page.scope.setCurrentIndex(w.data_page.scope.findText("Ações e ETFs da B3 (cotações)"))
    w.data_page.update_btn.click()
    qtbot.waitUntil(lambda: len(calls) == 2 and w.data_page.update_btn.isEnabled(), timeout=5000)
    assert calls[1] == ["COTAHIST"]


def test_search_all_words_any_order_without_accents() -> None:
    from polinvest.gui.funds import filter_funds

    df = pd.DataFrame({
        "fund_id": ["11111111000111", "22222222000122", "33333333000133"],
        "name": ["ITAÚ PRIVILÈGE RENDA FIXA REFERENCIADO DI", "BB RENDA FIXA LONGO PRAZO", "VERDE AM MULTIMERCADO"],
        "gestor": ["ITAU UNIBANCO ASSET", "BB GESTAO", "VERDE ASSET"],
        "classe": ["Renda Fixa", "Renda Fixa", "Multimercados Livre"],
        "publico": "Público Geral", "pl": 1e9, "has_lamina": True,
    })  # fmt: skip
    assert list(filter_funds(df, "fixa itau")["fund_id"]) == ["11111111000111"]
    assert len(filter_funds(df, "renda fixa")) == 2
    assert len(filter_funds(df, "privilege di")) == 1
    assert len(filter_funds(df, "verde livre")) == 1
    assert len(filter_funds(df, "verde fixa")) == 0
    assert (
        len(filter_funds(df, "priv")) == 1 and len(filter_funds(df, "ixa")) == 0
    )  # início de palavra
    assert list(filter_funds(df, "22.222.222/0001")["fund_id"]) == ["22222222000122"]


def test_quick_filters_brands_names_and_copy(qtbot: QtBot) -> None:
    from PySide6.QtGui import QGuiApplication

    from polinvest.gui.funds import FundsPage, brand_of, filter_funds, quick_tags, short_name

    assert brand_of("ITAU UNIBANCO ASSET MANAGEMENT LTDA") == "Itaú"
    assert brand_of("BANCO BRADESCO S.A.") == "Bradesco"
    assert brand_of("BB GESTAO DE RECURSOS DTVM S.A") == "Banco do Brasil"
    assert brand_of("SUL AMÉRICA INVESTIMENTOS") == "SulAmérica"
    assert (
        short_name("ITAÚ X RENDA FIXA FUNDO DE INVESTIMENTO FINANCEIRO RESPONSABILIDADE LIMITADA")
        == "ITAÚ X RENDA FIXA FIF"
    )

    df = pd.DataFrame({
        "fund_id": ["1", "2", "3", "4"],
        "name": ["ITAÚ RENDA FIXA REFERENCIADO DI FIF", "XP AÇÕES FIA", "TREND PÓS II XP SEGUROS PREVIDENCIÁRIO",
                 "BB RENDA FIXA IPCA"],
        "gestor": ["ITAU UNIBANCO ASSET", "XP VISTA ASSET", "XP ALLOCATION", "BB GESTAO DE RECURSOS"],
        "classe": ["Renda Fixa Duração Baixa Grau de Invest.", "Ações Livre", "Previdência Multimercado Livre",
                   "Renda Fixa Indexados"],
        "benchmark": ["DI de um dia", "Ibovespa", "DI de um dia", "IPCA"],
        "publico": ["Público Geral", "Público Geral", "Previdência (via plano PGBL/VGBL)", "Público Geral"],
        "vol_12m": [0.002, 0.2, 0.004, 0.05], "pl": 1e9, "has_lamina": True,
        "first_date": [date(2015, 1, 2)] * 4, "last_date": [date(2026, 12, 18)] * 4,
    })  # fmt: skip
    df = df.assign(tipo=["RF-DI", "RV", "RF-DI", "RF-IPCA"], risco=[1, 5, 1, 3],
                   liquidez=["Diária (até D+1)"] * 4, liq_dias=[0.0, 30.0, 1.0, 1.0],
                   stars=pd.array([5, 3, 4, None], dtype="Int64"), score=[0.9, 0.5, 0.7, None])  # fmt: skip
    tags = quick_tags(df)
    assert list(tags["tag:RF-DI · pós/DI"]) == [True, False, True, False]
    assert list(tags["tag:Previdência"]) == [False, False, True, False]
    assert list(tags["tag:1 · Muito baixo"]) == [True, False, True, False]
    assert (
        set(filter_funds(df, quick={"Tipo": {"RV · ações"}, "Veículo": {"Previdência"}})["fund_id"])
        == set()
    )
    assert set(filter_funds(df, quick={"Tipo": {"RV · ações", "RF-DI · pós/DI"}})["fund_id"]) == {
        "1",
        "2",
        "3",
    }
    assert set(filter_funds(df, quick={"Gestor / banco": {"XP"}})["fund_id"]) == {"2", "3"}
    assert set(
        filter_funds(df, quick={"Gestor / banco": {"XP"}, "Risco": {"1 · Muito baixo"}})["fund_id"]
    ) == {"3"}

    page = FundsPage(loader=lambda: df.assign(ret_12m=0.1, ret_36m_aa=None, ret_60m_aa=None, max_dd_36m=-0.01,
                                              holders=10, taxa_adm=None, risco=None, dias_resgate=None))  # fmt: skip
    qtbot.addWidget(page)
    focused: list[str] = []
    page.focused.connect(focused.append)
    page.ensure_loaded()
    qtbot.waitUntil(lambda: page.model.rowCount() == 4, timeout=3000)
    page.quick.set_brand_checked("XP")
    assert page.model.rowCount() == 2
    page.table.selectRow(1)
    assert focused and focused[-1].startswith("FI:")  # seleção alimenta o painel Sobre
    idx = page.model.index(1, 1)
    page._double(idx)
    assert QGuiApplication.clipboard().text() == page.model.df.iloc[1]["name"]
    assert re.fullmatch(
        r"\d+,\d [★☆]{5}", page.model.data(page.model.index(0, 2))
    )  # nota 0–10 + estrelas
    page.quick.clear()
    assert page.model.rowCount() == 4


def test_effective_class_risk_liquidity() -> None:
    from polinvest.market.fund_rating import guess_class, guess_liquidity, guess_risk

    # previdência "multimercado" que na prática é DI (caso TREND PÓS II)
    code, why = guess_class("Previdência Multimercado Livre", "TREND PÓS II XP SEGUROS PREVIDENCIÁRIO FC MULTIMERCADO",
                            "DI de um dia", 0.001)  # fmt: skip
    assert code == "RF-DI" and "na prática" in why
    assert (
        guess_class("Multimercados Macro", "VERDE AM", "DI de um dia", 0.06)[0] == "MM"
    )  # classe vence
    assert guess_class("Renda Fixa Indexados", "X", "IPCA", 0.04)[0] == "RF-IPCA"
    assert guess_class("Renda Fixa Duração Livre Crédito Livre", "X", "DI", 0.01)[0] == "RF-CP"
    assert guess_class("Ações Invest. no Exterior", "X S&P", "", 0.2)[0] == "RV-EXT"
    assert guess_class("Previdência Balanceados de 15-30", "X", "", 0.03)[0] == "BAL"
    assert guess_risk("RF-DI", 0.001, 0.0)[0] == 1
    assert guess_risk("RF-CP", 0.002, 0.0)[0] == 2  # piso do crédito privado
    assert guess_risk("RV", 0.22, -0.35)[0] == 5
    assert guess_risk("MM", 0.04, -0.20)[0] == 4  # queda pesa mesmo com volatilidade média
    assert guess_risk("RV", float("nan"), float("nan"))[0] == 5  # estimado pelo tipo
    nan = float("nan")
    assert guess_liquidity("Fechado", nan, "", None, nan, "RV")[0].startswith("Fechado")
    assert guess_liquidity("Aberto", 31.0, "dias corridos", date(2025, 3, 1), nan, "MM")[
        0
    ].startswith("Longa")
    assert guess_liquidity("Aberto", nan, "", None, 1.0, "RF-DI")[0].startswith("Diária")
    assert guess_liquidity("", nan, "", None, nan, "RF-DI")[0] == "Não informada"


def test_stars_by_peers_and_manual_override(tmp_path: Path) -> None:
    from polinvest.market.fund_rating import rate

    rng = np.random.default_rng(1)
    n = 40
    df = pd.DataFrame({
        "classe_ef": ["RF-DI"] * n, "ret_12m": np.linspace(0.10, 0.15, n), "ret_36m_aa": np.linspace(0.09, 0.13, n),
        "vol_12m": rng.uniform(0.001, 0.003, n), "max_dd_36m": -rng.uniform(0, 0.002, n),
        "taxa_adm": rng.uniform(0.1, 1.0, n), "cdi_12m": 0.12,
    })  # fmt: skip
    r = rate(df)
    assert r["stars"].notna().all() and set(r["stars"]) <= {1, 2, 3, 4, 5}
    assert r["stars"].iloc[-1] >= 4 and r["stars"].iloc[0] <= 2  # melhor retorno → mais estrelas
    assert (r["stars"] == 5).sum() == 4  # 10% dos 40

    with DataStore(tmp_path / "f.duckdb") as store:
        _seed_store(store)
        store.compute_fund_stats()
        t = store.funds_table()
        assert t.iloc[0]["tipo"] == "RF-DI" and not t.iloc[0]["tipo_manual"]
        store.set_fund_override("11111111000111", "tipo", "RF-CP")
        store.rate_funds()
        t = store.funds_table()
        assert (
            t.iloc[0]["tipo"] == "RF-CP"
            and t.iloc[0]["tipo_manual"]
            and t.iloc[0]["tipo_auto"] == "RF-DI"
        )
        store.set_fund_override("11111111000111", "tipo", None)
        store.rate_funds()
        assert store.funds_table().iloc[0]["tipo"] == "RF-DI"


def test_parse_extrato_uses_total_redemption_days() -> None:
    head = "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;DT_COMPTC;CONDOM;QT_DIA_CONVERSAO_COTA;QT_DIA_PAGTO_COTA;QT_DIA_RESGATE_COTAS;QT_DIA_PAGTO_RESGATE;TP_DIA_PAGTO_RESGATE;TAXA_ADM;TAXA_PERFM;APLIC_MIN"
    rows = ["FIF;11.111.111/0001-11;2025-03-01;ABERTO;30;2;;32;DIAS CORRIDOS;1.5;20;1000",
            "FIF;22.222.222/0001-22;2025-03-01;FECHADO;0;0;;0;DIAS ÚTEIS;3151.2;;0"]  # fmt: skip
    ext = cvm.parse_extrato(("\n".join([head, *rows])).encode("latin-1"))
    a = ext.set_index("fund_id")
    assert (
        a.loc["11111111000111", "dias_resgate"] == 32 and a.loc["11111111000111", "taxa_adm"] == 1.5
    )
    assert a.loc["22222222000122", "condominio"] == "Fechado"
    assert (
        a.loc["22222222000122", "taxa_adm"] != a.loc["22222222000122", "taxa_adm"]
    )  # R$ descartado


def test_stars_tooltip_accepts_pandas_int() -> None:
    from polinvest.gui.funds import stars_tooltip

    row = pd.DataFrame({"stars": pd.array([4], dtype="Int64"), "peers": [1205], "tipo": ["RF-DI"],
                        "ret_12m": [0.14], "p_ret_12m": [0.82]}).iloc[0]  # fmt: skip
    tip = stars_tooltip(row)
    assert "★★★★☆" in tip and "1205" in tip and "Sem nota" not in tip


def test_view_peers_lists_the_comparison_group(qtbot: QtBot) -> None:
    from polinvest.gui.funds import FundsPage

    n = 12
    df = pd.DataFrame({
        "fund_id": [f"{i:014d}" for i in range(n)] + ["99999999000199", "88888888000188"],
        "name": [f"FUNDO DI {i}" for i in range(n)] + ["FUNDO ACOES", "FUNDO DI NOVO"],
        "gestor": "X", "classe": "", "benchmark": "", "publico": "Público Geral", "pl": 1e9, "has_lamina": True,
        "tipo": ["RF-DI"] * n + ["RV", "RF-DI"], "risco": 1, "liquidez": "Diária (até D+1)", "liq_dias": 0.0,
        "ret_12m": [0.10 + i / 1000 for i in range(n)] + [0.2, None],  # o último não tem 12 meses
        "vol_12m": [0.002] * n + [0.2, None], "score": [i / n for i in range(n)] + [0.5, None],
        "stars": pd.array([1 + i * 4 // (n - 1) for i in range(n)] + [3, None], dtype="Int64"),
        "first_date": date(2020, 1, 2), "last_date": date(2026, 12, 18), "ret_36m_aa": None, "ret_60m_aa": None,
        "max_dd_36m": 0.0, "taxa_adm": None, "holders": 10,
    })  # fmt: skip
    page = FundsPage(loader=lambda: df)
    qtbot.addWidget(page)
    page.ensure_loaded()
    qtbot.waitUntil(lambda: page.model.rowCount() == 14, timeout=3000)
    page.show_peers("00000000000005")
    assert page.model.rowCount() == n  # só RF-DI com 12 meses: sem o de ações nem o novo
    assert page.model.df.iloc[0]["fund_id"] == "00000000000005"  # o fundo de origem fixo no topo
    assert page.model.df.iloc[1]["fund_id"] == f"{n - 1:014d}"  # depois, do melhor para o pior
    assert page.model.data(page.model.index(0, 1), Qt.ItemDataRole.BackgroundRole) is not None
    page.model.sort(9, Qt.SortOrder.AscendingOrder)  # reordenar não tira o destaque do topo
    assert page.model.df.iloc[0]["fund_id"] == "00000000000005"
    assert page.peer_bar.isVisibleTo(page) and "7º de 12" in page.peer_label.text()
    page.search.setText("acoes")  # filtros não mexem na lista de pares
    assert page.model.rowCount() == n
    page.search.setText("")
    page.exit_peers()
    assert page.model.rowCount() == 14 and not page.peer_bar.isVisibleTo(page)


def test_suspicious_quota_gets_no_stars() -> None:
    from polinvest.market.fund_rating import suspicion

    base = {
        "vol_robust": 0.002,
        "frac_flat": 0.0,
        "max_gap_days": 4,
        "ret_12m": 0.14,
        "cdi_12m": 0.141,
    }
    assert suspicion(base, "RF-DI") == ""
    spike = suspicion(
        {**base, "max_jump": 0.06, "has_spike": True, "max_jump_date": date(2025, 12, 15)}, "RF-DI"
    )
    assert "pico de 6,0%" in spike and "15/12/2025" in spike
    assert (
        suspicion({**base, "max_jump": 0.03, "has_spike": False}, "RF-DI") == ""
    )  # salto que fica: só ≥5%
    assert "sem o mercado" in suspicion({**base, "max_jump": 0.08}, "RF-DI")
    assert "dias sem cota" in suspicion({**base, "max_gap_days": 120}, "RF-DI")
    assert "CDI" in suspicion({**base, "ret_12m": 0.25}, "RF-DI")
    assert suspicion({**base, "max_jump": 0.3, "frac_flat": 0.8}, "MM-EXT") == ""  # cota esparsa


def test_multi_level_sort(qtbot) -> None:  # type: ignore[no-untyped-def]
    from polinvest.gui.funds import FundsPage, sort_frame, update_sort

    keys = update_sort([], "stars")  # clique: só a nota, maior primeiro
    assert keys == [("stars", False)]
    keys = update_sort(keys, "taxa_total", add=True)  # Shift: desempata pela taxa, menor primeiro
    assert keys == [("stars", False), ("taxa_total", True)]
    assert update_sort(keys, "taxa_total", add=True)[1] == (
        "taxa_total",
        False,
    )  # Shift de novo: inverte
    assert update_sort(keys, "stars", remove=True) == [("taxa_total", True)]  # Ctrl: tira
    assert update_sort(keys, "pl") == [("pl", False)]  # clique simples recomeça
    full = keys
    for c in ("pl", "ret_12m", "vol_12m"):
        full = update_sort(full, c, add=True)
    assert len(full) == 4 and full[-1][0] == "vol_12m"  # no máximo 4: troca o último

    df = pd.DataFrame(
        {
            "fund_id": list("abcd"),
            "score": [0.9, 0.9, 0.5, None],
            "taxa_total": [1.0, 0.5, 0.1, 0.2],
        }
    )
    assert list(sort_frame(df, keys)["fund_id"]) == [
        "b",
        "a",
        "c",
        "d",
    ]  # nota ↓, taxa ↑, sem nota no fim

    from polinvest.gui.funds import COLUMNS, FundsModel

    model = FundsModel()
    model.set_sort(keys)
    nota = next(i for i, c in enumerate(COLUMNS) if c[0] == "stars")
    taxa = next(i for i, c in enumerate(COLUMNS) if c[0] == "taxa_total")
    assert model.headerData(nota, Qt.Orientation.Horizontal).endswith("¹▼")
    assert model.headerData(taxa, Qt.Orientation.Horizontal).endswith("²▲")
    _ = FundsPage  # a tela usa o mesmo modelo (cabeçalho clicável + barra "Ordem")


def test_managers_tab_consolidates_and_opens_list(qtbot: QtBot) -> None:
    from polinvest.gui.funds import FundsPage
    from polinvest.gui.managers import manager_table

    rows = []
    # "Grande": 10 fundos nota 8; "Unico": 1 fundo nota 10 (não deve liderar só por isso)
    for i in range(10):
        rows.append(
            {
                "fund_id": f"g{i}",
                "name": f"FUNDO GRANDE {i}",
                "gestor": "GRANDE ASSET LTDA",
                "score": 0.8,
                "stars": 4,
                "pl": 1e8,
                "taxa_adm": 0.5,
                "tipo": "RF-DI",
                "excess_12m": 0.001,
            }
        )
    rows.append(
        {
            "fund_id": "u0",
            "name": "FUNDO UNICO",
            "gestor": "UNICO GESTAO LTDA",
            "score": 1.0,
            "stars": 5,
            "pl": 5e7,
            "taxa_adm": 1.0,
            "tipo": "MM",
            "excess_12m": 0.02,
        }
    )
    rows.append({"fund_id": "s0", "name": "FUNDO SEM NOTA", "gestor": "UNICO GESTAO LTDA", "score": None,
                 "stars": None, "pl": 1e7, "taxa_adm": None, "tipo": "MM", "excess_12m": None})  # fmt: skip
    for i in range(20):  # gestor mediano: leva a média geral para ~6
        rows.append(
            {
                "fund_id": f"m{i}",
                "name": f"FUNDO MEDIO {i}",
                "gestor": "MEDIO INVEST LTDA",
                "score": 0.5,
                "stars": 3,
                "pl": 2e7,
                "taxa_adm": 1.0,
                "tipo": "RF-CP",
                "excess_12m": 0.0,
            }
        )
    df = pd.DataFrame(rows)
    from polinvest.gui.funds import brand_of

    t = manager_table(df.assign(_brand=df["gestor"].map(brand_of))).set_index("brand")
    big, one = t.index[0], t.index[1]
    assert t.loc[big, "fundos"] == 10 and t.loc[one, "fundos"] == 2 and t.loc[one, "com_nota"] == 1
    assert t.loc[big, "nota"] > t.loc[one, "nota"]  # 10 fundos 8,0 > 1 fundo 10,0 (encolhido)
    assert abs(t.loc[one, "nota_media"] - 10.0) < 1e-9 and t.loc[big, "top"] == 1.0

    full = df.assign(
        classe="Renda Fixa", benchmark="DI de um dia", publico="Público Geral", vol_12m=0.01, has_lamina=True,
        first_date=date(2015, 1, 2), last_date=date(2026, 12, 18), risco=1, liquidez="Diária (até D+1)",
        liq_dias=0.0, ret_12m=0.1, ret_36m_aa=None, ret_60m_aa=None, max_dd_36m=-0.01, holders=10,
        stars=pd.array(df["stars"], dtype="Int64"),
    )  # fmt: skip
    page = FundsPage(loader=lambda: full)
    qtbot.addWidget(page)
    page.ensure_loaded()
    qtbot.waitUntil(lambda: page.model.rowCount() == 32, timeout=3000)
    page.tabs.setCurrentIndex(1)
    assert page.managers.model.rowCount() == 3
    first = page.managers.model.index(0, 0)
    brand = page.managers.model.df.iloc[0]["brand"]
    page.managers._double(first)  # duplo clique no gestor
    assert page.tabs.currentIndex() == 0
    assert page.model.rowCount() == 10 and page.quick.checked_brands() == {brand}


def test_managers_multi_sort_and_brand_counts(qtbot: QtBot) -> None:
    from polinvest.gui.funds import COUNT_ROLE
    from polinvest.gui.managers import COLUMNS, ManagersView

    df = pd.DataFrame({
        "_brand": ["A"] * 3 + ["B"] * 3 + ["C"],
        "score": [0.8, 0.8, 0.8, 0.6, 0.6, 0.6, 0.85], "stars": [4, 4, 4, 3, 3, 3, 5],
        "pl": [1e8] * 3 + [5e8] * 3 + [1e7], "taxa_adm": 0.5, "tipo": "RF-DI", "excess_12m": 0.0,
    })  # fmt: skip
    view = ManagersView()
    qtbot.addWidget(view)
    view.set_funds(df)
    assert view.model.df.iloc[0]["brand"] == "A"  # padrão: maior nota consolidada
    view.set_sort([("fundos", False), ("pl", False)])  # mais fundos; desempate: maior PL
    assert list(view.model.df["brand"]) == ["B", "A", "C"]
    assert view.model.headerData(1, Qt.Orientation.Horizontal).endswith(
        "¹▼"
    )  # Fundos é a 2ª coluna
    assert COLUMNS[1][0] == "fundos"
    assert int(Qt.ItemDataRole.UserRole) < COUNT_ROLE


def test_chart_browser_tabs_by_region_cover_all_series() -> None:
    from polinvest.data.catalog import SERIES
    from polinvest.gui.workspace import browser_tabs

    tabs = browser_tabs()
    assert [t for t, _g in tabs] == ["Brasil", "EUA", "Mundo"]
    keys = [k for _t, groups in tabs for _g, ids in groups for k in ids]
    assert len(keys) == len(set(keys))  # cada ativo uma vez
    assert set(SERIES) - {"TESOURO", "COTAHIST", "OHLC"} <= set(keys)  # séries da base nas abas
    where = {k: t for t, groups in tabs for _g, ids in groups for k in ids}
    assert where["IBOV"] == "Brasil" and where["IMAB"] == "Brasil" and where["SPX"] == "EUA"
    assert where["US10Y"] == "EUA" and where["GOLD"] == "Mundo"


def test_activity_log_keeps_steps_and_skips_quiet_jobs(qtbot: QtBot) -> None:
    from polinvest.gui.workers import Activity

    act = Activity()
    act.begin(1, "cotações")
    act.end(1)  # rápida e muda: fora do registro
    act.begin(2, "lendo regulamentos na CVM")
    act.note(2, "fundo 1: ok")
    act.note(2, "fundo 1: ok")  # repetida: uma vez só
    act.note(2, "\x00refresh")  # marca interna: fora
    assert act.details()[0][2] == "fundo 1: ok"
    act.end(2, "")
    act.begin(3, "atualizando a base local")
    act.end(3, "HTTPError: 503")
    lines = [ln.split("  ", 1)[1] for ln in act.log]
    assert lines == [
        "▶ lendo regulamentos na CVM", "   fundo 1: ok", "✓ lendo regulamentos na CVM: terminou em 0 s",
        "▶ atualizando a base local", "✗ atualizando a base local: falhou após 0 s — HTTPError: 503",
    ]  # fmt: skip
