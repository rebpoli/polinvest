"""Perfil por métricas (F3): faixas padrão, rótulo mais próximo, cone, calibração, coerência e
tela. Dados sintéticos e determinísticos; backtest/universo substituídos por versões mínimas
quando necessário."""

from __future__ import annotations

import itertools
import math
import time
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd
import pytest
from pytestqt.qtbot import QtBot

from polinvest.market import backtest
from polinvest.market import profile as pf
from polinvest.market.profile import LABELS, Bands

# ---------------------------------------------------------------------------------------------
# faixas e rótulos


def test_default_bands_monotone_by_label() -> None:
    bands = [pf.default_bands(lb) for lb in LABELS]
    for a, b in itertools.pairwise(bands):
        assert b.vol[0] >= a.vol[0] and b.vol[1] > a.vol[1]
        assert b.max_dd > a.max_dd
        assert b.potential[0] >= a.potential[0] and b.potential[1] > a.potential[1]
        assert b.k >= a.k
    nominal = pf.default_bands("Moderado", real=False)
    assert nominal.potential[0] > bands[2].potential[0] and not nominal.real
    with pytest.raises(ValueError):
        pf.default_bands("Kamikaze")


def test_default_bands_uses_calibration() -> None:
    b = pf.default_bands("Arrojado", {"Arrojado": (0.07, 0.03)})
    assert b.potential == (0.03, 0.07)  # ordenado
    assert (
        pf.default_bands("Moderado", {"Arrojado": (0.07, 0.03)}).potential
        == (pf.DEFAULT_POTENTIAL["BRL"]["Moderado"])
    )


def test_nearest_label() -> None:
    for lb in LABELS:
        assert pf.nearest_label(pf.default_bands(lb)) == lb
    mod, arr = pf.default_bands("Moderado"), pf.default_bands("Arrojado")
    mid = replace(mod, vol=(0.07, 0.13), max_dd=0.22)
    assert pf.nearest_label(mid) == "entre Moderado e Arrojado"
    assert pf.nearest_label(replace(arr, vol=(0.3, 0.4), max_dd=0.7)) == "Agressivo"
    assert pf.nearest_label(replace(mod, vol=(0.0, 0.0), max_dd=0.01)) == "Ultraconservador"


def test_to_from_dict_roundtrip() -> None:
    b = Bands(vol=(0.05, 0.1), max_dd=0.2, potential=(0.03, 0.06), k=3, recovery_months=24,
              worst_12m=0.1, fx=(0.0, 0.3), currency="USD", real=False, horizon_years=7)  # fmt: skip
    d = pf.to_dict(b)
    assert d["vol"] == [0.05, 0.1]
    assert pf.from_dict(d) == b
    assert pf.from_dict({"k": 2, "lixo": 1}).k == 2  # chaves desconhecidas ignoradas


# ---------------------------------------------------------------------------------------------
# cone


def test_cone_zero_sigma_collapses_on_center() -> None:
    b = replace(pf.default_bands("Moderado"), vol=(0.0, 0.0), potential=(0.05, 0.05))
    c = pf.cone(b, years=10)
    assert list(c.columns[:6]) == ["t", "center", "in_lo", "in_hi", "out_lo", "out_hi"]
    for col in ("in_lo", "in_hi", "out_lo", "out_hi"):
        assert np.allclose(c[col], c["center"])
    assert len(c) == 10 * 12 + 1 and c["t"].iloc[-1] == pytest.approx(10.0)
    assert c["center"].iloc[-1] == pytest.approx(100 * 1.05**10)  # μ_log = ln(1,05)
    assert np.allclose(c["dd_floor"], c["center"] * (1 - b.max_dd))


