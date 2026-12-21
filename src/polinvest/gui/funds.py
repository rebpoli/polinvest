"""Sessão Fundos: busca e comparação de fundos de investimento (dados abertos da CVM).

Tabela com os fundos ativos (sem exclusivos): classe, gestor, patrimônio, cotistas, taxa,
risco, retornos (12 meses, 3 e 5 anos), % do CDI, volatilidade e pior queda. Filtros por texto,
classe, público e patrimônio. Clique = "Sobre o ativo" (lâmina); + ou duplo clique = gráfico.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from polinvest import fmt
from polinvest.data.store import DataStore
from polinvest.gui import icons, theme, workers
from polinvest.market.items import FUND_PREFIX

Index = QModelIndex | QPersistentModelIndex

# (coluna do DataFrame, título, formato, dica)
COLUMNS: list[tuple[str, str, str, str]] = [
    ("add", "", "add", "Adicionar ao gráfico"),
    ("name", "Fundo", "text", "Nome na CVM"),
    ("classe", "Classe", "text", "Classificação ANBIMA (ou classe CVM)"),
    ("gestor", "Gestor", "text", ""),
    ("pl", "PL (R$ mi)", "mi", "Patrimônio líquido"),
    ("holders", "Cotistas", "int", ""),
    ("taxa_adm", "Taxa adm.", "fee", "% a.a. (lâmina ou cadastro)"),
    ("risco", "Risco", "int", "1 (menor) a 5 (maior), segundo o próprio gestor"),
    ("ret_12m", "12 meses", "pct", "Retorno da cota (já líquido de taxas, sem impostos)"),
    ("ret_36m_aa", "3 anos a.a.", "pct", ""),
    ("ret_60m_aa", "5 anos a.a.", "pct", ""),
    ("vol_12m", "Vol. 12m", "vol", "Volatilidade anualizada dos retornos diários"),
    ("max_dd_36m", "Pior queda 3a", "vol", "Maior queda desde um pico nos últimos 3 anos"),
    ("dias_resgate", "Resgate", "days", "Dias até o dinheiro (cotização + pagamento)"),
]
PCT_COLS = {"pct", "vol"}


def _fmt(kind: str, v: Any) -> str:
    if v is None or (isinstance(v, float) and v != v):
        return "—"
    if kind == "mi":
        return fmt.num(float(v) / 1e6, 1)
    if kind == "int":
        return fmt.num(float(v), 0)
    if kind == "fee":
        return fmt.num(float(v), 2) + "%"
    if kind == "pct":
        return fmt.signed_pct(float(v) * 100, 1)
    if kind == "vol":
        x = round(float(v) * 100, 1)
        return fmt.num(x if x != 0 else 0.0, 1) + "%"  # sem "-0,0%"
    if kind == "cdi":
        return fmt.num(float(v) * 100, 0) + "%"
    if kind == "days":
        return f"D+{int(v)}"
    return str(v)


class FundsModel(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self.df = pd.DataFrame(columns=[c for c, *_ in COLUMNS] + ["fund_id"])
        self.active: set[str] = set()

    def set_frame(self, df: pd.DataFrame) -> None:
        self.beginResetModel()
        self.df = df.reset_index(drop=True)
        self.endResetModel()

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
            return COLUMNS[section][1]
        if role == Qt.ItemDataRole.ToolTipRole:
            return COLUMNS[section][3] or None
        return None

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        col, _title, kind, _tip = COLUMNS[index.column()]
        row = self.df.iloc[index.row()]
        if kind == "add":
            if role == Qt.ItemDataRole.DisplayRole:
                return "−" if row["fund_id"] in self.active else "+"
            if role == Qt.ItemDataRole.TextAlignmentRole:
                return int(Qt.AlignmentFlag.AlignCenter)
            if role == Qt.ItemDataRole.ToolTipRole:
                return (
                    "Remover do gráfico"
                    if row["fund_id"] in self.active
                    else "Adicionar ao gráfico"
                )
            return None
        v = row.get(col)
        if role == Qt.ItemDataRole.DisplayRole:
            return _fmt(kind, v)
        if role == Qt.ItemDataRole.UserRole:  # ordenação numérica
            return (
                float(v)
                if isinstance(v, (int, float)) and v == v
                else (str(v) if kind == "text" else float("-inf"))
            )
        if role == Qt.ItemDataRole.TextAlignmentRole and kind != "text":
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if (
            role == Qt.ItemDataRole.ForegroundRole
            and kind == "pct"
            and isinstance(v, float)
            and v == v
        ):
            return QColor(theme.UP if v >= 0 else theme.DOWN)
        if role == Qt.ItemDataRole.ToolTipRole and kind == "text":
            return str(v)
        return None

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        col, _t, kind, _tip = COLUMNS[column]
        if kind == "add":
            return
        self.beginResetModel()
        self.df = self.df.sort_values(
            col, ascending=order == Qt.SortOrder.AscendingOrder, na_position="last", kind="stable"
        ).reset_index(drop=True)
        self.endResetModel()


PL_OPTIONS = [
    ("PL: todos", 0.0),
    ("PL ≥ R$ 10 mi", 1e7),
    ("PL ≥ R$ 100 mi", 1e8),
    ("PL ≥ R$ 1 bi", 1e9),
]
PUBLIC_OPTIONS = ["Público: todos", "Público geral", "Previdência", "Qualificado", "Profissional"]
# regex sobre a coluna "publico"; previdência conta como público geral (qualquer um entra pelo plano)
PUBLIC_MATCH = {
    "Público geral": "geral|previd",
    "Previdência": "previd",
    "Qualificado": "qualific",
    "Profissional": "profission",
}
MAX_ROWS = 3000  # mostra os maiores; os filtros refinam


def fold(text: str) -> str:
    """Maiúsculas sem acentos ("Itaú" → "ITAU"), para a busca."""
    norm = unicodedata.normalize("NFKD", text.upper())
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def haystack(df: pd.DataFrame) -> pd.Series:
    return (
        df["name"].fillna("") + " " + df["gestor"].fillna("") + " " + df["classe"].fillna("")
    ).map(fold)


def search_mask(df: pd.DataFrame, text: str) -> pd.Series:
    """Todas as palavras precisam aparecer, em qualquer ordem, no nome, gestor, classe ou CNPJ.
    Cada palavra casa com o início de uma palavra ("priv" acha "PRIVILÈGE"; "di" não acha "MÉDIA").
    Sem diferença de acentos e maiúsculas; pontuação do CNPJ é ignorada."""
    hay = (
        df["name"].fillna("") + " " + df["gestor"].fillna("") + " " + df["classe"].fillna("")
    ).map(fold)
    ids = df["fund_id"].fillna("")
    mask = pd.Series(True, index=df.index)
    for word in fold(text).split():
        digits = "".join(ch for ch in word if ch.isdigit())
        hit = hay.str.contains(r"(?<![A-Z0-9])" + re.escape(word), regex=True)  # início de palavra
        if len(digits) >= 4 and len(digits) == len("".join(ch for ch in word if ch.isalnum())):
            hit |= ids.str.contains(digits, regex=False)
        mask &= hit
    return mask


def filter_funds(
    df: pd.DataFrame,
    text: str = "",
    classe: str = "",
    publico: str = "",
    min_pl: float = 0.0,
    lamina_only: bool = False,
) -> pd.DataFrame:
    out = df
    if text.strip():
        out = out[search_mask(out, text)]
    if classe:
        out = out[out["classe"] == classe]
    if publico in PUBLIC_MATCH:
        out = out[
            out["publico"].str.contains(PUBLIC_MATCH[publico], case=False, na=False, regex=True)
        ]
    if min_pl:
        out = out[out["pl"].fillna(0) >= min_pl]
    if lamina_only:
        out = out[out["has_lamina"]]
    return out


class FundsPage(QWidget):
    focused = Signal(str)  # "FI:<id>" → Sobre o ativo
    add_to_chart = Signal(str)
    remove_from_chart = Signal(str)
    update_requested = Signal(list)  # escopo da atualização: ["FUNDOS"]

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        loader: Callable[[], pd.DataFrame] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._loader = loader or self._default_loader
        self.all = pd.DataFrame()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        head = QHBoxLayout()
        title = QLabel("Fundos de investimento")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        self.status = QLabel(" ")
        self.status.setObjectName("muted")
        head.addWidget(self.status, 1)
        self.update_btn = icons.button(
            "Atualizar fundos",
            "refresh",
            "Atualizar só os fundos",
            "Baixa da CVM só o que falta: cotas diárias dos meses novos (e revisa os 2 últimos), "
            "cadastro (semanal) e lâminas. Não mexe nas outras bases. Roda em segundo plano.",
            "A 1ª carga (desde 2015) baixa ~1 GB e leva alguns minutos.",
        )
        self.update_btn.clicked.connect(lambda: self.update_requested.emit(["FUNDOS"]))
        head.addWidget(self.update_btn)
        lay.addLayout(head)

        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(
            "Buscar: palavras em qualquer ordem (nome, gestor, classe ou CNPJ)…"
        )
        self.search.textChanged.connect(self.apply_filters)
        self.classe = QComboBox()
        self.classe.setMinimumWidth(220)
        self.classe.currentIndexChanged.connect(self.apply_filters)
        self.publico = QComboBox()
        self.publico.addItems(PUBLIC_OPTIONS)
        self.publico.setCurrentIndex(1)
        self.publico.currentIndexChanged.connect(self.apply_filters)
        self.min_pl = QComboBox()
        for label, _v in PL_OPTIONS:
            self.min_pl.addItem(label)
        self.min_pl.setCurrentIndex(1)
        self.min_pl.currentIndexChanged.connect(self.apply_filters)
        self.lamina_only = QCheckBox("Só com lâmina")
        self.lamina_only.setToolTip(
            icons.tip(
                "Só fundos com lâmina",
                "Lâmina = documento de fundos oferecidos ao público em geral (taxas, risco, objetivo).",
            )
        )
        self.lamina_only.toggled.connect(self.apply_filters)
        for w in (self.search, self.classe, self.publico, self.min_pl, self.lamina_only):
            bar.addWidget(w)
        lay.addLayout(bar)

        self.model = FundsModel()
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(24)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col, width in {2: 190, 3: 150}.items():
            self.table.setColumnWidth(col, width)
        for col in range(4, len(COLUMNS)):
            self.table.setColumnWidth(col, 74)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setColumnWidth(0, 28)
        self.table.clicked.connect(self._clicked)
        self.table.doubleClicked.connect(self._double)
        self.table.selectionModel().currentRowChanged.connect(self._row_changed)
        lay.addWidget(self.table, 1)
        note = QLabel(
            "Fonte: CVM (informe diário, cadastro e lâminas). Retornos pela cota, já líquidos de taxas e sem "
            "impostos; fundos exclusivos ficam de fora. Rentabilidade passada não garante resultados futuros."
        )
        note.setObjectName("muted")
        note.setWordWrap(True)
        lay.addWidget(note)
        self._loaded_once = False

    def _default_loader(self) -> pd.DataFrame:
        with DataStore(self._db_path) as store:
            return store.funds_table()

    def refresh(self) -> None:
        self.status.setText("Carregando fundos da base local…")
        loader = self._loader

        def task(_p: Callable[[str], None]) -> pd.DataFrame:
            return loader()

        job = workers.Job(task, "carregando a lista de fundos")
        job.signals.done.connect(self._loaded)
        job.signals.failed.connect(lambda m: self.status.setText(f"Falha: {m}"))
        workers.start(job)

    def set_updating(self, on: bool) -> None:
        self.update_btn.setEnabled(not on)
        self.update_btn.setText("Atualizando…" if on else "Atualizar fundos")

    def show_progress(self, text: str) -> None:
        if not self.update_btn.isEnabled():
            self.status.setText(text)

    def ensure_loaded(self) -> None:
        if not self._loaded_once:
            self._loaded_once = True
            self.refresh()

    def _loaded(self, result: object) -> None:
        assert isinstance(result, pd.DataFrame)
        df = result
        if not df.empty:
            df = df.assign(_hay=haystack(df))  # texto de busca preparado uma vez
        self.all = df
        current = self.classe.currentText()
        self.classe.blockSignals(True)
        self.classe.clear()
        self.classe.addItem("Classe: todas")
        counts = df["classe"].replace("", pd.NA).dropna().value_counts()
        for c in counts.index[:80]:
            self.classe.addItem(str(c))
        idx = self.classe.findText(current)
        self.classe.setCurrentIndex(max(idx, 0))
        self.classe.blockSignals(False)
        if df.empty:
            self.status.setText(
                'Nenhum fundo na base. Clique em "Atualizar fundos" (a 1ª carga baixa ~1 GB da CVM).'
            )
        self.apply_filters()

    def apply_filters(self) -> None:
        if self.all.empty:
            self.model.set_frame(self.all)
            return
        classe = self.classe.currentText() if self.classe.currentIndex() > 0 else ""
        df = filter_funds(
            self.all, self.search.text(), classe, self.publico.currentText(),
            PL_OPTIONS[self.min_pl.currentIndex()][1], self.lamina_only.isChecked(),
        )  # fmt: skip
        self.model.set_frame(df.head(MAX_ROWS))
        last = self.all["last_date"].max()
        more = f" (mostrando os {MAX_ROWS} maiores)" if len(df) > MAX_ROWS else ""
        self.status.setText(
            f"{len(df):,} fundos{more} · cotas até {last:%d/%m/%Y}".replace(",", ".")
        )

    def set_active(self, keys: set[str]) -> None:
        self.model.active = {k.removeprefix(FUND_PREFIX) for k in keys if k.startswith(FUND_PREFIX)}
        self.model.layoutChanged.emit()

    def _fund_at(self, index: QModelIndex) -> str | None:
        if not index.isValid() or index.row() >= len(self.model.df):
            return None
        return str(self.model.df.iloc[index.row()]["fund_id"])

    def _row_changed(self, current: QModelIndex, _prev: QModelIndex) -> None:
        fid = self._fund_at(current)
        if fid:
            self.focused.emit(FUND_PREFIX + fid)

    def _clicked(self, index: QModelIndex) -> None:
        fid = self._fund_at(index)
        if fid is None:
            return
        self.focused.emit(FUND_PREFIX + fid)
        if index.column() == 0:
            (self.remove_from_chart if fid in self.model.active else self.add_to_chart).emit(
                FUND_PREFIX + fid
            )

    def _double(self, index: QModelIndex) -> None:
        fid = self._fund_at(index)
        if fid and index.column() != 0 and fid not in self.model.active:
            self.add_to_chart.emit(FUND_PREFIX + fid)
