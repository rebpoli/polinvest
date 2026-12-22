"""Sessão Gráfico: navegador de ativos (abas com +), gráfico de comparação amplo e presets.

À esquerda: abas Brasil, EUA e Mundo (índices, ETFs e séries da base local por país e tipo), cada
linha com um botão +/−,
busca de qualquer ativo da B3 e o quadro de presets. No centro: os itens do gráfico, as
ferramentas (período, base 100, log, candles, proventos) e o gráfico. "Sobre" fica no
painel da direita da janela principal (sinal ``focused``).
"""

from __future__ import annotations

import html
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyqtgraph as pg
import shiboken6
from PySide6.QtCore import QStringListModel, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from polinvest import fmt
from polinvest.data.catalog import SERIES
from polinvest.data.groups import is_advanced
from polinvest.data.store import DataStore
from polinvest.gui import icons, plotkit, theme, workers
from polinvest.gui.chart import CandlestickItem
from polinvest.gui.flow import FlowLayout
from polinvest.market import indicators as ind
from polinvest.market.backtest import MonthlyContributions, monthly_contributions
from polinvest.market.history import HISTORY
from polinvest.market.items import Item
from polinvest.quotes.catalog import INDICATORS

DAY = 86_400.0
MA_COLORS = ["#f0b429", "#c678dd", "#56b6c2", "#e5c07b"]  # como no gráfico detalhado
WAITING = "aguardando a carga da base (aparece sozinho quando a série chegar)"
WAITING_PREFIX = "\x00aguardando:"  # resultado do job: "não é falha, espera a carga geral"

PALETTE = ["#58a6ff", "#f0883e", "#3fb950", "#d2a8ff", "#ff7b72", "#e3b341", "#39c5cf",
           "#f778ba", "#a5d6ff", "#7ee787", "#ffa657", "#bc8cff"]  # fmt: skip


def label_of(key: str) -> str:
    if key.startswith("FI:"):
        return "Fundo " + key[3:]
    if key in INDICATORS:
        return INDICATORS[key].label
    if key in SERIES:
        return SERIES[key].name
    if key in HISTORY:
        return HISTORY[key].label
    return key


def _group_keys(group: str) -> list[str]:
    return [k for k, i in INDICATORS.items() if i.group == group and k in HISTORY]


# (aba, grupo, chaves em ordem). Cada ativo aparece uma vez; o que existe na base local (séries) e
# nas cotações (indicadores) é mostrado pelo grupo de que é natural. Séries novas que não estão
# aqui caem em "Outras séries" da aba do país (Brasil, por padrão: as fontes locais são brasileiras).
LAYOUT: list[tuple[str, str, tuple[str, ...]]] = [
    ("Brasil", "Bolsa (índices B3)", ("IBOV", "IBXX", "IDIV", "SMLL", "IFIX")),
    ("Brasil", "ETFs B3", ("BOVA11", "SMAL11", "DIVO11", "IVVB11", "B5P211", "IMAB11", "IRFM11",
                           "LFTB11", "FIXA11", "GOLD11", "HASH11")),
    ("Brasil", "Juros e inflação (Banco Central)", ("CDI", "SELIC", "SELIC_META", "IPCA", "IPCA12",
                                                    "IGPM", "IPCA_6")),
    ("Brasil", "Curva pré (juro nominal)", ("BR1Y", "BR2Y", "BR5Y", "BR10Y", "BR1Y_CM", "BR2Y_CM",
                                           "BR5Y_CM", "BR10Y_CM", "DI1F27", "DI1F28", "DI1F29",
                                           "DI1F30", "DI1F31", "DI1F33", "DI1F35")),
    ("Brasil", "Juro real (IPCA+) e inflação implícita", ("BR5Y_REAL", "BR10Y_REAL", "BR20Y_REAL",
                                                          "BR30Y_REAL", "BEI5Y", "BEI10Y")),
    ("Brasil", "Renda fixa ANBIMA (por prazo)", ("IMAS", "IRFM1", "IDKAPRE1A", "IMAB5", "IDKAIPCA2A",
                                                 "IRFM", "IMAGERALEXC", "IMAGERAL", "IMAB",
                                                 "IRFM1MAIS", "IMAB5MAIS")),
    ("Brasil", "Fundos (índice ANBIMA)", ("IHFA",)),
    ("Brasil", "Câmbio", ("USDBRL", "PTAX_USD", "EURBRL")),
    ("EUA", "Bolsa", ("SPX", "NDX", "ES", "VIX")),
    ("EUA", "ETFs", ("VTI", "VNQ", "VXUS", "BND", "VGIT", "TLT", "TIP", "SGOV", "GLD")),
    ("EUA", "Juros (Tesouro americano)", ("US3M", "US5Y", "US10Y", "US30Y")),
    ("EUA", "Dólar", ("DXY",)),
    ("Mundo", "Commodities", ("UKOIL", "USOIL", "TIO", "GOLD", "COPPER")),
    ("Mundo", "Cripto", ("BTCUSD", "BTCBRL")),
]  # fmt: skip
TABS = ("Brasil", "EUA", "Mundo")
BROWSER_LABEL = {
    "SELIC": "Selic diária",
    "CDI": "CDI diário",
}  # o rótulo do "Mercado hoje" é a meta
_IND_TAB = {
    "EUA": "EUA",
    "Juros EUA": "EUA",
    "ETFs EUA": "EUA",
    "Commodities": "Mundo",
    "Moedas e cripto": "Mundo",
}  # fmt: skip  (grupos de indicadores novos sem lugar acima)


def browser_tabs() -> list[tuple[str, list[tuple[str, list[str]]]]]:
    """Abas do navegador: (aba, [(grupo, [chaves])]) — Brasil, EUA e Mundo, com índices, ETFs e as
    séries da base local juntos, por país e tipo."""
    available = set(HISTORY) | set(SERIES)
    placed: set[str] = set()
    tabs: dict[str, list[tuple[str, list[str]]]] = {t: [] for t in TABS}
    for tab, group, keys in LAYOUT:
        ids = [k for k in keys if k in available and k not in placed]
        placed.update(ids)
        tabs[tab].append((group, ids))
    extra: dict[str, list[str]] = {t: [] for t in TABS}
    for k, info in INDICATORS.items():
        if k in HISTORY and k not in placed:
            extra[_IND_TAB.get(info.group, "Brasil")].append(k)
            placed.add(k)
    _datasets = {"TESOURO", "COTAHIST", "OHLC"}  # conjuntos de dados, não curvas
    extra["Brasil"] += sorted(k for k in SERIES if k not in placed and k not in _datasets)
    for t in TABS:
        if extra[t]:
            tabs[t].append(("Outras séries", extra[t]))
    return [(t, [(g, ids) for g, ids in tabs[t] if ids]) for t in TABS]


