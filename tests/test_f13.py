"""F1.3: B3, ANBIMA, Tesouro Direto, curva de juros sintética, DI1 e painel agrupado."""

from __future__ import annotations

import io
import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from polinvest.data import derived
from polinvest.data.sources import anbima, b3, tesouro
from polinvest.quotes import parsers
from polinvest.quotes.catalog import INDICATORS, _di_contracts

FIX = Path(__file__).parent / "fixtures"


# --- B3 ---------------------------------------------------------------------------------------
def test_b3_token_and_parse() -> None:
    tok = b3.token("IBOV", 2024)
    assert json.loads(__import__("base64").b64decode(tok)) == {
        "index": "IBOV",
        "language": "pt-br",
        "year": "2024",
    }
    payload = {"results": [
        {"day": 2, "rateValue1": "132.697,48", "rateValue2": None},
        {"day": 31, "rateValue1": "127.752,28", "rateValue2": None},
        {"day": 1, "rateValue1": None, "rateValue2": "128.481,02"},
    ]}  # fmt: skip
    df = b3.parse(payload, 2024, date(2024, 12, 31))
    assert df["date"].tolist() == [date(2024, 1, 2), date(2024, 1, 31), date(2024, 2, 1)]
    assert df["value"].iloc[0] == pytest.approx(132697.48)


def test_ibov_divisions_make_series_continuous() -> None:
    df = pd.DataFrame({"date": [date(1997, 2, 28), date(1997, 3, 3)], "value": [88287.3, 8978.22]})
    adj = b3.adjust_divisions(df, b3.IBOV_DIVISIONS)
    assert adj["value"].iloc[1] / adj["value"].iloc[0] == pytest.approx(1.017, abs=0.01)
    old = pd.DataFrame({"date": [date(1980, 1, 2)], "value": [5614.5]})
    assert b3.adjust_divisions(old, b3.IBOV_DIVISIONS)["value"].iloc[0] == pytest.approx(
        5614.5 / 1e12
    )


# --- ANBIMA e Tesouro ---------------------------------------------------------------------------
def test_anbima_parse_xlsx() -> None:
    sheet = pd.DataFrame({
        "Índice": ["IMA-B", "IMA-B"],
        "Data de Referência": pd.to_datetime(["2026-12-17", "2026-12-18"]),
        "Número Índice": [12429.274328, 12429.199464],
        "Variação Diária (%)": [0.2, -0.0006],
    })  # fmt: skip
    buf = io.BytesIO()
    sheet.to_excel(buf, index=False)
    content = buf.getvalue()
    anbima.expect_xlsx(content)
    df = anbima.parse(content, date(2026, 12, 21))
    assert df["date"].tolist() == [date(2026, 12, 17), date(2026, 12, 18)]
    assert df["value"].iloc[-1] == pytest.approx(12429.199464)


def test_tesouro_parse() -> None:
    csv = (
        "Tipo Titulo;Data Vencimento;Data Base;Taxa Compra Manha;Taxa Venda Manha;PU Compra Manha;PU Venda Manha;PU Base Manha\n"
        "Tesouro Prefixado;01/01/2032;18/12/2026;14,01;14,13;400,10;398,00;398,00\n"
        "Tesouro IPCA+;15/05/2045;18/12/2026;7,15;7,27;1500,00;1480,00;1480,00\n"
    ).encode("latin-1")
    tesouro.expect_csv(csv)
    df = tesouro.parse(csv, date(2026, 12, 21))
    assert len(df) == 2
    assert df.iloc[0]["taxa_compra"] == pytest.approx(14.01)
    assert df.iloc[0]["vencimento"] == date(2032, 1, 1)


# --- curva sintética ------------------------------------------------------------------------
def _points() -> pd.DataFrame:
    return pd.DataFrame({
        "date": [date(2026, 12, 18)] * 3 + [date(2026, 12, 17)] * 2,
        "years": [2.0, 8.0, 10.5, 2.0, 8.0],
        "rate": [13.0, 14.0, 14.5, 13.1, 14.1],
    })  # fmt: skip


def test_constant_maturity_interpolates_without_extrapolating() -> None:
    s = derived.constant_maturity(_points(), 10.0)
    assert list(s.index) == [pd.Timestamp("2026-12-18")]  # 17/12 não tem título > 10 anos
    assert s.iloc[0] == pytest.approx(14.0 + 0.5 * 2 / 2.5)


