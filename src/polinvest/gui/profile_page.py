"""Tela Perfil (F3): rótulo tradicional ↔ faixas de métricas, simplicidade e faixa esperada.

O usuário escolhe um rótulo (Ultraconservador … Agressivo) ou mexe nas faixas; o cone da faixa
esperada é redesenhado na hora (fórmula fechada) e, por cima, aparecem as trajetórias históricas
REAIS da carteira-modelo do rótulo em todas as janelas do horizonte, com a contagem de quantas
ficaram dentro da faixa. Tudo com período, fontes e premissas à vista.
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from polinvest import fmt
from polinvest.gui import icons, plotkit, theme, workers
from polinvest.gui.basis import BasisBar
from polinvest.gui.volcharts import VolCharts, VolTexts
from polinvest.market import exposure as expo
from polinvest.market import profile as pf
from polinvest.market.profile import LABELS, Bands

WARN = "#d29922"
SPAGHETTI = (201, 209, 217, 34)  # trajetórias históricas, translúcidas
CALIBRATION_START = pd.Timestamp("2000-01-01")  # docs/02 §6.4: estatísticas desde 2000


def pct(x: float, decimals: int = 1) -> str:
    return f"{fmt.num(x * 100, decimals)}%"


# ---------------------------------------------------------------------------------------------
# controles


class RangeSlider(QWidget):
    """Controle deslizante com dois puxadores (mínimo e máximo), em passos inteiros."""

    valuesChanged = Signal(int, int)
    R = 7  # raio do puxador

    def __init__(self, minimum: int, maximum: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._min, self._max = minimum, maximum
        self._lo, self._hi = minimum, maximum
        self._drag: int | None = None
        self.setMinimumHeight(22)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def sizeHint(self) -> QSize:
        return QSize(220, 22)

    def values(self) -> tuple[int, int]:
        return self._lo, self._hi

    def setValues(self, lo: int, hi: int) -> None:
        lo = max(self._min, min(self._max, lo))
        hi = max(self._min, min(self._max, hi))
        lo, hi = min(lo, hi), max(lo, hi)
        if (lo, hi) != (self._lo, self._hi):
            self._lo, self._hi = lo, hi
            self.update()
            self.valuesChanged.emit(lo, hi)

    def _x(self, v: int) -> float:
        w = max(1, self.width() - 2 * self.R)
        return self.R + (v - self._min) / max(1, self._max - self._min) * w

    def _v(self, x: float) -> int:
        w = max(1, self.width() - 2 * self.R)
        frac = (x - self.R) / w
        return round(self._min + max(0.0, min(1.0, frac)) * (self._max - self._min))

    def paintEvent(self, _e: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        y = self.height() / 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#333a42"))
        p.drawRoundedRect(QRectF(self.R, y - 2, self.width() - 2 * self.R, 4), 2, 2)
        x0, x1 = self._x(self._lo), self._x(self._hi)
        p.setBrush(QColor(theme.ACCENT if self.isEnabled() else "#545d68"))
        p.drawRoundedRect(QRectF(x0, y - 2, max(1.0, x1 - x0), 4), 2, 2)
        p.setPen(QPen(QColor(theme.ACCENT), 1.5))
        p.setBrush(QColor("#c9d1d9" if self.isEnabled() else "#545d68"))
        for x in (x0, x1):
            p.drawEllipse(QPointF(x, y), self.R - 1, self.R - 1)
        p.end()

    def mousePressEvent(self, e: QMouseEvent) -> None:
        x = e.position().x()
        d0, d1 = abs(x - self._x(self._lo)), abs(x - self._x(self._hi))
        if self._lo == self._hi:
            self._drag = 1 if x > self._x(self._hi) else 0
        else:
            self._drag = 0 if d0 < d1 else 1
        self._move_to(x)

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        if self._drag is not None:
            self._move_to(e.position().x())

    def mouseReleaseEvent(self, _e: QMouseEvent) -> None:
        self._drag = None

    def _move_to(self, x: float) -> None:
        v = self._v(x)
        if self._drag == 0:
            self.setValues(min(v, self._hi), self._hi)
        else:
            self.setValues(self._lo, max(v, self._lo))


class RangeField(QWidget):
    """Título + valor atual ("5,0% – 10,0% a.a.") + controle com dois puxadores."""

    changed = Signal()

    def __init__(self, title: str, lo: float, hi: float, step: float, unit: str, tip: str,
                 decimals: int = 1, parent: QWidget | None = None) -> None:  # fmt: skip
        super().__init__(parent)
        self.step, self.unit, self.decimals = step, unit, decimals
        lay = QGridLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setVerticalSpacing(2)
        self.title = QLabel(title)
        self.value = QLabel()
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.value.setStyleSheet("font-weight:600")
        self.slider = RangeSlider(round(lo / step), round(hi / step))
        lay.addWidget(self.title, 0, 0)
        lay.addWidget(self.value, 0, 1)
        lay.addWidget(self.slider, 1, 0, 1, 2)
        self.setToolTip(icons.tip(title, tip))
        self.slider.valuesChanged.connect(self._changed)
        self._changed()

    def values(self) -> tuple[float, float]:
        a, b = self.slider.values()
        return round(a * self.step, 6), round(b * self.step, 6)

    def set_values(self, lo: float, hi: float) -> None:
        self.slider.blockSignals(True)
        self.slider.setValues(round(lo / self.step), round(hi / self.step))
        self.slider.blockSignals(False)
        self._show()

    def _show(self) -> None:
        a, b = self.values()
        self.value.setText(f"{pct(a, self.decimals)} – {pct(b, self.decimals)} {self.unit}".strip())

    def _changed(self, *_a: int) -> None:
        self._show()
        self.changed.emit()


class ValueField(QWidget):
    """Título + valor + controle simples; com ``optional`` uma caixa liga/desliga o limite."""

    changed = Signal()

    def __init__(self, title: str, lo: float, hi: float, step: float, tip: str, *,
                 kind: str = "pct", optional: bool = False,
                 parent: QWidget | None = None) -> None:  # fmt: skip
        super().__init__(parent)
        self.step, self.kind = step, kind
        lay = QGridLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setVerticalSpacing(2)
        self.check: QCheckBox | None = None
        if optional:
            self.check = QCheckBox(title)
            self.check.toggled.connect(self._toggled)
            lay.addWidget(self.check, 0, 0)
        else:
            lay.addWidget(QLabel(title), 0, 0)
        self.value = QLabel()
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.value.setStyleSheet("font-weight:600")
        lay.addWidget(self.value, 0, 1)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(round(lo / step), round(hi / step))
        lay.addWidget(self.slider, 1, 0, 1, 2)
        self.setToolTip(icons.tip(title, tip))
        self.slider.valueChanged.connect(self._changed)
        self.slider.setValue(round((lo + hi) / 4 / step))  # ponto de partida ao ligar o limite
        if self.check is not None:
            self.slider.setVisible(False)
        self._show()

    def enabled(self) -> bool:
        return self.check is None or self.check.isChecked()

    def number(self) -> float:
        return round(self.slider.value() * self.step, 6)

    def value_or_none(self) -> float | None:
        return self.number() if self.enabled() else None

    def set_value(self, v: float | None) -> None:
        self.slider.blockSignals(True)
        if self.check is not None:
            self.check.blockSignals(True)
            self.check.setChecked(v is not None)
            self.check.blockSignals(False)
            self.slider.setVisible(v is not None)
        if v is not None:
            self.slider.setValue(round(v / self.step))
        self.slider.blockSignals(False)
        self._show()

    def _show(self) -> None:
        v = self.number()
        if not self.enabled():
            text = "sem limite"
        elif self.kind == "pct":
            text = f"até {pct(v, 0)}"
        elif self.kind == "years":
            text = f"{v:.0f} {'ano' if v == 1 else 'anos'}"
        elif self.kind == "months":
            text = f"até {v:.0f} meses"
        else:
            text = f"até {v:.0f} {'ativo' if v == 1 else 'ativos'}"
        self.value.setText(text)

    def _toggled(self, on: bool) -> None:
        self.slider.setVisible(on)
        self._show()
        self.changed.emit()

    def _changed(self, _v: int) -> None:
        self._show()
        self.changed.emit()


# verde (protegido) → vermelho (exposto), por nível de permissividade 0..3
LEVEL_COLORS = ("#3fb27f", "#a3c44a", "#e3a33b", "#e5534b")


class LevelSlider(QWidget):
    """Barra de 4 posições para o nível de um risco, colorida do verde (mais protegido) ao
    vermelho (mais exposto). No IPCA (mínimo), a ordem de risco é a inversa dos níveis."""

    changed = Signal()

    def __init__(self, key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = key
        self.levels = list(expo.levels_for(key))
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, len(self.levels) - 1)
        self.slider.setPageStep(1)
        self.slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.slider.setTickInterval(1)
        self.slider.setMinimumWidth(90)
        self.value = QLabel()
        self.value.setMinimumWidth(140)
        h.addWidget(self.slider, 1)
        h.addWidget(self.value)
        self.slider.valueChanged.connect(self._moved)
        self._paint()

    def risk_index(self) -> int:
        """0 = mais protegido … 3 = mais exposto."""
        i = self.slider.value()
        return (len(self.levels) - 1 - i) if expo.is_floor(self.key) else i

    def level(self) -> str:
        return self.levels[self.slider.value()]

    def set_level(self, level: str) -> None:
        i = self.levels.index(level) if level in self.levels else 0
        self.slider.blockSignals(True)
        self.slider.setValue(i)
        self.slider.blockSignals(False)
        self._paint()

    def _moved(self, _v: int) -> None:
        self._paint()
        self.changed.emit()

    def _paint(self) -> None:
        color = LEVEL_COLORS[min(self.risk_index(), len(LEVEL_COLORS) - 1)]
        self.slider.setStyleSheet(
            f"QSlider::groove:horizontal {{ height: 4px; background: #3a414a; "
            f"border-radius: 2px; }}"
            f"QSlider::sub-page:horizontal {{ background: {color}; border-radius: 2px; }}"
            f"QSlider::handle:horizontal {{ background: {color}; width: 12px; margin: -5px 0; "
            f"border-radius: 6px; }}"
        )
        lv = self.level()
        v = expo.limit(self.key, lv)
        restricts = v > 0 if expo.is_floor(self.key) else math.isfinite(v)
        text = expo.LEVEL_TEXT[lv] + (f" · {expo.fmt_limit(self.key, v)}" if restricts else "")
        self.value.setText(f"<span style='color:{color}'>{html.escape(text)}</span>")


class AversionGrid(QWidget):
    """Aversão a riscos: uma barra de nível (evitar / pouca / moderada / sem limite) por risco.
    Cada nível vira um limite de exposição da carteira (``exposure.LIMITS``)."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 2, 0, 2)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(2)
        self.sliders: dict[str, LevelSlider] = {}
        short = {"dolar": "Dólar / exterior", "rv_eua": "Renda variável EUA",
                 "duration_br": "Juros (duration)", "ipca": "Inflação (IPCA, mínimo)"}  # fmt: skip
        for row, key in enumerate(expo.ALL_KEYS):
            lb = QLabel(short.get(key, expo.label_of(key)))
            sl = LevelSlider(key)
            explain = expo.CONCENTRATION_SHORT if key == expo.CONCENTRATION else next(
                e.short for e in expo.EXPOSURES if e.key == key
            )  # fmt: skip
            what = {expo.CONCENTRATION: "peso máximo por ativo e por gestora",
                    "duration_br": "duration máxima da carteira",
                    "ipca": "mínimo da carteira"}.get(key, "teto da carteira")  # fmt: skip
            tip = icons.tip(expo.label_of(key),
                            f"{explain}<br>Nível → {what}: {expo.levels_text(key)}.",
                            "Verde = mais protegido, vermelho = mais exposto. O Otimizador "
                            "descarta as carteiras fora do limite (exposição = soma dos pesos × "
                            "exposição de cada ativo; dado faltando conta como exposto).")  # fmt: skip
            lb.setToolTip(tip)
            sl.setToolTip(tip)
            sl.changed.connect(self.changed.emit)
            grid.addWidget(lb, row, 0)
            grid.addWidget(sl, row, 1)
            self.sliders[key] = sl
        grid.setColumnStretch(1, 1)

    def levels(self) -> dict[str, str]:
        return {k: s.level() for k, s in self.sliders.items()}

    def set_levels(self, levels: dict[str, str]) -> None:
        lv = expo.normalize_levels(levels)
        for k, s in self.sliders.items():
            s.set_level(lv[k])


