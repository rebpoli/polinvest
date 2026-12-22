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

import contextlib
import math
import unicodedata
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QResizeEvent,
    QShortcut,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from polinvest import fmt
from polinvest.data.store import DataStore
from polinvest.gui import icons, theme, workers
from polinvest.gui.asset_picker import AssetPicker
from polinvest.gui.flow import FlowLayout
from polinvest.gui.overview import heat_color, squarify
from polinvest.market.catalog import KIND_TIPS, KINDS, CatalogItem, build_catalog
from polinvest.market.portfolios import Holding, PortfolioLibrary, SavedPortfolio, Universe
from polinvest.market.universe import DEFAULT_UNIVERSE, NOT_INVESTABLE, Asset
from polinvest.market.universe_rules import Resolved, describe_rule, fmt_period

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
        self.allowed: set[str] | None = None  # só estas chaves (ex.: o universo); None = todas
        self._cells: list[tuple[CatalogItem, QRectF]] = []
        self._titles: list[tuple[str, QRectF]] = []
        self._hover: str | None = None
        self.setMouseTracking(True)
        self.setMinimumSize(QSize(260, 300))

    # dados ----------------------------------------------------------------------------------
    def set_items(self, items: list[CatalogItem]) -> None:
        self.items = list(items)
        self._layout_cells()

    def set_filter(self, kinds: set[str], query: str) -> None:
        self.kinds, self.query = set(kinds), _norm(query.strip())
        self._layout_cells()

    def set_allowed(self, keys: set[str] | None) -> None:
        self.allowed = None if keys is None else set(keys)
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
            if self.allowed is not None and it.key not in self.allowed:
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
            if not self.items:
                msg = "Carregando os ativos da base…"
            elif self.allowed is not None and not self.allowed:
                msg = "Universo vazio: desligue “Só o universo” e clique nos ativos para pôr."
            else:
                msg = "Nenhum ativo neste filtro."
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


RuleResolver = Callable[[dict[str, Any]], Resolved]


def resolver_from_base(db_path: Path | None) -> RuleResolver:
    def resolve(rule: dict[str, Any]) -> Resolved:
        from polinvest.market.universe_rules import resolve as resolve_rule

        with DataStore(db_path, wait_seconds=5) as store:
            return resolve_rule(rule, store)

    return resolve


