"""Motor de backtest (RF-6): fluxos, rebalanceamento, métricas, TIR, janelas móveis e crises.
Dados sintéticos e determinísticos; resultados conferidos contra fórmulas fechadas."""

from __future__ import annotations

import math
import time

import numpy as np
import pandas as pd
import pytest

from polinvest.market import backtest as bt
from polinvest.market.backtest import Contribution, Rebalance

NONE = Rebalance(kind="none")


def _monthly(data: dict[str, list[float]] | dict[str, np.ndarray], start: str = "2000-01-31"):
    n = len(next(iter(data.values())))
    idx = pd.date_range(start, periods=n, freq="ME")
    return pd.DataFrame(data, index=idx)


def _const(r: float, n: int, name: str = "A") -> pd.DataFrame:
    return _monthly({name: [r] * n})


# --- datas e caso fechado ---------------------------------------------------------------------
def test_lump_single_asset_constant_return_closed_form() -> None:
    res = bt.run(_const(0.01, 12), {"A": 1.0}, rebalance=NONE)
    assert len(res.wealth) == 13
    assert res.wealth.index[0] == pd.Timestamp("1999-12-31")  # período 0
    assert res.wealth.index[-1] == pd.Timestamp("2000-12-31")
    expected = 10_000 * 1.01 ** np.arange(13)
    assert res.wealth.to_numpy() == pytest.approx(expected)
    m = res.metrics
    assert m["final"] == pytest.approx(10_000 * 1.01**12)
    assert m["invested"] == pytest.approx(10_000)
    assert m["gain"] == pytest.approx(10_000 * (1.01**12 - 1))
    assert m["twr_pa"] == pytest.approx(1.01**12 - 1)
    assert m["cagr"] == pytest.approx(1.01**12 - 1)
    # 366 dias (2000 é bissexto) na convenção dias/365
    assert m["irr_pa"] == pytest.approx(1.01 ** (12 * 365 / 366) - 1, rel=1e-9)
    assert m["vol_pa"] == pytest.approx(0.0, abs=1e-12)
    assert math.isnan(m["sharpe"])
    assert m["max_dd"] == 0.0 and m["recovery_periods"] == 0.0
    assert m["max_dd_money"] == 0.0
    assert m["worst_12m"] == pytest.approx(1.01**12 - 1)
    assert m["best_12m"] == pytest.approx(1.01**12 - 1)
    assert m["pct_positive_12m"] == 1.0
    assert m["years"] == 1.0
    for key in bt._METRIC_KEYS:
        assert key in m
    assert any("Antes do IR" in a for a in res.assumptions)


def test_start_date_for_daily_and_month_start_indices() -> None:
    daily = pd.DataFrame({"A": [0.0] * 3}, index=pd.bdate_range("2024-01-08", periods=3))
    assert bt.run(daily, {"A": 1}, periods_per_year=252).wealth.index[0] == pd.Timestamp(
        "2024-01-05"
    )
    ms = pd.DataFrame({"A": [0.0] * 3}, index=pd.date_range("2024-02-01", periods=3, freq="MS"))
    assert bt.run(ms, {"A": 1}).wealth.index[0] == pd.Timestamp("2024-01-01")


def test_recurring_closed_form_and_timing_at_period_start() -> None:
    c = Contribution(kind="recurring", amount=100.0)
    res = bt.run(_const(0.01, 12), {"A": 1.0}, contribution=c, rebalance=NONE)
    # aportes em d0..d11 (início de cada período); d12 só mede
    assert res.flows.to_numpy() == pytest.approx([100.0] * 12 + [0.0])
    expected = sum(100 * 1.01 ** (12 - k) for k in range(12))
    assert res.metrics["final"] == pytest.approx(expected)
    assert res.metrics["invested"] == pytest.approx(1200)
    assert res.invested.iloc[-1] == pytest.approx(1200)
    # retorno constante: TWR = retorno do ativo
    assert res.metrics["twr_pa"] == pytest.approx(1.01**12 - 1)
    assert res.metrics["cagr"] == pytest.approx(res.metrics["twr_pa"])  # com fluxos, = TWR


