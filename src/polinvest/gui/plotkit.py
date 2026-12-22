"""Peças reutilizáveis dos gráficos: eixo com números comuns (sem expoente), cursor com
leitura de valores e barra de períodos (1M…Máx)."""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from polinvest import fmt
from polinvest.gui import icons

# --- navegação mais suave em todos os gráficos ------------------------------------------------
# pyqtgraph: arrastar com o botão direito dá zoom de 2% por pixel, e a roda 1/8 por passo; aqui
# ficam em um terço e na metade.
DRAG_ZOOM_PER_PX = 0.02 / 3
WHEEL_SCALE = -1.0 / 16

_orig_drag = pg.ViewBox.mouseDragEvent
_orig_init = pg.ViewBox.__init__


def _soft_drag(self: pg.ViewBox, ev: object, axis: int | None = None) -> None:
    if not (ev.button() & Qt.MouseButton.RightButton):  # type: ignore[attr-defined]
        _orig_drag(self, ev, axis)
        return
    ev.accept()  # type: ignore[attr-defined]
    mask = np.array(self.state["mouseEnabled"], dtype=float)
    if axis is not None:
        mask[1 - axis] = 0.0
    if self.state["aspectLocked"] is not False:
        mask[0] = 0.0
    d = ev.screenPos() - ev.lastScreenPos()  # type: ignore[attr-defined]
    dif = np.array([-d.x(), d.y()])
    sc = (mask * DRAG_ZOOM_PER_PX + 1.0) ** dif
    tr = pg.functions.invertQTransform(self.childGroup.transform())
    center = pg.Point(tr.map(ev.buttonDownPos(Qt.MouseButton.RightButton)))  # type: ignore[attr-defined]
    self._resetTarget()
    self.scaleBy(x=sc[0] if mask[0] else None, y=sc[1] if mask[1] else None, center=center)
    self.sigRangeChangedManually.emit(self.state["mouseEnabled"])


def _soft_init(self: pg.ViewBox, *args: object, **kwargs: object) -> None:
    _orig_init(self, *args, **kwargs)
    self.state["wheelScaleFactor"] = WHEEL_SCALE


pg.ViewBox.mouseDragEvent = _soft_drag
pg.ViewBox.__init__ = _soft_init

PERIODS: list[tuple[str, int]] = [
    ("1M", 31),
    ("3M", 92),
    ("6M", 183),
    ("1A", 365),
    ("5A", 5 * 365),
    ("10A", 10 * 365),
    ("Máx", 0),
]


PERIOD_TIPS = {
    name: icons.tip(f"Período: {label}", body)
    for name, label, body in [
        ("1M", "1 mês", "Mostra os últimos 30 dias até o dado mais recente."),
        ("3M", "3 meses", "Mostra os últimos 3 meses."),
        ("6M", "6 meses", "Mostra os últimos 6 meses."),
        ("1A", "1 ano", "Mostra os últimos 12 meses."),
        ("5A", "5 anos", "Mostra os últimos 5 anos."),
        ("10A", "10 anos", "Mostra os últimos 10 anos."),
        ("Máx", "todo o histórico", "Mostra a série completa disponível na base."),
    ]
}


def plain_number(value: float, spacing: float | None = None) -> str:
    """Número em formato brasileiro, sem notação científica; casas conforme a magnitude."""
    if not math.isfinite(value):
        return ""
    ref = abs(spacing) if spacing else abs(value)
    if ref >= 10 or (value == 0 and not spacing):
        decimals = 0
    elif ref > 0:
        decimals = min(6, max(0, -math.floor(math.log10(ref)) + (0 if spacing else 1)))
    else:
        decimals = 2
    return fmt.num(value, decimals)


def readout_number(value: float) -> str:
    """Valor para leitura do cursor: mais casas que os rótulos do eixo."""
    a = abs(value)
    return fmt.num(value, 0 if a >= 10_000 else 2 if a >= 1 else 4)


