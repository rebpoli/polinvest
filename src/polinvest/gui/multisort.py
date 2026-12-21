"""Ordenação em vários níveis (até 4 critérios), comum às tabelas de fundos e de gestores.

Clique no cabeçalho: só essa coluna (de novo: inverte). Shift+clique: acrescenta como próximo
critério (já na lista: inverte). Ctrl+clique: tira. Uma barra mostra os critérios em ordem.
"""

from __future__ import annotations

from collections.abc import Callable

import pandas as pd
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

MAX_SORT = 4
SortKeys = list[tuple[str, bool]]  # (coluna, crescente?) na ordem de prioridade
SUP = "¹²³⁴"
HINT = "clique no cabeçalho ordena · Shift+clique acrescenta critério (até 4) · Ctrl+clique tira"


def update_sort(
    keys: SortKeys, col: str, *, add: bool = False, remove: bool = False,
    asc_first: frozenset[str] | set[str] = frozenset(),
) -> SortKeys:  # fmt: skip
    keys = list(keys)
    pos = next((i for i, (c, _a) in enumerate(keys) if c == col), None)
    if remove:
        return [k for k in keys if k[0] != col]
    if add:
        if pos is not None:
            keys[pos] = (col, not keys[pos][1])
        elif len(keys) < MAX_SORT:
            keys.append((col, col in asc_first))
        else:
            keys[-1] = (col, col in asc_first)
        return keys
    if len(keys) == 1 and keys[0][0] == col:
        return [(col, not keys[0][1])]
    return [(col, col in asc_first)]


def sort_frame(
    df: pd.DataFrame, keys: SortKeys, key_map: dict[str, str] | None = None
) -> pd.DataFrame:
    cols, asc = [], []
    for col, a in keys:
        key = (key_map or {}).get(col, col)
        key = key if key in df else col
        if key in df and key not in cols:
            cols.append(key)
            asc.append(a)
    if not cols:
        return df
    return df.sort_values(cols, ascending=asc, na_position="last", kind="stable")


def header_label(title: str, col: str, keys: SortKeys) -> str:
    pos = next((i for i, (c, _a) in enumerate(keys) if c == col), None)
    if pos is None:
        return title
    arrow = "▲" if keys[pos][1] else "▼"
    return f"{title} {SUP[pos] if len(keys) > 1 else ''}{arrow}"


def clicked_keys(keys: SortKeys, col: str, asc_first: frozenset[str] | set[str]) -> SortKeys:
    """Novo conjunto de critérios para um clique no cabeçalho (lê Shift/Ctrl do teclado)."""
    mods = QGuiApplication.keyboardModifiers()
    return update_sort(
        keys, col, asc_first=asc_first,
        add=bool(mods & Qt.KeyboardModifier.ShiftModifier),
        remove=bool(mods & Qt.KeyboardModifier.ControlModifier),
    )  # fmt: skip


class SortBar(QFrame):
    """Barra "Ordem: 1. Nota ▼ ✕ · 2. Taxa ▲ ✕ … Limpar ordem"."""

    changed = Signal(list)  # SortKeys

    def __init__(self, default_text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.default_text = default_text
        self.keys: SortKeys = []
        self.titles: dict[str, str] = {}
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.title = QLabel("Ordem:")
        self.title.setObjectName("muted")
        lay.addWidget(self.title)
        self.chips = QHBoxLayout()
        self.chips.setSpacing(4)
        lay.addLayout(self.chips)
        hint = QLabel(HINT)
        hint.setObjectName("muted")
        lay.addWidget(hint, 1)
        self.clear = QPushButton("Limpar ordem")
        self.clear.setToolTip(f"Tira todos os critérios e volta à ordem padrão ({default_text})")
        self.clear.clicked.connect(lambda: self.changed.emit([]))
        lay.addWidget(self.clear)

    def show_keys(self, keys: SortKeys, titles: dict[str, str]) -> None:
        self.keys, self.titles = list(keys), titles
        while self.chips.count():
            item = self.chips.takeAt(0)
            if item is not None and (w := item.widget()) is not None:
                w.deleteLater()
        for i, (col, asc) in enumerate(keys):
            name = titles.get(col, col)
            chip = QPushButton(f"{i + 1}. {name} {'▲' if asc else '▼'}")
            chip.setToolTip("Clique inverte o sentido (▲ crescente, ▼ decrescente)")
            chip.clicked.connect(self._emit(col, add=True))
            close = QPushButton("✕")
            close.setFixedWidth(24)
            close.setStyleSheet("padding: 0px;")
            close.setToolTip(f"Tira {name} da ordenação")
            close.clicked.connect(self._emit(col, remove=True))
            self.chips.addWidget(chip)
            self.chips.addWidget(close)
        self.title.setText("Ordem:" if keys else f"Ordem: padrão ({self.default_text}) —")
        self.clear.setVisible(bool(keys))

    def _emit(self, col: str, *, add: bool = False, remove: bool = False) -> Callable[[bool], None]:
        def fire(_checked: bool = False) -> None:
            self.changed.emit(update_sort(self.keys, col, add=add, remove=remove))

        return fire