def _swatch(color: str) -> QIcon:
    pm = QPixmap(10, 10)
    pm.fill(QColor(color))
    return QIcon(pm)


class AssetBrowser(QWidget):
    """Abas com os ativos; botão + adiciona ao gráfico, − remove."""

    add = Signal(str)
    remove = Signal(str)
    focused = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Adicionar ativo da B3 (PETR4, HGLG11…) + Enter")
        self._model = QStringListModel(sorted(set(HISTORY) | set(SERIES)))
        completer = QCompleter(self._model, self)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.search.setCompleter(completer)
        self.search.returnPressed.connect(self._typed)
        lay.addWidget(self.search)
        self.tabs = QTabWidget()
        self.buttons: dict[str, list[QToolButton]] = {}
        self._rows: list[tuple[QTreeWidgetItem, QTreeWidgetItem, str]] = []
        for tab, groups in browser_tabs():
            tree = QTreeWidget()
            tree.setHeaderHidden(True)
            tree.setColumnCount(3)  # nome | +/− | cor da curva (só se está no gráfico)
            tree.setRootIsDecorated(False)
            tree.setIndentation(8)
            for group, keys in groups:
                if not keys:
                    continue
                head = QTreeWidgetItem(tree, [group])
                head.setFlags(Qt.ItemFlag.ItemIsEnabled)
                f = head.font(0)
                f.setBold(True)
                head.setFont(0, f)
                head.setForeground(0, QColor(theme.MUTED))
                head.setFirstColumnSpanned(True)
                for key in keys:
                    row = QTreeWidgetItem(tree, [BROWSER_LABEL.get(key, label_of(key))])
                    row.setData(0, Qt.ItemDataRole.UserRole, key)
                    row.setToolTip(0, key)
                    btn = QToolButton()
                    btn.setIcon(icons.icon("plus"))
                    btn.setAutoRaise(True)
                    btn.setToolTip(icons.tip("Adicionar ao gráfico", f"{label_of(key)} ({key})"))
                    btn.clicked.connect(lambda _c=False, k=key: self._clicked(k))
                    tree.setItemWidget(row, 1, btn)
                    self.buttons.setdefault(key, []).append(btn)
                    self._rows.append((head, row, key))
            tree.header().setStretchLastSection(False)
            tree.header().setSectionResizeMode(0, tree.header().ResizeMode.Stretch)
            tree.setColumnWidth(1, 30)
            tree.setColumnWidth(2, 22)
            tree.itemClicked.connect(self._item_clicked)
            tree.itemDoubleClicked.connect(self._item_double)
            self.tabs.addTab(tree, tab)
        lay.addWidget(self.tabs, 1)
        self.active: set[str] = set()
        self.set_advanced(False)

    def set_advanced(self, on: bool) -> None:
        """Modo avançado mostra as séries técnicas (ex.: _CM); grupos vazios somem."""
        shown: dict[int, bool] = {}
        for head, row, key in self._rows:
            hide = is_advanced(key) and not on
            row.setHidden(hide)
            shown[id(head)] = shown.get(id(head), False) or not hide
        for head, _row, _key in self._rows:
            head.setHidden(not shown[id(head)])

    def set_tickers(self, tickers: list[str]) -> None:
        self._model.setStringList(sorted(set(HISTORY) | set(SERIES) | set(tickers)))

    def _typed(self) -> None:
        key = self.search.text().strip().upper()
        if key:
            self.search.clear()
            self.add.emit(key)

    def _clicked(self, key: str) -> None:
        (self.remove if key in self.active else self.add).emit(key)

    def _item_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        key = item.data(0, Qt.ItemDataRole.UserRole)
        if key:
            self.focused.emit(str(key))

    def _item_double(self, item: QTreeWidgetItem, _col: int) -> None:
        key = item.data(0, Qt.ItemDataRole.UserRole)
        if key and key not in self.active:
            self.add.emit(str(key))

    def set_active(self, keys: set[str], colors: dict[str, str] | None = None) -> None:
        """Itens no gráfico: botão vira − e aparece a cor da curva à direita."""
        colors = colors or {}
        for _head, row, key in self._rows:
            color = colors.get(key) if key in keys else None
            row.setIcon(2, _swatch(color) if color else QIcon())
            row.setToolTip(
                2,
                "Cor no gráfico (c / Shift+C muda; duplo clique no chip configura)"
                if color
                else "",
            )
        self.active = set(keys)
        for key, btns in self.buttons.items():
            on = key in keys
            for b in btns:
                b.setIcon(icons.icon("minus" if on else "plus"))
                b.setToolTip(
                    icons.tip("Remover do gráfico" if on else "Adicionar ao gráfico", label_of(key))
                )


class PresetBox(QFrame):
    """Presets: + salva o gráfico atual (pede um nome); − apaga; clique carrega."""

    save_requested = Signal()
    load = Signal(str)
    delete = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("presetBox")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 0)
        head = QHBoxLayout()
        title = QLabel("Presets")
        title.setStyleSheet("font-weight: 600;")
        head.addWidget(title)
        head.addStretch(1)
        self.add_btn = QToolButton()
        self.add_btn.setIcon(icons.icon("plus"))
        self.add_btn.setToolTip(
            icons.tip(
                "Salvar preset",
                "Guarda tudo o que está no gráfico (itens, período, base, log, candles) com um nome.",
            )
        )
        self.add_btn.clicked.connect(self.save_requested.emit)
        head.addWidget(self.add_btn)
        lay.addLayout(head)
        self.list = QListWidget()
        self.list.setMaximumHeight(170)
        lay.addWidget(self.list)

    def set_presets(self, names: list[str]) -> None:
        self.list.clear()
        for name in names:
            item = QListWidgetItem(self.list)
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(4, 0, 0, 0)
            btn = QPushButton(name)
            btn.setFlat(True)
            btn.setStyleSheet("text-align: left; padding: 2px;")
            btn.setToolTip(icons.tip(name, "Clique para carregar este preset no gráfico."))
            btn.clicked.connect(lambda _c=False, n=name: self.load.emit(n))
            rm = QToolButton()
            rm.setIcon(icons.icon("minus"))
            rm.setAutoRaise(True)
            rm.setToolTip(icons.tip("Apagar preset", name))
            rm.clicked.connect(lambda _c=False, n=name: self.delete.emit(n))
            h.addWidget(btn, 1)
            h.addWidget(rm)
            item.setSizeHint(row.sizeHint())
            self.list.setItemWidget(item, row)