def log_ticks(lo: float, hi: float) -> tuple[list[float], list[float]]:
    """Marcas 1-2-5 (principais) e 1…9 (secundárias) entre 10**lo e 10**hi, em log10."""
    major, minor = [], []
    steps: tuple[float, ...] = (1, 2, 5) if hi - lo > 0.7 else (1, 1.5, 2, 3, 4, 5, 6, 7, 8, 9)
    if hi - lo > 4:
        steps = (1,)
    for e in range(math.floor(lo) - 1, math.ceil(hi) + 1):
        for k in range(1, 10):
            v = math.log10(k * 10.0**e)
            if lo <= v <= hi:
                minor.append(v)
        for m in steps:
            v = math.log10(m * 10.0**e)
            if lo <= v <= hi:
                major.append(v)
    if len(major) < 2:
        major = minor
    return major, [v for v in minor if v not in major]


class PlainAxis(pg.AxisItem):  # type: ignore[misc]
    """Eixo Y com números comuns também na escala log (ex.: 2.000, 5.000, 10.000)."""

    def __init__(self, orientation: str = "left", **kwargs: object) -> None:
        super().__init__(orientation, **kwargs)
        self.enableAutoSIPrefix(False)
        if orientation in ("left", "right"):
            self.setWidth(64)  # cabe '100.000,0'; também alinha gráficos empilhados

    def tickStrings(self, values: list[float], scale: float, spacing: float) -> list[str]:
        if self.logMode:
            return self.logTickStrings(values, scale, spacing)
        return [plain_number(v * scale, spacing * scale) for v in values]

    def tickValues(
        self, minVal: float, maxVal: float, size: float
    ) -> list[tuple[float, list[float]]]:
        if self.logMode and self.orientation in ("left", "right"):
            major, minor = log_ticks(min(minVal, maxVal), max(minVal, maxVal))
            return [(1.0, major), (0.5, minor)]
        return list(super().tickValues(minVal, maxVal, size))

    def logTickStrings(self, values: list[float], scale: float, spacing: float) -> list[str]:
        return [plain_number(10 ** float(v) * scale) for v in values]


MONTHS_PT = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]

# níveis de marcação do eixo de pregões, do mais fino ao mais grosso: (tipo, passo)
_LEVELS = [("D", 1), ("D", 2), ("W", 1), ("W", 2), ("M", 1), ("M", 2), ("M", 3), ("M", 6),
           ("Y", 1), ("Y", 2), ("Y", 5), ("Y", 10), ("Y", 20)]  # fmt: skip


def session_ticks(
    dates: pd.DatetimeIndex, lo: int, hi: int, max_ticks: int
) -> tuple[str, list[int]]:
    """Posições (índices de barra) das marcas entre lo e hi, em fronteiras de dia/semana/mês/ano."""
    d = dates[lo : hi + 1]
    if len(d) < 2:
        return "D", list(range(lo, hi + 1))
    years = np.asarray(d.year)
    months = years * 12 + np.asarray(d.month) - 1
    weeks = np.asarray(d.isocalendar().week) + years * 53
    for kind, step in _LEVELS:
        if kind == "D":
            pos = list(range(lo, hi + 1, step))
        else:
            key = {"W": weeks, "M": months, "Y": years}[kind]
            change = np.flatnonzero(np.diff(key) != 0) + 1
            if kind == "M":
                change = change[(months[change] % step) == 0]
            elif kind == "Y":
                change = change[(years[change] % step) == 0]
            elif step > 1:
                change = change[::step]
            pos = [lo + int(i) for i in change]
        if len(pos) <= max_ticks:
            return kind, pos
    return "Y", []


class SessionAxis(pg.AxisItem):  # type: ignore[misc]
    """Eixo de pregões (como TradingView): x = posição da barra; sem buracos em fins de
    semana e feriados. Os rótulos são as datas das barras."""

    def __init__(self, orientation: str = "bottom", **kwargs: object) -> None:
        super().__init__(orientation, **kwargs)
        self.dates = pd.DatetimeIndex([])
        self._kind = "D"

    def set_dates(self, dates: pd.DatetimeIndex) -> None:
        self.dates = pd.DatetimeIndex(dates)
        self.picture = None
        self.update()

    def tickValues(
        self, minVal: float, maxVal: float, size: float
    ) -> list[tuple[float, list[float]]]:
        n = len(self.dates)
        lo, hi = max(0, math.ceil(minVal)), min(n - 1, math.floor(maxVal))
        if n == 0 or hi <= lo:
            return []
        self._kind, pos = session_ticks(self.dates, lo, hi, max(2, int(size / 85)))
        return [(1.0, [float(p) for p in pos])]

    def tickStrings(self, values: list[float], scale: float, spacing: float) -> list[str]:
        out = []
        for v in values:
            i = round(v)
            if not 0 <= i < len(self.dates):
                out.append("")
                continue
            d = self.dates[i]
            if self._kind == "Y":
                out.append(f"{d.year}")
            elif self._kind == "M":
                out.append(f"{MONTHS_PT[d.month - 1]}/{d:%y}" if d.month != 1 else f"{d.year}")
            else:
                out.append(
                    f"{d:%d/%m}"
                    if not (d.month == 1 and d.day <= 7 and self._kind == "W")
                    else f"{d:%d/%m/%y}"
                )
        return out