def test_lump_recurring_every_quarter() -> None:
    c = Contribution(kind="lump_recurring", initial=1000.0, amount=300.0, every=3)
    res = bt.run(_const(0.0, 12), {"A": 1.0}, contribution=c)
    nz = res.flows[res.flows != 0]
    assert nz.to_numpy() == pytest.approx([1000, 300, 300, 300])
    assert list(np.nonzero(res.flows.to_numpy())[0]) == [0, 3, 6, 9]
    assert res.metrics["final"] == pytest.approx(1900)


def test_recurring_indexed_by_growth_and_by_inflation() -> None:
    c = Contribution(kind="recurring_indexed", amount=100.0, every=12, growth_pa=0.10)
    res = bt.run(_const(0.0, 36), {"A": 1.0}, contribution=c)
    assert res.flows[res.flows != 0].to_numpy() == pytest.approx([100, 110, 121])
    infl = pd.Series(0.01, index=_const(0.0, 3).index)
    c2 = Contribution(kind="recurring_indexed", amount=100.0)
    res2 = bt.run(_const(0.0, 3), {"A": 1.0}, contribution=c2, inflation=infl)
    assert res2.flows.to_numpy() == pytest.approx([100, 101, 102.01, 0])
    res3 = bt.run(_const(0.0, 3), {"A": 1.0}, contribution=c2)
    assert any("SEM reajuste" in a for a in res3.assumptions)


# --- rebalanceamento --------------------------------------------------------------------------
def test_periodic_rebalance_restores_weights() -> None:
    rets = _monthly({"A": [0.10] * 12, "B": [0.0] * 12})
    res = bt.run(rets, {"A": 0.5, "B": 0.5}, rebalance=Rebalance("periodic", every=3))
    wa = res.weights["A"]
    for k in (3, 6, 9):
        assert wa.iloc[k] == pytest.approx(0.5)
    assert wa.iloc[1] == pytest.approx(1.1 / 2.1)
    assert wa.iloc[2] == pytest.approx(1.21 / 2.21)
    assert wa.iloc[12] == pytest.approx(1.331 / 2.331)  # nunca rebalanceia na última data
    drift = bt.run(rets, {"A": 0.5, "B": 0.5}, rebalance=NONE)
    assert drift.weights["A"].iloc[12] == pytest.approx(1.1**12 / (1.1**12 + 1))
    # rebalancear vendendo o vencedor rende menos aqui (tendência pura)
    assert res.metrics["final"] < drift.metrics["final"]


def test_band_rebalance_only_fires_above_deviation() -> None:
    rets = _monthly({"A": [0.01] * 30, "B": [0.0] * 30})
    res = bt.run(rets, {"A": 0.5, "B": 0.5}, rebalance=Rebalance("band", band=0.05))
    wa = res.weights["A"].to_numpy()
    # 1,01^k / (1,01^k + 1) passa de 0,55 em k = 21 (1,01^21 ≈ 1,2324)
    for k in range(1, 21):
        assert wa[k] == pytest.approx(1.01**k / (1.01**k + 1))
        assert wa[k] < 0.55
    assert wa[21] == pytest.approx(0.5)
    assert wa[22] == pytest.approx(1.01 / 2.01)


def test_band_never_fires_within_band() -> None:
    rets = _monthly({"A": [0.01] * 10, "B": [0.0] * 10})
    res = bt.run(rets, {"A": 0.5, "B": 0.5}, rebalance=Rebalance("band", band=0.10))
    assert res.weights["A"].iloc[-1] == pytest.approx(1.01**10 / (1.01**10 + 1))


