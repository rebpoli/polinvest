"""Sessão Carteiras: criar, editar e guardar carteiras.

Três colunas:

* à esquerda, a lista das carteiras salvas (nova, duplicar, excluir);
* no centro, o mosaico de ativos (área = volume negociado ou patrimônio; cor = retorno em 12
  meses), com filtros por tipo e busca; clicar num quadro põe ou tira o ativo da carteira;
* à direita, a composição: nome, pesos (com busca para qualquer ativo da base, inclusive fundos
  fora do mosaico), divisão por classe, anotações e o botão para simular.

Tudo é salvo sozinho, logo depois de cada mudança (``carteiras.json`` na pasta de dados).
"""

from __future__ import annotations

import math
import unicodedata
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from polinvest import fmt
from polinvest.data.store import DataStore
from polinvest.gui import icons, theme, workers
from polinvest.gui.asset_picker import AssetPicker
from polinvest.gui.overview import heat_color, squarify
from polinvest.market.catalog import KIND_TIPS, KINDS, CatalogItem, build_catalog
from polinvest.market.portfolios import Holding, PortfolioLibrary, SavedPortfolio
from polinvest.market.universe import Asset

COLOR_SCALE = 0.30  # retorno em 12 meses que satura a cor
SAVE_DELAY_MS = 600
GROUP_COLORS = {
    "Caixa": "#8b949e",
    "Renda fixa": "#58a6ff",
    "Ações Brasil": "#3fb950",
    "Ações exterior": "#a371f7",
    "Imobiliário": "#d29922",
    "Alternativos": "#f0883e",
    "Fundos": "#39c5cf",
    "Outros": "#6e7681",
}


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return t.lower()


def _short(item: CatalogItem) -> str:
    a = item.asset
    if item.kind in ("ETFs", "Ações", "FIIs") or (item.kind == "Exterior" and len(a.key) <= 6):
        return a.key
    return a.label


