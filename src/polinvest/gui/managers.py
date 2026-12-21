"""Sub-aba Gestores: compara gestores consolidando a nota dos fundos de cada um."""

from __future__ import annotations

import html
from typing import Any

import numpy as np
import pandas as pd
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHeaderView, QLabel, QTableView, QVBoxLayout, QWidget

from polinvest import fmt
from polinvest.gui import theme
from polinvest.gui.multisort import SortBar, SortKeys, clicked_keys, header_label, sort_frame

Index = QModelIndex | QPersistentModelIndex
ASC_FIRST = frozenset({"brand", "taxa", "low"})  # 1º clique: do menor para o maior
DEFAULT_SORT: SortKeys = [("nota", False), ("pl", False)]
SHRINK = 5  # fundos "médios" somados a cada gestor: poucos fundos não bastam para liderar

COLUMNS = [  # coluna, título, formato, dica
    ("brand", "Gestor", "text", "Marca do gestor (agrupa as gestoras do mesmo grupo). Duplo clique abre os fundos dele."),
    ("fundos", "Fundos", "int", "Fundos do gestor na lista filtrada"),
    ("nota", "Nota", "num1", "Nota consolidada de 0 a 10: média das notas dos fundos, puxada para a média geral "
     f"quando o gestor tem poucos fundos com nota (como se tivesse mais {SHRINK} fundos medianos)."),
    ("nota_media", "Média", "num1", "Média simples das notas dos fundos com nota"),
    ("nota_pl", "Pond. PL", "num1", "Média das notas ponderada pelo patrimônio de cada fundo"),
    ("com_nota", "c/ nota", "int", "Fundos com nota (12 meses de cota, pares suficientes e dados confiáveis)"),
    ("top", "★4–5", "pct0", "Parte dos fundos com nota que têm 4 ou 5 estrelas"),
    ("low", "★1–2", "pct0", "Parte dos fundos com nota que têm 1 ou 2 estrelas"),
    ("pl", "PL R$ bi", "bi", "Patrimônio somado, em bilhões de reais"),
    ("taxa", "Taxa", "fee", "Taxa de administração média, ponderada pelo patrimônio (% a.a.)"),
    ("excess", "vs índ.", "pctp", "Mediana do retorno em 12 meses menos o do índice de comparação de cada fundo"),
    ("tipos", "Tipos principais", "text", "Tipos efetivos mais comuns entre os fundos do gestor"),
]  # fmt: skip


def manager_table(df: pd.DataFrame) -> pd.DataFrame:
    """Uma linha por gestor (coluna ``_brand`` de ``df``) com as notas consolidadas."""
    cols = [c for c, *_ in COLUMNS]
    if df.empty or "_brand" not in df:
        return pd.DataFrame(columns=cols)
    d = df[df["_brand"].fillna("") != ""].copy()
    score = pd.to_numeric(d.get("score"), errors="coerce") * 10
    if "suspeito" in d:
        score = score.where(~d["suspeito"].fillna(False).astype(bool))
    d["_s"] = score
    stars = pd.to_numeric(d.get("stars"), errors="coerce").where(score.notna())
    d["_top"] = (stars >= 4).astype(float).where(score.notna())
    d["_low"] = (stars <= 2).astype(float).where(score.notna())
    pl = pd.to_numeric(d.get("pl"), errors="coerce").fillna(0.0)
    d["_pl"] = pl
    d["_spl"] = d["_s"] * pl
    d["_wpl"] = pl.where(d["_s"].notna(), 0.0)
    fee = pd.to_numeric(d.get("taxa_total", d.get("taxa_adm")), errors="coerce")  # com investidos
    d["_fpl"] = fee * pl
    d["_fw"] = pl.where(fee.notna(), 0.0)
    g = d.groupby("_brand")
    out = pd.DataFrame({
        "fundos": g.size(), "com_nota": g["_s"].count(), "nota_media": g["_s"].mean(),
        "top": g["_top"].mean(), "low": g["_low"].mean(), "pl": g["_pl"].sum() / 1e9,
        "nota_pl": g["_spl"].sum() / g["_wpl"].sum().replace(0, np.nan),
        "taxa": g["_fpl"].sum() / g["_fw"].sum().replace(0, np.nan),
        "excess": g["excess_12m"].median() if "excess_12m" in d else np.nan,
    })  # fmt: skip
    overall = float(d["_s"].mean()) if d["_s"].notna().any() else np.nan
    n = out["com_nota"]
    out["nota"] = ((out["nota_media"].fillna(0) * n + overall * SHRINK) / (n + SHRINK)).where(n > 0)
    if "tipo" in d:

        def mix(s: pd.Series) -> str:
            share = s.value_counts(normalize=True).head(3)
            return ", ".join(f"{t} {v * 100:.0f}%" for t, v in share.items())

        out["tipos"] = g["tipo"].agg(mix)
    else:
        out["tipos"] = ""
    out = out.reset_index().rename(columns={"_brand": "brand"})
    return out.sort_values(["nota", "pl"], ascending=[False, False], na_position="last")[
        cols
    ].reset_index(drop=True)