def test_rebalance_via_contribution_buys_only_underweight() -> None:
    rets = _monthly({"A": [1.0, 0.0], "B": [0.0, 0.0]})
    c = Contribution(kind="rebalance_via_contribution", initial=100.0, amount=50.0)
    res = bt.run(rets, {"A": 0.5, "B": 0.5}, contribution=c)
    # em d1: A = 100, B = 50; total 200 → déficit de B = 50 → aporte todo em B
    assert res.weights.iloc[1].to_numpy() == pytest.approx([0.5, 0.5])
    assert res.wealth.iloc[1] == pytest.approx(200)
    assert any("sem vendas" in a for a in res.assumptions)


def test_alloc_via_partial_and_surplus() -> None:
    w = np.array([0.5, 0.5])
    h = np.array([100.0, 50.0])
    assert bt._alloc_via(h, w, 20.0) == pytest.approx([0, 20])  # déficit maior que o aporte
    assert bt._alloc_via(h, w, 70.0) == pytest.approx([10, 60])  # cobre e divide o resto


# --- TWR × TIR --------------------------------------------------------------------------------
def test_twr_independent_of_contributions_irr_depends() -> None:
    rets = _monthly({"A": [0.10, -0.20, 0.10, 0.15, -0.05, 0.10]})
    lump = bt.run(rets, {"A": 1.0}, rebalance=NONE)
    big_before_drop = Contribution(
        kind="flow", initial=1000.0, flow=((rets.index[0], 50_000.0),)
    )  # aporte em d1, antes da queda de 20%
    flow = bt.run(rets, {"A": 1.0}, rebalance=NONE, contribution=big_before_drop)
    assert flow.metrics["twr_pa"] == pytest.approx(lump.metrics["twr_pa"])
    assert flow.metrics["max_dd"] == pytest.approx(lump.metrics["max_dd"])
    assert flow.metrics["irr_pa"] < lump.metrics["irr_pa"] - 0.05
    assert lump.metrics["irr_pa"] == pytest.approx(lump.metrics["twr_pa"], abs=0.01)


def test_xirr_known_values() -> None:
    d = pd.DatetimeIndex(["2020-01-01", "2020-12-31"])  # 365 dias
    assert bt.xirr(d, [-1000.0, 1100.0]) == pytest.approx(0.10, abs=1e-10)
    # exemplo da documentação do XIRR do Excel: 0,373362535
    d2 = pd.DatetimeIndex(["2008-01-01", "2008-03-01", "2008-10-30", "2009-02-15", "2009-04-01"])
    assert bt.xirr(d2, [-10_000, 2750, 4250, 3250, 2750]) == pytest.approx(0.373362535, abs=1e-8)
    # ordem dos fluxos não importa
    assert bt.xirr(d2[::-1], [2750, 3250, 4250, 2750, -10_000]) == pytest.approx(0.373362535)
    # perda total quase completa e ganho enorme
    assert bt.xirr(d, [-1000.0, 1.0]) == pytest.approx(-0.999, abs=1e-6)
    assert bt.xirr(d, [-1.0, 50.0]) == pytest.approx(49.0, rel=1e-8)


def test_xirr_without_sign_change_is_nan() -> None:
    d = pd.DatetimeIndex(["2020-01-01", "2021-01-01"])
    assert math.isnan(bt.xirr(d, [-1.0, -2.0]))
    assert math.isnan(bt.xirr(d, [0.0, 0.0]))
    assert math.isnan(bt.xirr(pd.DatetimeIndex([]), []))
    with pytest.raises(ValueError):
        bt.xirr(d, [1.0])


# --- drawdown e recuperação -------------------------------------------------------------------
def test_drawdown_and_recovery_on_built_series() -> None:
    rets = _monthly({"A": [0.1, -0.5, 0.5, 0.5, 0.1]})
    res = bt.run(rets, {"A": 1.0}, contribution=Contribution(initial=100.0))
    # cota: 1; 1,1; 0,55; 0,825; 1,2375; 1,36125
    assert res.drawdown.to_numpy() == pytest.approx([0, 0, -0.5, -0.25, 0, 0])
    assert res.metrics["max_dd"] == pytest.approx(-0.5)
    assert res.metrics["recovery_periods"] == 2.0
    assert res.metrics["max_dd_money"] == pytest.approx(-55.0)  # de 110 a 55