# --- mosaico ---------------------------------------------------------------------------------
class AssetMosaic(QWidget):
    """Mapa de ativos agrupado por tipo; clique põe/tira da carteira."""

    toggled = Signal(object)  # CatalogItem

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.items: list[CatalogItem] = []
        self.kinds: set[str] = set(KINDS)
        self.query = ""
        self.selected: set[str] = set()
        self._cells: list[tuple[CatalogItem, QRectF]] = []
        self._titles: list[tuple[str, QRectF]] = []
        self._hover: str | None = None
        self.setMouseTracking(True)
        self.setMinimumSize(QSize(360, 300))

    # dados ----------------------------------------------------------------------------------
    def set_items(self, items: list[CatalogItem]) -> None:
        self.items = list(items)
        self._layout_cells()

    def set_filter(self, kinds: set[str], query: str) -> None:
        self.kinds, self.query = set(kinds), _norm(query.strip())
        self._layout_cells()

    def set_selected(self, keys: set[str]) -> None:
        self.selected = set(keys)
        self.update()

    def visible_items(self) -> list[CatalogItem]:
        words = self.query.split()
        out = []
        for it in self.items:
            if it.kind not in self.kinds:
                continue
            if words:
                hay = _norm(f"{it.key} {it.asset.label} {it.asset.note} {it.asset.group}")
                if not all(w in hay for w in words):
                    continue
            out.append(it)
        return out

    # geometria ------------------------------------------------------------------------------
    def resizeEvent(self, event: QResizeEvent) -> None:
        self._layout_cells()

    def _layout_cells(self) -> None:
        """Cada tipo ganha área ∝ √(nº de itens); dentro dele, área ∝ √tamanho (o maior não
        engole os outros)."""
        self._cells, self._titles = [], []
        vis = self.visible_items()
        groups = [(k, [i for i in vis if i.kind == k]) for k in KINDS]
        groups = [(k, g) for k, g in groups if g]
        if groups and self.width() > 10 and self.height() > 10:
            shares = [math.sqrt(len(g)) for _k, g in groups]
            blocks = squarify(shares, QRectF(self.rect()))
            for (kind, group), block in zip(groups, blocks, strict=True):
                title = QRectF(block.x(), block.y(), block.width(), 18)
                body = block.adjusted(0, 18, 0, 0)
                self._titles.append((f"{kind} ({len(group)})", title))
                group = sorted(group, key=lambda i: -i.size)
                lo = min((i.size for i in group if i.size > 0), default=1.0)
                weights = [math.sqrt(max(i.size, lo)) for i in group]
                for it, r in zip(group, squarify(weights, body), strict=True):
                    self._cells.append((it, r))
        self.update()

    def item_at(self, x: float, y: float) -> CatalogItem | None:
        for it, r in self._cells:
            if r.contains(x, y):
                return it
        return None

    # desenho ----------------------------------------------------------------------------------
    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self._cells:
            p.setPen(QColor(theme.MUTED))
            msg = "Nenhum ativo neste filtro." if self.items else "Carregando os ativos da base…"
            p.drawText(QRectF(self.rect()), int(Qt.AlignmentFlag.AlignCenter), msg)
            p.end()
            return
        small = QFont(self.font())
        small.setPointSizeF(7.5)
        bold = QFont(self.font())
        bold.setBold(True)
        for text, r in self._titles:
            p.fillRect(r, QColor("#1d2126"))
            p.setPen(QColor("#c9d1d9"))
            p.setFont(bold)
            p.drawText(r.adjusted(6, 0, -4, 0), int(Qt.AlignmentFlag.AlignVCenter), text)
        accent = QColor(theme.ACCENT)
        for it, r in self._cells:
            cell = r.adjusted(1, 1, -1, -1)
            p.fillRect(cell, heat_color(it.ret_12m, COLOR_SCALE))
            on = it.key in self.selected
            if on or it.key == self._hover:
                p.setPen(QPen(accent if on else QColor("#c9d1d9"), 3 if on else 1.5))
                p.drawRect(cell.adjusted(1, 1, -1, -1))
            if cell.width() < 26 or cell.height() < 14:
                continue
            big = cell.width() > 70 and cell.height() > 34
            f = QFont(bold if big else small)
            if big:
                f.setPointSizeF(9.5)
            p.setFont(f)
            p.setPen(QColor("#ffffff" if on else "#e6e6e6"))
            name = p.fontMetrics().elidedText(
                ("✓ " if on else "") + _short(it),
                Qt.TextElideMode.ElideRight,
                int(cell.width() - 6),
            )
            lines = name
            if cell.height() > 30 and it.ret_12m is not None:
                lines += "\n" + fmt.signed_pct(it.ret_12m * 100, 1)
            p.drawText(cell, int(Qt.AlignmentFlag.AlignCenter), lines)
        p.end()

    # mouse ----------------------------------------------------------------------------------
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        it = self.item_at(event.position().x(), event.position().y())
        key = it.key if it else None
        if key != self._hover:
            self._hover = key
            self.update()
        if it is None:
            self.setToolTip("")
            return
        ret = "—" if it.ret_12m is None else fmt.signed_pct(it.ret_12m * 100, 1)
        action = "tirar da carteira" if it.key in self.selected else "pôr na carteira"
        extra = f"<br>{it.detail}" if it.detail else ""
        note = f"<br><i>{it.asset.note}</i>" if it.asset.note else ""
        self.setToolTip(
            f"<b>{it.asset.label}</b><br>{it.kind} · {it.asset.group}<br>12 meses: {ret}"
            f"{extra}{note}<br><br>clique: {action}"
        )

    def leaveEvent(self, event: QEvent) -> None:
        self._hover = None
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        it = self.item_at(event.position().x(), event.position().y())
        if it is not None:
            self.toggled.emit(it)