def positions(index: pd.DatetimeIndex, dates: pd.DatetimeIndex) -> np.ndarray:
    """Posição de cada data no eixo de pregões (NaN se a data não é barra)."""
    idx = dates.get_indexer(index)
    return np.where(idx >= 0, idx, np.nan).astype(float)


def new_plot_item(*, sessions: bool = False, **kwargs: object) -> dict[str, object]:
    """axisItems padrão: datas embaixo (tempo de calendário, ou pregões), números à esquerda."""
    bottom = SessionAxis("bottom") if sessions else pg.DateAxisItem()
    return {"bottom": bottom, "left": PlainAxis("left"), **kwargs}


class Crosshair:
    """Linhas tracejadas que seguem o mouse e um rótulo com o valor de cada série na data."""

    def __init__(self, plot: pg.PlotItem, readout: QLabel) -> None:
        self.plot = plot
        self.readout = readout
        pen = pg.mkPen("#5a636e", style=Qt.PenStyle.DashLine)
        self.vline = pg.InfiniteLine(angle=90, movable=False, pen=pen)
        self.hline = pg.InfiniteLine(angle=0, movable=False, pen=pen)
        self.series: dict[str, tuple[pd.Series, str]] = {}
        self.extra: Callable[[pd.Timestamp], str] | None = None
        readout.setTextFormat(Qt.TextFormat.RichText)
        self._proxy = pg.SignalProxy(plot.scene().sigMouseMoved, rateLimit=30, slot=self._moved)

    def attach(self) -> None:
        """Chamar depois de plot.clear()."""
        self.plot.addItem(self.vline, ignoreBounds=True)
        self.plot.addItem(self.hline, ignoreBounds=True)

    def set_series(self, series: dict[str, tuple[pd.Series, str]]) -> None:
        self.series = series

    def text_at(self, when: pd.Timestamp, y: float | None = None) -> str:
        parts = [f"<b>{when:%d/%m/%Y}</b>"]
        if self.extra is not None:
            extra = self.extra(when)
            if extra:
                parts.append(extra)
        for label, (s, color) in self.series.items():
            if s.empty:
                continue
            j = s.index.searchsorted(when, side="right") - 1
            if j >= 0 and not np.isnan(s.iloc[j]):
                d = s.index[j]
                stale = (
                    f" <span style='color:#7d8590'>({d:%d/%m/%Y})</span>"
                    if (when - d).days > 31
                    else ""
                )
                parts.append(
                    f"<span style='color:{color}'>{label}: <b>{readout_number(float(s.iloc[j]))}</b></span>{stale}"
                )
        if y is not None:
            parts.append(f"<span style='color:#7d8590'>cursor: {readout_number(y)}</span>")
        return " &nbsp; ".join(parts)

    def _moved(self, evt: tuple[QPointF]) -> None:
        pos = evt[0]
        if not self.series or not self.plot.sceneBoundingRect().contains(pos):
            return
        pt = self.plot.getViewBox().mapSceneToView(pos)
        self.vline.setPos(pt.x())
        self.hline.setPos(pt.y())
        y = 10 ** pt.y() if self.plot.getAxis("left").logMode else pt.y()
        axis = self.plot.getAxis("bottom")
        if isinstance(axis, SessionAxis):
            if len(axis.dates) == 0:
                return
            when = axis.dates[int(min(max(round(pt.x()), 0), len(axis.dates) - 1))]
        else:
            try:
                when = pd.Timestamp(int(pt.x()), unit="s")
            except (ValueError, OverflowError):
                return
        self.readout.setText(self.text_at(when, y))