def test_drawdown_not_recovered_is_nan() -> None:
    rets = _monthly({"A": [0.1, -0.5, 0.2]})
    res = bt.run(rets, {"A": 1.0})
    assert math.isnan(res.metrics["recovery_periods"])
    assert res.metrics["max_dd"] == pytest.approx(-0.5)


def test_contribution_does_not_hide_drawdown_in_twr() -> None:
    rets = _monthly({"A": [-0.3, 0.0, 0.0]})
    c = Contribution(kind="flow", initial=100.0, flow=((rets.index[0], 1000.0),))
    res = bt.run(rets, {"A": 1.0}, contribution=c)
    assert res.wealth.iloc[1] > res.wealth.iloc[0]  # patrimônio subiu só pelo aporte
    assert res.metrics["max_dd"] == pytest.approx(-0.3)
    assert res.metrics["max_dd_money"] == pytest.approx(-30.0)


# --- estratégias ------------------------------------------------------------------------------
def test_dca_and_lump_converge_with_zero_return() -> None:
    rets = _const(0.0, 24)
    lump = bt.run(rets, {"A": 1.0})
    dca = bt.run(rets, {"A": 1.0}, contribution=Contribution(kind="dca", parcels=12))
    assert dca.metrics["final"] == pytest.approx(lump.metrics["final"])
    assert dca.flows.iloc[:12].to_numpy() == pytest.approx([10_000 / 12] * 12)
    assert dca.flows.iloc[12:].sum() == 0
    up = _const(0.01, 24)
    assert (
        bt.run(up, {"A": 1.0}).metrics["final"]
        > bt.run(up, {"A": 1.0}, contribution=Contribution(kind="dca", parcels=12)).metrics["final"]
    )


def test_value_averaging_follows_target() -> None:
    rng = np.random.default_rng(7)
    rets = _monthly({"A": rng.normal(0.01, 0.05, 36)})
    c = Contribution(kind="value_averaging", initial=1000.0, amount=100.0, target_growth_pa=0.12)
    res = bt.run(rets, {"A": 1.0}, contribution=c)
    g = 1.12 ** (1 / 12)
    k = np.arange(36)
    target = 1000 * g**k + 100 * (g**k - 1) / (g - 1)
    assert res.wealth.to_numpy()[:36] == pytest.approx(target)
    assert (res.flows < 0).any()  # mercado acima da meta → resgate
    assert (res.flows > 0).any()


def test_value_averaging_zero_growth() -> None:
    c = Contribution(kind="value_averaging", initial=1000.0, amount=10.0, target_growth_pa=0.0)
    res = bt.run(_const(0.0, 5), {"A": 1.0}, contribution=c)
    assert res.wealth.to_numpy()[:5] == pytest.approx([1000, 1010, 1020, 1030, 1040])


def test_fixed_real_withdrawal_never_negative_and_stops() -> None:
    c = Contribution(kind="withdrawal_fixed_real", initial=1000.0, amount=300.0, growth_pa=0.0)
    res = bt.run(_const(0.0, 8), {"A": 1.0}, contribution=c)
    assert (res.wealth >= 0).all()
    assert res.flows.to_numpy() == pytest.approx([1000, -300, -300, -300, -100, 0, 0, 0, 0])
    assert res.metrics["depleted"] == 1.0
    assert res.metrics["final"] == 0.0
    assert any("esgotou" in a for a in res.assumptions)


def test_fixed_real_withdrawal_indexed_by_inflation() -> None:
    rets = _const(0.0, 3)
    infl = pd.Series([0.10, 0.10, 0.10], index=rets.index)
    c = Contribution(kind="withdrawal_fixed_real", initial=1000.0, amount=100.0)
    res = bt.run(rets, {"A": 1.0}, contribution=c, inflation=infl)
    assert res.flows.to_numpy() == pytest.approx([1000, -110, -121, 0])
    assert res.metrics["depleted"] == 0.0