class PortfoliosPage(QWidget):
    """Sessão Carteiras: universos (conjuntos de ativos de interesse) e as carteiras de cada um.

    Sinais: ``simulate(pesos, nome)`` → Simulador; ``optimize_universe(id)`` → Otimizador."""

    simulate = Signal(dict, str)
    optimize_universe = Signal(str)
    optimize_portfolio = Signal(str)  # id da carteira: Otimizador realoca os pesos dela
    library_changed = Signal()

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        library: PortfolioLibrary | None = None,
        catalog: CatalogLoader | None = None,
        resolver: RuleResolver | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self.library = library or PortfolioLibrary(PortfolioLibrary.default_path())
        self._catalog_fn = catalog or catalog_from_base(db_path)
        self._resolver = resolver or resolver_from_base(db_path)
        self._resolved: dict[str, Resolved] = {}  # universos por regra já lidos da base
        self._resolving: set[str] = set()
        self._yahoo = False
        self._loaded_for: bool | None = None
        self._catalog: dict[str, CatalogItem] = {}
        self.universe: Universe | None = None  # universo escolhido (None = "sem universo")
        self.current: SavedPortfolio | None = (
            None  # carteira em edição (None = editando o universo)
        )
        self._loading = False  # preenchendo o editor: mudanças não contam como edição
        self._auto_equal = True  # pesos iguais automáticos até o usuário mexer num peso
        self._ensure_default_universe()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 8)
        head = QHBoxLayout()
        title = QLabel("Carteiras")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        sub = QLabel(
            "1) defina universos de ativos · 2) monte carteiras com eles · 3–4) otimize no "
            "universo ou num subconjunto (Otimizador); as aprovadas voltam para cá"
        )
        sub.setObjectName("muted")
        head.addWidget(sub, 1)
        outer.addLayout(head)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.addWidget(self._build_lists())
        split.addWidget(self._build_mosaic())
        self.editors = QStackedWidget()
        self.editors.addWidget(self._build_universe_editor())
        self.editors.addWidget(self._build_editor())
        self.editors.setMinimumWidth(300)
        split.addWidget(self.editors)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 0)
        split.setSizes([240, 800, 420])
        outer.addWidget(split, 1)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DELAY_MS)
        self._save_timer.timeout.connect(self.save_now)

        first = self.library.universes[0] if self.library.universes else None
        self.select_universe(first.id if first else "")
        if self.library.error:
            self.saved_label.setText(f"⚠ {self.library.error}")
            self.u_status.setText(f"⚠ {self.library.error}")

    def _ensure_default_universe(self) -> None:
        """Primeira vez: um universo inicial com o universo padrão do sistema (só BRL)."""
        if self.library.universes or self.library.error:
            return
        u = Universe(
            "Universo padrão",
            [
                Holding(a.key, 0.0, a.label, a.group)
                for a in DEFAULT_UNIVERSE
                if a.currency == "BRL" and a.key not in NOT_INVESTABLE
            ],
            notes="Um ativo por classe (caixa, renda fixa, ações, imobiliário, exterior em R$, "
            "alternativos). Edite à vontade ou crie outros universos.",
        )
        self.library.universes.append(u)
        with contextlib.suppress(OSError):
            self.library.save()

    # construção -------------------------------------------------------------------------------
    def _build_lists(self) -> QWidget:
        box = QFrame()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 6, 0)
        label = QLabel("Universos")
        label.setStyleSheet("font-weight: 600;")
        lay.addWidget(label)
        self.u_list = QListWidget()
        self.u_list.setObjectName("universeList")
        self.u_list.setMinimumWidth(200)
        self.u_list.itemClicked.connect(
            lambda it: self.select_universe(str(it.data(Qt.ItemDataRole.UserRole)))
        )
        lay.addWidget(self.u_list, 2)
        row = QHBoxLayout()
        self.u_new_btn = icons.button("Novo", "plus", "Novo universo",
                                      "Um conjunto de ativos de interesse, vazio.")  # fmt: skip
        self.u_new_btn.clicked.connect(lambda: self.new_universe())
        self.u_dup_btn = icons.button("", "copy", "Duplicar universo",
                                      "Cópia do universo (sem as carteiras).")  # fmt: skip
        self.u_dup_btn.clicked.connect(self.duplicate_universe)
        self.u_del_btn = icons.button("", "clear", "Excluir universo",
                                      "Apaga o universo; as carteiras dele ficam em “Sem "
                                      "universo”.")  # fmt: skip
        self.u_del_btn.clicked.connect(lambda: self.delete_universe())
        for b in (self.u_new_btn, self.u_dup_btn, self.u_del_btn):
            row.addWidget(b)
        lay.addLayout(row)

        self.p_title = QLabel("Carteiras")
        self.p_title.setStyleSheet("font-weight: 600; padding-top: 8px;")
        lay.addWidget(self.p_title)
        self.list = QListWidget()
        self.list.setObjectName("portfolioList")
        self.list.itemClicked.connect(
            lambda it: self.select(str(it.data(Qt.ItemDataRole.UserRole)))
        )
        lay.addWidget(self.list, 3)
        row = QHBoxLayout()
        self.new_btn = icons.button("Nova", "plus", "Nova carteira",
                                    "Começa uma carteira vazia neste universo.")  # fmt: skip
        self.new_btn.clicked.connect(lambda: self.new_portfolio())
        self.dup_btn = icons.button(
            "Duplicar", "copy", "Duplicar", "Cópia da carteira atual, para testar variações."
        )
        self.dup_btn.clicked.connect(self.duplicate)
        self.del_btn = icons.button("", "clear", "Excluir", "Apaga a carteira selecionada.")
        self.del_btn.clicked.connect(lambda: self.delete_current())
        for b in (self.new_btn, self.dup_btn, self.del_btn):
            row.addWidget(b)
        lay.addLayout(row)
        path = self.library.path
        where = QLabel(f"salvos em {path}" if path else "não salvos (modo de teste)")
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
        self.mode_label = QLabel("")
        self.mode_label.setTextFormat(Qt.TextFormat.RichText)
        self.mode_label.setWordWrap(True)
        lay.addWidget(self.mode_label)
        chips_box = QWidget()
        chips = FlowLayout(chips_box, spacing=4)  # quebra em duas linhas quando falta largura
        chips.setContentsMargins(0, 0, 0, 0)
        self.only_universe = QPushButton("Só o universo")
        self.only_universe.setCheckable(True)
        self.only_universe.setChecked(True)
        self.only_universe.setObjectName("toggleButton")
        self.only_universe.setToolTip(icons.tip(
            "Só o universo",
            "Mostra no mosaico apenas os ativos do universo desta carteira. Desligado, aparece "
            "tudo; um ativo de fora que você puser na carteira entra também no universo.",
        ))  # fmt: skip
        self.only_universe.toggled.connect(lambda _c: self._apply_filter())
        chips.addWidget(self.only_universe)
        sep = QLabel("|")
        sep.setObjectName("muted")
        chips.addWidget(sep)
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
        lay.addWidget(chips_box)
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
            "qualquer outro entra pela busca."
        )
        self.mosaic_note.setObjectName("muted")
        self.mosaic_note.setWordWrap(True)
        lay.addWidget(self.mosaic_note)
        return box

    def _build_universe_editor(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(6, 0, 0, 0)
        lay.setSpacing(6)
        self.u_name = QLineEdit()
        self.u_name.setPlaceholderText("Nome do universo")
        self.u_name.setStyleSheet("font-size: 13pt; font-weight: 600;")
        self.u_name.editingFinished.connect(self._universe_renamed)
        lay.addWidget(self.u_name)
        self.u_hint = QLabel("Ativos de interesse: clique no mosaico para pôr ou tirar, ou busque.")
        self.u_hint.setObjectName("muted")
        self.u_hint.setWordWrap(True)
        self.u_hint.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.u_hint)
        self.u_search = QLineEdit()
        self.u_search.setPlaceholderText("Acrescentar: código, índice, fundo (nome ou CNPJ)…")
        self.u_search.setClearButtonEnabled(True)
        self.u_search.returnPressed.connect(self._universe_search)
        lay.addWidget(self.u_search)
        self.u_assets = QListWidget()
        self.u_assets.setToolTip("Selecione e tecle Delete (ou use Tirar) para remover.")
        lay.addWidget(self.u_assets, 1)
        QShortcut(QKeySequence.StandardKey.Delete, self.u_assets, self._remove_universe_asset)
        row = QHBoxLayout()
        self.u_count = QLabel("")
        self.u_count.setObjectName("muted")
        row.addWidget(self.u_count, 1)
        self.u_rm_btn = icons.button("Tirar", "clear", "Tirar do universo",
                                     "Remove o ativo selecionado.")  # fmt: skip
        self.u_rm_btn.clicked.connect(self._remove_universe_asset)
        row.addWidget(self.u_rm_btn)
        lay.addLayout(row)
        self.u_bar = GroupBar()
        lay.addWidget(self.u_bar)
        self.u_groups = QLabel("")
        self.u_groups.setObjectName("muted")
        self.u_groups.setWordWrap(True)
        self.u_groups.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.u_groups)
        self.u_subsets = QLabel("")
        self.u_subsets.setObjectName("muted")
        self.u_subsets.setWordWrap(True)
        self.u_subsets.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.u_subsets)
        notes_label = QLabel("Anotações")
        notes_label.setObjectName("muted")
        lay.addWidget(notes_label)
        self.u_notes = QPlainTextEdit()
        self.u_notes.setPlaceholderText("Critério do universo: o que entra, o que fica de fora…")
        self.u_notes.setFixedHeight(60)
        self.u_notes.textChanged.connect(self._universe_notes_changed)
        lay.addWidget(self.u_notes)
        bottom = QHBoxLayout()
        self.u_status = QLabel("")
        self.u_status.setObjectName("muted")
        bottom.addWidget(self.u_status, 1)
        self.u_new_pf = icons.button("Carteira", "plus", "Nova carteira deste universo",
                                     "Monte à mão uma carteira com estes ativos.")  # fmt: skip
        self.u_new_pf.clicked.connect(lambda: self.new_portfolio())
        bottom.addWidget(self.u_new_pf)
        self.u_opt_btn = icons.button("Otimizar", "grid", "Otimizar este universo",
                                      "Abre o Otimizador com este universo: ele acha o melhor "
                                      "subconjunto ou otimiza num subconjunto que você "
                                      "escolher.")  # fmt: skip
        self.u_opt_btn.clicked.connect(self._optimize_clicked)
        bottom.addWidget(self.u_opt_btn)
        lay.addLayout(bottom)
        return box

    def _build_editor(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(6, 0, 0, 0)
        lay.setSpacing(6)
        self.back_btn = QPushButton("← universo")
        self.back_btn.setToolTip("Volta a editar o universo desta carteira.")
        self.back_btn.clicked.connect(
            lambda: self.select_universe(self.universe.id if self.universe else "")
        )
        top = QHBoxLayout()
        top.addWidget(self.back_btn)
        top.addStretch(1)
        lay.addLayout(top)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Nome da carteira")
        self.name_edit.setStyleSheet("font-size: 13pt; font-weight: 600;")
        self.name_edit.textEdited.connect(lambda _t: self._edited())
        lay.addWidget(self.name_edit)
        self.picker = AssetPicker(search=self._search, enable_yahoo=False)
        self.picker.default_button.setVisible(False)  # o ponto de partida é o universo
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
        self.notes.setFixedHeight(90)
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
        self.opt_pf_btn = icons.button("Otimizar pesos", "grid", "Otimizar os pesos",
                                       "Abre o Otimizador com os ativos desta carteira: ele só "
                                       "realoca os pesos e compara com os atuais. A aprovada "
                                       "vira uma carteira nova; esta não muda.")  # fmt: skip
        self.opt_pf_btn.clicked.connect(self._optimize_portfolio_clicked)
        bottom.addWidget(self.opt_pf_btn)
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
        self._refresh_mosaic_items()

    def _refresh_mosaic_items(self) -> None:
        """Catálogo + ativos do universo/carteira que não estão nele (ex.: fundo pequeno)."""
        items = list(self._catalog.values())
        extra: dict[str, Holding] = {}
        if self.universe is not None:
            extra.update({h.key: h for h in self.universe.assets})
        if self.current is not None:
            extra.update({h.key: h for h in self.current.holdings})
        res = self._resolved.get(self.universe.id) if self.universe is not None else None
        sizes = {m.key: m.size for m in res.members} if res is not None else {}
        for key, h in extra.items():
            if key not in self._catalog:
                etf = res is not None and res.rule.get("tipo") == "etfs" and key in sizes
                kind = "Fundos" if key.startswith("FI:") else "ETFs" if etf else "Índices"
                asset = Asset(key, h.label or key, h.group or "Outros", "BRL")
                note = "fora do catálogo do mosaico"
                items.append(CatalogItem(asset, kind, sizes.get(key, 0.0), None, note))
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
        restrict = (
            self.current is not None
            and self.universe is not None
            and self.only_universe.isChecked()
        ) or (self.current is None and self.universe is not None and self.universe.predefined)
        self.mosaic.allowed = (
            set(self.universe.asset_keys()) if restrict and self.universe else None
        )
        self.mosaic.set_filter(on or set(KINDS), self.filter_edit.text())

    # universos ---------------------------------------------------------------------------------
    def _fill_universes(self) -> None:
        self.u_list.clear()
        for u in self.library.all_universes():
            n_pf = len(self.library.portfolios_of(u.id))
            if u.predefined:
                n = f"{len(u.assets)} ativos" if u.id in self._resolved else "regra"
                it = QListWidgetItem(f"◆ {u.name}\npredefinido · {n} · {n_pf} carteiras")
                it.setForeground(QColor(theme.ACCENT))
                it.setToolTip(icons.tip(
                    f"{u.name} (predefinido)",
                    f"{u.notes}<br><br>Recalculado da base a cada uso; só leitura (duplique "
                    "para editar uma cópia fixa).",
                ))  # fmt: skip
            else:
                it = QListWidgetItem(f"{u.name}\n{len(u.assets)} ativos · {n_pf} carteiras")
                it.setToolTip(", ".join(a.label or a.key for a in u.assets[:20]))
            it.setData(Qt.ItemDataRole.UserRole, u.id)
            self.u_list.addItem(it)
            if self.universe is not None and u.id == self.universe.id:
                self.u_list.setCurrentItem(it)
        orphans = self.library.portfolios_of("")
        if orphans:
            it = QListWidgetItem(f"Sem universo\n{len(orphans)} carteiras")
            it.setData(Qt.ItemDataRole.UserRole, "")
            it.setForeground(QColor(theme.MUTED))
            self.u_list.addItem(it)
            if self.universe is None:
                self.u_list.setCurrentItem(it)
        has = self.universe is not None
        self.u_dup_btn.setEnabled(has)
        self.u_del_btn.setEnabled(has and not self.universe.predefined)  # type: ignore[union-attr]

    def select_universe(self, uid: str) -> None:
        """Mostra o universo (editor do universo) e a lista das carteiras dele."""
        self.save_now()
        self.universe = self.library.universe(uid) if uid else None
        self.current = None
        self._fill_universes()
        self._fill_list()
        self._show_universe()
        self._refresh_mosaic_items()
        if self.universe is not None and self.universe.predefined:
            self._ensure_resolved(self.universe)

    def _ensure_resolved(self, u: Universe, *, sync: bool = False) -> None:
        """Lê da base os ativos do universo por regra (uma vez por sessão)."""
        if u.rule is None or u.id in self._resolved or u.id in self._resolving:
            return
        rule, uid, fn = dict(u.rule), u.id, self._resolver
        if sync:
            self._rule_resolved(uid, fn(rule))
            return
        self._resolving.add(uid)
        job = workers.Job(lambda _p: fn(rule), f"carteiras: universo “{u.name}”", owner=self)
        job.signals.done.connect(lambda out: self._rule_resolved(uid, out))
        job.signals.failed.connect(lambda m: self._rule_failed(uid, m))
        workers.start(job)

    def _rule_resolved(self, uid: str, out: object) -> None:
        self._resolving.discard(uid)
        u = self.library.universe(uid)
        if u is None or not isinstance(out, Resolved):
            return
        self._resolved[uid] = out
        u.assets = out.holdings()
        self._fill_universes()
        if self.universe is u:
            if self.current is None:
                self._show_universe()
            self._refresh_mosaic_items()

    def _rule_failed(self, uid: str, message: str) -> None:
        self._resolving.discard(uid)
        if self.universe is not None and self.universe.id == uid:
            self.u_status.setText(f"⚠ não foi possível ler o universo: {message}")

    def new_universe(self, name: str = "", keys: list[Holding] | None = None) -> Universe:
        self.save_now()
        u = Universe(self.library.unique_universe_name(name or "Novo universo"), list(keys or []))
        self._put_universe(u)
        self.select_universe(u.id)
        self.u_name.setFocus()
        self.u_name.selectAll()
        return u

    def duplicate_universe(self) -> None:
        """Cópia comum e editável (de um predefinido: a lista de ativos de agora, fixa)."""
        u = self.universe
        if u is None:
            return
        if u.predefined and u.id not in self._resolved:
            self.u_status.setText("Aguarde: o universo ainda está sendo lido da base.")
            return
        try:
            copy = self.library.duplicate_universe(u.id)
        except OSError as exc:
            self.u_status.setText(f"⚠ não salvou: {exc}")
            return
        self.library_changed.emit()
        self.select_universe(copy.id)

    def delete_universe(self, *, confirm: bool = True) -> None:
        u = self.universe
        if u is None or u.predefined:
            return
        if confirm:
            n = len(self.library.portfolios_of(u.id))
            answer = QMessageBox.question(
                self,
                "Excluir universo",
                f"Excluir o universo “{u.name}”? As {n} carteiras dele continuam, em “Sem "
                "universo”.",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            self.library.remove_universe(u.id)
        except OSError as exc:
            self.u_status.setText(f"⚠ não salvou: {exc}")
            return
        nxt = self.library.universes[0].id if self.library.universes else ""
        self.select_universe(nxt)
        self.library_changed.emit()

    def _put_universe(self, u: Universe) -> None:
        if u.predefined:
            return  # recalculado da base, nunca gravado
        try:
            self.library.put_universe(u)
        except OSError as exc:
            self.u_status.setText(f"⚠ não salvou: {exc}")
            return
        self.u_status.setText(f"salvo às {datetime.now():%H:%M:%S}")
        self.library_changed.emit()

    def _show_universe(self) -> None:
        u = self.universe
        self.editors.setCurrentIndex(0)
        self._loading = True
        try:
            self.u_name.setText(u.name if u else "Sem universo")
            self.u_notes.setPlainText(u.notes if u else "")
        finally:
            self._loading = False
        for w in (self.u_name, self.u_search, self.u_assets, self.u_notes, self.u_opt_btn):
            w.setEnabled(u is not None)
        ro = u is not None and u.predefined
        self.u_name.setReadOnly(ro)
        self.u_notes.setReadOnly(ro)
        self.u_search.setEnabled(u is not None and not ro)
        self.u_rm_btn.setEnabled(u is not None and not ro)
        self.u_hint.setText(self._rule_text(u) if ro and u is not None else
                            "Ativos de interesse: clique no mosaico para pôr ou tirar, ou busque.")  # fmt: skip
        self._fill_universe_assets()
        if u is None:
            self.mode_label.setText(
                "<b>Sem universo</b>: carteiras antigas ou cujo universo foi apagado. Abra uma "
                "na lista abaixo para editar."
            )
        elif ro:
            self.mode_label.setText(
                f"<b>Universo predefinido “{u.name}”</b>: os ativos saem da base por uma regra "
                "(só leitura). Duplique para editar uma cópia, ou crie carteiras com ele."
            )
        else:
            self.mode_label.setText(
                f"<b>Universo “{u.name}”</b>: clique nos ativos para pôr ou tirar do universo."
            )

    def _rule_text(self, u: Universe) -> str:
        badge = (f"<span style='background:{theme.ACCENT}; color:white; padding:1px 4px;'>"
                 "&nbsp;PREDEFINIDO&nbsp;</span>")  # fmt: skip
        rule = describe_rule(u.rule or {})
        res = self._resolved.get(u.id)
        if res is None:
            return f"{badge} {rule}.<br>Lendo os ativos na base…"
        start, end = res.common_period()
        text = (
            f"{badge} {rule}.<br><b>{len(res.members)}</b> ativos hoje; período comum a todos: "
            f"<b>{fmt_period(start, end)}</b> (cada ativo mostra o próprio início)."
        )
        if res.notes:
            text += "<br>" + "; ".join(res.notes) + "."
        return text

    def _fill_universe_assets(self) -> None:
        u = self.universe
        self.u_assets.clear()
        groups: dict[str, float] = {}
        res = self._resolved.get(u.id) if u is not None else None
        members = {m.key: m for m in res.members} if res is not None else {}
        for h in u.assets if u else []:
            m = members.get(h.key)
            since = f"  ·  desde {m.start:%m/%Y}" if m is not None and m.start else ""
            it = QListWidgetItem(f"{h.label or h.key}  ·  {h.key}{since}")
            it.setData(Qt.ItemDataRole.UserRole, h.key)
            tip = h.group or ""
            if m is not None:
                tip = f"<b>{m.label}</b><br>{m.note}" + (f"<br>estilo {m.style}" if m.style else "")
            it.setToolTip(tip)
            self.u_assets.addItem(it)
            groups[h.group or "Outros"] = groups.get(h.group or "Outros", 0.0) + 1
        n = len(u.assets) if u else 0
        self.u_count.setText(f"{n} ativo{'s' if n != 1 else ''}")
        self.u_bar.set_parts(groups)
        self.u_groups.setText(
            " &nbsp; ".join(
                f"<span style='color:{GROUP_COLORS.get(k, '#6e7681')}'>■</span> {k} {int(v)}"
                for k, v in sorted(groups.items(), key=lambda kv: -kv[1])
            )
        )
        subsets = u.subsets if u else {}
        self.u_subsets.setText(
            "Subconjuntos salvos: "
            + "; ".join(f"<b>{k}</b> ({len(v)})" for k, v in subsets.items())
            if subsets
            else "Subconjuntos: escolha e salve no Otimizador."
        )

    def _toggle_universe_asset(self, item: CatalogItem) -> None:
        u = self.universe
        if u is None:
            return
        if u.predefined:
            self.u_status.setText("Universo predefinido: só leitura (duplique para editar).")
            return
        if item.key in u.asset_keys():
            u.assets = [h for h in u.assets if h.key != item.key]
        else:
            u.assets.append(Holding(item.key, 0.0, item.asset.label, item.asset.group))
        self._universe_changed()

    def _universe_changed(self) -> None:
        if self.universe is None:
            return
        self._put_universe(self.universe)
        self._fill_universe_assets()
        self._fill_universes()
        self._sync_selection()

    def _remove_universe_asset(self) -> None:
        u = self.universe
        it = self.u_assets.currentItem()
        if u is None or it is None or u.predefined:
            return
        key = str(it.data(Qt.ItemDataRole.UserRole))
        u.assets = [h for h in u.assets if h.key != key]
        self._universe_changed()

    def _universe_search(self) -> None:
        text = self.u_search.text().strip()
        if len(text) < 2 or self.universe is None or self.universe.predefined:
            return
        have = set(self.universe.asset_keys())
        menu = QMenu(self)
        for a in self._search(text)[:30]:
            if a.key in have:
                continue
            act = menu.addAction(f"{a.label} · {a.key} ({a.group})")
            act.triggered.connect(lambda _c=False, a=a: self._add_universe_asset(a))
        if menu.isEmpty():
            menu.addAction("Nada novo encontrado").setEnabled(False)
        menu.popup(self.u_search.mapToGlobal(self.u_search.rect().bottomLeft()))

    def _add_universe_asset(self, asset: Asset) -> None:
        if self.universe is None:
            return
        self.universe.assets.append(Holding(asset.key, 0.0, asset.label, asset.group))
        self.u_search.clear()
        self._universe_changed()
        self._refresh_mosaic_items()

    def _universe_renamed(self) -> None:
        u = self.universe
        name = self.u_name.text().strip()
        if u is None or u.predefined or not name or name == u.name:
            return
        u.name = name
        self._universe_changed()
        self._fill_list()
        self._show_universe()

    def _universe_notes_changed(self) -> None:
        u = self.universe
        if u is None or u.predefined or self._loading:
            return
        u.notes = self.u_notes.toPlainText()
        self._put_universe(u)

    def _optimize_clicked(self) -> None:
        if self.universe is not None:
            self.optimize_universe.emit(self.universe.id)

    def save_subset(self, uid: str, name: str, keys: list[str]) -> None:
        """Otimizador → guarda um subconjunto com nome no universo."""
        u = self.library.universe(uid)
        if u is None or u.predefined:
            return
        u.subsets[name] = list(keys)
        self._put_universe(u)
        if self.universe is not None and self.universe.id == uid:
            self._fill_universe_assets()

    # carteiras ---------------------------------------------------------------------------------
    def _fill_list(self) -> None:
        uid = self.universe.id if self.universe else ""
        items = self.library.portfolios_of(uid)
        self.p_title.setText(
            f"Carteiras de “{self.universe.name}”" if self.universe else "Carteiras sem universo"
        )
        self.list.clear()
        for p in items:
            it = QListWidgetItem(self._list_text(p))
            it.setData(Qt.ItemDataRole.UserRole, p.id)
            it.setToolTip(self._list_tip(p))
            self.list.addItem(it)
            if self.current is not None and p.id == self.current.id:
                self.list.setCurrentItem(it)
        has = self.current is not None
        self.dup_btn.setEnabled(has)
        self.del_btn.setEnabled(has)
        self.new_btn.setEnabled(self.universe is not None)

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

    def select(self, pid: str) -> None:
        self.save_now()  # nada pendente se perde ao trocar
        p = self.library.get(pid)
        if p is not None and (self.universe is None or p.universe_id != self.universe.id):
            self.universe = self.library.universe(p.universe_id)
            self._fill_universes()
        self._show_portfolio(p)
        self._fill_list()

    def new_portfolio(
        self, name: str = "", weights: dict[str, float] | None = None
    ) -> SavedPortfolio:
        self.save_now()
        uid = self.universe.id if self.universe else ""
        p = SavedPortfolio(self.library.unique_name(name or "Nova carteira"), universe_id=uid)
        self.library.put(p)
        self._show_portfolio(p)
        if weights:
            self.picker.set_weights(weights)
            self._auto_equal = False
            self.save_now()
        self._fill_list()
        self._fill_universes()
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
        self._fill_universes()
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
        self.current = None
        self.select_universe(self.universe.id if self.universe else "")
        self.library_changed.emit()

    # editor ---------------------------------------------------------------------------------
    def _show_portfolio(self, p: SavedPortfolio | None) -> None:
        self.current = p
        if p is None:
            self._show_universe()
            return
        self.editors.setCurrentIndex(1)
        self._loading = True
        try:
            self.name_edit.setText(p.name)
            self.notes.setPlainText(p.notes)
            assets = [
                Asset(h.key, h.label or h.key, h.group or "Outros", "BRL") for h in p.holdings
            ]
            self.picker.set_weights(p.weights(), assets)
            weights = list(p.weights().values())
            # pesos iguais (até o arredondamento): continuam automáticos
            self._auto_equal = not weights or max(weights) - min(weights) < 0.0015
        finally:
            self._loading = False
        self.saved_label.setText("")
        u = self.universe
        self.back_btn.setText(f"← {u.name}" if u else "← sem universo")
        self.mode_label.setText(
            f"<b>Carteira “{p.name}”</b>"
            + (f" do universo “{u.name}”" if u else "")
            + ": clique nos ativos para pôr ou tirar da carteira."
        )
        self._refresh_mosaic_items()
        self._update_groups()

    def toggle_item(self, item: CatalogItem) -> None:
        """Clique no mosaico: no universo, põe/tira do universo; na carteira, põe/tira da
        carteira (pesos iguais enquanto automáticos; ativo de fora entra também no universo)."""
        if self.current is None:
            self._toggle_universe_asset(item)
            return
        self._loading = True  # mudança feita por aqui não desliga os pesos automáticos
        try:
            if item.key in self.picker.weights():
                self.picker.remove_asset(item.key)
            else:
                self.picker.add_asset(item.asset, 0.0)
                u = self.universe
                if u is not None and not u.predefined and item.key not in u.asset_keys():
                    u.assets.append(Holding(item.key, 0.0, item.asset.label, item.asset.group))
                    self._put_universe(u)
                    self._fill_universes()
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
        if self.current is None:
            self.mosaic.set_selected(set(self.universe.asset_keys()) if self.universe else set())
        else:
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

    def _optimize_portfolio_clicked(self) -> None:
        self.save_now()
        p = self.current
        if p is None or not p.holdings:
            self.saved_label.setText("Ponha ao menos um ativo para otimizar.")
            return
        self.optimize_portfolio.emit(p.id)

    def _simulate(self) -> None:
        self.save_now()
        p = self.current
        if p is None or not p.holdings:
            self.saved_label.setText("Ponha ao menos um ativo para simular.")
            return
        self.simulate.emit(p.weights(), p.name)

    # para outras telas ------------------------------------------------------------------------
    def add_approved(
        self,
        weights: dict[str, float],
        name: str,
        notes: str = "",
        universe_id: str = "",
        labels: dict[str, str] | None = None,
    ) -> SavedPortfolio:
        """Guarda sem trocar o que está em edição (aprovação no Otimizador). ``labels``: nomes
        já conhecidos de quem chama (apelidos de fundos), para não ficar só a chave FI:cnpj."""
        from polinvest.market.universe import asset_for

        holdings = []
        for k, w in weights.items():
            item = self._catalog.get(k)
            a = item.asset if item is not None else asset_for(k)
            label = (labels or {}).get(k) or a.label
            holdings.append(Holding(k, float(w), label, a.group))
        uid = universe_id if self.library.universe(universe_id) else ""
        p = SavedPortfolio(self.library.unique_name(name), holdings, notes, uid)
        try:
            self.library.put(p)
        except OSError as exc:
            self.saved_label.setText(f"⚠ não salvou: {exc}")
            return p
        self._fill_universes()
        self._fill_list()
        self.library_changed.emit()
        return p

    def save_from(self, weights: dict[str, float], name: str) -> SavedPortfolio:
        """Guarda uma carteira vinda de fora (ex.: Simulador) no universo atual e a mostra."""
        return self.new_portfolio(name, weights)
