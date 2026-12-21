"""Seletor de ativos para montar uma carteira: lista com pesos, busca e atalhos.

Reutilizado pelo simulador, pelo perfil e pelo otimizador. A busca (``search_assets``) é rápida
o bastante para rodar na thread da interface; o universo padrão com dado disponível deve ser
calculado fora dela pelo dono da tela e entregue com :meth:`AssetPicker.set_universe`.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QLocale, QStringListModel, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCompleter,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from polinvest import fmt
from polinvest.data.store import DataStore
from polinvest.gui import icons, theme
from polinvest.market.universe import DEFAULT_UNIVERSE, Asset, asset_for, search_assets

SearchFn = Callable[[str], list[Asset]]
_SUM_TOLERANCE = 0.05  # p.p.: soma considerada 100%


class _Row:
    def __init__(self, asset: Asset, weight_pct: float, parent: QWidget) -> None:
        self.asset = asset
        self.name = QLabel(asset.label, parent)
        tip = f"<b>{asset.label}</b><br>{asset.group} · {asset.currency} · <code>{asset.key}</code>"
        if asset.note:
            tip += f"<br>{asset.note}"
        if asset.proxy:
            tip += f"<br>Histórico alongado com {asset.proxy} menos {fmt.num(asset.proxy_fee, 2)}% a.a."
        self.name.setToolTip(tip)
        self.group = QLabel(asset.group, parent)
        self.group.setStyleSheet(f"color: {theme.MUTED}; font-size: 9pt;")
        self.spin = QDoubleSpinBox(parent)
        self.spin.setRange(0.0, 100.0)
        self.spin.setDecimals(1)
        self.spin.setSingleStep(5.0)
        self.spin.setSuffix(" %")
        self.spin.setLocale(QLocale(QLocale.Language.Portuguese, QLocale.Country.Brazil))
        self.spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.spin.setValue(weight_pct)
        self.spin.setToolTip("Peso do ativo na carteira (passo de 5%)")
        self.remove = QPushButton(parent)
        self.remove.setObjectName("periodButton")
        self.remove.setFixedWidth(34)
        icons.decorate(self.remove, "clear", "Remover", f"Tira {asset.label} da carteira.")
        self.remove.setCursor(Qt.CursorShape.PointingHandCursor)

    def widgets(self) -> list[QWidget]:
        return [self.name, self.group, self.spin, self.remove]


class AssetPicker(QWidget):
    """Lista de ativos com peso (em %), busca com sugestões e atalhos de preenchimento.

    API: :meth:`weights` (frações), :meth:`set_weights`, sinal ``changed``."""

    changed = Signal()

    def __init__(
        self,
        store: DataStore | None = None,
        *,
        search: SearchFn | None = None,
        universe: list[Asset] | None = None,
        enable_yahoo: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._enable_yahoo = enable_yahoo
        self._search_fn = search
        self._universe = list(universe) if universe is not None else list(DEFAULT_UNIVERSE)
        self._rows: list[_Row] = []
        self._found: dict[str, Asset] = {}
        self._muted = False

        self.search = QLineEdit(self)
        self.search.setPlaceholderText("Acrescentar ativo: código, índice, fundo (nome ou CNPJ)…")
        self.search.setClearButtonEnabled(True)
        self.search.setToolTip(
            icons.tip(
                "Buscar ativo",
                "Séries da base (CDI, IMA-B, Ibovespa…), ETFs, ações e FIIs da B3 e fundos "
                "(pelo nome ou CNPJ).",
                "Escolha uma sugestão ou tecle Enter para a primeira.",
            )
        )
        self._model = QStringListModel(self)
        self._completer = QCompleter(self._model, self)
        self._completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._completer.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self._completer.setMaxVisibleItems(14)
        self.search.setCompleter(self._completer)
        self._completer.activated.connect(self._pick)
        self.search.returnPressed.connect(self._pick_first)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._refresh_suggestions)
        self.search.textEdited.connect(lambda _t: self._timer.start())

        self.default_button = icons.button(
            "Universo padrão",
            "grid",
            "Universo padrão",
            "Um ativo por classe (caixa, renda fixa, ações, imobiliário, exterior, alternativos), "
            "com pesos iguais.",
            "Substitui a lista atual.",
        )
        self.default_button.clicked.connect(self.load_default)
        self.equal_button = icons.button(
            "Pesos iguais",
            "average",
            "Pesos iguais",
            "Divide 100% igualmente entre os ativos da lista.",
        )
        self.equal_button.clicked.connect(self.equalize)
        self.clear_button = icons.button(
            "Limpar", "clear", "Limpar", "Tira todos os ativos da lista."
        )
        self.clear_button.clicked.connect(self.clear)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.search, 1)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        for b in (self.default_button, self.equal_button, self.clear_button):
            buttons.addWidget(b)
        buttons.addStretch(1)

        self._grid_host = QWidget(self)
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(2, 2, 2, 2)
        self._grid.setHorizontalSpacing(8)
        self._grid.setVerticalSpacing(3)
        self._grid.setColumnStretch(0, 1)
        self._empty = QLabel("Nenhum ativo. Use a busca ou o universo padrão.", self._grid_host)
        self._empty.setStyleSheet(f"color: {theme.MUTED};")
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self._grid_host)
        scroll.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)

        self.sum_label = QLabel(self)
        self.sum_label.setToolTip("Soma dos pesos: precisa dar 100%")
        self.count_label = QLabel(self)
        self.count_label.setStyleSheet(f"color: {theme.MUTED};")
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.addWidget(self.count_label)
        foot.addStretch(1)
        foot.addWidget(self.sum_label)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addLayout(top)
        lay.addLayout(buttons)
        lay.addWidget(scroll, 1)
        lay.addLayout(foot)
        self._relayout()

    # --- API --------------------------------------------------------------------------------
    def weights(self) -> dict[str, float]:
        """Pesos em fração (0,25 = 25%), na ordem da lista; inclui ativos com peso zero."""
        return {r.asset.key: r.spin.value() / 100.0 for r in self._rows}

    def assets(self) -> list[Asset]:
        return [r.asset for r in self._rows]

    def total(self) -> float:
        """Soma dos pesos em %."""
        return sum(r.spin.value() for r in self._rows)

    def is_complete(self) -> bool:
        return bool(self._rows) and abs(self.total() - 100.0) <= _SUM_TOLERANCE

    def set_weights(self, weights: dict[str, float], assets: list[Asset] | None = None) -> None:
        """Troca a lista inteira. ``weights`` em frações; ``assets`` dá rótulos já conhecidos."""
        known = {a.key: a for a in [*self._universe, *(assets or [])]}
        self._muted = True
        try:
            self._clear_rows()
            for key, w in weights.items():
                asset = known.get(key) or self._asset_for(key)
                self._add_row(asset, w * 100.0)
        finally:
            self._muted = False
        self._relayout()
        self.changed.emit()

    def set_universe(self, assets: list[Asset]) -> None:
        """Universo padrão com dado disponível (calculado fora da thread da interface)."""
        self._universe = list(assets)

    def add_asset(self, asset: Asset, weight_pct: float = 0.0) -> None:
        """Acrescenta (ou destaca, se já está na lista) um ativo."""
        for r in self._rows:
            if r.asset.key == asset.key:
                r.spin.setFocus()
                r.spin.selectAll()
                return
        self._add_row(asset, weight_pct)
        self._relayout()
        self.changed.emit()

    def remove_asset(self, key: str) -> None:
        for r in list(self._rows):
            if r.asset.key == key:
                self._rows.remove(r)
                for w in r.widgets():
                    self._grid.removeWidget(w)
                    w.deleteLater()
        self._relayout()
        self.changed.emit()

    def load_default(self) -> None:
        n = len(self._universe)
        if n:
            self.set_weights({a.key: 1.0 / n for a in self._universe}, self._universe)
            self.equalize()

    def equalize(self) -> None:
        """Pesos iguais; o resto do arredondamento (0,1%) vai para o primeiro ativo."""
        n = len(self._rows)
        if not n:
            return
        each = round(100.0 / n, 1)
        self._muted = True
        try:
            for r in self._rows:
                r.spin.setValue(each)
            self._rows[0].spin.setValue(round(100.0 - each * (n - 1), 1))
        finally:
            self._muted = False
        self._update_sum()
        self.changed.emit()

    def clear(self) -> None:
        self._clear_rows()
        self._relayout()
        self.changed.emit()

    # --- busca ------------------------------------------------------------------------------
    def _asset_for(self, key: str) -> Asset:
        try:
            return asset_for(key, self._store)
        except Exception:
            return Asset(key, key, "Fundos" if key.startswith("FI:") else "Ações Brasil", "BRL")

    def _run_search(self, text: str) -> list[Asset]:
        if self._search_fn is not None:
            return self._search_fn(text)
        if self._store is None:
            return []
        return search_assets(text, self._store, limit=40, enable_yahoo=self._enable_yahoo)

    @staticmethod
    def _display(a: Asset) -> str:
        return f"{a.label}  ·  {a.group}  ·  {a.key}"

    def _refresh_suggestions(self) -> None:
        text = self.search.text().strip()
        if len(text) < 1:
            self._model.setStringList([])
            return
        try:
            found = self._run_search(text)
        except Exception:
            found = []
        self._found = {self._display(a): a for a in found}
        self._model.setStringList(list(self._found))
        if found and self.search.hasFocus():
            self._completer.complete()

    def _pick(self, display: str) -> None:
        asset = self._found.get(display)
        if asset is None:
            return
        self.add_asset(asset)
        QTimer.singleShot(0, self.search.clear)

    def _pick_first(self) -> None:
        self._timer.stop()
        self._refresh_suggestions()  # garante sugestões do texto atual
        if self._found:
            self._pick(next(iter(self._found)))

    # --- linhas -----------------------------------------------------------------------------
    def _add_row(self, asset: Asset, weight_pct: float) -> None:
        row = _Row(asset, weight_pct, self._grid_host)
        row.spin.valueChanged.connect(self._on_spin)
        row.remove.clicked.connect(lambda _c=False, k=asset.key: self.remove_asset(k))
        self._rows.append(row)

    def _clear_rows(self) -> None:
        for r in self._rows:
            for w in r.widgets():
                self._grid.removeWidget(w)
                w.deleteLater()
        self._rows.clear()

    def _relayout(self) -> None:
        self._grid.removeWidget(self._empty)
        for i, r in enumerate(self._rows):
            for j, w in enumerate(r.widgets()):
                self._grid.addWidget(w, i, j)
        self._empty.setVisible(not self._rows)
        if not self._rows:
            self._grid.addWidget(self._empty, 0, 0, 1, 4)
        self._grid.setRowStretch(len(self._rows) + 1, 1)
        self._update_sum()

    def _on_spin(self, _value: float) -> None:
        self._update_sum()
        if not self._muted:
            self.changed.emit()

    def _update_sum(self) -> None:
        total = self.total()
        ok = self.is_complete()
        color = theme.UP if ok else theme.DOWN
        text = f"Soma: {fmt.num(total, 1)}%"
        if self._rows and not ok:
            diff = 100.0 - total
            text += (
                f"  (faltam {fmt.num(diff, 1)}%)"
                if diff > 0
                else (f"  (sobram {fmt.num(-diff, 1)}%)")
            )
        self.sum_label.setText(text)
        self.sum_label.setStyleSheet(
            f"color: {color if self._rows else theme.MUTED}; font-weight: 600;"
        )
        n = len(self._rows)
        self.count_label.setText(f"{n} ativo{'s' if n != 1 else ''}")
