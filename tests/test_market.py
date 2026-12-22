"""Históricos, indicadores técnicos, componentes de gráfico e visualizador."""

from __future__ import annotations

import math
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from polinvest.data.store import DataStore
from polinvest.market import indicators as ind
from polinvest.market.history import (
    HISTORY,
    History,
    ProviderDisabled,
    ipca_12m,
    load_history,
    parse_bitstamp,
    parse_yahoo_history,
)


def _daily(n: int = 400, start: str = "2020-01-01", growth: float = 0.0005) -> pd.Series:
    idx = pd.bdate_range(start, periods=n)
    return pd.Series(100 * np.exp(growth * np.arange(n)), index=idx)


# --- indicadores ------------------------------------------------------------------------------
def test_sma_ema_and_rebase() -> None:
    s = pd.Series([1.0, 2, 3, 4, 5], index=pd.date_range("2024-01-01", periods=5))
    assert ind.sma(s, 3).tolist()[2:] == [2.0, 3.0, 4.0]
    assert math.isnan(ind.sma(s, 3).iloc[1])
    assert ind.ema(s, 2).iloc[-1] == pytest.approx(4.5, abs=0.2)
    rb = ind.rebase(s, pd.Timestamp("2024-01-03"))
    assert rb.iloc[0] == 100 and rb.iloc[-1] == pytest.approx(500 / 3)


def test_log_trend_recovers_growth_rate() -> None:
    idx = pd.date_range("2000-01-01", periods=11, freq="YS")
    s = pd.Series(100 * 1.08 ** np.arange(11), index=idx)
    fit, growth = ind.log_trend(s)
    assert growth == pytest.approx(8.0, abs=0.05)
    assert fit.iloc[-1] == pytest.approx(s.iloc[-1], rel=0.01)
    assert ind.cagr(s) == pytest.approx(8.0, abs=0.05)


def test_drawdown_and_resample() -> None:
    s = pd.Series([100.0, 120, 90, 130], index=pd.date_range("2024-01-01", periods=4))
    assert ind.drawdown(s).tolist() == pytest.approx([0, 0, -25, 0])
    df = pd.DataFrame(
        {
            "open": [1.0, 2, 3, 4, 5],
            "high": [2.0, 5, 4, 6, 6],
            "low": [0.5, 1, 2, 3, 4],
            "close": [2.0, 3, 3, 5, 5.5],
        },
        index=pd.bdate_range("2024-01-01", periods=5),  # seg a sex: uma semana
    )
    w = ind.resample_ohlc(df, "W")
    assert len(w) == 1
    assert w.iloc[0].tolist() == [1.0, 6.0, 0.5, 5.5]


def test_ipca_plus_index_compounds_inflation_and_spread() -> None:
    ipca = pd.Series([0.5] * 12, index=pd.date_range("2024-01-01", periods=12, freq="MS"))
    days = pd.date_range("2024-01-01", "2024-12-31", freq="D")
    idx = ind.ipca_plus_index(ipca, 6.0, days)
    year = idx.iloc[-1] / idx.iloc[0] * (idx.iloc[0])  # índice começa ~1
    expected = 1.005**12 * 1.06
    assert year == pytest.approx(expected, rel=0.004)


def test_ipca_12m() -> None:
    s = pd.Series([1.0] * 13, index=pd.date_range("2023-01-01", periods=13, freq="MS"))
    out = ipca_12m(s)
    assert len(out) == 2
    assert out.iloc[0] == pytest.approx((1.01**12 - 1) * 100)


# --- parsers e cache --------------------------------------------------------------------------
def test_parse_yahoo_history_drops_missing_and_duplicates() -> None:
    payload = {
        "chart": {
            "result": [
                {
                    "timestamp": [1704205800, 1704292200, 1704378600, 1704378700],
                    "indicators": {
                        "quote": [
                            {
                                "open": [1.0, 2.0, None, 4.0],
                                "high": [1.5, 2.5, None, 4.5],
                                "low": [0.5, 1.5, None, 3.5],
                                "close": [1.2, 2.2, None, 4.2],
                            }
                        ]
                    },
                }
            ]
        }
    }
    df = parse_yahoo_history(payload)
    assert df["close"].tolist() == [1.2, 2.2, 4.2]
    assert df["date"].iloc[0] == date(2024, 1, 2)