def section(title: str) -> QLabel:
    lb = QLabel(title.upper())
    lb.setStyleSheet(f"color:{theme.MUTED}; font-weight:600; font-size:9pt; padding-top:8px")
    return lb


# ---------------------------------------------------------------------------------------------
# dados carregados em segundo plano


@dataclass
class LabelData:
    """Histórico da carteira-modelo de um rótulo (moeda e base nominal/real fixas)."""

    label: str
    weights: dict[str, float]
    returns: pd.DataFrame
    cash: pd.Series | None
    inflation: pd.Series | None
    ppy: int
    names: dict[str, str] = field(default_factory=dict)
    splices: dict[str, pd.Timestamp] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)


@dataclass
class Calibration:
    currency: str
    real: bool
    potential: dict[str, tuple[float, float]]
    details: pd.DataFrame
    frontier: pd.DataFrame
    labels: dict[str, LabelData]
    errors: list[str]
    panel: Any = None  # painel com todos os ativos das carteiras-modelo (para estimate_best)


def load_calibration(db_path: Path | None, currency: str, real: bool,
                     enable_yahoo: bool) -> Calibration:  # fmt: skip
    """Carrega o painel de cada carteira-modelo, recorta todas no mesmo período (o comum a
    todas, nunca antes de ``CALIBRATION_START``) para que sejam comparáveis, calibra o potencial
    e monta a fronteira para o aviso de coerência (carteiras-modelo + cada ativo sozinho)."""
    from polinvest.data.store import DataStore
    from polinvest.market import backtest, universe

    errors: list[str] = []
    panels: dict[str, tuple[dict[str, float], Any]] = {}
    with DataStore(db_path) as store:
        try:
            avail = [a.key for a in universe.available_universe(store, enable_yahoo=enable_yahoo)]
        except Exception as exc:
            avail = []
            errors.append(f"universo: {exc}")
        refs = pf.reference_keys(with_alternates=True)
        for label in LABELS:
            ref = pf.REFERENCE_PORTFOLIOS[label]
            weights = pf.resolve_weights(ref, avail) or pf.resolve_weights(ref, refs)
            if weights is None:
                errors.append(f"{label}: ativos da carteira-modelo sem dado")
                continue
            try:
                panel = universe.load_panel(list(weights), store, currency=currency, real=real,
                                            freq="M", start=CALIBRATION_START,
                                            enable_yahoo=enable_yahoo)  # fmt: skip
            except (LookupError, ValueError) as exc:
                errors.append(f"{label}: {exc}")
                continue
            panels[label] = (weights, panel)
    labels: dict[str, LabelData] = {}
    details: list[pd.DataFrame] = []
    front: list[dict[str, Any]] = []
    if panels:
        common = max(p.returns.index[0] for _w, p in panels.values())
    for label, (weights, raw) in panels.items():
        keep = raw.returns.index >= common
        panel = replace(raw, returns=raw.returns.loc[keep], cash=raw.cash.loc[keep],
                        inflation=raw.inflation.loc[keep])  # fmt: skip
        ld = LabelData(label, weights, panel.returns, panel.cash, panel.inflation,
                       panel.periods_per_year, dict(panel.labels), dict(panel.splices),
                       dict(panel.notes))  # fmt: skip
        labels[label] = ld
        det = pf.calibrate_details(panel, labels=[label])
        if not det.empty:
            details.append(det)
            r = det.iloc[0]
            front.append({"name": f"carteira-modelo {label}", "vol": r["vol"],
                          "potential": r["cagr"], "max_dd": r["max_dd"]})  # fmt: skip
        for key in weights:
            name = ld.names.get(key, key)
            if len(weights) == 1 or any(f["name"] == name for f in front):
                continue
            m = backtest.run(panel.returns[[key]], {key: 1.0},
                             periods_per_year=panel.periods_per_year).metrics  # fmt: skip
            front.append({"name": name, "vol": m.get("vol_pa", math.nan),
                          "potential": m.get("cagr", math.nan),
                          "max_dd": abs(m.get("max_dd", math.nan))})  # fmt: skip
    det_all = pd.concat(details) if details else pd.DataFrame()
    potential = {str(lb): (float(r["p25"]), float(r["p75"])) for lb, r in det_all.iterrows()}
    widest = None
    if panels:  # a carteira-modelo com mais ativos dá o universo da estimativa do retorno
        _w, raw = max(panels.values(), key=lambda wp: len(wp[0]))
        keep = raw.returns.index >= common
        widest = replace(raw, returns=raw.returns.loc[keep], cash=raw.cash.loc[keep],
                         inflation=raw.inflation.loc[keep])  # fmt: skip
    return Calibration(currency, real, potential, det_all, pd.DataFrame(front), labels, errors,
                       widest)  # fmt: skip