class PeriodBar(QWidget):
    """Botões 1M, 3M, 6M, 1A, 5A, 10A, Máx. Emite o número de dias (0 = tudo)."""

    changed = Signal(int)

    def __init__(self, default: str = "Máx", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.buttons: dict[str, QPushButton] = {}
        self.days = dict(PERIODS)[default]
        for name, _days in PERIODS:
            b = QPushButton(name)
            b.setCheckable(True)
            b.setObjectName("periodButton")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(PERIOD_TIPS[name])
            b.setChecked(name == default)
            b.clicked.connect(lambda _=False, n=name: self.select(n))
            self.buttons[name] = b
            lay.addWidget(b)

    def select(self, name: str) -> None:
        for n, b in self.buttons.items():
            b.setChecked(n == name)
        self.days = dict(PERIODS)[name]
        self.changed.emit(self.days)

    def current(self) -> str:
        return next(n for n, b in self.buttons.items() if b.isChecked())


def clip_period(
    s: pd.Series | pd.DataFrame, days: int, end: pd.Timestamp | None = None
) -> pd.Series | pd.DataFrame:
    if not days or len(s) == 0:
        return s
    end = end if end is not None else s.index[-1]
    return s[s.index >= end - pd.Timedelta(days=days)]


BASE_NONE, BASE_PERIOD, BASE_SERIES = "original", "periodo", "serie"


def base_description(mode: str, at: pd.Timestamp) -> str:
    if mode == BASE_NONE:
        return ""
    where = "no início do período exibido" if mode == BASE_PERIOD else "no início da série"
    return f"base 100 {where} ({at:%d/%m/%Y})"


class BaseSelector(QWidget):
    """Botões de base para comparar: valor original, base 100 no início do período exibido
    (compara períodos específicos) ou base 100 no início da série (acumulado desde sempre)."""

    changed = Signal()

    def __init__(self, default: str = BASE_NONE, *, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        options = [
            (
                BASE_NONE,
                "Original",
                "original",
                icons.tip(
                    "Valores originais",
                    "Mostra cada série na sua unidade (pontos, R$, %).",
                    "Com várias séries de escalas diferentes, prefira uma das bases 100.",
                ),
            ),
            (
                BASE_PERIOD,
                "100 no período",
                "base_period",
                icons.tip(
                    "Base 100 no início do período exibido",
                    "Todas as séries começam em 100 no primeiro dia visível. Serve para comparar o "
                    "desempenho num intervalo específico: escolha 1A, 5A… e leia quanto cada uma rendeu.",
                ),
            ),
            (
                BASE_SERIES,
                "100 na série",
                "base_series",
                icons.tip(
                    "Base 100 no início da série",
                    "Cada série vale 100 no seu primeiro dado histórico; o gráfico mostra o acumulado "
                    "desde sempre, mesmo olhando só um trecho.",
                ),
            ),
        ]
        self.buttons: dict[str, QPushButton] = {}
        self._mode = default
        for key, label, icon_name, tip in options:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setObjectName("toggleButton")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setIcon(icons.icon(icon_name))
            b.setToolTip(tip)
            b.setChecked(key == default)
            b.clicked.connect(lambda _=False, k=key: self.set_mode(k))
            self.buttons[key] = b
            lay.addWidget(b)

    def set_mode(self, mode: str) -> None:
        for k, b in self.buttons.items():
            b.setChecked(k == mode)
        if mode != self._mode:
            self._mode = mode
            self.changed.emit()

    @property
    def mode(self) -> str:
        return self._mode


def series_color(series_id: str) -> str:
    """Cor fixa da série: matiz do grupo; o prazo mais curto tem a cor mais forte (degradê)."""
    from PySide6.QtGui import QColor

    from polinvest.data.groups import OTHER, group_of

    group, idx = group_of(series_id)
    if group is OTHER or group.name.startswith("Conjuntos"):
        return "#8b949e"
    n = len(group.ids)
    t = idx / (n - 1) if n > 1 else 0.0  # 0 = mais curto (forte) … 1 = mais longo (claro)
    sat = 0.95 - 0.60 * t
    val = 1.00 - 0.10 * t
    return str(QColor.fromHsvF(group.hue / 360.0, sat, val).name())
