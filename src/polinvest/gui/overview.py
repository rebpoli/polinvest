"""Sessão Overview: visão geral do mercado hoje.

Quadros dos principais índices, tabela de retornos por horizonte (dia, semana, mês, ano, 12
meses, 3 e 5 anos) colorida como mapa de calor, e o mapa das ações mais negociadas da B3
(área = volume, cor = retorno no horizonte escolhido). Tudo da base local; o pregão de hoje
vem da B3 ao vivo (provisório).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from polinvest import fmt
from polinvest.data.store import DataStore
from polinvest.gui import icons, theme, workers
from polinvest.gui.sparkline import Sparkline
from polinvest.market.overview import (
    HORIZONS,
    MAP_HORIZONS,
    MapCell,
    OverviewData,
    Row,
    build_overview,
)


def heat_color(r: float | None, scale: float) -> QColor:
    """Verde/vermelho com intensidade proporcional ao retorno (saturando em ``scale``)."""
    if r is None or not math.isfinite(r) or abs(r) < 5e-5:  # aparece como 0,00%: neutro
        return QColor("#22272e")
    t = max(-1.0, min(1.0, r / scale))
    base = QColor(theme.UP if t >= 0 else theme.DOWN)
    bg = QColor("#1c2128")
    a = 0.15 + 0.85 * abs(t)
    return QColor(
        int(bg.red() + (base.red() - bg.red()) * a),
        int(bg.green() + (base.green() - bg.green()) * a),
        int(bg.blue() + (base.blue() - bg.blue()) * a),
    )


# escala de cor (retorno que satura) por horizonte
SCALES = {"Dia": 0.03, "Semana": 0.06, "Mês": 0.10, "No ano": 0.25, "12 meses": 0.30,
          "3 anos a.a.": 0.20, "5 anos a.a.": 0.20}  # fmt: skip


def pct(r: float | None) -> str:
    return "—" if r is None else fmt.signed_pct(r * 100, 2)


class Tile(QFrame):
    clicked = Signal(str)

    def __init__(self, row: Row, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = row.key
        self.setObjectName("tile")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        day = row.returns.get("Dia")
        border = theme.UP if (day or 0) >= 0 else theme.DOWN
        self.setStyleSheet(
            f"QFrame#tile {{ background: #1b1f24; border: 1px solid #2b3036; border-left: 3px solid {border}; border-radius: 6px; }}"
        )
        self.setToolTip(icons.tip(row.label, "Clique para abrir no gráfico."))
        lay = QGridLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        name = QLabel(row.label)
        name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        value = QLabel(fmt.num(row.last, 0 if row.last >= 10_000 else 2))
        value.setStyleSheet("font-size: 13pt; font-weight: 600;")
        change = QLabel(pct(day))
        change.setStyleSheet(f"color: {border}; font-weight: 600;")
        when = QLabel(f"{row.last_date:%d/%m}" + (" · ao vivo" if row.live else ""))
        when.setObjectName("muted")
        ytd = QLabel(f"ano {pct(row.returns.get('No ano'))}")
        ytd.setObjectName("muted")
        spark = Sparkline()
        spark.set_values([float(v) for v in row.spark.to_numpy()], border)  # cor do dia
        lay.addWidget(name, 0, 0, 1, 2)
        lay.addWidget(value, 1, 0)
        lay.addWidget(change, 1, 1, Qt.AlignmentFlag.AlignRight)
        lay.addWidget(spark, 2, 0, 1, 2)
        lay.addWidget(when, 3, 0)
        lay.addWidget(ytd, 3, 1, Qt.AlignmentFlag.AlignRight)
        self.setMinimumWidth(180)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.clicked.emit(self.key)
        super().mousePressEvent(event)


def squarify(weights: list[float], rect: QRectF) -> list[QRectF]:
    """Treemap 'squarified' (Bruls et al.): retângulos com proporção próxima de quadrados."""
    total = sum(weights)
    if total <= 0 or not weights:
        return [QRectF() for _ in weights]
    scale = rect.width() * rect.height() / total
    areas = [w * scale for w in weights]
    out: list[QRectF] = []
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    i = 0
    while i < len(areas):
        side = min(w, h)
        row = [areas[i]]
        i += 1

        def worst(r: list[float], side: float = side) -> float:
            s = sum(r)
            return max(max(side * side * a / (s * s), (s * s) / (side * side * a)) for a in r)

        while i < len(areas) and worst([*row, areas[i]]) <= worst(row):
            row.append(areas[i])
            i += 1
        s = sum(row)
        if w >= h:  # coluna à esquerda
            col_w = s / h if h else 0
            yy = y
            for a in row:
                hh = a / col_w if col_w else 0
                out.append(QRectF(x, yy, col_w, hh))
                yy += hh
            x, w = x + col_w, w - col_w
        else:  # linha em cima
            row_h = s / w if w else 0
            xx = x
            for a in row:
                ww = a / row_h if row_h else 0
                out.append(QRectF(xx, y, ww, row_h))
                xx += ww
            y, h = y + row_h, h - row_h
    return out


class StockMap(QWidget):
    """Mapa das ações: área = volume médio, cor = retorno no horizonte."""

    clicked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.cells: list[MapCell] = []
        self.horizon = "Dia"
        self._rects: list[QRectF] = []
        self.setMinimumHeight(300)
        self.setMouseTracking(True)

    def set_cells(self, cells: list[MapCell]) -> None:
        self.cells = sorted(cells, key=lambda c: -c.weight)
        self.update()

    def set_horizon(self, name: str) -> None:
        self.horizon = name
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._rects = squarify([c.weight for c in self.cells], QRectF(self.rect()))
        scale = SCALES.get(self.horizon, 0.1)
        for cell, r in zip(self.cells, self._rects, strict=True):
            ret = cell.returns.get(self.horizon)
            p.fillRect(r.adjusted(1, 1, -1, -1), heat_color(ret, scale))
            p.setPen(QPen(QColor("#e6e6e6")))
            big = min(r.width(), r.height()) > 46
            f = QFont(self.font())
            f.setBold(True)
            f.setPointSizeF(10.5 if big else 8)
            p.setFont(f)
            text = cell.ticker + ("\n" + pct(ret) if r.height() > 30 else "")
            p.drawText(r, int(Qt.AlignmentFlag.AlignCenter), text)
        p.end()

    def cell_at(self, x: float, y: float) -> MapCell | None:
        for cell, r in zip(self.cells, self._rects, strict=False):
            if r.contains(x, y):
                return cell
        return None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        cell = self.cell_at(event.position().x(), event.position().y())
        if cell is None:
            self.setToolTip("")
            return
        lines = "<br>".join(f"{h}: {pct(cell.returns.get(h))}" for h in MAP_HORIZONS)
        vol = fmt.num(cell.weight / 1e6, 0)
        self.setToolTip(
            f"<b>{cell.ticker}</b> · {cell.name}<br>{lines}<br>volume médio: R$ {vol} mi/dia<br><i>clique: gráfico</i>"
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        cell = self.cell_at(event.position().x(), event.position().y())
        if cell is not None:
            self.clicked.emit(cell.ticker)


Builder = Callable[[], OverviewData]


def default_builder(db_path: Path | None, enable_yahoo: Callable[[], bool]) -> Builder:
    def build() -> OverviewData:
        from polinvest.quotes.service import fetch_b3_today

        with DataStore(db_path) as store:
            return build_overview(store, enable_yahoo=enable_yahoo(), live=fetch_b3_today)

    return build


class OverviewPage(QScrollArea):
    open_in_chart = Signal(str)

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        builder: Builder | None = None,
        enable_yahoo: Callable[[], bool] = lambda: False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._builder = builder or default_builder(db_path, enable_yahoo)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        self.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(18, 12, 18, 12)
        head = QHBoxLayout()
        title = QLabel("Mercado hoje")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        self.status = QLabel(" ")
        self.status.setObjectName("muted")
        head.addWidget(self.status, 1)
        self.refresh_btn = icons.button(
            "Atualizar",
            "refresh",
            "Atualizar a visão geral",
            "Recalcula com a base local e as cotações ao vivo da B3.",
        )
        self.refresh_btn.clicked.connect(self.refresh)
        head.addWidget(self.refresh_btn)
        lay.addLayout(head)

        self.tiles_box = QWidget()
        self.tiles = QGridLayout(self.tiles_box)
        self.tiles.setContentsMargins(0, 0, 0, 0)
        self.tiles.setSpacing(8)
        lay.addWidget(self.tiles_box)

        sub = QLabel("Retornos por horizonte")
        sub.setStyleSheet("font-weight: 600; font-size: 11pt; margin-top: 8px;")
        self.table = QTableWidget(0, len(HORIZONS) + 1)
        self.table.setHorizontalHeaderLabels(["Ativo", *[h for h, _d, _a in HORIZONS]])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(
            0, self.table.horizontalHeader().ResizeMode.Stretch
        )
        self.table.cellDoubleClicked.connect(self._table_double)

        map_head = QHBoxLayout()
        sub2 = QLabel("Mapa das ações mais negociadas da B3")
        sub2.setStyleSheet("font-weight: 600; font-size: 11pt; margin-top: 8px;")
        map_head.addWidget(sub2)
        map_head.addStretch(1)
        self.horizon_btns: dict[str, QPushButton] = {}
        for h in MAP_HORIZONS:
            b = QPushButton(h)
            b.setObjectName("periodButton")
            b.setCheckable(True)
            b.clicked.connect(lambda _c=False, name=h: self.set_horizon(name))
            map_head.addWidget(b)
            self.horizon_btns[h] = b
        lay.addLayout(map_head)
        self.map = StockMap()
        self.map.clicked.connect(self.open_in_chart.emit)
        lay.addWidget(self.map)
        note = QLabel("Área = volume médio diário (3 meses); cor = retorno no horizonte (preços ajustados por eventos). "
                      "Clique num quadro, linha ou ação para abrir no gráfico.")  # fmt: skip
        note.setObjectName("muted")
        note.setWordWrap(True)
        lay.addWidget(note)
        lay.addWidget(sub)  # retornos por horizonte: por último
        lay.addWidget(self.table)
        self.set_horizon("Dia")
        self.data: OverviewData | None = None
        self._loading = False

    def set_horizon(self, name: str) -> None:
        for h, b in self.horizon_btns.items():
            b.setChecked(h == name)
        self.map.set_horizon(name)

    def refresh(self) -> None:
        if self._loading:
            return
        self._loading = True
        self.refresh_btn.setEnabled(False)
        self.status.setText("Calculando com a base local e a B3 ao vivo…")
        builder = self._builder

        def task(_progress: Callable[[str], None]) -> OverviewData:
            return builder()

        job = workers.Job(task, "montando o Overview")
        job.signals.done.connect(self._done)
        job.signals.failed.connect(self._failed)
        workers.start(job)

    def _failed(self, message: str) -> None:
        self._loading = False
        self.refresh_btn.setEnabled(True)
        self.status.setText(f"Falha ao montar a visão geral: {message}")

    def _done(self, data: object) -> None:
        self._loading = False
        self.refresh_btn.setEnabled(True)
        assert isinstance(data, OverviewData)
        self.data = data
        while self.tiles.count():
            item = self.tiles.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        for i, row in enumerate(data.tiles):
            tile = Tile(row)
            tile.clicked.connect(self.open_in_chart.emit)
            self.tiles.addWidget(tile, i // 5, i % 5)
        self.table.setRowCount(len(data.table))
        for r, row in enumerate(data.table):
            name = QTableWidgetItem(row.label + (" ·" if row.live else ""))
            name.setData(Qt.ItemDataRole.UserRole, row.key)
            name.setToolTip(
                f"{row.key} · último {row.last_date:%d/%m/%Y}"
                + (" (hoje ao vivo)" if row.live else "")
            )
            self.table.setItem(r, 0, name)
            for c, (h, _d, _a) in enumerate(HORIZONS, start=1):
                ret = row.returns.get(h)
                cell = QTableWidgetItem(pct(ret))
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                cell.setBackground(heat_color(ret, SCALES[h]))
                self.table.setItem(r, c, cell)
        self.table.setFixedHeight(28 + 27 * len(data.table))
        self.map.set_cells(data.stock_map)
        live = sum(r.live for r in data.table)
        missing = f" · sem dados locais: {', '.join(data.missing)}" if data.missing else ""
        self.status.setText(f"{live} ativos com o pregão de hoje ao vivo (provisório){missing}")

    def _table_double(self, row: int, _col: int) -> None:
        item = self.table.item(row, 0)
        if item is not None:
            self.open_in_chart.emit(str(item.data(Qt.ItemDataRole.UserRole)))