def test_pct_withdrawal() -> None:
    c = Contribution(kind="withdrawal_pct", initial=1000.0, withdrawal_pct_pa=0.12)
    res = bt.run(_const(0.0, 12), {"A": 1.0}, contribution=c)
    assert res.metrics["final"] == pytest.approx(1000 * 0.99**11)
    assert res.flows.iloc[1] == pytest.approx(-10.0)


def test_flow_dates_map_to_start_of_containing_period() -> None:
    rets = _const(0.0, 6)
    c = Contribution(
        kind="flow",
        initial=100.0,
        flow=(
            (pd.Timestamp("2000-02-15"), 50.0),  # meio de fev → d1 (31/01)
            (pd.Timestamp("2000-03-31"), -20.0),  # data exata → d3
            (pd.Timestamp("2030-01-01"), 999.0),  # depois do fim → ignorado
        ),
    )
    res = bt.run(rets, {"A": 1.0}, contribution=c)
    assert res.flows.to_numpy() == pytest.approx([100, 50, 0, -20, 0, 0, 0])
    assert any("ignorados" in a for a in res.assumptions)


# --- custos -----------------------------------------------------------------------------------
def test_costs_reduce_wealth() -> None:
    res = bt.run(_const(0.01, 12), {"A": 1.0}, cost=0.01)
    assert res.metrics["final"] == pytest.approx(10_000 * 0.99 * 1.01**12)
    assert res.metrics["costs"] == pytest.approx(100.0)
    rets = _monthly({"A": [0.10] * 12, "B": [0.0] * 12})
    free = bt.run(rets, {"A": 0.5, "B": 0.5}, rebalance=Rebalance("periodic", every=3))
    paid = bt.run(rets, {"A": 0.5, "B": 0.5}, rebalance=Rebalance("periodic", every=3), cost=0.002)
    assert paid.metrics["final"] < free.metrics["final"]
    assert paid.metrics["costs"] > 20.0  # 0,2% na entrada + giros
    assert paid.weights.iloc[3].to_numpy() == pytest.approx([0.5, 0.5])


# --- métricas ---------------------------------------------------------------------------------
def test_metrics_from_wealth_matches_run_and_sharpe_uses_cash() -> None:
    rets = _monthly({"A": [0.02, -0.01] * 12})
    cash = pd.Series(0.005, index=rets.index)
    res = bt.run(rets, {"A": 1.0}, cash=cash)
    m = bt.metrics_from_wealth(res.wealth, res.flows, 12, cash)
    for key in bt._METRIC_KEYS:
        a, b = res.metrics[key], m[key]
        assert (math.isnan(a) and math.isnan(b)) or a == pytest.approx(b)
    cash_pa = 1.005**12 - 1
    assert m["sharpe"] == pytest.approx((m["twr_pa"] - cash_pa) / m["vol_pa"])
    r = np.array([0.02, -0.01] * 12)
    assert m["vol_pa"] == pytest.approx(np.std(r, ddof=1) * math.sqrt(12))
    # 13 janelas de 12 meses, alternando começo em +2% e em −1%: mesmo retorno em todas
    assert m["worst_12m"] == pytest.approx((1.02 * 0.99) ** 6 - 1)
    assert m["best_12m"] == pytest.approx(m["worst_12m"])
    # cash por posição (índice diferente, mesmo tamanho)
    m2 = bt.metrics_from_wealth(res.wealth, res.flows, 12, cash.reset_index(drop=True))
    assert m2["sharpe"] == pytest.approx(m["sharpe"])


def test_twelve_month_windows_count_and_share_positive() -> None:
    r = [0.05] * 12 + [-0.05] * 12
    res = bt.run(_monthly({"A": r}), {"A": 1.0})
    assert res.metrics["best_12m"] == pytest.approx(1.05**12 - 1)
    assert res.metrics["worst_12m"] == pytest.approx(0.95**12 - 1)
    # 13 janelas; 1,05^a·0,95^(12−a) > 1 ⇔ a ≥ 7 → a = 12..7 (6 janelas)
    assert res.metrics["pct_positive_12m"] == pytest.approx(6 / 13)