def test_cone_width_grows_with_sqrt_t() -> None:
    b = replace(pf.default_bands("Arrojado"), vol=(0.1, 0.1), potential=(0.04, 0.04))
    c = pf.cone(b, years=16, periods_per_year=1)
    half = np.log(c["in_hi"] / c["center"]).to_numpy()
    assert half[0] == pytest.approx(0.0)
    assert half[4] / half[1] == pytest.approx(2.0)  # √4
    assert half[16] / half[4] == pytest.approx(2.0)  # √16 / √4
    outer = np.log(c["out_hi"] / c["center"]).to_numpy()
    assert outer[9] / half[9] == pytest.approx(pf.Z_OUTER / pf.Z_INNER)
    wider = pf.cone(replace(b, vol=(0.2, 0.2)), years=16, periods_per_year=1)
    assert (wider["out_hi"] - wider["out_lo"]).iloc[-1] > (c["out_hi"] - c["out_lo"]).iloc[-1]


def test_cone_is_fast() -> None:
    b = pf.default_bands("Agressivo", horizon_years=30)
    t0 = time.perf_counter()
    for _ in range(20):
        pf.cone(b)
    assert (time.perf_counter() - t0) / 20 < 0.05


def test_fit_paths_counts_inside() -> None:
    b = replace(pf.default_bands("Moderado"), vol=(0.1, 0.1), potential=(0.05, 0.05),
                horizon_years=2)  # fmt: skip
    c = pf.cone(b)
    paths = pd.DataFrame({"centro": c["center"].to_numpy(), "alto": c["out_hi"].to_numpy() * 1.2,
                          "queda": c["center"].to_numpy() * np.r_[1, [0.5] * (len(c) - 1)]})  # fmt: skip
    fit = pf.fit_paths(paths, b)
    assert fit["windows"] == 3
    assert fit["end_inside"] == 1 and fit["dd_ok"] == 2
    assert fit["pct_time_inside"] == pytest.approx(1 / 3)
    assert fit["pct_below"] == pytest.approx(0.5) and fit["pct_above"] == pytest.approx(0.5)
    assert pf.fit_paths(pd.DataFrame(), b)["windows"] == 0


# ---------------------------------------------------------------------------------------------
# coerência


def test_coherence_flags_implausible() -> None:
    ok = pf.default_bands("Moderado")
    assert pf.coherence(ok) is None
    # retorno é resultado: pedir muito retorno não é mais "incoerente"
    assert pf.coherence(replace(ok, potential=(0.3, 0.3))) is None
    loose12 = replace(ok, worst_12m=0.4)
    assert "não restringe" in (pf.coherence(loose12) or "")


def test_coherence_with_frontier() -> None:
    front = pd.DataFrame({"name": ["A", "B"], "vol": [0.03, 0.15], "potential": [0.05, 0.07],
                          "max_dd": [0.04, 0.35]})  # fmt: skip
    ok = replace(pf.default_bands("Conservador"), vol=(0.0, 0.06))
    assert pf.coherence(ok, front) is None
    bad = replace(ok, max_dd=0.02)
    msg = pf.coherence(bad, front)
    assert msg is not None and "Nenhuma das 2" in msg and "(A)" in msg


# ---------------------------------------------------------------------------------------------
# calibração (backtest mínimo falso se o real ainda não existir)


def _fake_run(returns: pd.DataFrame, weights: dict[str, float], **kw: object) -> backtest.Result:
    w = pd.Series(weights)
    r = (returns[w.index] * w).sum(axis=1)
    wealth = (1 + r).cumprod()
    ppy = int(kw.get("periods_per_year", 12))  # type: ignore[call-overload]
    dd = wealth / wealth.cummax() - 1
    years = len(r) / ppy
    m = {"cagr": float(wealth.iloc[-1] ** (1 / years) - 1), "vol_pa": float(r.std() * ppy**0.5),
         "max_dd": float(dd.min())}  # fmt: skip
    m["twr_pa"] = m["cagr"]
    return backtest.Result(wealth, wealth * 0 + 1, dd, pd.DataFrame(), r * 0, m)