def test_benchmark_picks_closest_bond_like_tvc() -> None:
    s = derived.benchmark(_points(), 10.0, tolerance=2.5)
    assert s[pd.Timestamp("2026-12-18")] == 14.5  # 10,5 anos é o mais próximo
    assert s[pd.Timestamp("2026-12-17")] == 14.1  # só havia 8 anos: dentro da tolerância


def test_derived_recompute_replaces_old_values(tmp_path: Path) -> None:
    from polinvest.data.catalog import SERIES
    from polinvest.data.store import DataStore
    from polinvest.data.update import update_series

    with DataStore(tmp_path / "t.duckdb") as store:
        store.register_series(SERIES["BR10Y"])
        store.upsert_observations(
            "BR10Y", pd.DataFrame({"date": [date(2000, 1, 3)], "value": [20.0]}), None
        )
        frame = pd.DataFrame({
            "tipo": ["Tesouro Prefixado com Juros Semestrais"] * 2,
            "vencimento": [date(2035, 1, 1), date(2037, 1, 1)],
            "date": [date(2026, 12, 18)] * 2,
            "taxa_compra": [14.15, 14.13], "taxa_venda": [14.27, 14.25],
            "pu_compra": [1.0, 1.0], "pu_venda": [1.0, 1.0], "pu_base": [1.0, 1.0],
        })  # fmt: skip
        store.replace_tesouro(frame)
        update_series(store, None, SERIES["BR10Y"], date(2026, 12, 21))  # type: ignore[arg-type]
        s = store.get_series("BR10Y")
        assert list(s.index) == [pd.Timestamp("2026-12-18")]  # valor antigo removido
        assert s.iloc[0] == pytest.approx(14.13)  # 2037 (10,04 anos) é o mais próximo


# --- cotações B3 e DI1 ----------------------------------------------------------------------
def test_parse_b3_instrument_fixture() -> None:
    payload = json.loads((FIX / "b3_divo11.json").read_text())
    q = parsers.parse_b3_instrument(INDICATORS["DIVO11"], payload)
    assert q.ok and q.value and q.value > 0 and q.source == "B3"
    assert q.change_pct is not None and q.timestamp is not None


def test_parse_di_curve_fixture_and_interpolation() -> None:
    payload = json.loads((FIX / "b3_di1.json").read_text())
    curve = parsers.parse_b3_di1(payload, date(2026, 12, 21))
    assert len(curve.years) > 30 and list(curve.years) == sorted(curve.years)
    rate, prev = curve.at(5.0)
    assert 5 < rate < 30 and 5 < prev < 30
    q = parsers.quote_from_di_contract(
        INDICATORS[next(k for k in INDICATORS if k.startswith("DI1F"))], curve
    )
    assert q.ok
    with pytest.raises(ValueError):
        curve.at(60.0)


def test_di_contracts_roll_with_the_year() -> None:
    keys = [i.key for i in _di_contracts(date(2026, 12, 21))]
    assert keys[0] == "DI1F27" and "DI1F30" in keys and "DI1F35" in keys


# --- históricos e painel ----------------------------------------------------------------------
def test_etf_history_falls_back_to_index_without_yahoo(tmp_path: Path) -> None:
    from polinvest.data.catalog import SERIES
    from polinvest.data.store import DataStore
    from polinvest.market.history import load_history

    with DataStore(tmp_path / "t.duckdb") as store:
        store.register_series(SERIES["IDIV"])
        store.upsert_observations(
            "IDIV", pd.DataFrame({"date": [date(2024, 1, 2)], "value": [9000.0]}), None
        )
        h = load_history("DIVO11", store, enable_yahoo=False)
        assert "IDIV" in h.note and h.frame["close"].iloc[0] == 9000.0


def test_every_panel_indicator_has_history_or_curve() -> None:
    from polinvest.market.history import HISTORY

    missing = [k for k, i in INDICATORS.items() if k not in HISTORY and i.provider != "di1c"]
    assert missing == []


def test_panel_groups_collapse_yahoo_only_groups(qtbot) -> None:  # type: ignore[no-untyped-def]
    from polinvest.gui.market_panel import MarketPanel

    panel = MarketPanel(list(INDICATORS), fetcher=lambda _k, _y: [], auto_refresh=False)
    qtbot.addWidget(panel)
    assert not panel.headers["Commodities"].expanded
    assert panel.headers["ETFs B3"].expanded
    panel.yahoo_box.setChecked(True)
    assert panel.headers["Commodities"].expanded
    with qtbot.waitSignal(panel.open_curve, timeout=1000):
        panel._row_clicked(next(k for k in INDICATORS if k.startswith("DI1F")))


