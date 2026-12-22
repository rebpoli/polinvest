"""Otimizador em grade (F4): tamanho e enumeração do grid, métricas de trajetória, otimização em
painel sintético, aderência por janelas, cancelamento e a tela."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from polinvest.market import optimizer as opt
from polinvest.market.profile import Bands


@dataclass
class FakePanel:
    returns: pd.DataFrame
    freq: str = "M"
    currency: str = "BRL"
    real: bool = True
    inflation: pd.Series = field(default_factory=pd.Series)
    cash: pd.Series = field(default_factory=pd.Series)
    labels: dict[str, str] = field(default_factory=dict)
    splices: dict[str, pd.Timestamp] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)
    starts: dict[str, pd.Timestamp] = field(default_factory=dict)

    @property
    def periods_per_year(self) -> int:
        return 12


def _panel(cols: dict[str, np.ndarray], start: str = "2000-01-31") -> FakePanel:
    n = len(next(iter(cols.values())))
    idx = pd.date_range(start, periods=n, freq="ME")
    return FakePanel(pd.DataFrame(cols, index=idx), cash=pd.Series(0.005, index=idx))


# ------------------------------------------------------------------ grid


def test_grid_size_matches_docs_table() -> None:
    assert opt.grid_size(10, 3) == 10 + 45 * 19 + 120 * 171 == 21_385  # "21 mil"
    assert round(opt.grid_size(10, 4), -3) == 225_000
    assert round(opt.grid_size(15, 4) / 1e6, 1) == 1.4
    assert round(opt.grid_size(20, 3), -3) == 199_000
    assert round(opt.grid_size(15, 5) / 1e6) == 13
    assert opt.grid_size(3, 10) == opt.grid_size(3, 3)  # k > N não inventa carteiras


def test_enumerate_grid_sums_one_respects_k_and_is_complete() -> None:
    g = opt.enumerate_grid(6, 3)
    assert g.shape == (opt.grid_size(6, 3), 6)
    assert np.allclose(g.sum(axis=1), 1.0)
    assert (np.count_nonzero(g, axis=1) <= 3).all()
    units = np.round(g / opt.STEP)
    assert np.allclose(units * opt.STEP, g)  # múltiplos de 5%
    assert len(np.unique(units, axis=0)) == len(g)  # sem repetidas
    assert ((g == 0) | (g >= opt.STEP - 1e-12)).all()


def test_iter_grid_blocks_cover_the_grid() -> None:
    total = sum(len(b) for b in opt.iter_grid(8, 3, block=1000))
    assert total == opt.grid_size(8, 3)
    with pytest.raises(ValueError):
        opt.grid_size(4, 2, step=0.03)


# ------------------------------------------------------------------ trajetórias


def test_path_metrics_on_known_path() -> None:
    wealth = np.array([1.0, 1.1, 0.88, 0.99, 1.1, 1.21])[:, None]
    m = opt.path_metrics(wealth, periods_per_year=12)
    assert m["max_dd"][0] == pytest.approx(0.2)
    assert m["recovery"][0] == pytest.approx(2)  # 2 meses abaixo do pico (0,88 e 0,99)
    assert m["potential"][0] == pytest.approx(1.21 ** (12 / 5) - 1)
    assert math.isnan(m["worst_12m"][0])  # menos de 12 meses


def test_wealth_paths_rebalancing() -> None:
    r = np.array([[0.10, 0.0], [0.10, 0.0], [0.0, 0.0]])
    w = np.array([[0.5, 0.5]])
    never = opt.wealth_paths(r, w, every=0)[:, 0]
    assert never[-1] == pytest.approx(0.5 * 1.21 + 0.5)
    monthly = opt.wealth_paths(r, w, every=1)[:, 0]
    assert monthly[-1] == pytest.approx(1.05**2)
    two = opt.wealth_paths(r, w, every=2)[:, 0]
    assert two[2] == pytest.approx(0.5 * 1.21 + 0.5)


# ------------------------------------------------------------------ otimização


def _synthetic() -> FakePanel:
    rng = np.random.default_rng(7)
    n = 180
    return _panel({
        "BOM": 0.010 + rng.normal(0, 0.004, n),  # ~12,7% a.a., vol baixa
        "MEDIO": 0.005 + rng.normal(0, 0.01, n),
        "RUIM": -0.004 + rng.normal(0, 0.03, n),
        "VOLATIL": 0.004 + rng.normal(0, 0.08, n),
    })  # fmt: skip


def test_optimize_finds_obvious_portfolio() -> None:
    bands = Bands(vol=(0.0, 0.5), max_dd=0.6, potential=(-0.5, 0.5), k=2)
    res = opt.optimize(_synthetic(), bands, top=5, reference_weights={"MEDIO": 1.0},
                       reference_name="teste")  # fmt: skip
    assert res.tested == opt.grid_size(4, 2)
    assert res.survivors > 0 and not res.cancelled
    best = res.candidates.iloc[0]
    assert best["BOM"] == pytest.approx(1.0)
    assert best["n_assets"] == 1
    assert res.keys == ["BOM", "MEDIO", "RUIM", "VOLATIL"]
    for col in ["potential", "vol", "max_dd", "recovery", "worst_12m", "sharpe", "robust_score",
                "rank_reason", "adh_5", "adh_10"]:  # fmt: skip
        assert col in res.candidates.columns
    assert np.isnan(res.candidates["adh_20"]).all()  # 15 anos de dados: 20 anos não cabe
    assert set(res.comparison["kind"]) == {"1/N", "modelo"} if res.comparison is not None else False
    assert res.equal_weight["potential"] < best["potential"]
    assert res.reference["potential"] == pytest.approx(
        float(res.comparison.iloc[1]["potential"])  # type: ignore[union-attr]
    )
    assert res.frontier is not None and res.frontier["pareto"].any()
    assert any("testadas" in n for n in res.notes)


def test_optimize_respects_bands_and_prefers_simple() -> None:
    bands = Bands(vol=(0.0, 0.05), max_dd=0.10, potential=(0.0, 0.08), k=3)
    res = opt.optimize(_synthetic(), bands, top=10)
    c = res.candidates
    assert not c.empty and c["in_bands"].all()
    assert (c["vol"] <= 0.05 + 1e-9).all() and (c["max_dd"] <= 0.10 + 1e-9).all()
    # o retorno não é limite: é maximizado — nenhuma avaliada nos limites vai muito além
    fr = res.frontier
    assert fr is not None
    assert c["potential"].max() >= fr.loc[fr["in_band"], "potential"].max() - 0.01
    assert np.allclose(c[res.keys].sum(axis=1), 1.0)
    assert (c["n_assets"] <= 3).all()
    # mesmo resultado em nova execução (P3)
    again = opt.optimize(_synthetic(), bands, top=10)
    pd.testing.assert_frame_equal(c, again.candidates)


def test_optimize_min_dd_and_fallback_when_impossible() -> None:
    p = _synthetic()
    res = opt.optimize(p, Bands(vol=(0.0, 0.5), max_dd=0.9, potential=(-0.5, 0.5), k=2),
                       objective="min_dd", top=3)  # fmt: skip
    assert res.candidates.iloc[0]["max_dd"] <= res.candidates["max_dd"].max()
    impossible = Bands(vol=(0.0, 0.001), max_dd=0.001, potential=(0.5, 0.6), k=2)
    res2 = opt.optimize(p, impossible, top=3)
    assert res2.survivors == 0
    assert not res2.candidates.empty and not res2.candidates["in_bands"].any()
    assert any("Nenhuma carteira" in n for n in res2.notes)


def test_expected_return_is_median_over_horizon_windows() -> None:
    # 12 meses a +2% e depois 12 a 0%: janelas de 12 meses vão de +26,8% a 0%
    r = np.r_[np.full(12, 0.02), np.zeros(12)]
    wealth = np.r_[1.0, np.cumprod(1 + r)][:, None]
    m = opt.path_metrics(wealth, 12, horizon_periods=12)
    ann = wealth[12:, 0] / wealth[:-12, 0] - 1
    assert m["potential"][0] == pytest.approx(np.median(ann))
    assert m["worst_horizon"][0] == pytest.approx(0.0)
    full = opt.path_metrics(wealth, 12)  # sem horizonte: período todo
    assert full["potential"][0] == pytest.approx((1.02**12) ** 0.5 - 1)  # 2 anos
    # o horizonte do perfil entra nas premissas; retorno não é objetivo antigo de faixa
    res = opt.optimize(_synthetic(), Bands(vol=(0, 1), max_dd=1, potential=(0, 0), k=2,
                                           horizon_years=3), top=2)  # fmt: skip
    assert any("janelas de 3 anos" in p for p in res.premises)
    with pytest.raises(ValueError):
        opt.optimize(_synthetic(), Bands(vol=(0, 1), max_dd=1, potential=(0, 0)),
                     objective="max_adherence")  # fmt: skip


def test_cancel_stops_early() -> None:
    calls: list[str] = []
    res = opt.optimize(_synthetic(), Bands(vol=(0, 1), max_dd=1, potential=(-1, 1), k=4),
                       progress=calls.append, stop=lambda: True)  # fmt: skip
    assert res.cancelled and res.candidates.empty
    assert any("interrompida" in n for n in res.notes)


def test_too_big_grid_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(opt, "MAX_GRID", 10)
    with pytest.raises(ValueError, match="demais"):
        opt.optimize(_synthetic(), Bands(vol=(0, 1), max_dd=1, potential=(-1, 1), k=4))


# ------------------------------------------------------------------ aderência


def test_adherence_constructed_case() -> None:
    n = 12 * 12  # 12 anos
    on_center = np.full(n, 1.06 ** (1 / 12) - 1)  # cresce exatamente no centro do cone
    rocket = np.full(n, 1.40 ** (1 / 12) - 1)  # sempre acima da faixa
    p = _panel({"CENTRO": on_center, "FOGUETE": rocket})
    bands = Bands(vol=(0.04, 0.06), max_dd=0.05, potential=(0.05, 0.07))
    tab = opt.adherence(p, {"CENTRO": 1.0}, bands, windows=(5, 10, 20))
    five = tab.loc[5]
    assert five["pct_time_in_band"] == pytest.approx(1.0)
    assert five["pct_end_in_band"] == pytest.approx(1.0)
    assert five["pct_dd_ok"] == pytest.approx(1.0)
    assert np.isnan(five["pct_below"]) and np.isnan(five["pct_above"])  # nunca saiu da faixa
    assert five["median_pa"] == pytest.approx(0.06)
    assert five["n_windows"] == n - 60 + 1
    assert five["n_independent"] == pytest.approx(n / 60, abs=0.01)
    assert np.isnan(tab.loc[20, "pct_time_in_band"]) and tab.loc[20, "n_windows"] == 0
    assert "dados insuficientes" in tab.loc[20, "note"]
    assert any("dados insuficientes" in t for t in tab.attrs["notes"])
    up = opt.adherence(p, {"FOGUETE": 1.0}, bands, windows=(5,)).loc[5]
    assert up["pct_above"] == pytest.approx(1.0) and up["pct_time_in_band"] == 0
    paths = opt.window_paths(p, {"CENTRO": 1.0}, 5)
    assert paths.shape == (61, n - 60 + 1)
    assert paths.iloc[0].eq(100).all()


# ------------------------------------------------------------------ tela


def test_optimizer_page_runs_and_sends(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    from polinvest.gui import optimizer_page as page_mod
    from polinvest.market.universe import Asset

    panel = _synthetic()
    assets = [Asset(k, k, "Teste", "BRL") for k in panel.returns.columns]
    monkeypatch.setattr(page_mod, "_universe", lambda _db, _y: assets)
    monkeypatch.setattr(page_mod, "_load_panel", lambda _db, keys, _b, _y: panel)
    page = page_mod.OptimizerPage()
    qtbot.addWidget(page)
    page.reload_universe(sync=True)
    assert page.selected_keys() == list(panel.returns.columns)
    page.set_bands(Bands(vol=(0.0, 0.5), max_dd=0.6, potential=(-0.5, 0.5), k=2))
    assert page.k_spin.value() == 2
    page.run_sync()
    assert page.result is not None and page.table_model.rowCount() >= 2
    assert "testadas" in page.summary.text()
    sent: list[tuple[dict[str, float], str]] = []
    page.send_to_simulator.connect(lambda w, name: sent.append((w, name)))
    page.table.selectRow(0)
    page.send_button.click()
    assert sent and sum(sent[0][0].values()) == pytest.approx(1.0)
    # aprovar: vai para o conjunto de carteiras com as métricas anotadas; seleção avança
    approved: list[tuple[dict[str, float], str, str]] = []
    page.approved.connect(lambda w, name, notes: approved.append((w, name, notes)))
    first = sum(1 for r in page.rows if r["_compare"])
    page.table.selectRow(first)
    page.approve_selected()
    assert approved and "#1" in approved[0][1] and "retorno esperado" in approved[0][2]
    assert page.rows[first]["_decision"] == "approved"
    assert page._selected_row() is page.rows[first + 1]
    page.reject_selected()
    assert page.rows[first + 1]["_decision"] == "rejected"
    page.table.selectRow(first + 1)
    page.reject_selected()  # desfaz
    assert page.rows[first + 1]["_decision"] == ""


def test_optimizer_page_background_job(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    from polinvest.gui import optimizer_page as page_mod
    from polinvest.market.universe import Asset

    panel = _synthetic()
    assets = [Asset(k, k, "Teste", "BRL") for k in panel.returns.columns]
    monkeypatch.setattr(page_mod, "_universe", lambda _db, _y: assets)
    monkeypatch.setattr(page_mod, "_load_panel", lambda _db, keys, _b, _y: panel)
    page = page_mod.OptimizerPage()
    qtbot.addWidget(page)
    page.reload_universe(sync=True)
    page.set_bands(Bands(vol=(0.0, 0.5), max_dd=0.6, potential=(-0.5, 0.5), k=3))
    page.run()
    qtbot.waitUntil(lambda: page.result is not None, timeout=20_000)
    assert page.result is not None and not page.result.cancelled
    assert page.heat.rowCount() == page.table_model.rowCount()
    assert page.run_button.isEnabled() and not page.stop_button.isEnabled()


def test_scatter_accepts_frontier_without_index_zero(qtbot: QtBot) -> None:
    """Regressão: a fronteira ordenada tinha índice sem o rótulo 0 e o pyqtgraph quebrava."""
    from polinvest.gui import optimizer_page as page_mod

    page = page_mod.OptimizerPage()
    qtbot.addWidget(page)
    fr = pd.DataFrame(
        {"vol": [0.10, 0.05, 0.08], "potential": [0.07, 0.03, 0.05],
         "max_dd": [0.2, 0.1, 0.15], "in_band": [True, False, True],
         "pareto": [True, False, True]},
        index=[7, 3, 9],
    )  # fmt: skip
    res = opt.OptimizeResult(candidates=pd.DataFrame(), tested=3, survivors=2, frontier=fr)
    page._draw_scatter(res, Bands(vol=(0.0, 0.2), max_dd=0.3, potential=(0.0, 0.1)), [])


def test_optimizer_universe_modes_and_subsets(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from polinvest.gui import optimizer_page as page_mod
    from polinvest.market.portfolios import Holding, PortfolioLibrary, Universe

    panel = _synthetic()
    keys = list(panel.returns.columns)
    monkeypatch.setattr(page_mod, "_load_panel", lambda _db, ks, _b, _y: panel)
    lib = PortfolioLibrary(None)
    u = Universe("Meu", [Holding(k, 0.0, k, "Teste") for k in keys], {"Dois": keys[:2]})
    lib.universes.append(u)
    page = page_mod.OptimizerPage()
    qtbot.addWidget(page)
    page.set_library(lib)
    assert page.universe_combo.count() == 3 + len(lib.predefined)  # título + padrão + pré + o salvo
    page.select_universe(u.id)
    assert page.selected_keys() == keys
    assert page.universe_list.isEnabled()  # sempre clicável
    # desmarcar um ativo no modo "melhor subconjunto" passa para "subconjunto que eu escolho"
    page.universe_list.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert page.mode_subset.isChecked() and page.selected_keys() == keys[1:]
    page.mode_best.setChecked(True)
    assert page.selected_keys() == keys
    page.mode_subset.setChecked(True)
    assert page.universe_list.isEnabled() and page.subset_box.isVisibleTo(page)
    page.subset_combo.setCurrentIndex(1)
    page._apply_subset()
    assert page.selected_keys() == keys[:2]
    saved: list[tuple[str, str, list[str]]] = []
    page.save_subset.connect(lambda uid, name, ks: saved.append((uid, name, ks)))
    monkeypatch.setattr(page_mod.QInputDialog, "getText", lambda *_a, **_k: ("Só dois", True))
    page._save_subset_clicked()
    assert saved == [(u.id, "Só dois", keys[:2])]
    page.set_bands(Bands(vol=(0.0, 0.5), max_dd=0.6, potential=(-0.5, 0.5), k=2))
    page.run_sync()
    got: list[str] = []
    page.approved.connect(lambda _w, _n, notes, uid: got.extend([notes, uid]))
    page.table.selectRow(sum(1 for r in page.rows if r["_compare"]))
    page.approve_selected()
    assert got[1] == u.id and "universo “Meu”, subconjunto escolhido" in got[0]
    page.mode_best.setChecked(True)
    assert page.selected_keys() == keys


def test_reference_index_never_enters_the_search() -> None:
    p = _synthetic()
    p.returns = p.returns.assign(IPCA_6=0.006)  # referência que "rende" sem oscilar
    res = opt.optimize(p, Bands(vol=(0, 1), max_dd=1, potential=(0, 0), k=2), top=3)
    assert "IPCA_6" not in res.keys
    assert any("não negociável" in n for n in res.notes)


def test_window_cone_comes_from_the_portfolio_not_from_the_profile(qtbot: QtBot) -> None:
    from polinvest.gui import optimizer_page as page_mod

    page = page_mod.OptimizerPage()
    qtbot.addWidget(page)
    page._job_bands = Bands(vol=(0.0, 0.10), max_dd=0.15, potential=(0.02, 0.02), k=3)
    b = page._cone_bands({"potential": 0.11, "vol": 0.07})
    assert b.potential == (0.11, 0.11) and b.vol == (0.07, 0.07)  # medidos, não a priori
    assert b.max_dd == 0.15 and b.k == 3
    assert page._cone_bands({"potential": float("nan"), "vol": 0.07}) is page._job_bands


def test_extra_comparison_row_and_model_metrics() -> None:
    p = _synthetic()
    bands = Bands(vol=(0, 1), max_dd=1, potential=(0, 0), k=2)
    res = opt.optimize(p, bands, top=3, reference_weights={"MEDIO": 1.0}, reference_name="t",
                       extra_comparisons=[("Atual: X", {"BOM": 0.5, "RUIM": 0.5}),
                                          ("Fora", {"NADA": 1.0})])  # fmt: skip
    assert res.comparison is not None
    assert list(res.comparison["kind"]) == ["1/N", "modelo", "atual"]
    atual = res.comparison.iloc[2]
    assert atual["name"] == "Atual: X" and atual["BOM"] == pytest.approx(0.5)
    assert res.reference["potential"] == pytest.approx(res.comparison.iloc[1]["potential"])
    assert any(n.startswith("Fora: fora da comparação") for n in res.notes)


def test_optimizer_portfolio_mode_reallocates_weights(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from polinvest.gui import optimizer_page as page_mod
    from polinvest.market.portfolios import Holding, PortfolioLibrary, SavedPortfolio, Universe

    panel = _synthetic()
    asked: list[list[str]] = []

    def load(_db: object, ks: list[str], _b: object, _y: object) -> FakePanel:
        asked.append(list(ks))
        return panel

    monkeypatch.setattr(page_mod, "_load_panel", load)
    lib = PortfolioLibrary(None)
    u = Universe("U", [Holding(k, 0.0, k, "Teste") for k in panel.returns.columns])
    lib.universes.append(u)
    src = SavedPortfolio("Minha", [Holding("BOM", 0.2, "BOM"), Holding("RUIM", 0.5, "RUIM"),
                                   Holding("VOLATIL", 0.3, "VOLATIL")], universe_id=u.id)  # fmt: skip
    lib.items.append(src)
    page = page_mod.OptimizerPage()
    qtbot.addWidget(page)
    page.set_library(lib)
    texts = [page.universe_combo.itemText(i) for i in range(page.universe_combo.count())]
    assert "Minha · 3 ativos" in texts and any("Carteiras" in t for t in texts)
    page.select_portfolio(src.id)
    assert page.selected_keys() == ["BOM", "RUIM", "VOLATIL"]  # exatamente os da carteira
    assert page.k_spin.value() == 3 and not page.universe_list.isEnabled()
    assert not page.mode_best.isVisibleTo(page) and "Realocar os pesos de “Minha”" in (
        page.portfolio_label.text()
    )
    page.set_bands(Bands(vol=(0.0, 0.5), max_dd=0.6, potential=(-0.5, 0.5), k=2))
    assert page.k_spin.value() == 3  # o perfil não muda k na realocação
    page.run_sync()
    assert asked[-1] == ["BOM", "RUIM", "VOLATIL"]
    names = [r["name"] for r in page.rows if r["_compare"]]
    assert "Atual: Minha" in names
    assert all(set(r["_w"]) <= {"BOM", "RUIM", "VOLATIL"} for r in page.rows if not r["_compare"])
    got: list[tuple[str, str, str]] = []
    page.approved.connect(lambda _w, name, notes, uid: got.append((name, notes, uid)))
    page.table.selectRow(len(names))
    page.approve_selected()
    assert got[0][0] == "Minha realocada #1" and got[0][2] == u.id
    assert "carteira de origem “Minha”" in got[0][1]
    assert lib.get(src.id).weights() == {"BOM": 0.2, "RUIM": 0.5, "VOLATIL": 0.3}  # type: ignore[union-attr]
    page.select_universe(u.id)  # volta ao modo universo
    assert page.portfolio_id == "" and page.mode_best.isVisibleTo(page)