def test_short_series_has_nan_12m_metrics() -> None:
    res = bt.run(_const(0.01, 6), {"A": 1.0})
    assert math.isnan(res.metrics["worst_12m"])
    assert res.metrics["years"] == 0.5


# --- validação --------------------------------------------------------------------------------
def test_input_validation() -> None:
    rets = _monthly({"A": [0.01, np.nan], "B": [0.0, 0.0]})
    with pytest.raises(ValueError, match="sem série"):
        bt.run(rets, {"X": 1.0})
    with pytest.raises(ValueError, match="lacunas"):
        bt.run(rets, {"A": 1.0})
    with pytest.raises(ValueError, match="negativos"):
        bt.run(rets, {"B": -1.0})
    res = bt.run(rets, {"A": 0.0, "B": 2.0})  # peso zero ignora a lacuna; normaliza
    assert list(res.weights.columns) == ["B"]
    assert any("normalizados" in a for a in res.assumptions)


# --- janelas móveis ---------------------------------------------------------------------------
def test_rolling_counts_paths_and_independence() -> None:
    rng = np.random.default_rng(1)
    rets = _monthly({"A": rng.normal(0.008, 0.04, 300), "B": rng.normal(0.006, 0.02, 300)})
    roll = bt.rolling(rets, {"A": 0.6, "B": 0.4}, years=5)
    assert len(roll.table) == 300 - 60 + 1
    assert roll.independent == pytest.approx(5.0)
    assert roll.paths.shape == (61, 241)
    assert roll.paths.iloc[0].to_numpy() == pytest.approx(100.0)
    assert roll.table.index[0] == pd.Timestamp("1999-12-31")
    assert roll.table.index[1] == rets.index[0]
    # janela 10 confere com um run() isolado
    one = bt.run(rets.iloc[10:70], {"A": 0.6, "B": 0.4})
    for key in ("final", "twr_pa", "irr_pa", "max_dd", "vol_pa", "worst_12m"):
        assert roll.table.iloc[10][key] == pytest.approx(one.metrics[key])
    assert roll.paths.iloc[-1, 10] == pytest.approx(one.metrics["final"] / 10_000 * 100)
    stepped = bt.rolling(rets, {"A": 0.6, "B": 0.4}, years=5, step=12)
    assert len(stepped.table) == 21  # inícios 0, 12, …, 240


def test_rolling_insufficient_data() -> None:
    roll = bt.rolling(_const(0.01, 30), {"A": 1.0}, years=5)
    assert roll.table.empty
    assert roll.independent == pytest.approx(0.5)
    assert any("insuficientes" in n for n in roll.notes)


def test_rolling_paths_with_recurring_divide_by_contributed() -> None:
    c = Contribution(kind="recurring", amount=100.0)
    roll = bt.rolling(_const(0.0, 24), {"A": 1.0}, years=1, contribution=c)
    assert len(roll.table) == 13
    assert roll.paths.to_numpy() == pytest.approx(100.0)


def test_rolling_speed_25y_monthly_5y_windows_5_assets() -> None:
    rng = np.random.default_rng(3)
    rets = _monthly({k: rng.normal(0.007, 0.04, 300) for k in "ABCDE"})
    w = dict.fromkeys("ABCDE", 0.2)
    t0 = time.perf_counter()
    bt.rolling(rets, w, years=5)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0, f"{elapsed:.2f} s"


# --- crises -----------------------------------------------------------------------------------
def test_crises_catalog() -> None:
    keys = [c.key for c in bt.CRISES]
    assert len(keys) == len(set(keys))
    for required in ("dotcom", "br_2002", "gfc_2008", "br_2015", "covid_2020", "rates_2022"):
        assert required in keys
    for c in bt.CRISES:
        assert c.start < c.end
        assert "Fonte" in c.description