def _fake_rolling(returns: pd.DataFrame, weights: dict[str, float], *, years: int,
                  periods_per_year: int = 12, **kw: object) -> backtest.RollingResult:  # fmt: skip
    n = years * periods_per_year
    rows, paths = {}, {}
    for i in range(len(returns) - n + 1):
        sub = returns.iloc[i : i + n]
        res = _fake_run(sub, weights, periods_per_year=periods_per_year)
        rows[returns.index[i]] = res.metrics
        paths[returns.index[i]] = np.r_[100.0, res.wealth.to_numpy() * 100]
    return backtest.RollingResult(years, pd.DataFrame(rows).T, pd.DataFrame(paths),
                                  len(returns) / n)  # fmt: skip


@dataclass
class FakePanel:
    returns: pd.DataFrame
    freq: str = "M"
    labels: dict[str, str] = field(default_factory=dict)
    cash: pd.Series | None = None
    inflation: pd.Series | None = None

    @property
    def periods_per_year(self) -> int:
        return 12


def _synthetic_returns(months: int = 180) -> pd.DataFrame:
    rng = np.random.default_rng(7)
    idx = pd.date_range("2005-01-31", periods=months, freq="ME")
    return pd.DataFrame({
        "CDI": np.full(months, 0.004),
        "IMAB5": 0.005 + rng.normal(0, 0.01, months),
        "IMAB": 0.006 + rng.normal(0, 0.02, months),
        "BOVA11": 0.007 + rng.normal(0, 0.06, months),  # alternativa ao IBOV
    }, index=idx)  # fmt: skip


@pytest.fixture
def fake_backtest(monkeypatch: pytest.MonkeyPatch) -> None:
    def real_or_fake(name: str, fake: object) -> None:
        try:
            r = _synthetic_returns(72)
            if name == "run":
                backtest.run(r, {"CDI": 1.0})
            else:
                backtest.rolling(r, {"CDI": 1.0}, years=5)
        except NotImplementedError:
            monkeypatch.setattr(backtest, name, fake)

    real_or_fake("run", _fake_run)
    real_or_fake("rolling", _fake_rolling)


@pytest.mark.usefixtures("fake_backtest")
def test_calibrate_from_panel() -> None:
    panel = FakePanel(_synthetic_returns())
    cal = pf.calibrate(panel)
    assert set(cal) == set(LABELS)
    lo, hi = cal["Ultraconservador"]
    assert lo == pytest.approx(1.004**12 - 1, abs=1e-6) and hi == pytest.approx(lo, abs=1e-6)
    for a, b in cal.values():
        assert a <= b
    det = pf.calibrate_details(panel)
    assert det.loc["Agressivo", "vol"] > det.loc["Conservador", "vol"]
    assert det.loc["Conservador", "windows"] == 180 - 60 + 1
    assert pf.calibrate(FakePanel(_synthetic_returns()[["CDI"]])) == {
        "Ultraconservador": cal["Ultraconservador"]
    }
    assert pf.calibrate(FakePanel(_synthetic_returns(30))) == {}  # menos de 5 anos


def test_resolve_weights() -> None:
    assert pf.resolve_weights({"IBOV": 0.7, "IMAB": 0.3}, ["IMAB", "BOVA11"]) == {
        "BOVA11": 0.7, "IMAB": 0.3,
    }  # fmt: skip
    assert pf.resolve_weights({"IFIX": 1.0}, ["CDI"]) is None


# ---------------------------------------------------------------------------------------------
# tela