def test_parse_bitstamp() -> None:
    payload = {
        "data": {
            "ohlc": [
                {
                    "timestamp": "1325376000",
                    "open": "4.58",
                    "high": "5.00",
                    "low": "4.58",
                    "close": "5.00",
                }
            ]
        }
    }
    df = parse_bitstamp(payload)
    assert df.iloc[0]["date"] == date(2012, 1, 1)
    assert df.iloc[0]["close"] == 5.0


def test_store_ohlc_roundtrip(tmp_path: Path) -> None:
    with DataStore(tmp_path / "t.duckdb") as store:
        frame = pd.DataFrame(
            {
                "date": [date(2024, 1, 2), date(2024, 1, 3)],
                "open": [1.0, 2.0],
                "high": [1.0, 2.0],
                "low": [1.0, 2.0],
                "close": [1.0, 2.0],
            }
        )
        assert store.upsert_ohlc("BTCUSD", frame, "bitstamp") == 2
        assert store.upsert_ohlc("BTCUSD", frame, "bitstamp") == 0
        got = store.get_ohlc("BTCUSD")
        assert got["close"].tolist() == [1.0, 2.0]
        assert store.ohlc_last_date("BTCUSD") == date(2024, 1, 3)


def test_yahoo_history_requires_opt_in(tmp_path: Path) -> None:
    with DataStore(tmp_path / "t.duckdb") as store, pytest.raises(ProviderDisabled):
        load_history("SPX", store, enable_yahoo=False)


def test_local_history_from_bcb_series(tmp_path: Path) -> None:
    from polinvest.data.catalog import SERIES

    with DataStore(tmp_path / "t.duckdb") as store:
        store.register_series(SERIES["CDI"])
        obs = pd.DataFrame({"date": [date(2024, 1, 2), date(2024, 1, 3)], "value": [0.05, 0.05]})
        store.upsert_observations("CDI", obs, None)
        h = load_history("CDI", store)
        assert not h.has_ohlc
        assert h.frame["close"].iloc[-1] == pytest.approx(100 * 1.0005**2)


# --- componentes de gráfico --------------------------------------------------------------------
def test_plain_numbers_have_no_exponent() -> None:
    from polinvest.gui import plotkit

    assert plotkit.plain_number(10000) == "10.000"
    assert plotkit.plain_number(0.5) == "0,50"
    assert "e" not in plotkit.plain_number(1e9)
    assert plotkit.readout_number(171133) == "171.133"
    assert plotkit.readout_number(5.4321) == "5,43"


def test_log_ticks_are_1_2_5() -> None:
    from polinvest.gui import plotkit

    major, _minor = plotkit.log_ticks(math.log10(80), math.log10(12000))
    assert [round(10**v) for v in major] == [100, 200, 500, 1000, 2000, 5000, 10000]


def test_plain_axis_log_labels(qtbot: object) -> None:
    from polinvest.gui import plotkit

    axis = plotkit.PlainAxis("left")
    axis.setLogMode(False, True)
    assert axis.tickStrings([2.0, 3.0, 4.0], 1.0, 1.0) == ["100", "1.000", "10.000"]


# --- tela Dados: várias séries, períodos, base e janela destacada -------------------------------
def _seed(db: Path) -> None:
    from polinvest.data.catalog import SERIES

    with DataStore(db) as store:
        for sid in ("CDI", "PTAX_USD"):
            store.register_series(SERIES[sid])
        idx = pd.bdate_range("2015-01-01", "2024-12-31")
        store.upsert_observations("CDI", pd.DataFrame({"date": idx.date, "value": 0.04}), None)
        ptax = pd.DataFrame({"date": idx.date, "value": np.linspace(2.5, 6.0, len(idx))})
        store.upsert_observations("PTAX_USD", ptax, None)