class Chip(QFrame):
    """Item do gráfico: cor, nome (clique = seleciona, duplo clique = configurar curva) e ×."""

    removed = Signal(str)
    clicked = Signal(str)
    detail = Signal(str)  # duplo clique: configurar a curva

    def __init__(
        self,
        key: str,
        label: str,
        color: str,
        selected: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.key = key
        self.setObjectName("chip")
        bg = "#263244" if selected else "transparent"
        width = 2 if selected else 1
        self.setStyleSheet(
            f"QFrame#chip {{ border: {width}px solid {color}; border-radius: 10px; background: {bg}; }}"
        )
        h = QHBoxLayout(self)
        h.setContentsMargins(8, 1, 2, 1)
        h.setSpacing(4)
        dot = QLabel("●")
        dot.setStyleSheet(f"color: {color};")
        self.name = QLabel(label)
        self.name.setToolTip(
            icons.tip(
                label,
                f"{key} · clique: seleciona (e mostra 'Sobre') · duplo clique: configurar a curva",
                "Com o item selecionado: tecla c troca a cor, Shift+C volta.",
            )
        )
        x = QToolButton()
        x.setText("×")
        x.setAutoRaise(True)
        x.setToolTip("Remover do gráfico")
        x.clicked.connect(lambda: self.removed.emit(self.key))
        for w in (dot, self.name, x):
            h.addWidget(w)

    def mousePressEvent(self, event: Any) -> None:
        self.clicked.emit(self.key)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: Any) -> None:
        self.detail.emit(self.key)
        super().mouseDoubleClickEvent(event)


LINE_STYLES = {"solid": Qt.PenStyle.SolidLine, "dash": Qt.PenStyle.DashLine, "dot": Qt.PenStyle.DotLine,
               "dashdot": Qt.PenStyle.DashDotLine}  # fmt: skip


class CurveDialog(QDialog):
    """Configuração da curva de um item: cor (paleta ou livre), espessura e tipo de linha."""

    def __init__(
        self, label: str, color: str, style: dict[str, Any], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Curva: {label}")
        self.color = color
        form = QFormLayout(self)
        swatches = QHBoxLayout()
        self.color_btn = QPushButton("Outra cor…")
        self.color_btn.clicked.connect(self._pick)
        for c in PALETTE:
            b = QToolButton()
            b.setFixedSize(20, 20)
            b.setStyleSheet(f"background: {c}; border: 1px solid #2b3036; border-radius: 3px;")
            b.clicked.connect(lambda _c=False, cc=c: self._set(cc))
            swatches.addWidget(b)
        swatches.addWidget(self.color_btn)
        self.preview = QLabel("━━━━━━")
        form.addRow("Cor", swatches)
        self.width_spin = QDoubleSpinBox()
        self.width_spin.setRange(0.5, 6.0)
        self.width_spin.setSingleStep(0.5)
        self.width_spin.setValue(float(style.get("width", 1.5)))
        form.addRow("Espessura", self.width_spin)
        self.style_combo = QComboBox()
        for key, name in (
            ("solid", "contínua"),
            ("dash", "tracejada"),
            ("dot", "pontilhada"),
            ("dashdot", "traço-ponto"),
        ):
            self.style_combo.addItem(name, key)
        idx = self.style_combo.findData(style.get("style", "solid"))
        self.style_combo.setCurrentIndex(max(idx, 0))
        form.addRow("Linha", self.style_combo)
        form.addRow("Prévia", self.preview)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self._set(color)

    def _set(self, color: str) -> None:
        self.color = color
        self.preview.setStyleSheet(f"color: {color}; font-size: 14pt;")

    def _pick(self) -> None:
        c = QColorDialog.getColor(QColor(self.color), self, "Cor da curva")
        if c.isValid():
            self._set(c.name())


INTERVALS = {"Auto": "", "Diário": "D", "Semanal": "W", "Mensal": "M"}


@dataclass
class Preset:
    name: str
    keys: list[str]
    period: str = "5A"
    base: str = plotkit.BASE_PERIOD
    log: bool = False
    candles: bool = True
    total_return: bool = False
    colors: dict[str, str] = field(default_factory=dict)
    styles: dict[str, dict[str, Any]] = field(default_factory=dict)
    interval: str = "Auto"  # Auto | Diário | Semanal | Mensal
    contributions: bool = False  # "Aportes mensais": saldo de quem aporta todo mês
    contribution_amount: float = 1000.0
    moving_averages: bool = False  # médias móveis do ativo em foco
    ma_periods: str = "50, 200"
    ma_type: str = "MMS"  # MMS | MME

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Preset:
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})


ItemLoader = Callable[[str], Item]


def default_item_loader(db_path: Path | None, enable_yahoo: Callable[[], bool]) -> ItemLoader:
    def load(key: str) -> Item:
        from polinvest.market.ondemand import load_or_fetch

        with DataStore(db_path) as store:
            return load_or_fetch(key, store, enable_yahoo=enable_yahoo())

    return load