def test_curve_window_with_fake_data(qtbot) -> None:  # type: ignore[no-untyped-def]
    from polinvest.gui.curve import CurveData, CurveWindow

    curve = parsers.DiCurve(
        (1.0, 5.0, 10.0),
        (13.5, 13.8, 13.9),
        (13.4, 13.7, 13.9),
        None,
        ("DI1F28", "DI1F32", "DI1F37"),
    )
    tes = {
        "Tesouro prefixado (18/12/2026)": pd.DataFrame({"years": [1.0, 10.0], "rate": [13.5, 14.1]})
    }
    w = CurveWindow(loader=lambda: CurveData(curve, "", tes))
    qtbot.addWidget(w)
    qtbot.waitUntil(lambda: w.data is not None, timeout=5000)
    assert any("DI1F32" in p[2] for p in w._points)
    assert any("Tesouro" in p[2] for p in w._points)


# --- painel de descrição e barra "Exibir" -----------------------------------------------------
def test_describe_every_panel_indicator_has_text() -> None:
    from polinvest import describe

    missing = [k for k in INDICATORS if describe._text_for(k) is None]
    assert missing == []


def test_describe_key_with_local_stats(tmp_path: Path) -> None:
    from polinvest.data.catalog import SERIES
    from polinvest.data.store import DataStore
    from polinvest.gui.info_dock import describe_key

    db = tmp_path / "t.duckdb"
    with DataStore(db) as store:
        store.register_series(SERIES["IBOV"])
        idx = pd.bdate_range("1990-01-01", "2024-12-31")
        vals = pd.Series(range(len(idx)), index=idx, dtype=float) + 100
        store.upsert_observations(
            "IBOV", pd.DataFrame({"date": idx.date, "value": vals.to_numpy()}), None
        )
    html = describe_key("IBOV", db)
    assert "O que é" in html and "Volatilidade" in html
    assert "01/07/1994" in html  # números só desde o Plano Real


def test_view_bar_toggles(qtbot, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QHelpEvent

    from polinvest.gui.main_window import MainWindow
    from polinvest.settings import Settings

    w = MainWindow(
        Settings(),
        persist=False,
        auto_refresh=False,
        fetcher=lambda _k, _y: [],
        db_path=tmp_path / "m.duckdb",
    )
    qtbot.addWidget(w)
    w.show()
    w.info_action.setChecked(False)
    assert not w.info.isVisible() and not w.settings.show_info
    w.info_action.setChecked(True)
    assert w.info.isVisible()
    w.market_action.setChecked(False)
    assert not w.market.isVisible()
    w.tips_action.setChecked(False)
    ev = QHelpEvent(QEvent.Type.ToolTip, w.rect().center(), w.mapToGlobal(w.rect().center()))
    assert w._tip_filter.eventFilter(w, ev) is True
    w.yahoo_action.setChecked(True)
    assert w.market.yahoo_box.isChecked()
    w.open_curve()
    assert "Curva" in w.info.view.toPlainText()


def test_series_groups_and_gradient_colors() -> None:
    from PySide6.QtGui import QColor

    from polinvest.data.catalog import SERIES
    from polinvest.data.groups import GROUPS, group_of
    from polinvest.gui.plotkit import series_color

    grouped = {s for g in GROUPS for s in g.ids}
    assert set(SERIES) <= grouped  # toda série tem grupo
    g, i = group_of("BR10Y")
    assert g.ids[:4] == ("BR1Y", "BR2Y", "BR5Y", "BR10Y") and i == 3
    short, long_ = QColor(series_color("BR1Y")), QColor(series_color("BR10Y"))
    assert short.hsvHue() == long_.hsvHue()  # mesmo tipo, mesma cor
    assert short.hsvSaturation() > long_.hsvSaturation()  # curto mais forte
    assert QColor(series_color("BR5Y_REAL")).hsvHue() != short.hsvHue()  # outro tipo, outra cor


def test_panel_shows_etfs_instead_of_indices() -> None:
    from polinvest.market.history import HISTORY
    from polinvest.quotes.catalog import DEFAULT_PANEL, INDICATORS

    assert "BOVA11" in DEFAULT_PANEL and "DIVO11" in DEFAULT_PANEL
    assert "IBOV" not in DEFAULT_PANEL and "IDIV" not in DEFAULT_PANEL
    assert INDICATORS["BOVA11"].group == "Brasil"
    assert "IBOV" in HISTORY  # índice continua disponível para gráficos e comparações
