"""Sessão Simulador: cálculo puro (recorte, janelas, crises, CSV) e tela com motor falso."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from polinvest.gui import simulator as sim
from polinvest.market import backtest, universe
from polinvest.market.backtest import Contribution, Crisis, Rebalance, Result, RollingResult
from polinvest.market.portfolios import Holding, SavedPortfolio
from polinvest.market.universe import Asset, ReturnsPanel

IDX = pd.date_range("2005-01-31", periods=12 * 18, freq="ME")
ASSETS = [
    Asset("CDI", "CDI", "Caixa", "BRL"),
    Asset("IMAB5", "IMA-B 5", "Renda fixa", "BRL"),
    Asset("BOVA11", "BOVA11", "Ações Brasil", "BRL", proxy="IBOV", proxy_fee=0.10),
]


def synthetic_returns() -> pd.DataFrame:
    rng = np.random.default_rng(7)
    n = len(IDX)
    stocks = rng.normal(0.008, 0.06, n)
    stocks[IDX.get_indexer(pd.date_range("2008-06-30", "2009-02-28", freq="ME"))] = -0.08
    return pd.DataFrame(
        {"CDI": np.full(n, 0.009), "IMAB5": rng.normal(0.01, 0.01, n), "BOVA11": stocks},
        index=IDX,
    )


def make_panel(keys: list[str] | None = None) -> ReturnsPanel:
    r = synthetic_returns()
    if keys is not None:
        r = r[keys]
    return ReturnsPanel(
        returns=r,
        freq="M",
        currency="BRL",
        real=False,
        inflation=pd.Series(0.004, index=IDX),
        cash=pd.Series(0.009, index=IDX),
        labels={a.key: a.label for a in ASSETS},
        splices={"BOVA11": pd.Timestamp("2008-11-30")},
        notes={"CDI": "BCB"},
    )


def fake_run(
    returns: pd.DataFrame,
    weights: dict[str, float],
    *,
    rebalance: Rebalance | None = None,
    contribution: Contribution | None = None,
    periods_per_year: int = 12,
    cash: pd.Series | None = None,
    inflation: pd.Series | None = None,
    cost: float = 0.0,
) -> Result:
    """Motor mínimo: rebalanceamento mensal, aporte inicial + recorrente."""
    contribution = contribution or Contribution()
    port = (returns[list(weights)] * pd.Series(weights)).sum(axis=1)
    flows = pd.Series(0.0, index=returns.index)
    flows.iloc[0] += contribution.initial
    if contribution.kind in ("recurring", "lump_recurring"):
        flows.iloc[:: contribution.every] += contribution.amount
    w, vals = 0.0, []
    for f, r in zip(flows, port, strict=True):
        w = (w + f) * (1 + r)
        vals.append(w)
    wealth = pd.Series(vals, index=returns.index)
    dd = wealth / wealth.cummax() - 1
    twr = float((1 + port).prod() ** (periods_per_year / len(port)) - 1)
    metrics = {
        "final": float(wealth.iloc[-1]),
        "invested": float(flows.sum()),
        "gain": float(wealth.iloc[-1] - flows.sum()),
        "twr_pa": twr,
        "irr_pa": twr,
        "cagr": twr,
        "vol_pa": float(port.std() * np.sqrt(periods_per_year)),
        "sharpe": 0.5,
        "max_dd": float(dd.min()),
        "max_dd_money": 1000.0,
        "recovery_periods": float("nan"),
        "worst_12m": -0.2,
        "best_12m": 0.3,
        "pct_positive_12m": 0.8,
        "years": len(port) / periods_per_year,
    }
    return Result(wealth, flows.cumsum(), dd, pd.DataFrame(index=returns.index), flows, metrics)


def fake_rolling(
    returns: pd.DataFrame, weights: dict[str, float], *, years: int, **kw: object
) -> RollingResult:
    span = years * 12
    starts = returns.index[: len(returns) - span + 1]
    rows, paths = [], {}
    for i, s in enumerate(starts):
        res = fake_run(returns.iloc[i : i + span], weights)
        rows.append(res.metrics)
        paths[s] = (res.wealth / res.invested * 100).to_numpy()
    table = pd.DataFrame(rows, index=starts)
    return RollingResult(years, table, pd.DataFrame(paths), len(returns) / span)


CRISIS = Crisis(
    "2008", "Crise de 2008", pd.Timestamp("2008-06-30"), pd.Timestamp("2009-02-28"), "subprime"
)


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backtest, "run", fake_run)
    monkeypatch.setattr(backtest, "rolling", fake_rolling)
    monkeypatch.setattr(backtest, "CRISES", [CRISIS])
    monkeypatch.setattr(universe, "available_universe", lambda store, **kw: list(ASSETS))
    monkeypatch.setattr(universe, "load_panel", lambda keys, store, **kw: make_panel(sorted(keys)))


# --- funções puras ------------------------------------------------------------------------------
def test_fit_example_swaps_missing_assets() -> None:
    w = sim.fit_example({"BOVA11": 0.6, "IMAB": 0.4}, {"IBOV", "IMAB5"})
    assert w == pytest.approx({"IBOV": 0.6, "IMAB5": 0.4})
    assert sim.fit_example({"XYZ": 1.0}, {"CDI"}) == {}
    assert sim.normalized({"A": 2, "B": 2, "C": 0}) == {"A": 0.5, "B": 0.5}


def test_simulate_uses_same_period_and_slices(fakes: None) -> None:
    panel = make_panel()
    pfs = [
        sim.Portfolio("A", "X", {"CDI": 1.0}),
        sim.Portfolio("B", "Y", {"BOVA11": 0.5, "CDI": 0.5}),
    ]
    params = sim.SimParams(start=pd.Timestamp("2010-01-31"), end=pd.Timestamp("2015-12-31"))
    out = sim.simulate(panel, pfs, params)
    assert out.returns.index[0] == pd.Timestamp("2010-01-31")
    assert len(out.returns) == 72
    assert set(out.results) == {"A", "B"}
    # CDI puro a 0,9% a.m. com aporte único de 10 mil
    assert out.results["A"].metrics["final"] == pytest.approx(10_000 * 1.009**72)
    with pytest.raises(ValueError, match="período"):
        sim.simulate(panel, pfs, sim.SimParams(start=pd.Timestamp("2030-01-31")))


def test_transparency_lists_period_sources_and_splice(fakes: None) -> None:
    out = sim.simulate(
        make_panel(), [sim.Portfolio("A", "X", {"BOVA11": 1.0, "CDI": 0.0})], sim.SimParams()
    )
    text = sim.transparency_text(out, {a.key: a for a in ASSETS})
    assert "01/2005 a 12/2022" in text
    assert "BOVA11 antes de 11/2008: IBOV − 0,10% a.a." in text
    assert "antes do IR" in text and "não garante" in text


def test_rolling_summary_percentiles_and_real_loss(fakes: None) -> None:
    out = sim.simulate(make_panel(), [sim.Portfolio("A", "X", {"CDI": 1.0})], sim.SimParams())
    rr = sim.rolling_for(out, "A", 5)
    s = sim.summarize_rolling(rr, out.inflation, real=False, ppy=12)
    assert s.windows == len(out.returns) - 60 + 1
    twr = 1.009**12 - 1
    assert s.twr[50] == pytest.approx(twr)
    assert s.pct_real_loss == 0.0  # CDI 0,9% a.m. > inflação 0,4% a.m.
    s2 = sim.summarize_rolling(rr, pd.Series(0.02, index=IDX), real=False, ppy=12)
    assert s2.pct_real_loss == 1.0


def test_replay_crisis_drawdown_and_recovery(fakes: None) -> None:
    r = pd.DataFrame({"X": 0.0}, index=IDX)
    r.loc["2008-07-31":"2008-08-31", "X"] = -0.10
    r.loc["2009-01-31":"2009-12-31", "X"] = 0.02
    row = sim.replay_crisis(r, {"X": 1.0}, CRISIS, after_months=12, rebalance=Rebalance())
    assert row.covered
    assert row.max_dd == pytest.approx(0.81 - 1)
    assert row.crisis_return == pytest.approx(0.81 * 1.02**2 - 1)
    # vale em 08/2008; 0,81 × 1,02^11 ≥ 1 só em 11/2009 (4 meses parados + 11 de alta)
    assert row.recovery_months == pytest.approx(15)
    late = sim.replay_crisis(
        r.loc["2012":], {"X": 1.0}, CRISIS, after_months=12, rebalance=Rebalance()
    )
    assert not late.covered and "2012" in late.note


def test_parse_flow_csv() -> None:
    flow = sim.parse_flow_csv("data;valor\n05/01/2010;1.000,50\n2011-03-01;-200\n\n")
    assert flow == ((pd.Timestamp("2010-01-05"), 1000.5), (pd.Timestamp("2011-03-01"), -200.0))
    with pytest.raises(ValueError, match="linha 3"):
        sim.parse_flow_csv("01/01/2010;1\n02/01/2010;2\nxx;3")


def test_formatting() -> None:
    assert sim.money(1234567.8, "BRL") == "R$ 1.234.568"
    assert sim.money(-50, "USD") == "−US$ 50"
    assert sim.pct(0.1234, signed=True) == "+12,34%"
    assert sim.months_text(float("nan")) == "não recuperou"
    assert sim.months_text(30) == "30 meses (2,5 anos)"
    assert sim._readable("LookupError: série X não está na base") == "série X não está na base"


# --- tela ---------------------------------------------------------------------------------------
def _saved(name: str, weights: dict[str, float], updated: str) -> SavedPortfolio:
    return SavedPortfolio(name, [Holding(k, w, k, "") for k, w in weights.items()],
                          updated=updated)  # fmt: skip


def make_page(
    qtbot: QtBot, tmp_path: Path, library: list[SavedPortfolio] | None = None
) -> sim.SimulatorPage:
    page = sim.SimulatorPage(tmp_path / "x.duckdb")
    qtbot.addWidget(page)
    page.resize(1600, 950)
    lib = (
        library
        if library is not None
        else [
            _saved("Conservadora", {"CDI": 0.7, "IMAB5": 0.2, "BOVA11": 0.1}, "2026-12-02"),
            _saved("60/40 Brasil", {"BOVA11": 0.6, "IMAB5": 0.4}, "2026-12-01"),
        ]
    )
    page.set_library(lambda: lib)
    return page


def test_page_opens_with_saved_portfolios_and_simulates(
    qtbot: QtBot, tmp_path: Path, fakes: None
) -> None:
    page = make_page(qtbot, tmp_path)
    page.show()
    qtbot.waitUntil(lambda: page._out is not None, timeout=5000)
    names = [e.display_name() for e in page.editors]
    assert names == ["Conservadora", "60/40 Brasil"]  # as da sessão Carteiras, mais recente 1º
    t = page.table
    assert t.columnCount() == len(page.editors)
    assert t.rowCount() == len(sim.METRIC_ROWS)
    assert (it := t.item(0, 0)) is not None and it.text().startswith("R$ ")
    assert "Período:" in page.footer.text() and "antes do IR" in page.footer.text()
    assert "IBOV" in page.footer.text()  # emenda do BOVA11

    # janelas móveis
    page.rtabs.setCurrentWidget(page.tab_rolling)
    qtbot.waitUntil(lambda: page.roll_table.rowCount() == len(page.editors), timeout=5000)
    assert "independentes" in page.roll_info.text()

    # crises
    page.rtabs.setCurrentWidget(page.tab_crisis)
    qtbot.waitUntil(lambda: page.crisis_table.rowCount() == len(page.editors), timeout=5000)
    assert (c := page.crisis_table.item(0, 0)) is not None and c.text().startswith("-")


def test_only_portfolios_from_library(qtbot: QtBot, tmp_path: Path, fakes: None) -> None:
    lib = [_saved(f"P{i}", {"CDI": 1.0 - 0.1 * i, "BOVA11": 0.1 * i}, f"2026-12-0{i + 1}")
           for i in range(5)]  # fmt: skip
    page = make_page(qtbot, tmp_path, lib)
    page.show()
    qtbot.waitUntil(lambda: page._out is not None, timeout=5000)
    n = len(page.editors)
    assert n == sim.MAX_PORTFOLIOS - 1
    assert not hasattr(page, "save_portfolio")  # não cria nem salva carteira aqui
    # todas as carteiras da sessão Carteiras aparecem na lista; as simuladas, marcadas
    assert page.plist.count() == len(lib)
    checked = [page.plist.item(i) for i in range(page.plist.count())
               if page.plist.item(i).checkState() == Qt.CheckState.Checked]  # fmt: skip
    assert len(checked) == n and all(" · " in it.text() for it in checked)
    shown = {e.pid for e in page.editors}
    other = next(p for p in lib if p.id not in shown)
    page.show_portfolio(other.id)
    assert len(page.editors) == n + 1 and page.editors[-1].pid == other.id
    # marcar uma 5ª (já há 4) não entra
    fifth = next(p for p in lib if p.id not in {e.pid for e in page.editors})
    it5 = page._item_for(fifth.id)
    assert it5 is not None
    it5.setCheckState(Qt.CheckState.Checked)
    assert fifth.id not in {e.pid for e in page.editors}
    # desmarcar tira da simulação
    it = page._item_for(other.id)
    assert it is not None
    it.setCheckState(Qt.CheckState.Unchecked)
    assert other.id not in {e.pid for e in page.editors}
    page.show_portfolio(other.id)
    # selecionar na lista → composição (com pizza) no painel Sobre
    seen: list[tuple[str, str]] = []
    page.details.connect(lambda k, h: seen.append((k, h)))
    page.plist.setCurrentRow(-1)
    page.plist.setCurrentItem(page._item_for(other.id))
    assert seen and seen[-1][0] == f"sim:{other.id}" and "data:image/png" in seen[-1][1]
    # mudou na sessão Carteiras → acompanha; apagou → sai
    other.holdings[0].weight = 0.25
    other.holdings[1].weight = 0.75
    other.name = "Renomeada"
    page.refresh_from_library()
    view = next(e for e in page.editors if e.pid == other.id)
    assert view.display_name() == "Renomeada"
    assert view.weights() == pytest.approx({"CDI": 0.25, "BOVA11": 0.75})
    lib.remove(other)
    page.refresh_from_library()
    assert other.id not in {e.pid for e in page.editors}
    # pedir para editar → sinal com o id da selecionada
    got: list[str] = []
    page.edit_portfolio.connect(got.append)
    page.plist.setCurrentRow(0)
    page.edit_btn.click()
    assert got == [page.plist.item(0).data(Qt.ItemDataRole.UserRole)]


def test_display_name_drops_composition() -> None:
    assert sim.display_name("Otimizada #1: 55% BOVA11 · 45% CDI") == "Otimizada #1"
    assert sim.display_name("Renda: fixa") == "Renda: fixa"


def test_empty_library_shows_hint(qtbot: QtBot, tmp_path: Path, fakes: None) -> None:
    page = make_page(qtbot, tmp_path, [])
    page.show()
    qtbot.waitUntil(lambda: page.empty_note.isVisibleTo(page), timeout=5000)
    assert "Carteiras" in page.empty_note.text() and not page.editors


def test_contribution_fields_follow_kind(qtbot: QtBot, tmp_path: Path, fakes: None) -> None:
    page = make_page(qtbot, tmp_path)
    kinds = [k for k, _l, _d in sim.CONTRIBUTION_KINDS]
    page.kind.setCurrentIndex(kinds.index("recurring_indexed"))
    assert page.form.isRowVisible(page.growth)
    assert not page.form.isRowVisible(page.initial)
    p = page.params()
    assert p.contribution.kind == "recurring_indexed" and p.contribution.growth_pa is None
    page.kind.setCurrentIndex(kinds.index("withdrawal_pct"))
    assert page.form.isRowVisible(page.withdrawal)
    page.rebalance.setCurrentIndex(len(sim.REBALANCE_OPTIONS) - 1)
    page.band.setValue(10)
    assert page.params().rebalance == Rebalance("band", band=0.10)


def test_error_is_readable(
    qtbot: QtBot, tmp_path: Path, fakes: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(keys: list[str], store: object, **kw: object) -> ReturnsPanel:
        raise LookupError("BOVA11 não tem dado na base local")

    monkeypatch.setattr(universe, "load_panel", missing)
    page = make_page(qtbot, tmp_path)
    page.show()
    qtbot.waitUntil(lambda: "Não foi possível" in page.status.text(), timeout=5000)
    assert "BOVA11 não tem dado" in page.status.text()
    assert "LookupError" not in page.status.text()


def test_benchmarks_follow_same_dates_and_contributions(fakes: None) -> None:
    out = sim.simulate(
        make_panel(),
        [sim.Portfolio("A", "X", {"BOVA11": 1.0})],
        sim.SimParams(start=pd.Timestamp("2010-01-31"), end=pd.Timestamp("2015-12-31")),
    )
    bench = make_panel(["CDI"])  # sem IPCA_6 na base: essa referência fica de fora
    res = sim.simulate_benchmarks(bench, out)
    assert set(res) == {"CDI"}
    assert res["CDI"].metrics["final"] == pytest.approx(10_000 * 1.009**72)


def test_rolling_for_benchmark_uses_bench_returns(fakes: None) -> None:
    out = sim.simulate(make_panel(), [sim.Portfolio("A", "X", {"BOVA11": 1.0})], sim.SimParams())
    sim.simulate_benchmarks(make_panel(["CDI"]), out)
    rr = sim.rolling_for(out, "CDI", 5)
    s = sim.summarize_rolling(rr, out.inflation, real=False, ppy=12)
    assert s.twr[50] == pytest.approx(1.009**12 - 1)