def test_data_page_multi_selection_periods_and_base(qtbot, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    from polinvest.gui import plotkit
    from polinvest.gui.data_page import DataPage

    db = tmp_path / "d.duckdb"
    _seed(db)
    page = DataPage(db)
    qtbot.addWidget(page)
    page.select_series(["CDI", "PTAX_USD"])
    assert page.selected_ids() == ["CDI", "PTAX_USD"]
    drawn = page.cross.series
    assert len(drawn) == 2
    assert all(s.iloc[0] == pytest.approx(100) for s, _ in drawn.values())  # base 100 comum

    page.periods.select("1A")
    first = min(s.index[0] for s, _ in page.cross.series.values())
    assert first >= pd.Timestamp("2023-12-01")
    assert all(s.iloc[0] == pytest.approx(100) for s, _ in page.cross.series.values())

    page.base.set_mode(plotkit.BASE_SERIES)  # acumulado desde o início: > 100 no fim de 2024
    assert all(s.iloc[0] > 100 for s, _ in page.cross.series.values())
    text = page.cross.text_at(pd.Timestamp("2024-06-03"))
    assert "CDI diário" in text and "Dólar PTAX venda" in text


def test_data_page_detach_and_reattach(qtbot, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    from polinvest.gui.data_page import DataPage

    db = tmp_path / "d.duckdb"
    _seed(db)
    page = DataPage(db)
    qtbot.addWidget(page)
    page.show()
    page.detach_btn.click()
    assert page.detached is not None and page.plot_box.window() is page.detached
    page.detached.close()
    assert page.detached is None and page.plot_box.window() is page


# --- visualizador ---------------------------------------------------------------------------
def _fake_loader(key: str, _yahoo: bool) -> History:
    s = _daily(800)
    frame = pd.DataFrame({"open": s * 0.99, "high": s * 1.01, "low": s * 0.98, "close": s})
    return History(HISTORY[key], frame, "teste")


def test_chart_window_candles_periods_and_ma(qtbot, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    from polinvest.gui.chart import ChartWindow

    w = ChartWindow("SPX", enable_yahoo=True, db_path=tmp_path / "c.duckdb", loader=_fake_loader)
    qtbot.addWidget(w)
    qtbot.waitUntil(lambda: w.history is not None, timeout=5000)
    assert w.mode.currentText() == "Candles"
    w.set_period("1A")
    assert len(w.visible_frame()) < 300
    labels = list(w.cross.series)
    assert "MMS 50" in labels and "MMS 200" in labels
    w.trend_box.setChecked(True)
    assert any(lbl.startswith("Tendência") for lbl in w.cross.series)
    assert "A " in w.cross.text_at(w.visible_frame().index[-1])  # leitura OHLC


def test_quote_row_click_opens_chart(qtbot) -> None:  # type: ignore[no-untyped-def]
    from PySide6.QtCore import Qt

    from polinvest.gui.market_panel import MarketPanel

    panel = MarketPanel(["IBOV"], fetcher=lambda _k, _y: [], auto_refresh=False)
    qtbot.addWidget(panel)
    with qtbot.waitSignal(panel.open_chart, timeout=1000) as sig:
        qtbot.mouseClick(panel.rows["IBOV"], Qt.MouseButton.LeftButton)
    assert sig.args == ["IBOV"]


def test_index_candles_from_replicating_etf() -> None:
    from polinvest.market.history import candles_from_etf

    idx = pd.date_range("2024-01-01", periods=30, freq="B")
    index = pd.DataFrame(
        {"open": None, "high": None, "low": None, "close": np.linspace(100_000, 110_000, 30)},
        index=idx,
    )
    etf_idx = idx[5:]
    c = index["close"].iloc[5:].to_numpy() / 1000
    etf = pd.DataFrame(
        {"open": c * 0.99, "high": c * 1.02, "low": c * 0.97, "close": c}, index=etf_idx
    )
    out = candles_from_etf(index, etf)
    assert out is not None
    assert (out["close"] == index["close"]).all()  # fechamento oficial preservado
    assert out["high"].iloc[10] == pytest.approx(index["close"].iloc[10] * 1.02)
    assert out["open"].iloc[3] == pytest.approx(
        index["close"].iloc[2]
    )  # antes do ETF: fechamento anterior
    assert (out["high"] >= out[["open", "close"]].max(axis=1)).all()
    assert (out["low"] <= out[["open", "close"]].min(axis=1)).all()


def test_live_today_candle_appended_without_storing() -> None:
    import json
    from pathlib import Path

    from polinvest.market.history import History, HistorySpec, with_live_today
    from polinvest.quotes.parsers import parse_b3_today

    payload = json.loads((Path(__file__).parent / "fixtures" / "b3_ibov_live.json").read_text())
    day, o, h, low, c = parse_b3_today(payload)  # type: ignore[misc]
    assert low <= o <= h and low <= c <= h
    idx = pd.DatetimeIndex([pd.Timestamp(day) - pd.Timedelta(days=3)])
    v = c * 0.99
    base = pd.DataFrame({"open": [v], "high": [v], "low": [v], "close": [v]}, index=idx)
    hist = History(HistorySpec("PETR4", "PETR4", "b3", "PETR4.SA", "BRL", True), base, "x")
    today = pd.DataFrame(
        {"open": [o], "high": [h], "low": [low], "close": [c]}, index=pd.DatetimeIndex([day])
    )
    out = with_live_today("PETR4", hist, fetch=lambda _s: today)
    assert len(out.frame) == 2 and out.frame["close"].iloc[-1] == c and "provisório" in out.note
    # base já tem o dia: nada muda
    assert len(with_live_today("PETR4", out, fetch=lambda _s: today).frame) == 2
    # fora da B3 (ex.: Bitstamp): não consulta
    btc = History(HistorySpec("BTCUSD", "BTC", "bitstamp", "btcusd", "USD", True), base, "x")
    assert with_live_today("BTCUSD", btc, fetch=lambda _s: 1 / 0).frame is base  # type: ignore[arg-type,return-value]


def test_live_today_not_spliced_into_substitute_series() -> None:
    from polinvest.market.history import History, HistorySpec, with_live_today

    idx = pd.DatetimeIndex([pd.Timestamp("2026-12-18")])
    index_frame = pd.DataFrame(
        {"open": [12274.0], "high": [12274.0], "low": [12274.0], "close": [12274.0]}, index=idx
    )
    # B5P211 sem COTAHIST: histórico do índice IMAB5 (outra escala)
    hist = History(
        HistorySpec("B5P211", "B5P211", "local", "IMAB5", "BRL", False), index_frame, "x"
    )
    today = pd.DataFrame({"open": [120.0], "high": [121.0], "low": [119.0], "close": [120.5]},
                         index=pd.DatetimeIndex([pd.Timestamp("2026-12-21")]))  # fmt: skip
    assert with_live_today("B5P211", hist, fetch=lambda _s: today).frame is index_frame
    # escala incompatível também é recusada mesmo num ativo da B3
    b3 = History(HistorySpec("XPTO3", "XPTO3", "b3", "XPTO3.SA", "BRL", True), index_frame, "x")
    assert len(with_live_today("XPTO3", b3, fetch=lambda _s: today).frame) == 1


def test_etf_missing_names_the_etf_not_the_index(tmp_path: Path) -> None:
    """1ª carga: sem cotações do BOVA11 e sem IBOV, o erro fala do BOVA11 (o que falta)."""
    from polinvest.market.history import MissingSeries, load_history

    with DataStore(tmp_path / "t.duckdb") as store, pytest.raises(MissingSeries) as exc:
        load_history("BOVA11", store, refresh=False)
    assert exc.value.series_id == "BOVA11"


def test_load_or_fetch_downloads_missing_series_on_demand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gráfico pede série que não está na base: baixa só ela, em vez de esperar a carga geral."""
    import pandas as pd

    from polinvest.market import ondemand

    asked: list[list[str]] = []

    def fake_update(store: DataStore, ids: list[str]) -> list[object]:
        asked.append(list(ids))
        days = pd.bdate_range("2024-01-01", periods=30)
        store.upsert_observations(
            ids[-1], pd.DataFrame({"date": days, "value": range(100, 130)}), None
        )
        return []

    monkeypatch.setattr(ondemand, "update_all", fake_update)
    with DataStore(tmp_path / "t.duckdb") as store:
        item = ondemand.load_or_fetch("BOVA11", store)  # ETF sem cotações: busca o índice
        assert asked == [["IBOV"]] and len(item.close) == 30
        with pytest.raises(ondemand.WaitForLoad, match="cotações da B3"):
            ondemand.load_or_fetch("PETR4", store)  # só com o COTAHIST
        assert asked == [["IBOV"]]


def test_btcbrl_is_btcusd_times_ptax_with_last_rate_on_weekends(tmp_path: Path) -> None:
    from polinvest.data.catalog import SERIES

    with DataStore(tmp_path / "t.duckdb") as store:
        days = [date(2024, 1, 5), date(2024, 1, 6), date(2024, 1, 8)]  # sex, sáb, seg
        frame = pd.DataFrame({"date": days, "open": [10.0] * 3, "high": [12.0] * 3,
                              "low": [9.0] * 3, "close": [11.0] * 3})  # fmt: skip
        store.upsert_ohlc("BTCUSD", frame, "bitstamp")
        store.register_series(SERIES["PTAX_USD"])
        ptax = pd.DataFrame({"date": [date(2024, 1, 5), date(2024, 1, 8)], "value": [5.0, 6.0]})
        store.upsert_observations("PTAX_USD", ptax, None)
        h = load_history("BTCBRL", store, refresh=False)
    assert h.has_ohlc and h.spec.provider == "cross"
    assert h.frame["close"].tolist() == [55.0, 55.0, 66.0]  # sábado usa a PTAX de sexta
    assert h.frame["high"].iloc[-1] == 72.0
