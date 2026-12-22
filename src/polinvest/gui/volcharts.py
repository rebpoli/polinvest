"""Dois gráficos de oscilação, usados no Perfil e no Simulador.

* **Em cima** (``top``): retorno em 12 meses, com faixas ± 1 e ± 2 volatilidades em volta do
  retorno médio, a linha do 0% (perder dinheiro no ano) e a pior queda (aceita ou observada).
* **Embaixo** (``bottom``): retorno médio por ano desde o início, faixa ± σ/√anos, que estreita
  com o prazo.

Nos dois, linhas finas são trajetórias reais (janelas da história), quando há.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor

from polinvest.gui import plotkit, theme

SPAGHETTI = (201, 209, 217, 34)


@dataclass(frozen=True)
class VolTexts:
    center: str = "retorno esperado (a.a.)"
    floor: str = "pior queda aceita"
    paths_top: str = "12 meses reais (janelas históricas)"
    paths_bottom: str = "média real desde o início (janelas)"


def _plot(left: str, bottom: str) -> tuple[pg.PlotWidget, pg.LegendItem]:
    p = pg.PlotWidget(axisItems={"left": plotkit.PlainAxis("left")})
    p.showGrid(x=True, y=True, alpha=0.15)
    p.setLabel("bottom", bottom)
    p.setLabel("left", left)
    p.setMouseEnabled(x=False, y=False)
    p.hideButtons()
    lg = p.addLegend(offset=(10, 4), colCount=3)
    lg.setBrush(pg.mkBrush(22, 25, 29, 210))
    return p, lg


def _swatch(alpha: int) -> pg.BarGraphItem:
    c = QColor(theme.ACCENT)
    c.setAlpha(alpha)
    return pg.BarGraphItem(x=[0], height=[1], width=1, brush=c, pen=pg.mkPen(None))


class _Bands:
    """Centro, faixas ± 1 e ± 2, linha do zero e (opcional) piso, num gráfico."""

    def __init__(self, plot: pg.PlotWidget) -> None:
        accent = QColor(theme.ACCENT)
        self.spaghetti = pg.PlotDataItem(pen=pg.mkPen(SPAGHETTI, width=1), connect="finite")
        self.spaghetti.setZValue(-5)
        self.center = pg.PlotDataItem(pen=pg.mkPen(theme.ACCENT, width=2.4))
        self.inner = (pg.PlotDataItem(pen=pg.mkPen(accent, width=1)),
                      pg.PlotDataItem(pen=pg.mkPen(accent, width=1)))  # fmt: skip
        self.outer = (pg.PlotDataItem(pen=pg.mkPen(None)), pg.PlotDataItem(pen=pg.mkPen(None)))
        dark, light = QColor(accent), QColor(accent)
        dark.setAlpha(55)
        light.setAlpha(28)
        f_out = pg.FillBetweenItem(*self.outer, brush=light)
        f_in = pg.FillBetweenItem(*self.inner, brush=dark)
        self.fills = (f_in, f_out)
        self.path_color: tuple[int, int, int] | None = None  # None: cinza translúcido
        f_out.setZValue(-10)
        f_in.setZValue(-9)
        self.zero = pg.PlotDataItem(
            pen=pg.mkPen(QColor(150, 40, 45, 200), width=1, style=Qt.PenStyle.DotLine)
        )
        self.floor = pg.PlotDataItem(
            pen=pg.mkPen(theme.DOWN, width=1.4, style=Qt.PenStyle.DashLine)
        )
        for item in (f_out, f_in, self.spaghetti, *self.outer, *self.inner, self.center,
                     self.zero, self.floor):  # fmt: skip
            plot.addItem(item)

    def set(self, t: np.ndarray, mu: float, sd: np.ndarray, floor: float | None) -> None:
        self.center.setData(t, np.full(len(t), mu))
        self.inner[0].setData(t, mu - sd)
        self.inner[1].setData(t, mu + sd)
        self.outer[0].setData(t, mu - 2 * sd)
        self.outer[1].setData(t, mu + 2 * sd)
        self.zero.setData(t, np.zeros(len(t)))
        if floor is None:
            self.floor.setData([], [])
        else:
            self.floor.setData(t, np.full(len(t), floor))

    def set_paths(self, x: np.ndarray, y: np.ndarray) -> None:
        if y.size == 0:
            self.spaghetti.setData([], [])
            return
        xs = np.concatenate([np.append(x, np.nan) for _ in range(y.shape[1])])
        ys = np.concatenate([np.append(y[:, j], np.nan) for j in range(y.shape[1])])
        if self.path_color is not None:  # carteira: cor viva, mais forte
            alpha = int(np.clip(4000 / max(1, y.shape[1]), 60, 230))
            self.spaghetti.setPen(pg.mkPen((*self.path_color, alpha), width=1.6))
        else:
            alpha = int(np.clip(2400 / max(1, y.shape[1]), 22, 110))
            self.spaghetti.setPen(pg.mkPen((*SPAGHETTI[:3], alpha), width=1))
        self.spaghetti.setData(xs, ys)


class VolCharts:
    """Os dois gráficos (``top`` e ``bottom``); quem usa decide onde pôr cada um."""

    def __init__(self, texts: VolTexts | None = None, *, relative: bool = False,
                 window_paths: bool = True) -> None:  # fmt: skip
        """``relative``: em torno da média (centro = 0; não precisa do retorno esperado). As
        trajetórias reais entram descontada a média de cada uma."""
        tx = texts or VolTexts()
        self.relative = relative
        unit = "p.p. da média" if relative else "% a.a."
        self.top, lg1 = _plot(f"retorno em 12 meses ({unit})", "anos")
        self.bottom, lg2 = _plot(f"retorno médio ({unit})", "anos investidos")
        self._b1 = _Bands(self.top)
        self._b2 = _Bands(self.bottom)
        line = pg.PlotDataItem(pen=pg.mkPen((201, 209, 217, 160), width=1))
        self._line = line
        self._lg1, self._lg2 = lg1, lg2
        self._multi: list[tuple[pg.PlotWidget, pg.PlotDataItem]] = []
        lg1.addItem(self._b1.center, tx.center)
        lg1.addItem(_swatch(95), "± 1 volatilidade: 2 em 3 anos")
        lg1.addItem(_swatch(40), "± 2 volatilidades: 19 em 20 anos")
        lg1.addItem(self._b1.floor, tx.floor)
        if not relative:
            lg1.addItem(self._b1.zero, "0%: perder dinheiro no ano")
        if window_paths:
            lg1.addItem(line, tx.paths_top)
        lg2.addItem(self._b2.center, tx.center.replace(" (a.a.)", ""))
        lg2.addItem(_swatch(95), "± 1 volatilidade ÷ √anos")
        lg2.addItem(_swatch(40), "± 2 volatilidades ÷ √anos")
        if not relative:
            lg2.addItem(self._b2.zero, "0%: terminar perdendo")
        self._line2 = pg.PlotDataItem(pen=pg.mkPen((201, 209, 217, 160), width=1))
        if window_paths:
            lg2.addItem(self._line2, tx.paths_bottom)

    def set_style(self, path_color: str | None = None, band_alpha: float = 1.0) -> None:
        """Cor das trajetórias (ex.: a da carteira) e intensidade das faixas (1 = padrão)."""
        rgb = None
        if path_color:
            c = QColor(path_color)
            rgb = (c.red(), c.green(), c.blue())
        for b in (self._b1, self._b2):
            b.path_color = rgb
            for f, base in zip(b.fills, (55, 28), strict=True):
                c = QColor(theme.ACCENT)
                c.setAlpha(int(base * band_alpha))
                f.setBrush(c)
            c = QColor(theme.ACCENT)
            c.setAlpha(int(255 * min(1.0, band_alpha + 0.2)))
            for line in b.inner:
                line.setPen(pg.mkPen(c, width=1))
        self._line.setPen(pg.mkPen((*(rgb or (201, 209, 217)), 220), width=1.6 if rgb else 1))
        self._line2.setPen(self._line.opts["pen"])

    def show(self, mu: float, sigma: float, years: int, *, floor: float | None = None,
             paths: pd.DataFrame | None = None, ppy: int = 12) -> None:  # fmt: skip
        """``mu``, ``sigma``, ``floor`` em fração a.a. (floor = pior queda, positiva).
        ``paths``: patrimônio de janelas reais (uma coluna por janela, linhas por período)."""
        mu, sig = (0.0 if self.relative else mu * 100), sigma * 100
        n = max(1, int(years))
        fl = None if floor is None else -abs(floor) * 100
        t1 = np.array([0.0, float(n)])
        self._b1.set(t1, mu, np.full(2, sig), fl)
        t2 = np.linspace(1.0, float(n), max(2, 12 * (n - 1) + 1))  # a partir de 1 ano
        self._b2.set(t2, mu, sig / np.sqrt(t2), None)
        if self.relative:
            self._b1.zero.setData([], [])
            self._b2.zero.setData([], [])
        lo1 = min(mu - 2.3 * sig, fl if fl is not None else 0.0, mu)
        hi1 = mu + 2.3 * sig
        lo2, hi2 = min(mu - 2.2 * sig, mu if self.relative else 0.0), mu + 2.2 * sig
        v = None if paths is None or paths.empty else paths.to_numpy(dtype=float)
        if v is not None and v.shape[0] > ppy:
            r12 = (v[ppy:] / v[:-ppy] - 1.0) * 100.0
            x = np.arange(ppy, v.shape[0], dtype=float) / ppy
            self._b1.set_paths(x, r12)
            with np.errstate(invalid="ignore", divide="ignore"):
                avg = ((v[ppy:] / v[0:1]) ** (1.0 / x[:, None]) - 1.0) * 100.0
            if self.relative:  # cada trajetória em volta da sua própria média
                r12 = r12 - np.nanmean(r12, axis=0, keepdims=True)
                avg = avg - avg[-1:, :]
            self._b2.set_paths(x, avg)
            if np.isfinite(r12).any():
                hi1 = max(hi1, float(np.nanpercentile(r12, 99.5)))
                lo1 = min(lo1, float(np.nanpercentile(r12, 0.5)))
            if np.isfinite(avg).any():
                hi2 = max(hi2, float(np.nanpercentile(avg, 99.5)))
                lo2 = min(lo2, float(np.nanpercentile(avg, 0.5)))
        else:
            self._b1.set_paths(np.array([]), np.empty((0, 0)))
            self._b2.set_paths(np.array([]), np.empty((0, 0)))
        for p, lo, hi in ((self.top, lo1, hi1), (self.bottom, lo2, hi2)):
            p.setXRange(0, float(n), padding=0.01)
            p.setYRange(lo, hi + 0.3 * (hi - lo), padding=0.03)  # espaço da legenda


def windows(index_level: pd.Series, years: int, ppy: int = 12) -> pd.DataFrame:
    """Janelas móveis de ``years`` anos de um índice de patrimônio (uma coluna por início,
    normalizadas a 1 no começo)."""
    v = index_level.dropna().to_numpy(dtype=float)
    n = int(years * ppy)
    if len(v) <= n:
        return pd.DataFrame()
    cols = {i: v[i : i + n + 1] / v[i] for i in range(len(v) - n)}
    return pd.DataFrame(cols)


@dataclass(frozen=True)
class Series:
    """Uma carteira no gráfico de várias: patrimônio por cota (TWR) do período inteiro."""

    name: str
    color: str
    level: pd.Series  # começa em 1
    mu: float
    sigma: float


def show_multi(vc: VolCharts, series: list[Series], focus: int, years: int, *,
               floor: float | None = None, ppy: int = 12) -> None:  # fmt: skip
    """Várias carteiras: cada uma na sua cor (retorno de 12 meses e média desde o início do
    período); as faixas ± σ são as da carteira ``focus``."""
    for plot, item in vc._multi:
        plot.removeItem(item)
        for lg in (vc._lg1, vc._lg2):
            lg.removeItem(item)
    vc._multi = []
    if not series:
        return
    f = series[max(0, min(focus, len(series) - 1))]
    span = max((len(s.level) - 1) / ppy for s in series)
    n = max(1, int(np.ceil(max(years, span))))
    vc.show(f.mu, f.sigma, n, floor=floor, paths=None, ppy=ppy)
    lo1, hi1 = vc.top.getViewBox().viewRange()[1]
    lo2, hi2 = vc.bottom.getViewBox().viewRange()[1]
    for i, s in enumerate(series):
        v = s.level.to_numpy(dtype=float)
        if len(v) <= ppy:
            continue
        x = np.arange(ppy, len(v), dtype=float) / ppy
        r12 = (v[ppy:] / v[:-ppy] - 1.0) * 100.0
        avg = ((v[ppy:] / v[0]) ** (1.0 / x) - 1.0) * 100.0
        width = 2.8 if i == focus else 1.8
        for plot, y, lg in ((vc.top, r12, vc._lg1), (vc.bottom, avg, vc._lg2)):
            item = pg.PlotDataItem(x, y, pen=pg.mkPen(s.color, width=width))
            plot.addItem(item)
            vc._multi.append((plot, item))
            if lg is vc._lg1:
                lg.addItem(item, s.name)
        lo1, hi1 = min(lo1, float(np.nanmin(r12))), max(hi1, float(np.nanmax(r12)))
        lo2, hi2 = min(lo2, float(np.nanmin(avg))), max(hi2, float(np.nanmax(avg)))
    vc.top.setYRange(lo1, hi1, padding=0.03)
    vc.bottom.setYRange(lo2, hi2, padding=0.03)