class GroupBar(QWidget):
    """Barra empilhada com a divisão da carteira por classe."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.parts: list[tuple[str, float]] = []
        self.setFixedHeight(16)

    def set_parts(self, parts: dict[str, float]) -> None:
        total = sum(v for v in parts.values() if v > 0)
        self.parts = [(k, v / total) for k, v in parts.items() if v > 0] if total > 0 else []
        self.setToolTip(
            "<br>".join(f"{k}: {fmt.num(v * 100, 1)}%" for k, v in self.parts) or "carteira vazia"
        )
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        r = QRectF(self.rect())
        p.fillRect(r, QColor("#22272e"))
        x = 0.0
        for k, v in self.parts:
            w = r.width() * v
            p.fillRect(QRectF(x, 0, w, r.height()), QColor(GROUP_COLORS.get(k, "#6e7681")))
            x += w
        p.end()


# --- sessão --------------------------------------------------------------------------------
CatalogLoader = Callable[[bool], list[CatalogItem]]


def catalog_from_base(db_path: Path | None) -> CatalogLoader:
    def load(yahoo: bool) -> list[CatalogItem]:
        with DataStore(db_path, wait_seconds=5) as store:
            return build_catalog(store, enable_yahoo=yahoo)

    return load


class PortfoliosPage(QWidget):
    """Sessão Carteiras. Sinal ``simulate(pesos, nome)`` leva a carteira para o Simulador."""

    simulate = Signal(dict, str)
    library_changed = Signal()

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        library: PortfolioLibrary | None = None,
        catalog: CatalogLoader | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self.library = library or PortfolioLibrary(PortfolioLibrary.default_path())
        self._catalog_fn = catalog or catalog_from_base(db_path)
        self._yahoo = False
        self._loaded_for: bool | None = None
        self._catalog: dict[str, CatalogItem] = {}
        self.current: SavedPortfolio | None = None
        self._loading = False  # preenchendo o editor: mudanças não contam como edição
        self._auto_equal = True  # pesos iguais automáticos até o usuário mexer num peso

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 8)
        head = QHBoxLayout()
        title = QLabel("Carteiras")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        sub = QLabel(
            "monte e guarde suas carteiras; clique nos ativos do mosaico para pôr ou tirar"
        )
        sub.setObjectName("muted")
        head.addWidget(sub, 1)
        outer.addLayout(head)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.addWidget(self._build_list())
        split.addWidget(self._build_mosaic())
        split.addWidget(self._build_editor())
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 0)
        split.setSizes([230, 800, 420])
        outer.addWidget(split, 1)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DELAY_MS)
        self._save_timer.timeout.connect(self.save_now)

        self._fill_list()
        if self.library.error:
            self.saved_label.setText(f"⚠ {self.library.error}")
        if self.library.items:
            self.select(self.library.items[0].id)
        else:
            self._show_portfolio(None)

    # construção -------------------------------------------------------------------------------
    def _build_list(self) -> QWidget:
        box = QFrame()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 6, 0)
        label = QLabel("Minhas carteiras")
        label.setStyleSheet("font-weight: 600;")
        lay.addWidget(label)
        self.list = QListWidget()
        self.list.setObjectName("portfolioList")
        self.list.setMinimumWidth(190)
        self.list.currentItemChanged.connect(self._list_changed)
        lay.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.new_btn = icons.button("Nova", "plus", "Nova carteira", "Começa uma carteira vazia.")
        self.new_btn.clicked.connect(lambda: self.new_portfolio())
        self.dup_btn = icons.button(
            "Duplicar", "copy", "Duplicar", "Cópia da carteira atual, para testar variações."
        )
        self.dup_btn.clicked.connect(self.duplicate)
        self.del_btn = icons.button("", "clear", "Excluir", "Apaga a carteira selecionada.")
        self.del_btn.clicked.connect(lambda: self.delete_current())
        row.addWidget(self.new_btn)
        row.addWidget(self.dup_btn)
        row.addWidget(self.del_btn)
        lay.addLayout(row)
        path = self.library.path
        where = QLabel(f"salvas em {path}" if path else "não salvas (modo de teste)")
        where.setObjectName("muted")
        where.setWordWrap(True)
        where.setToolTip(
            "Arquivo JSON legível: dá para copiar como backup ou levar para outro computador."
        )
        lay.addWidget(where)
        return box

    def _build_mosaic(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(6, 0, 6, 0)
        lay.setSpacing(6)
        chips = QHBoxLayout()
        chips.setSpacing(4)
        self.all_chip = QPushButton("Todos")
        self.all_chip.setCheckable(True)
        self.all_chip.setChecked(True)
        self.all_chip.setObjectName("toggleButton")
        self.all_chip.clicked.connect(self._all_clicked)
        chips.addWidget(self.all_chip)
        self.chips: dict[str, QPushButton] = {}
        for kind in KINDS:
            b = QPushButton(kind)
            b.setCheckable(True)
            b.setObjectName("toggleButton")
            b.setToolTip(icons.tip(kind, KIND_TIPS[kind], "Clique em vários para combinar."))
            b.clicked.connect(self._chip_clicked)
            self.chips[kind] = b
            chips.addWidget(b)
        chips.addStretch(1)
        lay.addLayout(chips)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filtrar o mosaico: código, nome, classe…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(lambda _t: self._apply_filter())
        lay.addWidget(self.filter_edit)
        self.mosaic = AssetMosaic()
        self.mosaic.toggled.connect(self.toggle_item)
        lay.addWidget(self.mosaic, 1)
        self.mosaic_note = QLabel(
            "Área: volume negociado (B3) ou patrimônio (fundos); índices com área igual. "
            "Cor: retorno em 12 meses (ações e FIIs só pelo preço). Fundos: os 200 maiores; "
            "qualquer outro entra pela busca da composição."
        )
        self.mosaic_note.setObjectName("muted")
        self.mosaic_note.setWordWrap(True)
        lay.addWidget(self.mosaic_note)
        return box

    def _build_editor(self) -> QWidget:
        box = QWidget()
        box.setMinimumWidth(380)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(6, 0, 0, 0)
        lay.setSpacing(6)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Nome da carteira")
        self.name_edit.setStyleSheet("font-size: 13pt; font-weight: 600;")
        self.name_edit.textEdited.connect(lambda _t: self._edited())
        lay.addWidget(self.name_edit)
        self.picker = AssetPicker(search=self._search, enable_yahoo=False)
        self.picker.changed.connect(self._picker_changed)
        lay.addWidget(self.picker, 1)
        self.group_bar = GroupBar()
        lay.addWidget(self.group_bar)
        self.group_label = QLabel("")
        self.group_label.setObjectName("muted")
        self.group_label.setWordWrap(True)
        self.group_label.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.group_label)
        notes_label = QLabel("Anotações")
        notes_label.setObjectName("muted")
        lay.addWidget(notes_label)
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("Por que esta carteira? Premissas, quando rebalancear…")
        self.notes.setFixedHeight(70)
        self.notes.textChanged.connect(self._edited)
        lay.addWidget(self.notes)
        bottom = QHBoxLayout()
        self.saved_label = QLabel("")
        self.saved_label.setObjectName("muted")
        bottom.addWidget(self.saved_label, 1)
        self.sim_btn = icons.button(
            "Simular",
            "chart",
            "Simular esta carteira",
            "Abre o Simulador com esta carteira (história real, aportes, crises).",
        )
        self.sim_btn.clicked.connect(self._simulate)
        bottom.addWidget(self.sim_btn)
        lay.addLayout(bottom)
        return box

    # catálogo -----------------------------------------------------------------------------------
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._ensure_catalog()

    def set_enable_yahoo(self, on: bool) -> None:
        self._yahoo = on
        self.picker._enable_yahoo = on
        self.chips["Exterior"].setVisible(on)
        if self._loaded_for is not None and self._loaded_for != on:
            self._loaded_for = None
            if self.isVisible():
                self._ensure_catalog()

    def _ensure_catalog(self) -> None:
        if self._loaded_for == self._yahoo:
            return
        self._loaded_for = self._yahoo
        loader, yahoo = self._catalog_fn, self._yahoo
        job = workers.Job(lambda _p: loader(yahoo), "carteiras: montando o mosaico", owner=self)
        job.signals.done.connect(self._catalog_loaded)
        job.signals.failed.connect(self._catalog_failed)
        workers.start(job)

    def _catalog_loaded(self, items: object) -> None:
        if not isinstance(items, list):
            return
        self._catalog = {i.key: i for i in items}
        self.mosaic.set_items(items)
        self._apply_filter()
        self._sync_selection()

    def _catalog_failed(self, message: str) -> None:
        self._loaded_for = None
        self.mosaic_note.setText(f"Não foi possível montar o mosaico: {message}")

    def _search(self, text: str) -> list[Asset]:
        from polinvest.market.universe import search_assets

        try:
            with DataStore(self._db_path, wait_seconds=0) as store:
                return search_assets(text, store, enable_yahoo=self._yahoo)
        except Exception:  # base ocupada: busca só no catálogo
            q = _norm(text)
            return [i.asset for i in self._catalog.values() if q in _norm(i.asset.label)][:50]

    # filtros ------------------------------------------------------------------------------------
    def _all_clicked(self) -> None:
        for b in self.chips.values():
            b.setChecked(False)
        self.all_chip.setChecked(True)
        self._apply_filter()

    def _chip_clicked(self) -> None:
        any_on = any(b.isChecked() for b in self.chips.values())
        self.all_chip.setChecked(not any_on)
        self._apply_filter()

    def set_kinds(self, kinds: set[str]) -> None:
        for k, b in self.chips.items():
            b.setChecked(k in kinds)
        self.all_chip.setChecked(not kinds)
        self._apply_filter()

    def _apply_filter(self) -> None:
        on = {k for k, b in self.chips.items() if b.isChecked()}
        self.mosaic.set_filter(on or set(KINDS), self.filter_edit.text())

    # lista ----------------------------------------------------------------------------------
    def _fill_list(self) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for p in self.library.items:
            it = QListWidgetItem(self._list_text(p))
            it.setData(Qt.ItemDataRole.UserRole, p.id)
            it.setToolTip(self._list_tip(p))
            self.list.addItem(it)
            if self.current is not None and p.id == self.current.id:
                self.list.setCurrentItem(it)
        self.list.blockSignals(False)
        has = self.current is not None
        self.dup_btn.setEnabled(has)
        self.del_btn.setEnabled(has)

    @staticmethod
    def _list_text(p: SavedPortfolio) -> str:
        n = len(p.holdings)
        return f"{p.name}\n{n} ativo{'s' if n != 1 else ''}"

    @staticmethod
    def _list_tip(p: SavedPortfolio) -> str:
        rows = "<br>".join(
            f"{fmt.num(h.weight * 100, 1)}% {h.label or h.key}" for h in p.holdings[:12]
        )
        more = "<br>…" if len(p.holdings) > 12 else ""
        return (
            f"<b>{p.name}</b><br>{rows}{more}<br><i>alterada em {p.updated.replace('T', ' ')}</i>"
        )

    def _list_changed(self, item: QListWidgetItem | None, _prev: object) -> None:
        if item is None:
            return
        self.select(str(item.data(Qt.ItemDataRole.UserRole)))

    def select(self, pid: str) -> None:
        self.save_now()  # nada pendente se perde ao trocar
        self._show_portfolio(self.library.get(pid))
        self._fill_list()

    def new_portfolio(
        self, name: str = "", weights: dict[str, float] | None = None
    ) -> SavedPortfolio:
        self.save_now()
        p = SavedPortfolio(self.library.unique_name(name or "Nova carteira"))
        self.library.put(p)
        self._show_portfolio(p)
        if weights:
            self.picker.set_weights(weights)
            self._auto_equal = False
            self.save_now()
        self._fill_list()
        self.library_changed.emit()
        self.name_edit.setFocus()
        self.name_edit.selectAll()
        return p

    def duplicate(self) -> None:
        if self.current is None:
            return
        self.save_now()
        copy = self.current.copy(self.library.unique_name(f"{self.current.name} (cópia)"))
        self.library.put(copy)
        self._show_portfolio(copy)
        self._fill_list()
        self.library_changed.emit()

    def delete_current(self, *, confirm: bool = True) -> None:
        if self.current is None:
            return
        if confirm:
            answer = QMessageBox.question(
                self,
                "Excluir carteira",
                f"Excluir a carteira “{self.current.name}”? Não dá para desfazer.",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._save_timer.stop()
        self.library.remove(self.current.id)
        nxt = self.library.items[0] if self.library.items else None
        self._show_portfolio(nxt)
        self._fill_list()
        self.library_changed.emit()

    # editor ---------------------------------------------------------------------------------
    def _show_portfolio(self, p: SavedPortfolio | None) -> None:
        self.current = p
        self._loading = True
        try:
            self.name_edit.setText(p.name if p else "")
            self.notes.setPlainText(p.notes if p else "")
            assets = (
                [Asset(h.key, h.label or h.key, h.group or "Outros", "BRL") for h in p.holdings]
                if p
                else []
            )
            self.picker.set_weights(p.weights() if p else {}, assets)
            weights = list(p.weights().values()) if p else []
            self._auto_equal = (
                not weights or max(weights) - min(weights) < 0.0015
            )  # iguais (até o arredondamento)
        finally:
            self._loading = False
        enabled = p is not None
        for w in (self.name_edit, self.picker, self.notes, self.sim_btn, self.mosaic):
            w.setEnabled(enabled)
        self.saved_label.setText(
            "" if p else "Crie uma carteira em “Nova” (ou pelo Otimizador) para começar."
        )
        self._sync_selection()
        self._update_groups()

    def toggle_item(self, item: CatalogItem) -> None:
        """Clique no mosaico: tira se já está, senão põe (pesos iguais enquanto automáticos)."""
        if self.current is None:
            self.new_portfolio()
        self._loading = True  # mudança feita por aqui não desliga os pesos automáticos
        try:
            if item.key in self.picker.weights():
                self.picker.remove_asset(item.key)
            else:
                self.picker.add_asset(item.asset, 0.0)
            if self._auto_equal and self.picker.weights():
                self.picker.equalize()
        finally:
            self._loading = False
        self._edited()

    def _picker_changed(self) -> None:
        if self._loading:
            return
        self._auto_equal = False  # mexeu num peso: daqui em diante os pesos são do usuário
        self._edited()

    def _edited(self) -> None:
        self._sync_selection()
        self._update_groups()
        if self._loading or self.current is None:
            return
        self.saved_label.setText("alterada…")
        self._save_timer.start()

    def save_now(self) -> None:
        self._save_timer.stop()
        p = self.current
        if p is None or self._loading:
            return
        labels = {a.key: a for a in self.picker.assets()}
        new_holdings = [
            Holding(
                k, w, labels[k].label if k in labels else k, labels[k].group if k in labels else ""
            )
            for k, w in self.picker.weights().items()
        ]
        name = self.name_edit.text().strip() or p.name
        notes = self.notes.toPlainText()
        changed = (
            name != p.name
            or notes != p.notes
            or [(h.key, round(h.weight, 6)) for h in new_holdings]
            != [(h.key, round(h.weight, 6)) for h in p.holdings]
        )
        if not changed:
            return
        p.name, p.notes, p.holdings = name, notes, new_holdings
        try:
            self.library.put(p)
        except OSError as exc:
            self.saved_label.setText(f"⚠ não salvou: {exc}")
            return
        self.saved_label.setText(f"salva às {datetime.now():%H:%M:%S}")
        self._fill_list()
        self.library_changed.emit()

    def _sync_selection(self) -> None:
        self.mosaic.set_selected(set(self.picker.weights()))

    def _update_groups(self) -> None:
        groups: dict[str, float] = {}
        for a in self.picker.assets():
            w = self.picker.weights().get(a.key, 0.0)
            groups[a.group or "Outros"] = groups.get(a.group or "Outros", 0.0) + w
        self.group_bar.set_parts(groups)
        total = sum(groups.values())
        if total <= 0:
            self.group_label.setText("Divisão por classe aparece aqui.")
            return
        parts = [
            f"<span style='color:{GROUP_COLORS.get(k, '#6e7681')}'>■</span> {k} "
            f"{fmt.num(v / total * 100, 0)}%"
            for k, v in sorted(groups.items(), key=lambda kv: -kv[1])
        ]
        self.group_label.setText(" &nbsp; ".join(parts))

    def _simulate(self) -> None:
        self.save_now()
        p = self.current
        if p is None or not p.holdings:
            self.saved_label.setText("Ponha ao menos um ativo para simular.")
            return
        self.simulate.emit(p.weights(), p.name)

    # para outras telas ------------------------------------------------------------------------
    def add_approved(self, weights: dict[str, float], name: str, notes: str = "") -> SavedPortfolio:
        """Guarda sem trocar a carteira em edição (aprovação no Otimizador)."""
        from polinvest.market.universe import asset_for

        holdings = []
        for k, w in weights.items():
            item = self._catalog.get(k)
            a = item.asset if item is not None else asset_for(k)
            holdings.append(Holding(k, float(w), a.label, a.group))
        p = SavedPortfolio(self.library.unique_name(name), holdings, notes)
        try:
            self.library.put(p)
        except OSError as exc:
            self.saved_label.setText(f"⚠ não salvou: {exc}")
            return p
        if self.current is None:
            self._show_portfolio(p)
        self._fill_list()
        self.library_changed.emit()
        return p

    def save_from(self, weights: dict[str, float], name: str) -> SavedPortfolio:
        """Guarda uma carteira vinda de fora (ex.: Otimizador) e a mostra."""
        return self.new_portfolio(name, weights)
