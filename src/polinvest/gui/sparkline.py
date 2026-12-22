from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from polinvest.gui import theme


class Sparkline(QWidget):
    """Mini-gráfico de linha, na cor dada (a do dia, no card) ou, sem cor, verde se o último
    valor ≥ o primeiro e vermelho caso contrário."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._values: tuple[float, ...] = ()
        self._color: str | None = None
        self.setMinimumSize(QSize(70, 22))

    def set_values(self, values: Sequence[float], color: str | None = None) -> None:
        self._values = tuple(values)
        self._color = color
        self.update()

    def values(self) -> tuple[float, ...]:
        return self._values

    def paintEvent(self, event: QPaintEvent) -> None:
        if len(self._values) < 2:
            return
        lo, hi = min(self._values), max(self._values)
        span = (hi - lo) or 1.0
        w, h, pad = self.width(), self.height(), 2.0
        n = len(self._values) - 1
        poly = QPolygonF(
            [
                QPointF(pad + i * (w - 2 * pad) / n, h - pad - (v - lo) / span * (h - 2 * pad))
                for i, v in enumerate(self._values)
            ]
        )
        color = self._color or (theme.UP if self._values[-1] >= self._values[0] else theme.DOWN)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(color), 1.4, Qt.PenStyle.SolidLine))
        p.drawPolyline(poly)
        p.end()