def test_crisis_replay_cuts_window_and_reports() -> None:
    n = 26 * 12
    r = np.full(n, 0.01)
    rets = _monthly({"A": r})
    gfc = next(c for c in bt.CRISES if c.key == "gfc_2008")
    rets.loc["2008-01-31":"2008-10-31", "A"] = -0.05
    res = bt.crisis_replay(rets, {"A": 1.0}, gfc, recovery_months=24)
    assert res.wealth.index[0] == pd.Timestamp("2007-10-31")
    assert res.wealth.index[-1] == pd.Timestamp("2011-02-28")
    assert res.metrics["crisis_dd"] == pytest.approx(0.95**10 - 1)
    assert res.metrics["recovered"] == 0.0  # 1%/mês por 28 meses não recupera −40%
    assert res.metrics["coverage"] == pytest.approx(1.0)
    assert "Crise financeira global" in res.assumptions[0]
    late = rets.loc["2009-06-30":]
    with pytest.raises(ValueError):
        bt.crisis_replay(late, {"A": 1.0}, gfc)


# --- aportes mensais num ativo (sessão Gráfico) --------------------------------------------------
def test_monthly_contributions_constant_price_keeps_what_was_paid() -> None:
    idx = pd.bdate_range("2023-01-02", "2023-12-29")
    r = bt.monthly_contributions(pd.Series(50.0, index=idx), 1000.0)
    assert len(r.contribution_dates) == 12
    assert all(d == idx[idx.to_period("M") == d.to_period("M")][0] for d in r.contribution_dates)
    assert r.total_invested == pytest.approx(12_000.0)
    assert np.allclose(r.balance.to_numpy(), r.invested.to_numpy())
    assert r.gain == pytest.approx(0.0, abs=1e-9)
    assert r.irr_pa == pytest.approx(0.0, abs=1e-6)


def test_monthly_contributions_asset_that_doubles() -> None:
    # preço 10 em janeiro e 20 de fevereiro em diante: o aporte de janeiro dobra, os outros não
    idx = pd.bdate_range("2024-01-01", "2024-03-29")
    price = pd.Series(np.where(idx.month == 1, 10.0, 20.0), index=idx)
    r = bt.monthly_contributions(price, 1000.0)
    assert r.total_invested == pytest.approx(3000.0)
    assert r.final == pytest.approx(4000.0)  # 100 + 50 + 50 cotas × 20
    assert r.gain == pytest.approx(1000.0)
    assert r.balance.loc["2024-01-31"] == pytest.approx(1000.0)
    assert r.irr_pa > 1.0  # dobrar em 1 mês: TIR anual altíssima


def test_monthly_contributions_start_and_irr_against_closed_form() -> None:
    # 1% ao mês, cotado no 1º dia útil; o aporte começa em `start`
    idx = pd.bdate_range("2020-01-01", "2022-12-30")
    months = (idx.year - 2020) * 12 + idx.month - 1
    price = pd.Series(100 * 1.01 ** months.to_numpy(dtype=float), index=idx)
    r = bt.monthly_contributions(price, 500.0, pd.Timestamp("2021-01-01"))
    assert r.balance.index[0] >= pd.Timestamp("2021-01-01")
    assert len(r.contribution_dates) == 24
    expected = 500.0 * sum(1.01**j for j in range(24))  # o 1º rende 23 meses, o último nada
    assert r.final == pytest.approx(expected, rel=1e-9)
    assert r.irr_pa == pytest.approx(1.01**12 - 1, abs=0.01)


def test_monthly_contributions_empty_after_start() -> None:
    idx = pd.bdate_range("2020-01-01", periods=10)
    r = bt.monthly_contributions(pd.Series(1.0, index=idx), 100.0, pd.Timestamp("2030-01-01"))
    assert r.balance.empty and math.isnan(r.irr_pa) and r.total_invested == 0.0
