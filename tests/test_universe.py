"""Universo de ativos e painel de retornos: índices acumulados, encadeamento com proxy, moeda,
inflação, alinhamento e busca. Dados sintéticos e determinísticos, sem rede."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from pytestqt.qtbot import QtBot

from polinvest.data.catalog import SERIES
from polinvest.data.store import DataStore
from polinvest.market import universe as U

START = "2000-01-03"
END = "2005-12-30"
IBOV_DAILY = 0.001  # 0,1% por dia útil
FX_DAILY = 0.0002
CDI_DAILY_PCT = 0.04
IPCA_MONTHLY_PCT = 0.5


def _put(store: DataStore, sid: str, s: pd.Series) -> None:
    store.register_series(SERIES[sid])
    store.upsert_observations(sid, pd.DataFrame({"date": s.index, "value": s.to_numpy()}), None)


def _geo(days: pd.DatetimeIndex, start: float, rate: float) -> pd.Series:
    return pd.Series(start * (1 + rate) ** np.arange(len(days)), index=days)


def _b3_rows(
    ticker: str, prices: pd.Series, bdi: str = "14", name: str = "ISHARES BOVA"
) -> pd.DataFrame:
    n = len(prices)
    return pd.DataFrame(
        {
            "ticker": ticker,
            "date": prices.index.date,
            "open": prices.to_numpy(),
            "high": prices.to_numpy(),
            "low": prices.to_numpy(),
            "close": prices.to_numpy(),
            "avg": prices.to_numpy(),
            "trades": np.full(n, 10),
            "quantity": np.full(n, 100),
            "volume": np.full(n, 1000.0),
            "bdi": bdi,
            "especi": "CI",
            "name": name,
            "isin": f"BR{ticker}CI000",
        }
    )


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    U.clear_cache()
    yield
    U.clear_cache()


@pytest.fixture
def store(tmp_path: Path) -> Iterator[DataStore]:
    st = DataStore(tmp_path / "x.duckdb")
    days = pd.bdate_range(START, END)
    _put(st, "CDI", pd.Series(CDI_DAILY_PCT, index=days))
    months = pd.date_range("2000-01-01", "2005-11-01", freq="MS")  # IPCA até nov (dez a divulgar)
    _put(st, "IPCA", pd.Series(IPCA_MONTHLY_PCT, index=months))
    _put(st, "IBOV", _geo(days, 17000.0, IBOV_DAILY))
    _put(st, "PTAX_USD", _geo(days, 1.80, FX_DAILY))
    late = pd.bdate_range("2003-01-02", END)
    _put(st, "IMAB", _geo(late, 1000.0, 0.0005))
    etf_days = pd.bdate_range("2004-01-02", END)
    st.ingest_b3("A", _b3_rows("BOVA11", _geo(etf_days, 50.0, 0.0009)))
    st.ingest_b3("B", _b3_rows("PETR4", _geo(etf_days, 20.0, 0.0), bdi="02", name="PETROBRAS"))
    yield st
    st.close()


def test_rates_to_index_daily_and_monthly() -> None:
    d = pd.Series([1.0, 2.0], index=pd.to_datetime(["2020-01-02", "2020-01-03"]))
    idx = U.rates_to_index(d, monthly=False)
    assert idx.iloc[0] == 1.0 and idx.index[0] == pd.Timestamp("2020-01-01")
    assert idx.iloc[-1] == pytest.approx(1.01 * 1.02)
    m = pd.Series([0.5, 0.5], index=pd.to_datetime(["2020-02-01", "2020-03-01"]))
    midx = U.rates_to_index(m, monthly=True)
    # base no último dia útil de janeiro; cada mês no seu último dia útil
    assert list(midx.index) == list(pd.to_datetime(["2020-01-31", "2020-02-28", "2020-03-31"]))
    assert midx.iloc[-1] == pytest.approx(1.005**2)


def test_total_return_index_of_rate_cuts_before_plano_real(tmp_path: Path) -> None:
    st = DataStore(tmp_path / "y.duckdb")
    days = pd.bdate_range("1994-01-03", "1994-12-30")
    _put(st, "CDI", pd.Series(1.0, index=days))  # hiperinflação: 1% ao dia
    s, splice, note = U.total_return_index("CDI", st)
    assert splice is None and "07/1994" in note
    assert s.index[0] < pd.Timestamp("1994-07-01") <= s.index[1]  # base 1 no dia útil anterior
    n = int((days >= "1994-07-01").sum())
    assert s.iloc[-1] == pytest.approx(1.01**n)
    st.close()


def test_chain_index_has_no_jump_and_discounts_fee() -> None:
    days = pd.bdate_range("2010-01-01", "2012-12-31")
    proxy = _geo(days, 100.0, 0.001)
    etf = _geo(days[days >= "2012-01-02"], 7.0, 0.001)
    out, splice = U.chain_index(etf, proxy, 1.0)
    assert splice == pd.Timestamp("2012-01-02")
    assert out.index.is_unique and out.index[0] == days[0]
    pd.testing.assert_series_equal(out[out.index >= splice], etf, check_names=False)
    r = out.pct_change().dropna()
    # sem salto: o retorno do dia da emenda é o do proxy menos a taxa do período
    dt = (splice - out.index[out.index < splice][-1]).days
    assert r[splice] == pytest.approx(1.001 * 1.01 ** (-dt / 365.25) - 1, rel=1e-9)
    # antes da emenda: proxy menos 1% a.a.
    head = out[out.index <= splice]
    years = (head.index[-1] - head.index[0]).days / 365.25
    growth_proxy = proxy[splice] / proxy.iloc[0]
    assert head.iloc[-1] / head.iloc[0] == pytest.approx(growth_proxy / 1.01**years)


def test_chain_index_without_overlap_keeps_etf() -> None:
    days = pd.bdate_range("2012-01-02", "2012-03-30")
    etf = _geo(days, 10.0, 0.001)
    proxy = _geo(pd.bdate_range("2012-02-01", "2012-03-30"), 100.0, 0.001)
    out, splice = U.chain_index(etf, proxy, 0.5)
    assert splice is None
    pd.testing.assert_series_equal(out, etf)


def test_etf_is_chained_with_proxy_in_store(store: DataStore) -> None:
    s, splice, note = U.total_return_index("BOVA11", store)
    assert splice == pd.Timestamp("2004-01-02")
    assert s.index[0] < pd.Timestamp("2000-01-05")
    assert "IBOV" in note and "0,10%" in note
    r = s.pct_change().dropna()
    assert r.abs().max() < 0.002  # nenhum salto na emenda
    off, none, _ = U.total_return_index("BOVA11", store, chain=False)
    assert none is None and off.index[0] == pd.Timestamp("2004-01-02")


def test_monthly_panel_intersection_and_cash(store: DataStore) -> None:
    p = U.load_panel(["IBOV", "IMAB", "CDI"], store)
    assert p.freq == "M" and p.periods_per_year == 12 and p.currency == "BRL"
    # IMA-B começa em 01/2003: a base é jan/2003 e o 1º retorno é fevereiro
    assert p.returns.index[0] == pd.Timestamp("2003-02-28")
    # IPCA só até novembro: dezembro sai no modo real, mas no nominal fica com a última taxa
    assert p.returns.index[-1] == pd.Timestamp("2005-12-30")
    assert p.inflation.iloc[-1] == pytest.approx(0.005)
    assert any("ainda não divulgada" in x for x in p.premises)
    pd.testing.assert_series_equal(p.cash, p.returns["CDI"], check_names=False)
    assert p.starts["IMAB"] == pd.Timestamp("2003-01-02")
    assert p.labels["IBOV"] == SERIES["IBOV"].name
    assert set(p.notes) == {"IBOV", "IMAB", "CDI"}
    assert not p.returns.isna().any().any()
    assert any("antes do IR" in x for x in p.premises)


def test_last_incomplete_month_is_dropped(tmp_path: Path) -> None:
    st = DataStore(tmp_path / "z.duckdb")
    days = pd.bdate_range("2020-01-02", "2020-03-12")
    _put(st, "IBOV", _geo(days, 100.0, 0.001))
    _put(st, "CDI", pd.Series(0.01, index=days))
    p = U.load_panel(["IBOV"], st)
    assert p.returns.index[-1] == pd.Timestamp("2020-02-28")  # março incompleto fica de fora
    st.close()


def test_real_returns_discount_inflation(store: DataStore) -> None:
    nom = U.load_panel(["CDI"], store)
    real = U.load_panel(["CDI"], store, real=True)
    assert real.real and real.returns.index[-1] == pd.Timestamp("2005-11-30")
    common = real.returns.index
    expected = (1 + nom.returns.loc[common, "CDI"]) / 1.005 - 1
    pd.testing.assert_series_equal(real.returns["CDI"], expected, check_names=False)
    assert real.inflation.iloc[0] == pytest.approx(0.005)


def test_currency_conversion_with_ptax(store: DataStore) -> None:
    usd = U.load_panel(["IBOV", "PTAX_USD"], store, currency="USD")
    brl = U.load_panel(["IBOV", "PTAX_USD"], store)
    # dólar visto de quem tem dólares: retorno zero
    assert usd.returns["PTAX_USD"].abs().max() < 1e-12
    fx = brl.returns["PTAX_USD"]
    expected = (1 + brl.returns["IBOV"]) / (1 + fx) - 1
    pd.testing.assert_series_equal(usd.returns["IBOV"], expected, check_names=False)
    assert "PTAX" in usd.notes["IBOV"]
    assert (usd.cash == 0).all() and any("T-bill" in x for x in usd.premises)


def test_usd_asset_into_brl(store: DataStore) -> None:
    days = pd.bdate_range(START, END)
    spx = _geo(days, 1400.0, 0.0003)
    store.upsert_ohlc("SPX", pd.DataFrame({"date": days, "close": spx.to_numpy()}), "yahoo")
    p = U.load_panel(["SPX", "PTAX_USD"], store)  # cache local do Yahoo, sem rede
    r_usd = (1.0003) ** pd.Series(
        [
            len(pd.bdate_range(a, b)) - 1
            for a, b in zip(p.returns.index[:-1], p.returns.index[1:], strict=True)
        ]
    )
    # retorno em BRL = (1 + r_usd)(1 + r_fx) − 1
    got = (1 + p.returns["SPX"].iloc[1:]).to_numpy() / (
        1 + p.returns["PTAX_USD"].iloc[1:]
    ).to_numpy()
    np.testing.assert_allclose(got, r_usd.to_numpy(), rtol=1e-9)


def test_real_usd_without_cpi_is_readable_error(store: DataStore) -> None:
    with pytest.raises(ValueError, match="CPI"):
        U.load_panel(["IBOV"], store, currency="USD", real=True)


def test_daily_panel_interpolates_inflation(store: DataStore) -> None:
    p = U.load_panel(["IBOV", "CDI"], store, freq="D", start=pd.Timestamp("2005-01-01"))
    assert p.freq == "D" and p.periods_per_year == 252
    assert p.returns["IBOV"].to_numpy() == pytest.approx(np.full(len(p.returns), IBOV_DAILY))
    assert (p.inflation > 0).all()
    jun = p.inflation["2005-06-01":"2005-06-30"]
    assert (1 + jun).prod() == pytest.approx(1.005, rel=1e-6)


def test_readable_errors(store: DataStore) -> None:
    with pytest.raises(LookupError, match="NAOEXISTE"):
        U.load_panel(["IBOV", "NAOEXISTE"], store)
    with pytest.raises(LookupError, match="IHFA"):
        U.load_panel(["IHFA"], store)  # série conhecida, mas fora da base
    with pytest.raises(ValueError, match="período comum vazio"):
        U.load_panel(["IBOV"], store, start=pd.Timestamp("2010-01-01"))
    with pytest.raises(ValueError, match="moeda"):
        U.load_panel(["IBOV"], store, currency="EUR")
    with pytest.raises(LookupError, match="taxa anual"):
        _put(store, "SELIC_META", pd.Series(10.0, index=pd.bdate_range(START, END)))
        U.load_panel(["SELIC_META"], store)


def test_panel_is_cached_and_copied(store: DataStore) -> None:
    a = U.load_panel(["IBOV"], store)
    a.returns.iloc[0, 0] = 99.0
    b = U.load_panel(["IBOV"], store)
    assert b.returns.iloc[0, 0] != 99.0


def test_available_universe_filters_by_data(store: DataStore) -> None:
    keys = [a.key for a in U.available_universe(store, min_years=0)]
    assert "CDI" in keys and "BOVA11" in keys and "IHFA" not in keys
    assert not any(a.currency == "USD" for a in U.available_universe(store, min_years=0))
    assert "IMAB" not in [a.key for a in U.available_universe(store, min_years=5)]


def test_default_universe_shape() -> None:
    keys = [a.key for a in U.DEFAULT_UNIVERSE]
    assert 12 <= len(keys) <= 16 and len(set(keys)) == len(keys)
    assert all(a.currency == "BRL" for a in U.DEFAULT_UNIVERSE)
    assert {"CDI", "BOVA11", "IFIX", "IPCA_6", "PTAX_USD"} <= set(keys)
    for a in U.DEFAULT_UNIVERSE:
        assert a.proxy is None or a.proxy_fee > 0


def test_search_assets(store: DataStore) -> None:
    store.con.execute(
        "INSERT INTO fund_registry (fund_id, name, classe_anbima) VALUES "
        "('12345678000199', 'VERDE AÇÕES FIC FIA', 'Ações Livre')"
    )
    store.con.execute(
        "INSERT INTO fund_stats (fund_id, first_date, pl) VALUES ('12345678000199', '2010-01-04', 1e9)"
    )
    assert U.search_assets("bova", store)[0].key == "BOVA11"
    assert "PETR4" in [a.key for a in U.search_assets("petro", store)]
    assert "CDI" in [a.key for a in U.search_assets("cdi", store)]
    funds = U.search_assets("verde acoes", store)
    assert funds and funds[0].key == "FI:12345678000199" and funds[0].group == "Fundos"
    assert U.search_assets("FI:12345678", store)[0].key == "FI:12345678000199"
    assert U.search_assets("", store) == []
    assert not any(a.currency == "USD" for a in U.search_assets("t", store))
    assert "VTI" in [a.key for a in U.search_assets("vti", store, enable_yahoo=True)]


def test_fund_quota_in_panel(store: DataStore) -> None:
    days = pd.bdate_range("2004-01-02", END)
    q = _geo(days, 1.0, 0.0004)
    frame = pd.DataFrame(
        {"fund_id": "12345678000199", "date": days.date, "quota": q.to_numpy(),
         "pl": 1e6, "holders": 10, "inflow": 0.0, "outflow": 0.0}
    )  # fmt: skip
    store.ingest_funds_daily("F", frame)
    p = U.load_panel(["FI:12345678000199", "CDI"], store)
    assert p.returns.index[0] == pd.Timestamp("2004-02-27")
    assert "CVM" in p.notes["FI:12345678000199"]


# --- seletor de ativos (GUI) ----------------------------------------------------------------
def test_asset_picker_weights_and_sum(qtbot: QtBot) -> None:
    from polinvest.gui import theme
    from polinvest.gui.asset_picker import AssetPicker

    found = [
        U.Asset("FI:1", "Fundo Verde", "Fundos", "BRL"),
        U.Asset("BOVA11", "Ibov", "Ações Brasil", "BRL"),
    ]
    w = AssetPicker(search=lambda text: [a for a in found if text.lower() in a.label.lower()])
    qtbot.addWidget(w)
    assert w.weights() == {}
    with qtbot.waitSignal(w.changed):
        w.set_weights({"CDI": 0.6, "IBOV": 0.4})
    assert w.weights() == pytest.approx({"CDI": 0.6, "IBOV": 0.4})
    assert w.is_complete() and theme.UP in w.sum_label.styleSheet()
    assert w.assets()[0].label == "Caixa (CDI)"  # rótulo do universo conhecido

    w._rows[0].spin.setValue(50.0)
    assert not w.is_complete() and "faltam 10,0%" in w.sum_label.text()
    assert theme.DOWN in w.sum_label.styleSheet()

    w.equalize()
    assert w.weights() == pytest.approx({"CDI": 0.5, "IBOV": 0.5})

    # busca: Enter acrescenta a 1ª sugestão (fundo pelo nome)
    w.search.setText("verde")
    w._pick_first()
    assert "FI:1" in w.weights() and w.weights()["FI:1"] == 0.0
    w.add_asset(found[0])  # repetido não duplica
    assert list(w.weights()).count("FI:1") == 1

    w.remove_asset("IBOV")
    assert list(w.weights()) == ["CDI", "FI:1"]
    w.clear()
    assert w.weights() == {}


def test_asset_picker_default_universe_and_screenshot(qtbot: QtBot, tmp_path: Path) -> None:
    from PySide6.QtWidgets import QApplication

    from polinvest.gui import theme
    from polinvest.gui.asset_picker import AssetPicker

    app = QApplication.instance()
    assert isinstance(app, QApplication)
    app.setStyleSheet(theme.STYLESHEET)
    w = AssetPicker(universe=U.DEFAULT_UNIVERSE[:12])
    qtbot.addWidget(w)
    w.resize(560, 520)
    w.load_default()
    assert len(w.weights()) == 12 and w.is_complete()
    assert sum(w.weights().values()) == pytest.approx(1.0)
    w.show()
    qtbot.waitExposed(w)
    out = Path(os.environ.get("POLINVEST_SHOT_DIR", tmp_path)) / "asset_picker.png"
    assert w.grab().save(str(out))