class ManagersModel(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self.df = pd.DataFrame(columns=[c for c, *_ in COLUMNS])
        self.sort_keys: SortKeys = []

    def set_frame(self, df: pd.DataFrame) -> None:
        self.beginResetModel()
        self.df = sort_frame(df, self.sort_keys or DEFAULT_SORT).reset_index(drop=True)
        self.endResetModel()

    def set_sort(self, keys: SortKeys) -> None:
        self.sort_keys = list(keys)
        self.set_frame(self.df)
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(COLUMNS) - 1)

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.df)

    def columnCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return len(COLUMNS)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation != Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return header_label(COLUMNS[section][1], COLUMNS[section][0], self.sort_keys)
        if role == Qt.ItemDataRole.ToolTipRole:
            return (COLUMNS[section][3] + "<br><i>Clique: ordena · Shift+clique: acrescenta critério "
                    "(até 4) · Ctrl+clique: tira</i>")  # fmt: skip
        return None

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        col, _t, kind, _tip = COLUMNS[index.column()]
        v = self.df.iloc[index.row()][col]
        missing = v is None or (isinstance(v, float) and np.isnan(v))
        if role == Qt.ItemDataRole.DisplayRole:
            if missing:
                return "—"
            if kind == "num1":
                return fmt.num(float(v), 1)
            if kind == "int":
                return fmt.num(float(v), 0)
            if kind == "pct0":
                return f"{float(v) * 100:.0f}%"
            if kind == "bi":
                return fmt.num(float(v), 1)
            if kind == "fee":
                return fmt.num(float(v), 2) + "%"
            if kind == "pctp":
                return fmt.signed_pct(float(v) * 100, 1)
            return str(v)
        if role == Qt.ItemDataRole.TextAlignmentRole and kind != "text":
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole and not missing:
            if col == "nota":
                return QColor("#e3b341")
            if kind == "pctp":
                return QColor(theme.UP if float(v) >= 0 else theme.DOWN)
        if role == Qt.ItemDataRole.ToolTipRole and col == "brand":
            return f"<b>{html.escape(str(v))}</b><br><i>Duplo clique: abre a lista com os fundos deste gestor</i>"
        return None

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        self.set_sort([(COLUMNS[column][0], order == Qt.SortOrder.AscendingOrder)])


class ManagersView(QWidget):
    open_manager = Signal(str)  # marca do gestor → lista de fundos filtrada

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 0)
        self.info = QLabel(" ")
        self.info.setObjectName("muted")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.sort_bar = SortBar("maior nota consolidada")
        self.sort_bar.changed.connect(self.set_sort)
        lay.addWidget(self.sort_bar)
        self.model = ManagersModel()
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.horizontalHeader().setSectionsClickable(True)
        self.table.horizontalHeader().sectionClicked.connect(self._header_clicked)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(24)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setStretchLastSection(True)  # "Tipos principais" fica com a sobra
        self.sort_bar.show_keys([], {})
        self.table.setColumnWidth(0, 230)
        for i in range(1, len(COLUMNS) - 1):
            self.table.setColumnWidth(i, 66)
        self.table.doubleClicked.connect(self._double)
        lay.addWidget(self.table, 1)

    def set_funds(self, df: pd.DataFrame) -> None:
        table = manager_table(df)
        self.model.set_frame(table)
        rated = int(table["com_nota"].sum()) if not table.empty else 0
        self.info.setText(
            f"{len(table):,} gestores · {rated:,} fundos com nota na lista filtrada (os filtros da "
            "esquerda e a busca valem aqui). Nota consolidada: média das notas dos fundos, puxada "
            f"para a média geral quando há poucos fundos (+{SHRINK} medianos). Duplo clique abre os "
            "fundos do gestor.".replace(",", ".")
        )

    def set_sort(self, keys: SortKeys) -> None:
        self.model.set_sort(keys)
        self.sort_bar.show_keys(keys, {c: t for c, t, *_ in COLUMNS})

    def _header_clicked(self, section: int) -> None:
        self.set_sort(clicked_keys(self.model.sort_keys, COLUMNS[section][0], ASC_FIRST))

    def _double(self, index: QModelIndex) -> None:
        if index.isValid():
            self.open_manager.emit(str(self.model.df.iloc[index.row()]["brand"]))