def _fake_calibration(currency: str, real: bool) -> object:
    from polinvest.gui import profile_page as pp

    r = _synthetic_returns()
    labels = {}
    for lb in LABELS:
        w = pf.resolve_weights(pf.REFERENCE_PORTFOLIOS[lb], list(r.columns))
        assert w is not None
        labels[lb] = pp.LabelData(lb, w, r[list(w)], None, None, 12, {"BOVA11": "BOVA11"})
    det = pd.DataFrame(
        {"p25": [0.01 * i for i in range(5)], "p50": [0.015 * i for i in range(5)],
         "p75": [0.02 * i + 0.01 for i in range(5)], "worst": -0.1, "best": 0.2, "windows": 121,
         "independent": 3.0, "vol": [0.01, 0.04, 0.07, 0.11, 0.18], "max_dd": 0.2,
         "cagr": 0.05, "start": r.index[0], "end": r.index[-1], "portfolio": "x", "years": 5},
        index=LABELS,
    )  # fmt: skip
    front = pd.DataFrame({"name": LABELS, "vol": det["vol"], "potential": det["p50"],
                          "max_dd": [0.01, 0.05, 0.12, 0.25, 0.4]})  # fmt: skip
    pot = {lb: (float(r_["p25"]), float(r_["p75"])) for lb, r_ in det.iterrows()}
    from types import SimpleNamespace

    panel = SimpleNamespace(returns=r, periods_per_year=12, currency=currency, real=real,
                            labels={}, cash=pd.Series(dtype=float))  # fmt: skip
    return pp.Calibration(currency, real, pot, det, front, labels, [], panel)


def _fake_paths(data: object, years: int) -> pd.DataFrame:
    n = years * 12
    t = np.arange(n + 1) / 12
    return pd.DataFrame({i: 100 * np.exp((0.02 + 0.01 * i) * t) for i in range(6)})


def test_page_opens_and_emits(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    from polinvest.gui import profile_page as pp

    monkeypatch.setattr(pp, "load_calibration",
                        lambda _db, cur, real, _y: _fake_calibration(cur, real))  # fmt: skip
    monkeypatch.setattr(pp, "load_paths", _fake_paths)
    page = pp.ProfilePage(None)
    qtbot.addWidget(page)
    page.resize(1400, 900)
    page.show()
    # calibração chega pelo worker e aplica o potencial calibrado do Moderado
    qtbot.waitUntil(
        lambda: page.current_bands().potential == pytest.approx((0.02, 0.05)), timeout=5000
    )
    assert page.label_buttons["Moderado"].isChecked()
    assert page.label_view.text().startswith("Seu perfil: Moderado")
    qtbot.waitUntil(lambda: "janelas de 10 anos" in page.stats.text(), timeout=5000)

    # retorno esperado = resultado da busca dentro dos limites (não um controle)
    qtbot.waitUntil(lambda: "Melhor carteira" in page.result_label.text(), timeout=10000)
    b0 = page.current_bands()
    assert b0.potential[0] == b0.potential[1] and "a.a." in page.result_label.text()

    got: list[Bands] = []
    page.bands_changed.connect(got.append)
    page.choose_label("Arrojado")
    assert got[-1].vol == pf.DEFAULT_VOL["Arrojado"]
    assert page.label_buttons["Arrojado"].isChecked()
    assert not page.label_buttons["Moderado"].isChecked()

    # mexer no slider de pior queda: emite e o rótulo passa a "entre …"
    page.vol.slider.setValue(26)  # 13%
    page.dd.slider.setValue(22)
    assert got[-1].max_dd == pytest.approx(0.22) and got[-1].vol == (0.0, 0.13)
    assert "entre Moderado e Arrojado" in page.label_view.text()
    assert not any(b.isChecked() for b in page.label_buttons.values())

    # combinação implausível → aviso
    # limites apertados: as carteiras-modelo não cabem (aviso), mas a busca acha 100% CDI
    page.vol.slider.setValue(1)  # 0,5%
    qtbot.waitUntil(lambda: "100% CDI" in page.result_label.text(), timeout=10000)
    assert not page.warning.isVisibleTo(page)

    # cone redesenhado ao mudar horizonte
    page.horizon.slider.setValue(3)
    assert got[-1].horizon_years == 3
    x, y = page.vc._b1.center.getData()
    assert x is not None and x[-1] == pytest.approx(3.0)
    assert y is not None and y[0] == pytest.approx(0.0)  # Perfil: em torno da média (centro 0)

    # restaurar de dicionário
    page.set_bands(pf.from_dict(pf.to_dict(pf.default_bands("Conservador"))))
    assert page.current_bands().max_dd == pytest.approx(0.08)
    page.set_enable_yahoo(True)
    assert math.isfinite(page.current_bands().vol[1])