def load_paths(data: LabelData, years: int) -> pd.DataFrame:
    """Trajetórias da carteira-modelo em todas as janelas de ``years`` anos (base 100)."""
    from polinvest.market import backtest

    sub = data.returns[list(data.weights)].dropna()
    if len(sub) < years * data.ppy + 1:
        return pd.DataFrame()
    roll = backtest.rolling(sub, data.weights, years=years, periods_per_year=data.ppy,
                            cash=data.cash, inflation=data.inflation)  # fmt: skip
    return roll.paths


# ---------------------------------------------------------------------------------------------
# a tela


class ProfilePage(QWidget):
    """Perfil por métricas e faixa esperada (docs/05 §1 e §3)."""

    bands_changed = Signal(object)  # Bands

    def __init__(self, db_path: Path | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._yahoo = False
        self._calib: dict[tuple[str, bool], Calibration] = {}
        self._paths: dict[tuple[str, bool, str, int], pd.DataFrame] = {}
        self._pending: set[tuple[Any, ...]] = set()
        self._gen = 0
        self._label = "Moderado"  # rótulo escolhido (ou o mais próximo, se ajustado à mão)
        self._bands = pf.default_bands("Moderado")
        self._build()
        self._apply_bands(self._bands)
        self._refresh()
        self._ensure_calibration()

    # ---- montagem ---------------------------------------------------------------------------

    def _build(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 8)
        root.setSpacing(14)

        left = QWidget()
        left.setMinimumWidth(320)
        left.setMaximumWidth(440)
        col = QVBoxLayout(left)
        col.setContentsMargins(0, 0, 8, 0)
        col.setSpacing(4)
        title = QLabel("Perfil")
        title.setObjectName("pageTitle")
        col.addWidget(title)
        self.basis_bar = BasisBar(self)
        col.addWidget(self.basis_bar)
        sub = QLabel("Diga quanto de oscilação e de queda você aceita, com quantos ativos e por "
                     "quanto tempo; o app calcula o maior retorno que o histórico permitiu nesses "
                     "limites.")  # fmt: skip
        sub.setObjectName("muted")
        sub.setWordWrap(True)
        col.addWidget(sub)

        col.addWidget(section("Rótulo"))
        row = QHBoxLayout()
        row.setSpacing(4)
        self.label_group = QButtonGroup(self)
        self.label_group.setExclusive(False)
        self.label_buttons: dict[str, QPushButton] = {}
        short = {"Ultraconservador": "Ultra", "Conservador": "Conserv.", "Moderado": "Moderado",
                 "Arrojado": "Arrojado", "Agressivo": "Agressivo"}  # fmt: skip
        for label in LABELS:
            b = QPushButton(short[label])
            b.setCheckable(True)
            b.setObjectName("toggleButton")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            ref = pf.describe_portfolio(pf.REFERENCE_PORTFOLIOS[label])
            b.setToolTip(icons.tip(label, "Posiciona as faixas no padrão deste perfil (docs/05 "
                                   "§1.2) com o potencial calibrado pelo histórico.",
                                   f"Carteira-modelo: {ref}"))  # fmt: skip
            b.clicked.connect(lambda _c=False, lb=label: self.choose_label(lb))
            self.label_group.addButton(b)
            self.label_buttons[label] = b
            row.addWidget(b)
        col.addLayout(row)
        self.label_view = QLabel()
        self.label_view.setStyleSheet("font-size:13pt; font-weight:600; padding:4px 0")
        col.addWidget(self.label_view)

        col.addWidget(section("Risco"))
        self.vol = ValueField("Volatilidade máxima (a.a.)", 0.005, 0.40, 0.005,
                              "Oscilação típica em um ano (desvio-padrão anualizado dos retornos) "
                              "que você aceita. Define a largura da faixa em volta da curva "
                              "central.")  # fmt: skip
        self.dd = ValueField("Pior queda (drawdown máx.)", 0.01, 0.70, 0.01,
                             "Maior queda do pico ao vale que você aceita atravessar sem vender. "
                             "Desenhada como piso tracejado no gráfico.")  # fmt: skip
        self.worst12 = ValueField("Perda máx. em 12 meses", 0.01, 0.60, 0.01,
                                  "Pior resultado de uma janela de 1 ano.", optional=True)  # fmt: skip
        self.recovery = ValueField("Tempo de recuperação", 3, 120, 1,
                                   "Meses que a carteira pode levar para voltar ao pico anterior.",
                                   kind="months", optional=True)  # fmt: skip
        for w in (self.vol, self.dd, self.worst12, self.recovery):
            col.addWidget(w)

        # retorno esperado: calculado (usado no cone e no Otimizador), mas fora do painel
        self.result_label = QLabel("calculando…", self)
        self.result_label.hide()
        self.result_label.setWordWrap(True)
        self.result_label.setTextFormat(Qt.TextFormat.RichText)
        self.result_label.setToolTip(icons.tip(
            "Retorno esperado",
            "Não é escolhido: é o maior retorno que o histórico permitiu respeitando os limites "
            "acima (volatilidade, pior queda, nº de ativos e horizonte), procurando entre os "
            "ativos das carteiras-modelo. Mediana das janelas do tamanho do horizonte.",
        ))  # fmt: skip
        self.calib_note = QLabel(self)
        self.calib_note.setObjectName("muted")
        self.calib_note.setWordWrap(True)
        self.calib_note.hide()

        col.addWidget(section("Simplicidade e horizonte"))
        self.k = ValueField("Nº máximo de ativos", 1, 8, 1,
                            "Carteiras simples custam menos e são mais fáceis de manter. O "
                            "otimizador só procura carteiras com até esse número de ativos.",
                            kind="count")  # fmt: skip
        self.horizon = ValueField("Horizonte", 1, 30, 1,
                                  "Por quanto tempo o dinheiro fica investido. Também é o tamanho "
                                  "das janelas históricas sobrepostas ao cone.", kind="years")  # fmt: skip
        col.addWidget(self.k)
        col.addWidget(self.horizon)

        aversion_title = section("Aversão a riscos")
        aversion_title.setToolTip(icons.tip(
            "Aversão a riscos",
            "Quanto de cada risco você aceita. Cada nível vira um teto da exposição da carteira "
            "(evitar = 0%; a concentração é o peso máximo de um ativo). O rótulo traz níveis "
            "padrão; mude à vontade.",
            "Tetos por nível (sem limite = 100%):<br>"
            + expo.caps_table_text().replace("\n", "<br>"),
        ))  # fmt: skip
        col.addWidget(aversion_title)
        self.aversion = AversionGrid()
        col.addWidget(self.aversion)

        # moeda e nominal/real vêm da barra global da janela (set_currency/set_real)
        self.currency = QComboBox(self)
        self.currency.addItems(["BRL", "USD"])
        self.currency.setToolTip(icons.tip("Moeda", "Moeda em que os retornos são medidos. O "
                                           "potencial muda com a moeda (e com o período)."))  # fmt: skip
        self.currency.hide()
        self.real_btn = icons.toggle("Real", "original", "Descontar a inflação",
                                     "Ligado: retornos acima da inflação (IPCA em reais, CPI em "
                                     "dólares). Desligado: nominais.", checked=True)  # fmt: skip
        self.real_btn.setParent(self)
        self.real_btn.hide()
        self.reset_btn = icons.button("Voltar ao padrão do rótulo", "refresh",
                                      "Voltar ao padrão",
                                      "Reposiciona todas as faixas e os níveis de aversão a "
                                      "riscos no padrão do rótulo mais próximo.")  # fmt: skip
        self.reset_btn.clicked.connect(lambda: self.choose_label(self._label))
        col.addWidget(self.reset_btn, 0, Qt.AlignmentFlag.AlignLeft)
        col.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidget(left)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(340)
        scroll.setMaximumWidth(460)
        root.addWidget(scroll)

        right = QVBoxLayout()
        right.setSpacing(6)
        bar = QHBoxLayout()
        chart_title = QLabel("Faixa esperada")
        chart_title.setObjectName("panelTitle")
        bar.addWidget(chart_title)
        bar.addStretch(1)
        self.paths_btn = icons.toggle("Trajetórias históricas", "compare",
                                      "Trajetórias históricas reais",
                                      "Sobrepõe a carteira-modelo do rótulo começando em cada mês "
                                      "do histórico (janelas do tamanho do horizonte), base 100.",
                                      checked=True)  # fmt: skip
        self.log_btn = icons.toggle("Escala log", "log", "Escala logarítmica",
                                    "Distâncias iguais = variações percentuais iguais "
                                    "(padrão: o patrimônio cresce em juros compostos).",
                                    checked=True)  # fmt: skip
        self.rel_btn = icons.toggle("Volatilidade anual", "average", "Volatilidade anual",
                                    "Ligado: retorno em 12 meses em volta do retorno esperado — a "
                                    "faixa escura é ±1 volatilidade (a que você aceita), a clara "
                                    "±2; linha do 0% (perder dinheiro no ano) e a pior queda "
                                    "aceita. Desligado: patrimônio acumulado (100 no início).",
                                    checked=True)  # fmt: skip
        self.rel_btn.toggled.connect(self._set_relative)
        bar.addWidget(self.paths_btn)
        bar.addWidget(self.rel_btn)
        bar.addWidget(self.log_btn)
        right.addLayout(bar)

        pg.setConfigOptions(antialias=True, background="#16191d", foreground="#c9d1d9")
        self.plot = pg.PlotWidget(axisItems={"left": plotkit.PlainAxis("left")})
        self.plot.showGrid(x=True, y=True, alpha=0.15)
        self.plot.setLabel("bottom", "anos")
        self.plot.setLabel("left", "patrimônio (100 no início)")
        self.plot.setMouseEnabled(x=False, y=False)
        self.plot.hideButtons()
        self.legend = self.plot.addLegend(offset=(10, 4), colCount=3)
        accent = QColor(theme.ACCENT)
        self.spaghetti = pg.PlotDataItem(pen=pg.mkPen(SPAGHETTI, width=1), connect="finite")
        self.spaghetti.setZValue(-5)
        self.c_out_lo = pg.PlotDataItem(pen=pg.mkPen(None))
        self.c_out_hi = pg.PlotDataItem(pen=pg.mkPen(None))
        self.c_in_lo = pg.PlotDataItem(pen=pg.mkPen(accent, width=1))
        self.c_in_hi = pg.PlotDataItem(pen=pg.mkPen(accent, width=1))
        self.c_center = pg.PlotDataItem(pen=pg.mkPen(theme.ACCENT, width=2.4),
                                        name="retorno esperado (máximo nos limites)")  # fmt: skip
        self.c_floor = pg.PlotDataItem(
            pen=pg.mkPen(theme.DOWN, width=1.4, style=Qt.PenStyle.DashLine),
            name="piso da pior queda aceita",
        )
        out_fill = QColor(accent)
        out_fill.setAlpha(28)
        in_fill = QColor(accent)
        in_fill.setAlpha(55)
        self.fill_out = pg.FillBetweenItem(self.c_out_lo, self.c_out_hi, brush=out_fill)
        self.fill_in = pg.FillBetweenItem(self.c_in_lo, self.c_in_hi, brush=in_fill)
        self.fill_out.setZValue(-10)
        self.fill_in.setZValue(-9)
        # possíveis perdas: do pico da curva central até o piso da pior queda aceita
        self.fill_loss = pg.FillBetweenItem(self.c_floor, self.c_center,
                                            brush=QColor(200, 60, 60, 38))  # fmt: skip
        self.fill_loss.setZValue(-11)
        self.plot.addItem(self.fill_loss)
        for item in (self.fill_out, self.fill_in, self.spaghetti, self.c_out_lo, self.c_out_hi,
                     self.c_in_lo, self.c_in_hi, self.c_center, self.c_floor):  # fmt: skip
            self.plot.addItem(item)
        # abaixo de 100 = perda (patrimônio menor que o aplicado): faixa vermelho-escura ao fundo
        self.loss_zone = pg.LinearRegionItem(
            orientation="horizontal", movable=False, brush=QColor(110, 20, 24, 70),
            pen=pg.mkPen(QColor(150, 40, 45, 160), width=1),
        )  # fmt: skip
        self.loss_zone.setZValue(-20)
        self.loss_curve = pg.PlotDataItem(
            pen=pg.mkPen(QColor(150, 40, 45, 200), width=1, style=Qt.PenStyle.DotLine)
        )
        self.loss_curve.setToolTip("Abaixo desta linha: patrimônio menor que o aplicado")
        self.loss_curve.setVisible(False)
        self.plot.addItem(self.loss_curve)
        self.loss_zone.setToolTip("Abaixo de 100: perda (patrimônio menor que o aplicado)")
        self.plot.addItem(self.loss_zone)
        self._legend_rel: bool | None = None
        self.legend.setBrush(pg.mkBrush(22, 25, 29, 210))
        right.addWidget(self.plot, 1)
        self.vc = VolCharts(VolTexts(center="média", floor="pior queda aceita"), relative=True)
        self.vc.top.setVisible(False)
        right.addWidget(self.vc.top, 1)
        right.addWidget(self.vc.bottom, 1)

        self.readout = QLabel(" ")
        self.readout.setTextFormat(Qt.TextFormat.RichText)
        right.addWidget(self.readout)
        self.stats = QLabel()
        self.stats.setWordWrap(True)
        self.stats.setTextFormat(Qt.TextFormat.RichText)
        right.addWidget(self.stats)
        self.warning = QLabel()
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet(f"color:{WARN}; border:1px solid {WARN}; border-radius:4px; "
                                   "padding:6px; background:#2a2416")  # fmt: skip
        self.warning.hide()
        right.addWidget(self.warning)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet("color:#2b3036")
        right.addWidget(line)
        self.explain = QLabel()
        self.explain.setObjectName("muted")
        self.explain.setWordWrap(True)
        self.explain.setTextFormat(Qt.TextFormat.RichText)
        right.addWidget(self.explain)
        self.footer = QLabel("carregando o histórico das carteiras-modelo…")
        self.footer.setObjectName("muted")
        self.footer.setWordWrap(True)
        right.addWidget(self.footer)
        holder = QWidget()
        holder.setLayout(right)
        root.addWidget(holder, 1)

        self._est: dict[tuple[Any, ...], pf.Estimate | None] = {}
        self._est_timer = QTimer(self)
        self._est_timer.setSingleShot(True)
        self._est_timer.setInterval(250)
        self._est_timer.timeout.connect(self._request_estimate)
        for w in (self.vol, self.dd, self.worst12, self.recovery, self.k,
                  self.horizon):  # fmt: skip
            w.changed.connect(self._from_widgets)
        self.aversion.changed.connect(self._from_widgets)
        self.currency.currentTextChanged.connect(lambda _t: self._basis_changed())
        self.real_btn.toggled.connect(lambda _on: self._basis_changed())
        self.paths_btn.toggled.connect(lambda _on: self._refresh())
        self.log_btn.toggled.connect(self._set_log)
        # abre "em torno da média" (desvio % da curva central); a escala log vale no outro modo
        self.plot.setLogMode(x=False, y=False)
        self.log_btn.setEnabled(False)
        self.plot.setLabel("left", "desvio da média (%)")
        self._mouse = pg.SignalProxy(self.plot.scene().sigMouseMoved, rateLimit=30,
                                     slot=self._moved)  # fmt: skip
        self._cone = pd.DataFrame()

    # ---- API pública ------------------------------------------------------------------------

    def current_bands(self) -> Bands:
        return self._bands

    def set_bands(self, bands: Bands) -> None:
        """Restaura faixas salvas (ex.: ``profile.from_dict`` das preferências)."""
        self._bands = bands
        self._label = LABELS[round(pf.label_position(bands))]
        self._apply_bands(bands)
        self._ensure_calibration()
        self._refresh()
        self.bands_changed.emit(bands)

    def set_enable_yahoo(self, on: bool) -> None:
        if on == self._yahoo:
            return
        self._yahoo = on
        self._gen += 1
        self._calib.clear()
        self._paths.clear()
        self._ensure_calibration()

    def set_currency(self, currency: str) -> None:
        self.currency.setCurrentText(currency)

    def set_real(self, real: bool) -> None:
        self.real_btn.setChecked(real)

    def choose_label(self, label: str) -> None:
        """Posiciona as faixas no padrão do rótulo (potencial calibrado, se já houver)."""
        self._label = label
        cal = self._calib.get(self._basis())
        b = pf.default_bands(label, cal.potential if cal else None,
                             currency=self._bands.currency, real=self._bands.real,
                             horizon_years=self._bands.horizon_years)  # fmt: skip
        self._bands = b
        self._apply_bands(b)
        self._refresh()
        self.bands_changed.emit(b)

    # ---- sincronização ----------------------------------------------------------------------

    def _basis(self) -> tuple[str, bool]:
        return self._bands.currency, self._bands.real

    def _apply_bands(self, b: Bands) -> None:
        self.vol.set_value(b.vol[1])
        self.dd.set_value(b.max_dd)
        self.worst12.set_value(b.worst_12m)
        self.recovery.set_value(None if b.recovery_months is None else float(b.recovery_months))
        self.k.set_value(float(b.k))
        self.horizon.set_value(float(b.horizon_years))
        self.aversion.set_levels(pf.levels(b))
        for w in (self.currency, self.real_btn):
            w.blockSignals(True)
        self.currency.setCurrentText(b.currency)
        self.real_btn.setChecked(b.real)
        for w in (self.currency, self.real_btn):
            w.blockSignals(False)

    def _from_widgets(self) -> None:
        rec = self.recovery.value_or_none()
        self._bands = replace(
            self._bands,
            vol=(0.0, self.vol.number()),
            max_dd=self.dd.number(),
            worst_12m=self.worst12.value_or_none(),
            recovery_months=None if rec is None else int(rec),
            k=int(self.k.number()),
            horizon_years=int(self.horizon.number()),
            aversion=expo.as_pairs(self.aversion.levels()),
        )
        self._label = LABELS[round(pf.label_position(self._bands))]
        self._refresh()
        self.bands_changed.emit(self._bands)

    def _basis_changed(self) -> None:
        """Moeda ou nominal/real mudou: o potencial padrão muda junto (outro histórico)."""
        was_default = self._matching_label() is not None
        self._bands = replace(self._bands, currency=self.currency.currentText(),
                              real=self.real_btn.isChecked())  # fmt: skip
        if was_default:
            self.choose_label(self._label)
        else:
            self._refresh()
            self.bands_changed.emit(self._bands)
        self._ensure_calibration()

    def _matching_label(self) -> str | None:
        """Rótulo cujo padrão é exatamente as faixas atuais (para marcar o botão)."""
        b = self._bands
        cal = self._calib.get(self._basis())
        for label in LABELS:
            d = pf.default_bands(label, cal.potential if cal else None, currency=b.currency,
                                 real=b.real, horizon_years=b.horizon_years)  # fmt: skip
            same = (
                np.allclose(d.vol, b.vol, atol=1e-6)
                and abs(d.max_dd - b.max_dd) < 1e-6
                and d.k == b.k
                and b.worst_12m is None
                and b.recovery_months is None
                and pf.levels(d) == pf.levels(b)
            )
            if same:
                return label
        return None

    # ---- desenho ----------------------------------------------------------------------------

    def _refresh(self) -> None:
        b = self._bands
        match = self._matching_label()
        for label, btn in self.label_buttons.items():
            btn.setChecked(label == match)
        near = pf.nearest_label(b)
        self.label_view.setText(f"Seu perfil: {near}" + ("" if match else "  (ajustado)"))

        self._cone = c = pf.cone(b)
        t = c["t"].to_numpy()
        rel = self.rel_btn.isChecked()
        self._build_legend(False)  # legenda do gráfico de patrimônio (o outro é o VolCharts)
        self.plot.setVisible(not rel)
        self.vc.top.setVisible(rel)
        paths0 = self._current_paths()
        show0 = self.paths_btn.isChecked() and paths0 is not None and not paths0.empty
        self.vc.show(sum(b.potential) / 2, b.vol[1], b.horizon_years, floor=b.max_dd,
                     paths=paths0 if show0 else None)  # fmt: skip
        if rel:
            self._update_texts(paths0 if show0 else None)
            self._est_timer.start()
            return
        self.fill_loss.setVisible(True)
        self.plot.setLabel("left", "patrimônio (100 no início)")
        center = c["center"].to_numpy(float)

        def y(v: np.ndarray) -> np.ndarray:
            # modo "em torno da média": desvio percentual em relação à curva central
            return (v / center - 1.0) * 100.0 if rel else v

        self.c_out_lo.setData(t, y(c["out_lo"].to_numpy(float)))
        self.c_out_hi.setData(t, y(c["out_hi"].to_numpy(float)))
        self.c_in_lo.setData(t, y(c["in_lo"].to_numpy(float)))
        self.c_in_hi.setData(t, y(c["in_hi"].to_numpy(float)))
        self.c_center.setData(t, y(center))
        self.c_floor.setData(t, y(c["dd_floor"].to_numpy(float)))

        paths = self._current_paths()
        show = self.paths_btn.isChecked() and paths is not None and not paths.empty
        if show and paths is not None:
            v = paths.to_numpy(dtype=float)
            v = v / v[0:1, :] * 100.0
            n = v.shape[0]
            tt = np.arange(n, dtype=float) / 12.0
            if rel:
                v = (v / np.interp(tt, t, center)[:, None] - 1.0) * 100.0
            xs = np.concatenate([np.append(tt, np.nan) for _ in range(v.shape[1])])
            ys = np.concatenate([np.append(v[:, j], np.nan) for j in range(v.shape[1])])
            alpha = int(np.clip(2400 / max(1, v.shape[1]), 22, 110))
            self.spaghetti.setPen(pg.mkPen((*SPAGHETTI[:3], alpha), width=1))
            self.spaghetti.setData(xs, ys)
        else:
            self.spaghetti.setData([], [])
        ymax = float(np.nanmax(y(c["out_hi"].to_numpy(float))))
        ymin = float(min(np.nanmin(y(c["out_lo"].to_numpy(float))),
                         np.nanmin(y(c["dd_floor"].to_numpy(float)))))  # fmt: skip
        if show and paths is not None:
            v = paths.to_numpy(dtype=float)
            v = v / v[0:1, :] * 100.0
            if rel:
                tt = np.arange(v.shape[0], dtype=float) / 12.0
                v = (v / np.interp(tt, t, center)[:, None] - 1.0) * 100.0
            ymax = max(ymax, float(np.nanpercentile(v, 99.5)))
            ymin = min(ymin, float(np.nanmin(v)))
        self.plot.setXRange(0, float(t[-1]), padding=0.01)
        if rel:
            # perda = patrimônio abaixo do aplicado (100): abaixo de 100/centro − 1
            self.plot.setYRange(ymin, ymax, padding=0.03)
            self.loss_zone.setVisible(False)
            self.loss_curve.setData(t, y(np.full(len(t), 100.0)))
            self.loss_curve.setVisible(True)
        elif self.log_btn.isChecked():
            self.plot.setYRange(math.log10(max(ymin, 1.0)), math.log10(ymax), padding=0.03)
            self.loss_zone.setRegion((math.log10(max(min(ymin, 99.0), 1.0)) - 1.0, 2.0))
        else:
            self.plot.setYRange(max(0.0, ymin), ymax, padding=0.03)
            self.loss_zone.setRegion((0.0, 100.0))
        if not rel:
            self.loss_zone.setVisible(True)
            self.loss_curve.setVisible(False)

        self._update_texts(paths if show else None)
        self._est_timer.start()

    def _set_log(self, on: bool) -> None:
        self.plot.setLogMode(x=False, y=on and not self.rel_btn.isChecked())
        self._refresh()

    def _set_relative(self, on: bool) -> None:
        self.log_btn.setEnabled(not on)
        self.plot.setLogMode(x=False, y=self.log_btn.isChecked() and not on)
        self.plot.setLabel(
            "left", "retorno em 12 meses (% a.a.)" if on else "patrimônio (100 no início)"
        )
        self._refresh()

    def _current_paths(self) -> pd.DataFrame | None:
        key = (*self._basis(), self._label, self._bands.horizon_years)
        if key in self._paths:
            return self._paths[key]
        self._request_paths()
        return None

    def _build_legend(self, rel: bool) -> None:
        if self._legend_rel == rel:
            return
        self._legend_rel = rel
        lg = self.legend
        lg.clear()
        accent = QColor(theme.ACCENT)

        def swatch(color: QColor) -> pg.BarGraphItem:
            return pg.BarGraphItem(x=[0], height=[1], width=1, brush=color, pen=pg.mkPen(None))

        dark, light = QColor(accent), QColor(accent)
        dark.setAlpha(95)
        light.setAlpha(40)
        lg.addItem(self.c_center, "retorno esperado (máximo nos limites)")
        lg.addItem(swatch(dark), "volatilidade: 8 em 10 casos")
        lg.addItem(swatch(light), "volatilidade: 19 em 20")
        lg.addItem(self.c_floor, "piso da pior queda aceita")
        lg.addItem(swatch(QColor(200, 60, 60, 90)), "possíveis perdas (até a pior queda)")
        lg.addItem(pg.PlotDataItem(pen=pg.mkPen((201, 209, 217, 160), width=1)),
                   "janelas históricas")  # fmt: skip

    def _vol_readout(self) -> str:
        b = self._bands
        mu, sig = sum(b.potential) / 2, b.vol[1]
        base = "real" if b.real else "nominal"
        return (
            f"Volatilidade <b>{pct(sig, 1)}</b> a.a.: o retorno de 12 meses fica a ± "
            f"{pct(sig, 1)} da média em 2 de cada 3 anos e a ± {pct(2 * sig, 1)} em 19 de 20; "
            f"em {b.horizon_years} anos, a média por ano fica a ± "
            f"{pct(sig / max(1, b.horizon_years) ** 0.5, 1)} (2 em 3) · pior queda aceita "
            f"−{pct(b.max_dd, 0)} <span style='color:{theme.MUTED}'>(média estimada: "
            f"{pct(mu, 1)} a.a., {b.currency}, {base})</span>"
        )

    def _update_texts(self, paths: pd.DataFrame | None) -> None:
        b = self._bands
        base = "real (acima da inflação)" if b.real else "nominal"
        mu = sum(b.potential) / 2
        sigma = b.vol[1]  # a volatilidade máxima aceita é a largura da faixa
        c = self._cone
        end = c.iloc[-1]
        n = b.horizon_years
        if self.rel_btn.isChecked():
            self.readout.setText(self._vol_readout())
        else:
            self.readout.setText(
                f"Em {n} {'ano' if n == 1 else 'anos'}, R$ 100 viram "
                f"<b>{fmt.num(end['center'], 0)}</b> no centro; faixa de 80%: "
                f"{fmt.num(end['in_lo'], 0)} a {fmt.num(end['in_hi'], 0)}; faixa de 95%: "
                f"{fmt.num(end['out_lo'], 0)} a {fmt.num(end['out_hi'], 0)} "
                f"<span style='color:{theme.MUTED}'>({b.currency}, {base}; μ = {pct(mu, 2)} a.a., "
                f"σ = {pct(sigma)} a.a.)</span>"
            )
        cal = self._calib.get(self._basis())
        data = cal.labels.get(self._label) if cal else None
        ref = pf.describe_portfolio(pf.REFERENCE_PORTFOLIOS[self._label])
        if data is not None:
            ref = pf.describe_portfolio(data.weights, data.names)
        if paths is not None and not paths.empty and data is not None:
            fit = pf.fit_paths(paths, b, periods_per_year=data.ppy)
            w = int(fit["windows"])
            indep = data.returns.shape[0] / (n * data.ppy)
            self.stats.setText(
                f"<b>Carteira-modelo {self._label}</b> ({ref}) em <b>{w}</b> janelas de {n} anos "
                f"(≈ {fmt.num(indep, 1)} independentes): <b>{pct(fit['pct_time_inside'], 0)}</b> "
                f"do tempo dentro da faixa de 80% <span style='color:{theme.MUTED}'>(se o modelo "
                f"acertasse, ~80%)</span>; <b>{int(fit['end_inside'])} de {w}</b> terminaram "
                f"dentro; {int(fit['dd_ok'])} de {w} respeitaram a pior queda de "
                f"{pct(b.max_dd, 0)}. Quando fora: {pct(fit['pct_below'], 0)} abaixo, "
                f"{pct(fit['pct_above'], 0)} acima."
            )
        elif data is not None:
            years = data.returns.shape[0] / data.ppy
            if years < n:
                self.stats.setText(
                    f"Carteira-modelo {self._label} ({ref}): <b>dados insuficientes</b> para "
                    f"janelas de {n} anos — o histórico comum tem {fmt.num(years, 1)} anos. "
                    "Reduza o horizonte para ver as trajetórias reais."
                )
            else:
                self.stats.setText(f"Carteira-modelo {self._label} ({ref}): calculando janelas…")
        elif cal is not None:
            self.stats.setText(f"Carteira-modelo {self._label} ({ref}): sem histórico na base. "
                               + "; ".join(cal.errors[:3]))  # fmt: skip
        else:
            self.stats.setText(f"Carteira-modelo {self._label}: {ref} — carregando o histórico…")

        # a busca (estimate_best) é a palavra final; a fronteira das carteiras-modelo só avisa
        # enquanto ela não respondeu ou quando nem ela achou carteira dentro dos limites
        est = self._est.get(self._estimate_key()) if hasattr(self, "_est") else None
        front = None if est is not None and est.feasible else (cal.frontier if cal else None)
        msg = pf.coherence(b, front)
        self.warning.setVisible(bool(msg))
        self.warning.setText(f"⚠ {msg}" if msg else "")

        self._update_calib_note(cal)
        if self.rel_btn.isChecked():
            self.explain.setText(
                "<b>Em cima</b>: quanto o retorno de cada período de 12 meses se afasta da "
                "<b>média</b> (a linha do 0); a faixa escura é ± a <b>volatilidade</b> que você aceita (2 em cada 3 anos caem "
                "nela) e a clara, ± 2 volatilidades (19 em 20). <b>Embaixo</b>: o retorno "
                "<b>médio por ano</b> desde o início, também em volta da média — a faixa estreita com o tempo (± "
                "volatilidade ÷ √anos): num prazo longo os anos ruins e bons se compensam. "
                "Linhas finas: a carteira-modelo em janelas reais da história, cada uma em volta da "
                "sua própria média. A média em si (o retorno esperado) é o resultado à esquerda. "
                "É um modelo, não "
                "previsão nem promessa; antes do IR, sem custos."
            )
            return
        self.explain.setText(
            "A curva central é o <b>maior retorno esperado</b> que o histórico permitiu dentro dos "
            "seus limites; em volta dela, a <b>volatilidade</b> que você aceita (faixas onde o "
            "patrimônio deveria ficar 8 em 10 e 19 em 20 vezes, num modelo log-normal) e, em "
            "vermelho, as <b>possíveis perdas</b> até a pior queda aceita. É um modelo, não "
            "previsão nem promessa. O retorno depende da moeda e do período medido — no Brasil "
            "desde 2003 o CDI rendeu tanto quanto a bolsa, então ele pode não crescer com o "
            "risco. Valores antes do IR, sem custos nem taxas de corretagem; índices sem taxa de "
            "administração."
        )

    def _update_calib_note(self, cal: Calibration | None) -> None:
        if cal is None:
            self.calib_note.setText("Potencial: valores padrão conservadores enquanto o histórico "
                                    "carrega.")  # fmt: skip
            self.footer.setText("carregando o histórico das carteiras-modelo…")
            return
        det = cal.details
        if self._label in det.index:
            r = det.loc[self._label]
            self.calib_note.setText(
                f"Referência — carteira-modelo {self._label}: p25–p75 do retorno anual em {int(r['windows'])} "
                f"janelas de {int(r['years'])} anos da carteira-modelo "
                f"({pd.Timestamp(r['start']):%m/%Y} → {pd.Timestamp(r['end']):%m/%Y}): "
                f"{pct(r['p25'])} a {pct(r['p75'])} (mediana {pct(r['p50'])}; pior "
                f"{pct(r['worst'])}, melhor {pct(r['best'])})."
            )
        else:
            self.calib_note.setText(
                "Potencial padrão: valores conservadores documentados (sem calibração com a base)."
            )
        data = cal.labels.get(self._label)
        parts: list[str] = []
        if data is not None and not data.returns.empty:
            idx = data.returns.index
            parts.append(f"Período {idx[0]:%m/%Y} → {idx[-1]:%m/%Y} (mensal)")
            for key, when in data.splices.items():
                parts.append(f"{data.names.get(key, key)} alongado com índice até {when:%m/%Y}")
            notes = [f"{data.names.get(k, k)}: {v}" for k, v in data.notes.items() if v]
            if notes:
                parts.append("Fontes: " + "; ".join(notes))
        parts.append(f"{cal.currency}, {'real' if cal.real else 'nominal'}")
        if cal.errors:
            parts.append("Avisos: " + "; ".join(cal.errors[:3]))
        self.footer.setText(" · ".join(parts))

    def _moved(self, evt: tuple[QPointF]) -> None:
        if self._cone.empty:
            return
        pos = self.plot.plotItem.vb.mapSceneToView(evt[0])
        t = float(pos.x())
        c = self._cone
        i = int(np.clip(np.searchsorted(c["t"].to_numpy(), t), 0, len(c) - 1))
        r = c.iloc[i]
        if self.rel_btn.isChecked():
            self.readout.setText(self._vol_readout())
            return
        self.readout.setText(
            f"<b>{fmt.num(r['t'], 1)} anos</b>: centro {fmt.num(r['center'], 0)} · 80%: "
            f"{fmt.num(r['in_lo'], 0)}–{fmt.num(r['in_hi'], 0)} · 95%: "
            f"{fmt.num(r['out_lo'], 0)}–{fmt.num(r['out_hi'], 0)} · piso da pior queda "
            f"{fmt.num(r['dd_floor'], 0)}"
        )

    # ---- trabalho em segundo plano ----------------------------------------------------------

    def _ensure_calibration(self) -> None:
        basis = self._basis()
        key = ("cal", *basis, self._yahoo)
        if basis in self._calib or key in self._pending:
            return
        self._pending.add(key)
        db, yahoo = self._db_path, self._yahoo
        gen = self._gen
        job = workers.Job(lambda _p: load_calibration(db, basis[0], basis[1], yahoo),
                          "perfil: calibrando as carteiras-modelo", owner=self)  # fmt: skip
        job.signals.done.connect(lambda r, k=key, g=gen: self._calibrated(k, g, r))
        job.signals.failed.connect(lambda m, k=key: self._failed(k, m))
        workers.start(job)

    def _calibrated(self, key: tuple[Any, ...], gen: int, result: object) -> None:
        self._pending.discard(key)
        if gen != self._gen or not isinstance(result, Calibration):
            return
        if key[3] != self._yahoo:
            return
        was_default = self._matching_label() is not None
        self._calib[(result.currency, result.real)] = result
        if was_default and self._basis() == (result.currency, result.real):
            self.choose_label(self._label)  # aplica o potencial calibrado
        else:
            self._refresh()

    def _failed(self, key: tuple[Any, ...], message: str) -> None:
        self._pending.discard(key)
        self.footer.setText(f"Não foi possível carregar o histórico: {message}")

    def _estimate_key(self) -> tuple[Any, ...]:
        b = self._bands
        return (*self._basis(), self._yahoo, b.k, round(b.vol[1], 4), round(b.max_dd, 4),
                b.worst_12m, b.recovery_months, b.horizon_years, b.aversion)  # fmt: skip

    def _request_estimate(self) -> None:
        """Retorno esperado = o máximo que o histórico permitiu dentro dos limites (em fundo)."""
        cal = self._calib.get(self._basis())
        if cal is None or cal.panel is None:
            return
        key = self._estimate_key()
        if key in self._est:
            self._apply_estimate(key)
            return
        if ("est", *key) in self._pending:
            return
        self._pending.add(("est", *key))
        self.result_label.setText("calculando o maior retorno dentro dos limites…")
        panel, bands = cal.panel, self._bands
        job = workers.Job(lambda _p: pf.estimate_best(panel, bands),
                          "perfil: retorno esperado máximo", owner=self)  # fmt: skip
        job.signals.done.connect(lambda r, k=key: self._estimated(k, r))
        job.signals.failed.connect(lambda m, k=key: self._failed(("est", *k), m))
        workers.start(job)

    def _estimated(self, key: tuple[Any, ...], result: object) -> None:
        self._pending.discard(("est", *key))
        self._est[key] = result if isinstance(result, pf.Estimate) else None
        if key == self._estimate_key():
            self._apply_estimate(key)

    def _apply_estimate(self, key: tuple[Any, ...]) -> None:
        est = self._est.get(key)
        b = self._bands
        base = "real" if b.real else "nominal"
        if est is None:
            self.result_label.setText("Sem histórico para estimar (veja o rodapé).")
            return
        cal = self._calib.get(self._basis())
        names = dict(getattr(cal.panel, "labels", {}) or {}) if cal is not None else {}
        n = b.horizon_years
        head = (f"<b style='font-size:15px'>{pct(est.potential, 1)} a.a.</b> "
                f"<span style='color:{theme.MUTED}'>({b.currency}, {base}; mediana das janelas "
                f"de {n} {'ano' if n == 1 else 'anos'})</span>")  # fmt: skip
        body = (f"Melhor carteira nos limites: {pf.describe_portfolio(est.weights, names)}. "
                f"Pior janela de {n} {'ano' if n == 1 else 'anos'}: {pct(est.worst_horizon, 1)} "
                f"a.a.; volatilidade {pct(est.vol, 1)}; pior queda {pct(abs(est.max_dd), 0)}.")  # fmt: skip
        if est.binding:
            lim = ", ".join(f"{expo.label_lower(k)} {expo.fmt_limit(k, est.caps[k])}"
                            for k in est.binding if k in est.caps)  # fmt: skip
            body += (f" <span style='color:{theme.MUTED}'>Limitada pela aversão a riscos: "
                     f"{lim}.</span>")  # fmt: skip
        if not est.feasible:
            body = (
                f"<span style='color:{WARN}'>Nenhuma carteira respeitou todos os limites; "
                "esta é a mais próxima.</span> "
            ) + body
        self.result_label.setText(f"{head}<br>{body}")
        if abs(b.potential[0] - est.potential) > 1e-9 or abs(b.potential[1] - est.potential) > 1e-9:
            self._bands = replace(b, potential=(est.potential, est.potential))
            self._refresh()
            self.bands_changed.emit(self._bands)

    def _request_paths(self) -> None:
        basis = self._basis()
        cal = self._calib.get(basis)
        if cal is None:
            return
        data = cal.labels.get(self._label)
        years = self._bands.horizon_years
        key = (*basis, self._label, years)
        if data is None or ("paths", *key) in self._pending:
            return
        if data.returns.shape[0] < years * data.ppy + 1:
            self._paths[key] = pd.DataFrame()
            return
        self._pending.add(("paths", *key))
        job = workers.Job(lambda _p: load_paths(data, years),
                          f"perfil: janelas de {years} anos ({self._label})", owner=self)  # fmt: skip
        job.signals.done.connect(lambda r, k=key: self._paths_loaded(k, r))
        job.signals.failed.connect(lambda m, k=key: self._failed(("paths", *k), m))
        workers.start(job)

    def _paths_loaded(self, key: tuple[Any, ...], result: object) -> None:
        self._pending.discard(("paths", *key))
        if isinstance(result, pd.DataFrame):
            self._paths[key] = result
        current = (*self._basis(), self._label, self._bands.horizon_years)
        if key == current:
            self._refresh()