class ChartWorkspace(QWidget):
    focused = Signal(str)  # painel "Sobre"
    open_detail = Signal(str)  # janela de gráfico detalhado (candles, médias, drawdown…)
    presets_changed = Signal(list)  # lista de dicts para gravar nas preferências
    keys_changed = Signal(set)  # itens no gráfico (para os botões +/− de outras telas)

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        presets: list[dict[str, Any]] | None = None,
        loader: ItemLoader | None = None,
        enable_yahoo: Callable[[], bool] = lambda: False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._loader = loader or default_item_loader(db_path, enable_yahoo)
        self.keys: list[str] = []
        self.items: dict[str, Item] = {}
        self.colors: dict[str, str] = {}
        self.styles: dict[str, dict[str, Any]] = {}  # espessura e tipo de linha por item
        self.errors: dict[str, str] = {}
        self.presets = [Preset.from_dict(p) for p in presets or []]
        self._pending: set[str] = set()
        self._jobs: list[workers.Job] = []

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        split = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(split)

        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(6, 6, 6, 6)
        self.browser = AssetBrowser()
        self.browser.add.connect(self.add_key)
        self.browser.remove.connect(self.remove_key)
        self.browser.focused.connect(self._browser_focus)
        # c / Shift+C: cicla a cor do item selecionado (campos de texto continuam recebendo a letra)
        for seq, step in (("C", 1), ("Shift+C", -1)):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(lambda st=step: self.cycle_color(st))
        lv.addWidget(self.browser, 1)
        self.preset_box = PresetBox()
        self.preset_box.save_requested.connect(self._save_preset_dialog)
        self.preset_box.load.connect(self.load_preset)
        self.preset_box.delete.connect(self.delete_preset)
        self.preset_box.set_presets([p.name for p in self.presets])
        lv.addWidget(self.preset_box)
        split.addWidget(left)

        center = QWidget()
        cv = QVBoxLayout(center)
        cv.setContentsMargins(8, 6, 8, 6)
        # itens no gráfico + limpar
        chips_row = QHBoxLayout()
        # séries no gráfico: quebram em mais linhas quando não cabem (sem rolagem horizontal)
        self.chips_area = QWidget()
        self.chips_area.setObjectName("chipsArea")
        self.chips_area.setStyleSheet(
            "QWidget#chipsArea { border: none; background: transparent; }"
        )
        self.chips_lay = FlowLayout(self.chips_area, spacing=6)
        self.chips_lay.setContentsMargins(0, 2, 0, 2)
        self.empty_hint = QLabel(
            "Use o + nas abas à esquerda (ou no painel Mercado hoje) para adicionar ativos."
        )
        self.empty_hint.setObjectName("muted")
        chips_row.addWidget(self.empty_hint)
        chips_row.addWidget(self.chips_area, 1)
        self.clear_btn = icons.button(
            "Limpar",
            "clear",
            "Limpar o gráfico",
            "Remove todos os itens do gráfico (os presets continuam salvos).",
        )
        self.clear_btn.clicked.connect(self.clear)
        chips_row.addWidget(self.clear_btn)
        cv.addLayout(chips_row)

        # ferramentas
        self.periods = plotkit.PeriodBar(default="5A")
        self.periods.changed.connect(self.redraw)
        self.base = plotkit.BaseSelector(default=plotkit.BASE_PERIOD)
        self.base.changed.connect(self.redraw)
        self.log_box = icons.toggle(
            "Log", "log", "Escala logarítmica", "Distâncias iguais = variações percentuais iguais."
        )
        self.candle_box = icons.toggle(
            "Candles", "candles", "Candles",
            "Com um único ativo que tenha abertura/máxima/mínima, desenha candles no intervalo escolhido.",
        )  # fmt: skip
        self.candle_box.setChecked(True)
        self.interval = QComboBox()
        for name in INTERVALS:
            self.interval.addItem(icons.icon("calendar"), name)
        self.interval.setToolTip(
            icons.tip(
                "Intervalo de cada candle (e ponto das linhas)",
                "Auto escolhe pelo período: diário até 2 anos, semanal até 10 anos e mensal acima disso.",
            )
        )
        self.interval.currentIndexChanged.connect(self.redraw)
        self.tr_box = icons.toggle(
            "Proventos", "accum", "Retorno total",
            "Ativos da B3 com proventos conhecidos entram com dividendos e JCP reinvestidos.",
        )  # fmt: skip
        self.detail_btn = icons.button(
            "Detalhes", "detach", "Gráfico detalhado",
            "Abre o ativo em foco numa janela com médias móveis, tendência, drawdown e comparações.",
        )  # fmt: skip
        self.detail_btn.clicked.connect(self._detail_focused)
        self.dca_box = icons.toggle(
            "Aportes mensais", "brl", "Aportes mensais",
            "Cada série vira o saldo de quem aporta o valor ao lado todo mês naquele ativo, no 1º "
            "pregão de cada mês, a partir do início do período. A linha tracejada é o total aportado.",
            "Taxas de nível (juros, Selic meta) não são preço e ficam de fora.",
        )  # fmt: skip
        self.dca_amount = QDoubleSpinBox()
        self.dca_amount.setRange(1.0, 10_000_000.0)
        self.dca_amount.setDecimals(0)
        self.dca_amount.setSingleStep(100.0)
        self.dca_amount.setValue(1000.0)
        self.dca_amount.setPrefix("R$ ")
        self.dca_amount.setSuffix("/mês")
        self.dca_amount.setKeyboardTracking(False)  # redesenha ao terminar de digitar
        self.dca_amount.setToolTip(
            icons.tip(
                "Valor do aporte mensal",
                "Na moeda de cada ativo (ativos em dólar recebem US$ do mesmo valor).",
            )
        )
        self.dca_amount.setEnabled(False)
        self.dca_amount.valueChanged.connect(self.redraw)
        self.dca_box.toggled.connect(self._dca_toggled)
        self.ma_box = icons.toggle(
            "Médias", "average", "Médias móveis",
            "Desenha as médias móveis do ativo em foco (o último clicado), nos períodos ao lado, "
            "contados em barras do intervalo escolhido (ex.: 50, 200 no diário).",
            "Cruzamentos de médias são descritivos, não previsões.",
        )  # fmt: skip
        self.ma_edit = QLineEdit("50, 200")
        self.ma_edit.setFixedWidth(80)
        self.ma_edit.setToolTip(
            icons.tip(
                "Períodos das médias", "Até 4, separados por vírgula. Ex.: <b>21, 50, 200</b>."
            )
        )
        self.ma_type = QComboBox()
        self.ma_type.addItems(["MMS", "MME"])
        self.ma_type.setToolTip(
            icons.tip(
                "Tipo de média",
                "<b>MMS</b>: média simples, peso igual para todas as barras.<br>"
                "<b>MME</b>: média exponencial, dá mais peso às barras recentes e reage mais rápido.",
            )
        )
        self.ma_box.toggled.connect(self._ma_toggled)
        self.ma_edit.editingFinished.connect(self.redraw)
        self.ma_type.currentIndexChanged.connect(self.redraw)
        self._ma_enable(False)
        for box in (self.log_box, self.candle_box, self.tr_box):
            box.toggled.connect(self.redraw)
        # quebra linha quando falta largura (não impõe largura mínima à janela)
        tools_box = QWidget()
        flow = FlowLayout(tools_box)
        for w in (
            self.base,
            self.log_box,
            self.candle_box,
            self.interval,
            self.tr_box,
            self.ma_box,
            self.ma_edit,
            self.ma_type,
            self.dca_box,
            self.dca_amount,
            self.detail_btn,
            self.periods,
        ):
            flow.addWidget(w)
        cv.addWidget(tools_box)

        # gráfico com eixo extra à direita para taxas (% a.a.)
        self.plot = pg.PlotWidget(
            axisItems=plotkit.new_plot_item(sessions=True, right=plotkit.PlainAxis("right"))
        )
        self.pi = self.plot.getPlotItem()
        self.pi.showGrid(x=True, y=True, alpha=0.15)
        self.legend = self.pi.addLegend(offset=(10, 10))
        self.vb2 = pg.ViewBox()
        self.pi.scene().addItem(self.vb2)
        self.pi.getAxis("right").linkToView(self.vb2)
        self.vb2.setXLink(self.pi)
        self.pi.vb.sigResized.connect(self._sync_views)
        self.pi.hideAxis("right")
        cv.addWidget(self.plot, 1)
        self.readout = QLabel(" ")
        cv.addWidget(self.readout)
        self.note = QLabel(" ")
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        cv.addWidget(self.note)
        self.cross = plotkit.Crosshair(self.pi, self.readout)
        split.addWidget(center)
        split.setStretchFactor(1, 1)
        split.setSizes([330, 900])
        left.setMinimumWidth(300)
        self.focused_key = ""
        self._refresh_chips()
        self.redraw()

    # itens ---------------------------------------------------------------------------------
    def add_key(self, key: str) -> None:
        key = key.strip()
        if not key:
            return
        self.focused_key = key
        self.focused.emit(key)
        if key in self.keys:
            if self.ma_box.isChecked():
                self.redraw()  # as médias seguem o ativo em foco
            return
        self.keys.append(key)
        used = set(self.colors.values())
        # cor própria deste gráfico (o mesmo ticker pode ter outra cor em outro gráfico)
        self.colors[key] = next(
            (c for c in PALETTE if c not in used), PALETTE[len(self.keys) % len(PALETTE)]
        )
        self.browser.set_active(set(self.keys), self.colors)
        self._refresh_chips()
        if key not in self.items:
            self._load(key)
        else:
            self.redraw()

    def _load(self, key: str) -> None:
        self._pending.add(key)
        self.note.setText(f"Carregando {label_of(key)}…")
        loader = self._loader

        def task(_progress: Callable[[str], None]) -> Item | str:
            from polinvest.market.ondemand import WaitForLoad

            try:
                return loader(key)
            except WaitForLoad as exc:
                return f"{WAITING_PREFIX}{exc}"  # tenta de novo ao fim da próxima atualização
            except LookupError as exc:
                if "ainda não está na base" in str(exc):
                    return f"{WAITING_PREFIX}{WAITING}"
                raise

        job = workers.Job(task, f"carregando {label_of(key)}")
        job.signals.done.connect(lambda item, k=key: self._loaded(k, item))
        job.signals.failed.connect(lambda msg, k=key: self._failed(k, msg))
        workers.start(job)

    def _loaded(self, key: str, item: object) -> None:
        self._pending.discard(key)
        if isinstance(item, Item):
            self.items[key] = item
            self.errors.pop(key, None)
        elif isinstance(item, str) and item.startswith(WAITING_PREFIX):
            self.errors[key] = item.removeprefix(WAITING_PREFIX)
        self.redraw()

    def reload_after_update(self) -> None:
        """Depois de uma atualização da base: recarrega as séries do gráfico — as que faltavam e
        as mostradas por substituto (ex.: BOVA11 pelo Ibovespa até as cotações da B3 chegarem,
        sem candles)."""
        for key in [k for k in self.keys if k not in self._pending]:
            self._load(key)

    def _failed(self, key: str, message: str) -> None:
        self._pending.discard(key)
        self.errors[key] = message
        self.redraw()

    def remove_key(self, key: str) -> None:
        if key in self.keys:
            self.keys.remove(key)
            self.colors.pop(key, None)
            self.styles.pop(key, None)
        self.browser.set_active(set(self.keys), self.colors)
        self._refresh_chips()
        self.redraw()

    def clear(self) -> None:
        self.keys.clear()
        self.colors.clear()
        self.styles.clear()
        self.browser.set_active(set())
        self._refresh_chips()
        self.redraw()

    def _refresh_chips(self) -> None:
        while self.chips_lay.count() > 0:
            taken = self.chips_lay.takeAt(0)
            w = taken.widget() if taken is not None else None
            if w is not None:
                w.hide()  # fora do layout ficaria visível (640×480) até ser apagado
                w.setParent(None)
                w.deleteLater()
        for key in self.keys:
            label = self.items[key].label if key in self.items else label_of(key)
            chip = Chip(key, label, self.colors[key], selected=key == self.focused_key)
            chip.removed.connect(self.remove_key)
            chip.clicked.connect(self._focus)
            chip.detail.connect(self.configure_curve)
            self.chips_lay.addWidget(chip)
        self.empty_hint.setVisible(not self.keys)
        self.browser.set_active(set(self.keys), self.colors)
        self.keys_changed.emit(set(self.keys))
        self.clear_btn.setEnabled(bool(self.keys))

    def _focus(self, key: str) -> None:
        self.focused_key = key
        self.focused.emit(key)
        self._refresh_chips()
        self.setFocus()  # atalhos c / Shift+C
        if self.ma_box.isChecked():
            self.redraw()  # as médias seguem o ativo em foco

    # cores e estilo ---------------------------------------------------------------------------
    def cycle_color(self, step: int = 1) -> None:
        """Tecla c (step=1) / Shift+C (step=-1): próxima/anterior cor da paleta no item selecionado."""
        key = self.focused_key
        if key not in self.keys:
            return
        cur = self.colors.get(key, PALETTE[0])
        i = PALETTE.index(cur) if cur in PALETTE else -1
        self.colors[key] = PALETTE[(i + step) % len(PALETTE)]
        self._refresh_chips()
        self.redraw()

    def set_curve(self, key: str, color: str, width: float, style: str) -> None:
        self.colors[key] = color
        self.styles[key] = {"width": float(width), "style": style}
        self._refresh_chips()
        self.redraw()

    def configure_curve(self, key: str) -> None:
        """Duplo clique no item: cor, espessura e tipo de linha da curva neste gráfico."""
        self._focus(key)
        dlg = CurveDialog(
            label_of(key), self.colors.get(key, PALETTE[0]), self.styles.get(key, {}), self
        )
        if dlg.exec():
            self.set_curve(key, dlg.color, dlg.width_spin.value(), dlg.style_combo.currentData())

    def _pen(self, key: str, *, dashed: bool = False) -> Any:
        st = self.styles.get(key, {})
        style = LINE_STYLES.get(
            str(st.get("style", "dash" if dashed else "solid")), Qt.PenStyle.SolidLine
        )
        return pg.mkPen(self.colors[key], width=float(st.get("width", 1.5)), style=style)

    def _browser_focus(self, key: str) -> None:
        if key in self.keys:  # item da aba que já está no gráfico: c / Shift+C valem para ele
            self.focused_key = key
            self._refresh_chips()
            if self.ma_box.isChecked():
                self.redraw()
        self.focused.emit(key)

    def _detail_focused(self) -> None:
        key = (
            self.focused_key
            if self.focused_key in self.keys
            else (self.keys[-1] if self.keys else "")
        )
        if key:
            self.open_detail.emit(key)

    # médias móveis --------------------------------------------------------------------------
    def _ma_enable(self, on: bool) -> None:
        self.ma_edit.setEnabled(on)
        self.ma_type.setEnabled(on)

    def _ma_toggled(self, on: bool) -> None:
        self._ma_enable(on)
        self.redraw()

    def ma_periods(self) -> list[int]:
        out = []
        for part in self.ma_edit.text().replace(";", ",").split(","):
            part = part.strip()
            if part.isdigit() and 1 < int(part) < 2000:
                out.append(int(part))
        return out[:4]

    def _ma_target(self, levels: list[str]) -> str | None:
        """Ativo cujas médias aparecem: o em foco, se for preço; senão o primeiro preço."""
        if not levels:
            return None
        return self.focused_key if self.focused_key in levels else levels[0]

    # presets ------------------------------------------------------------------------------
    def current_preset(self, name: str) -> Preset:
        return Preset(
            name, list(self.keys), self.periods.current(), self.base.mode,
            self.log_box.isChecked(), self.candle_box.isChecked(), self.tr_box.isChecked(),
            dict(self.colors), {k: dict(v) for k, v in self.styles.items()},
            self.interval.currentText(), self.dca_box.isChecked(), self.dca_amount.value(),
            self.ma_box.isChecked(), self.ma_edit.text(), self.ma_type.currentText(),
        )  # fmt: skip

    def _save_preset_dialog(self) -> None:
        if not self.keys:
            self.note.setText("Adicione ativos ao gráfico antes de salvar um preset.")
            return
        name, ok = QInputDialog.getText(self, "Salvar preset", "Nome do preset:")
        if ok and name.strip():
            self.save_preset(name.strip())

    def save_preset(self, name: str) -> None:
        self.presets = [p for p in self.presets if p.name != name] + [self.current_preset(name)]
        self._presets_updated()

    def delete_preset(self, name: str) -> None:
        self.presets = [p for p in self.presets if p.name != name]
        self._presets_updated()

    def _presets_updated(self) -> None:
        self.preset_box.set_presets([p.name for p in self.presets])
        self.presets_changed.emit([p.__dict__.copy() for p in self.presets])

    def load_preset(self, name: str) -> None:
        preset = next((p for p in self.presets if p.name == name), None)
        if preset is not None:
            self.apply_preset(preset)

    def apply_preset(self, preset: Preset) -> None:
        for box, value in (
            (self.log_box, preset.log),
            (self.candle_box, preset.candles),
            (self.tr_box, preset.total_return),
        ):
            box.blockSignals(True)
            box.setChecked(value)
            box.blockSignals(False)
        self.base.set_mode(preset.base)
        self.interval.blockSignals(True)
        self.interval.setCurrentIndex(max(0, self.interval.findText(preset.interval)))
        self.interval.blockSignals(False)
        self.dca_amount.blockSignals(True)
        self.dca_amount.setValue(float(preset.contribution_amount))
        self.dca_amount.blockSignals(False)
        self.dca_box.blockSignals(True)
        self.dca_box.setChecked(bool(preset.contributions))
        self.dca_box.blockSignals(False)
        self._dca_enable(bool(preset.contributions))
        for w in (self.ma_box, self.ma_edit, self.ma_type):
            w.blockSignals(True)
        self.ma_box.setChecked(bool(preset.moving_averages))
        self.ma_edit.setText(preset.ma_periods)
        self.ma_type.setCurrentIndex(max(0, self.ma_type.findText(preset.ma_type)))
        for w in (self.ma_box, self.ma_edit, self.ma_type):
            w.blockSignals(False)
        self._ma_enable(bool(preset.moving_averages))
        self.periods.select(preset.period)
        self.clear()
        for key in preset.keys:
            self.add_key(key)
        self.colors.update({k: c for k, c in preset.colors.items() if k in self.keys})
        self.styles.update({k: dict(v) for k, v in preset.styles.items() if k in self.keys})
        self._refresh_chips()
        self.redraw()

    # desenho ------------------------------------------------------------------------------
    def _sync_views(self) -> None:
        self.vb2.setGeometry(self.pi.vb.sceneBoundingRect())
        self.vb2.linkedViewChanged(self.pi.vb, self.vb2.XAxis)

    def _dca_enable(self, on: bool) -> None:
        """Com aportes, base 100 e candles não se aplicam; o valor do aporte sim."""
        self.dca_amount.setEnabled(on)
        self.base.setEnabled(not on)
        self.candle_box.setEnabled(not on)

    def _dca_toggled(self, on: bool) -> None:
        self._dca_enable(on)
        self.redraw()

    def _close_of(self, item: Item) -> pd.Series:
        if self.tr_box.isChecked() and item.total_return is not None:
            return item.total_return
        return item.close

    def bar_interval(self) -> str:
        """D, W ou M: escolhido, ou pelo período (Auto)."""
        choice = self.interval.currentText()
        if choice != "Auto":
            return INTERVALS[choice]
        days = self.periods.days or 99999
        return "D" if days <= 2 * 365 else ("W" if days <= 10 * 365 else "M")

    def redraw(self) -> None:
        if not shiboken6.isValid(self.pi) or not shiboken6.isValid(self.pi.vb):
            return  # widget fechado antes de um carregamento terminar
        self.pi.clear()
        self.vb2.clear()
        self.legend.clear()
        self.cross.set_series({})
        ready = [k for k in self.keys if k in self.items]
        problems = [f"{label_of(k)}: {self.errors[k]}" for k in self.keys if k in self.errors]
        loading = [label_of(k) for k in self.keys if k in self._pending]
        if not ready:
            self.pi.hideAxis("right")
            self.note.setText(
                " · ".join(problems)
                or ("Carregando " + ", ".join(loading) + "…" if loading else " ")
            )
            return
        items = {k: self.items[k] for k in ready}
        end = max(i.close.index[-1] for i in items.values())
        levels = [k for k in ready if not items[k].is_rate]
        rates = [k for k in ready if items[k].is_rate]
        if self.dca_box.isChecked():
            self._redraw_contributions(items, levels, rates, end, problems, loading)
            return
        mode = self.base.mode
        if len(levels) > 1 and mode == plotkit.BASE_NONE:
            mode = plotkit.BASE_PERIOD  # vários preços: precisa de base comum
        candle_key = levels[0] if (len(levels) == 1 and self.candle_box.isChecked()
                                   and items[levels[0]].ohlc is not None and not self.tr_box.isChecked()) else None  # fmt: skip
        log = self.log_box.isChecked()
        bar = self.bar_interval()
        rule = ind.RULES[bar]

        def resample(series: pd.Series) -> pd.Series:
            return series if rule is None else series.resample(rule).last().dropna()

        # 1) séries inteiras (para navegar além do período), na base escolhida; o período só
        #    define a janela visível e o ponto da base "100 no período"
        lines: list[tuple[str, pd.Series, bool]] = []  # (chave, série, é taxa)
        scales: dict[str, float] = {}
        view_start: pd.Timestamp | None = None
        for k in levels:
            full = self._close_of(items[k])
            clip = resample(plotkit.clip_period(full, self.periods.days, end))
            if clip.empty:
                continue
            s = resample(full)
            scale = 1.0
            if mode == plotkit.BASE_PERIOD:
                scale = 100.0 / float(clip.iloc[0])
            elif mode == plotkit.BASE_SERIES:
                scale = 100.0 / float(full.iloc[0])
            scales[k] = scale
            lines.append((k, s * scale, False))
            view_start = clip.index[0] if view_start is None else min(view_start, clip.index[0])
            if log and not bool((s > 0).all()):
                log = False
        for k in rates:
            clip = resample(plotkit.clip_period(items[k].close, self.periods.days, end))
            if not clip.empty:
                lines.append((k, resample(items[k].close), True))
                view_start = clip.index[0] if view_start is None else min(view_start, clip.index[0])
        if not lines:
            self.note.setText("Sem dados no período escolhido.")
            return
        # 2) eixo de pregões: união das datas dos itens (sem fins de semana/feriados vazios);
        #    item sem pregão num dia repete o último valor (como as comparações do TradingView)
        dates = pd.DatetimeIndex(sorted(set().union(*(s.index for _k, s, _r in lines))))
        axis = self.pi.getAxis("bottom")
        if isinstance(axis, plotkit.SessionAxis):
            axis.set_dates(dates)
        on_right = bool(levels)
        drawn: dict[str, tuple[pd.Series, str]] = {}
        for k, s, is_rate in lines:
            aligned = s.reindex(dates).ffill()
            aligned = aligned[(aligned.index >= s.index[0]) & (aligned.index <= s.index[-1])]
            x = plotkit.positions(pd.DatetimeIndex(aligned.index), dates)
            color = self.colors[k]
            if not is_rate:
                label = items[k].label
                if k == candle_key:
                    o = items[k].ohlc
                    assert o is not None
                    o = ind.resample_ohlc(o, bar).reindex(s.index)
                    sc = scales[k]
                    # em escala log o gráfico trabalha em log10(y): o candle vai já convertido
                    conv = (
                        (lambda a: np.log10(np.where(a > 0, a, np.nan))) if log else (lambda a: a)
                    )
                    self.pi.addItem(CandlestickItem(
                        plotkit.positions(pd.DatetimeIndex(s.index), dates),
                        conv(o["open"].to_numpy() * sc), conv(o["high"].to_numpy() * sc),
                        conv(o["low"].to_numpy() * sc), conv(s.to_numpy()), 1.0,
                    ))  # fmt: skip
                    self.legend.addItem(pg.PlotDataItem(pen=pg.mkPen(color)), label)
                else:
                    self.pi.plot(x, aligned.to_numpy(), pen=self._pen(k), name=label)
            else:
                style = Qt.PenStyle.DashLine if on_right else Qt.PenStyle.SolidLine
                curve = pg.PlotDataItem(
                    x, aligned.to_numpy(), pen=pg.mkPen(color, width=1.5, style=style)
                )
                label = items[k].label + (" (% · eixo dir.)" if on_right else " (%)")
                (self.vb2 if on_right else self.pi).addItem(curve)
                self.legend.addItem(curve, label)
            drawn[label] = (s, color)
        ma_note = self._draw_moving_averages(levels, lines, dates, items, drawn)
        self.pi.setLogMode(y=log)
        if on_right and rates:
            self.pi.showAxis("right")
            self.vb2.enableAutoRange()
            self._sync_views()
        else:
            self.pi.hideAxis("right")
        self.cross.set_series(drawn)
        self.cross.attach()
        # janela visível = período escolhido; o resto da série fica carregado (arrastar/zoom)
        first = view_start if view_start is not None else dates[0]
        x0 = float(min(dates.searchsorted(first), len(dates) - 1))
        x1 = float(len(dates) - 1)
        self.pi.getViewBox().setAutoVisible(y=True)
        self.pi.setXRange(x0, x1 + max(1.0, (x1 - x0) * 0.01), padding=0)
        self.pi.enableAutoRange(axis="y")
        parts = [f"{first:%d/%m/%Y} a {end:%d/%m/%Y}"]
        if levels and mode != plotkit.BASE_NONE:
            parts.append(
                "preços e índices em " + plotkit.base_description(mode, first).split(" (")[0]
            )
        if rates and levels:
            parts.append("taxas (tracejadas) no eixo da direita, em %")
        if ma_note:
            parts.append(ma_note)
        if self.tr_box.isChecked():
            with_tr = [items[k].label for k in levels if items[k].total_return is not None]
            parts.append(
                "retorno total: "
                + (", ".join(with_tr) if with_tr else "nenhum ativo com proventos na base")
            )
        parts += problems
        if loading:
            parts.append("carregando " + ", ".join(loading) + "…")
        self.note.setText(" · ".join(parts))
        self._refresh_chip_labels(items)

    def _draw_moving_averages(
        self,
        levels: list[str],
        lines: list[tuple[str, pd.Series, bool]],
        dates: pd.DatetimeIndex,
        items: dict[str, Item],
        drawn: dict[str, tuple[pd.Series, str]],
    ) -> str:
        """Médias móveis do ativo em foco, calculadas sobre a série inteira (sem buraco no
        início do período) e na mesma base da linha do ativo."""
        periods = self.ma_periods()
        drawn_levels = [k for k, _s, is_rate in lines if not is_rate]
        key = self._ma_target(drawn_levels) if self.ma_box.isChecked() else None
        if key is None or not periods:
            return ""
        series = next(s for k, s, _r in lines if k == key)  # já na base e no intervalo
        kind = self.ma_type.currentText()
        fn = ind.sma if kind == "MMS" else ind.ema
        for color, n in zip(MA_COLORS, periods, strict=False):
            ma = fn(series, n).dropna()
            if ma.empty:
                continue
            aligned = ma.reindex(dates).ffill()
            aligned = aligned[(aligned.index >= ma.index[0]) & (aligned.index <= ma.index[-1])]
            label = f"{kind} {n} · {items[key].label}"
            self.pi.plot(
                plotkit.positions(pd.DatetimeIndex(aligned.index), dates),
                aligned.to_numpy(),
                pen=pg.mkPen(color, width=1.1),
                name=label,
            )
            drawn[label] = (ma, color)
        return f"médias ({kind} {', '.join(map(str, periods))}) de {items[key].label}"

    def _redraw_contributions(
        self,
        items: dict[str, Item],
        levels: list[str],
        rates: list[str],
        end: pd.Timestamp,
        problems: list[str],
        loading: list[str],
    ) -> None:
        """Aportes mensais: saldo de cada ativo com aporte fixo no 1º pregão de cada mês, desde o
        início do período (o mesmo para todos: o mais tardio entre o período e o começo de cada
        série), e o total aportado tracejado."""
        self.pi.hideAxis("right")
        amount = float(self.dca_amount.value())
        skipped = [items[k].label for k in rates]
        fulls = {k: self._close_of(items[k]).dropna() for k in levels}
        fulls = {k: s for k, s in fulls.items() if not s.empty}
        notes: list[str] = []
        if skipped:
            notes.append("fora dos aportes (taxa, não preço): " + ", ".join(skipped))
        if not fulls:
            self.note.setText(
                " · ".join(
                    [
                        "Aportes mensais: nenhum item com preço ou índice no gráfico",
                        *notes,
                        *problems,
                    ]
                )
            )
            return
        days = self.periods.days
        period_start = end - pd.Timedelta(days=days) if days else None
        latest_first = max(s.index[0] for s in fulls.values())
        start = max(period_start, latest_first) if period_start is not None else latest_first
        if period_start is None or latest_first > period_start:
            notes.append(f"início comum das séries: {latest_first:%d/%m/%Y}")
        results: dict[str, MonthlyContributions] = {}
        for k, s in fulls.items():
            r = monthly_contributions(s, amount, start)
            if len(r.balance):
                results[k] = r
        if not results:
            self.note.setText("Sem dados no período escolhido.")
            return
        rule = ind.RULES[self.bar_interval()]

        def resample(series: pd.Series) -> pd.Series:
            return series if rule is None else series.resample(rule).last().dropna()

        shown = {k: resample(r.balance) for k, r in results.items()}
        invested = resample(
            pd.concat([r.invested for r in results.values()], axis=1).ffill().max(axis=1)
        )
        dates = pd.DatetimeIndex(
            sorted(set(invested.index).union(*(s.index for s in shown.values())))
        )
        axis = self.pi.getAxis("bottom")
        if isinstance(axis, plotkit.SessionAxis):
            axis.set_dates(dates)
        log = self.log_box.isChecked()
        drawn: dict[str, tuple[pd.Series, str]] = {}
        for k, s in shown.items():
            aligned = s.reindex(dates).ffill()
            aligned = aligned[aligned.index >= s.index[0]]
            x = plotkit.positions(pd.DatetimeIndex(aligned.index), dates)
            self.pi.plot(x, aligned.to_numpy(), pen=self._pen(k), name=items[k].label)
            drawn[items[k].label] = (s, self.colors[k])
        inv = invested.reindex(dates).ffill().dropna()
        self.pi.plot(
            plotkit.positions(pd.DatetimeIndex(inv.index), dates),
            inv.to_numpy(),
            pen=pg.mkPen(theme.MUTED, width=1.2, style=Qt.PenStyle.DashLine),
            name="Total aportado",
        )
        drawn["Total aportado"] = (invested, theme.MUTED)
        self.pi.setLogMode(y=log)
        self.cross.set_series(drawn)
        self.cross.attach()
        self.pi.enableAutoRange()
        first = min(r.balance.index[0] for r in results.values())
        lines = []
        for k, r in results.items():
            sym = "US$" if items[k].unit == "USD" else "R$"
            gain_pct = r.gain / r.total_invested * 100 if r.total_invested else float("nan")
            irr = f"{fmt.num(r.irr_pa * 100, 2)}% a.a." if np.isfinite(r.irr_pa) else "—"
            lines.append(
                f"<span style='color:{self.colors[k]}'><b>{html.escape(items[k].label)}</b></span>: "
                f"saldo <b>{sym} {fmt.num(r.final, 0)}</b> · aportado {sym} "
                f"{fmt.num(r.total_invested, 0)} ({len(r.contribution_dates)}×) · ganho "
                f"{'−' if r.gain < 0 else '+'}{sym} {fmt.num(abs(r.gain), 0)} "
                f"({fmt.signed_pct(gain_pct, 1)}) · TIR {irr}"
            )
        head = [
            f"Aportes mensais de {fmt.num(amount, 0)} (1º pregão do mês) de {first:%d/%m/%Y} "
            f"a {end:%d/%m/%Y}",
            *notes,
        ]
        if self.tr_box.isChecked():
            head.append("proventos reinvestidos onde a base tem")
        head += problems
        if loading:
            head.append("carregando " + ", ".join(loading) + "…")
        self.note.setText(html.escape(" · ".join(head)) + "<br>" + "<br>".join(lines))
        self._refresh_chip_labels(items)

    def _refresh_chip_labels(self, items: dict[str, Item]) -> None:
        for i in range(self.chips_lay.count()):
            layout_item = self.chips_lay.itemAt(i)
            chip = layout_item.widget() if layout_item is not None else None
            if isinstance(chip, Chip) and chip.key in items:
                chip.name.setText(items[chip.key].label)


def describe_items(keys: list[str]) -> str:
    """Texto curto com os itens (para títulos e testes)."""
    return ", ".join(label_of(k) for k in keys)


__all__ = ["ChartWorkspace", "Preset", "browser_tabs", "describe_items", "np"]
