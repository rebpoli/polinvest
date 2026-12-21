"""Janela "Curva de juros": DI futuro (DI1) da B3 hoje e no ajuste anterior, com as curvas
do Tesouro Direto (prefixado e IPCA+) guardadas na base local, hoje e no passado."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import httpx
import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from polinvest.data.derived import PRE_FAMILIES, REAL_FAMILIES
from polinvest.data.store import DataStore
from polinvest.gui import icons, plotkit, theme, workers
from polinvest.quotes import parsers
from polinvest.quotes.service import TIMEOUT, USER_AGENT, fetch_di_curve

PAST = [("1 ano atrás", 365), ("5 anos atrás", 5 * 365)]
COLORS = {"di": theme.ACCENT, "di_prev": "#6e7681", "pre": "#f0b429", "real": "#98c379"}
PAST_COLORS = ["#c678dd", "#e06c75"]


@dataclass
class CurveData:
    di: parsers.DiCurve | None
    di_error: str
    tesouro: dict[str, pd.DataFrame]  # rótulo → (years, rate)


def tesouro_curve(
    store: DataStore, families: tuple[str, ...], on: date
) -> tuple[date | None, pd.DataFrame]:
    """Taxas dos títulos da família na data mais próxima ≤ `on` (prazo em anos, taxa)."""
    marks = ", ".join("?" for _ in families)
    row = store.con.execute(
        f"SELECT max(date) FROM tesouro WHERE tipo IN ({marks}) AND date <= ?", [*families, on]
    ).fetchall()
    d = row[0][0] if row else None
    if d is None:
        return None, pd.DataFrame(columns=["years", "rate"])
    df = store.con.execute(
        f"""SELECT (vencimento - date) / 365.25 AS years, avg(taxa_compra) AS rate FROM tesouro
            WHERE tipo IN ({marks}) AND date = ? AND vencimento - date >= 60
            GROUP BY vencimento, date ORDER BY years""",
        [*families, d],
    ).df()
    return d, df


def load_curves(
    db_path: Path | None, di_fetch: Callable[[], parsers.DiCurve] | None = None
) -> CurveData:
    di, err = None, ""
    try:
        if di_fetch is not None:
            di = di_fetch()
        else:
            with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT) as client:
                di = fetch_di_curve(client)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        err = str(exc)
    curves: dict[str, pd.DataFrame] = {}
    try:
        with DataStore(db_path) as store:
            today = date.today()
            d, pre = tesouro_curve(store, PRE_FAMILIES, today)
            if d is not None:
                curves[f"Tesouro prefixado ({d:%d/%m/%Y})"] = pre
                for label, days in PAST:
                    dp, past = tesouro_curve(store, PRE_FAMILIES, d - timedelta(days=days))
                    if dp is not None and not past.empty:
                        curves[f"Tesouro prefixado, {label} ({dp:%d/%m/%Y})"] = past
            d, real = tesouro_curve(store, REAL_FAMILIES, today)
            if d is not None:
                curves[f"Tesouro IPCA+ juro real ({d:%d/%m/%Y})"] = real
    except Exception:
        curves = {}
    return CurveData(di, err, curves)


class CurveWindow(QWidget):
    def __init__(
        self,
        *,
        db_path: Path | None = None,
        loader: Callable[[], CurveData] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Curva de juros · Polinvest")
        self.resize(1100, 680)
        self._loader = loader or (lambda: load_curves(db_path))
        self.data: CurveData | None = None
        self._points: list[tuple[float, float, str]] = []  # (x, y, descrição) para o cursor

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 8)
        top = QHBoxLayout()
        title = QLabel("Curva de juros (taxa pré × prazo)")
        title.setObjectName("pageTitle")
        top.addWidget(title)
        top.addStretch(1)
        self.real_btn = icons.toggle(
            "Juro real", "flag", "Curva de juro real (IPCA+)",
            "Mostra também as taxas reais dos títulos IPCA+ do Tesouro: quanto rendem acima da "
            "inflação em cada prazo.",
        )  # fmt: skip
        self.past_btn = icons.toggle(
            "Curvas passadas", "calendar", "Comparar com o passado",
            "Sobrepõe a curva prefixada do Tesouro de 1 e 5 anos atrás, para ver como os juros "
            "mudaram em cada prazo.",
            checked=True,
        )  # fmt: skip
        self.refresh_btn = icons.button(
            "Atualizar",
            "refresh",
            "Atualizar a curva",
            "Busca de novo as taxas do DI futuro na B3.",
        )
        for b in (self.real_btn, self.past_btn):
            b.toggled.connect(self.redraw)
            top.addWidget(b)
        self.refresh_btn.clicked.connect(self.load)
        top.addWidget(self.refresh_btn)
        lay.addLayout(top)

        pg.setConfigOptions(antialias=True, background="#16191d", foreground="#c9d1d9")
        self.plot = pg.PlotWidget(axisItems={"left": plotkit.PlainAxis("left")})
        self.plot.showGrid(x=True, y=True, alpha=0.15)
        self.plot.setLabel("bottom", "prazo (anos)")
        self.plot.setLabel("left", "% a.a.")
        self.legend = self.plot.addLegend(offset=(10, 10))
        lay.addWidget(self.plot, 1)
        self.readout = QLabel(" ")
        self.readout.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.readout)
        self.footer = QLabel("carregando…")
        self.footer.setObjectName("muted")
        self.footer.setWordWrap(True)
        lay.addWidget(self.footer)
        self._proxy = pg.SignalProxy(
            self.plot.scene().sigMouseMoved, rateLimit=30, slot=self._moved
        )
        self.load()

    def load(self) -> None:
        self.footer.setText("buscando a curva DI1 na B3…")
        loader = self._loader
        job = workers.Job(lambda _p: loader(), "carregando a curva de juros")
        job.signals.done.connect(self._loaded)
        job.signals.failed.connect(lambda m: self.footer.setText(f"Erro: {m}"))
        workers.start(job)

    def _loaded(self, data: object) -> None:
        assert isinstance(data, CurveData)
        self.data = data
        self.redraw()

    def _add(self, x: np.ndarray, y: np.ndarray, label: str, color: str, *, dashed: bool = False,
             symbol: str | None = "o", names: list[str] | None = None) -> None:  # fmt: skip
        pen = pg.mkPen(
            color, width=1.6, style=Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine
        )
        self.plot.plot(
            x,
            y,
            pen=pen,
            symbol=symbol,
            symbolSize=5,
            symbolBrush=color,
            symbolPen=None,
            name=label,
        )
        for i, (xi, yi) in enumerate(zip(x, y, strict=True)):
            tag = names[i] if names else f"{xi:.1f} anos"
            self._points.append(
                (
                    float(xi),
                    float(yi),
                    f"<span style='color:{color}'>{label}</span>: {tag} → <b>{plotkit.readout_number(float(yi))}%</b>",
                )
            )

    def redraw(self) -> None:
        if self.data is None:
            return
        self.plot.clear()
        self.legend.clear()
        self._points = []
        d = self.data
        notes = []
        if d.di is not None:
            x = np.array(d.di.years)
            when = f"{d.di.timestamp.astimezone():%d/%m %H:%M}" if d.di.timestamp else "hoje"
            self._add(
                x,
                np.array(d.di.rates),
                f"DI futuro ({when})",
                COLORS["di"],
                names=list(d.di.contracts),
            )
            self._add(x, np.array(d.di.previous), "DI futuro, ajuste anterior", COLORS["di_prev"],
                      dashed=True, symbol=None, names=list(d.di.contracts))  # fmt: skip
            notes.append(f"DI1: {len(x)} vencimentos com posição em aberto, B3 (atraso ~15 min)")
        else:
            notes.append(f"curva DI1 indisponível ({d.di_error})")
        past_i = 0
        for label, df in d.tesouro.items():
            if df.empty:
                continue
            is_past = "atrás" in label
            is_real = "IPCA+" in label
            if (is_past and not self.past_btn.isChecked()) or (
                is_real and not self.real_btn.isChecked()
            ):
                continue
            if is_past:
                color = PAST_COLORS[past_i % len(PAST_COLORS)]
                past_i += 1
            else:
                color = COLORS["real" if is_real else "pre"]
            self._add(df["years"].to_numpy(), df["rate"].to_numpy(), label, color, dashed=is_past)
        if d.tesouro:
            notes.append(
                "Tesouro Direto: taxas de compra dos títulos (base local; atualize em Dados)"
            )
        else:
            notes.append("sem dados do Tesouro na base: use 'Atualizar dados' na sessão Status")
        notes.append("passe o mouse sobre os pontos para ver contrato e taxa")
        self.footer.setText(" · ".join(notes))
        self.plot.enableAutoRange()

    def _moved(self, evt: tuple[QPointF]) -> None:
        pos = evt[0]
        if not self._points or not self.plot.sceneBoundingRect().contains(pos):
            return
        vb = self.plot.getPlotItem().getViewBox()
        pt = vb.mapSceneToView(pos)
        (x0, x1), (y0, y1) = vb.viewRange()
        sx, sy = (x1 - x0) or 1, (y1 - y0) or 1
        best = min(
            self._points, key=lambda p: ((p[0] - pt.x()) / sx) ** 2 + ((p[1] - pt.y()) / sy) ** 2
        )
        self.readout.setText(f"prazo {plotkit.readout_number(best[0])} anos · {best[2]}")
