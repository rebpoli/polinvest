"""Sessão Fundos: busca e comparação de fundos de investimento (dados abertos da CVM).

Tabela com os fundos ativos (sem exclusivos): classe, gestor, patrimônio, cotistas, taxa,
risco, retornos (12 meses, 3 e 5 anos), % do CDI, volatilidade e pior queda. Filtros por texto,
classe, público e patrimônio. Clique ou setas = painel "Sobre" (lâmina e cadastro); + = gráfico; duplo clique = copia a célula.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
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
    ("pl", "PL R$ mi", "mi", "Patrimônio líquido, em milhões de reais"),
    ("holders", "Cotistas", "int", "Número de cotistas"),
    ("taxa_adm", "Taxa", "fee", "% a.a. (lâmina ou cadastro)"),
    ("risco", "Risco", "int", "1 (menor) a 5 (maior), segundo o próprio gestor"),
    ("ret_12m", "12m", "pct", "Retorno em 12 meses da cota (já líquido de taxas, sem impostos)"),
    ("ret_36m_aa", "3a a.a.", "pct", "Retorno de 3 anos, ao ano"),
    ("ret_60m_aa", "5a a.a.", "pct", "Retorno de 5 anos, ao ano"),
    ("vol_12m", "Vol 12m", "vol", "Volatilidade anualizada dos retornos diários"),
    ("max_dd_36m", "Queda 3a", "vol", "Pior queda: maior queda desde um pico nos últimos 3 anos"),
    ("dias_resgate", "Resgate", "days", "Dias até o dinheiro (cotização + pagamento)"),
]
PCT_COLS = {"pct", "vol"}


def format_cnpj(cnpj: str) -> str:
    if len(cnpj) != 14:
        return cnpj
    return f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}"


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
            if col == "name":
                return short_name(str(v))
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
        if role == Qt.ItemDataRole.ToolTipRole:
            if col == "name":
                cnpj = str(row["fund_id"]).split("-")[0]
                return (
                    f"<b>{html.escape(str(v))}</b><br>CNPJ {html.escape(format_cnpj(cnpj))}"
                    f"<br>Gestor: {html.escape(str(row.get('gestor') or '—'))}"
                    f"<br><i>Duplo clique copia o nome</i>"
                )
            if kind == "text":
                return f"{html.escape(str(v))}<br><i>Duplo clique copia</i>"
            return "Duplo clique copia o valor"
        return None

    def copy_text(self, index: Index) -> str:
        """Texto copiado no duplo clique: nome completo (com CNPJ) ou o valor mostrado."""
        col, _t, kind, _tip = COLUMNS[index.column()]
        row = self.df.iloc[index.row()]
        if col == "name":
            return str(row["name"])
        return "" if kind == "add" else str(self.data(index))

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
    hay = df["_hay"] if "_hay" in df else haystack(df)
    ids = df["fund_id"].fillna("")
    mask = pd.Series(True, index=df.index)
    for word in fold(text).split():
        digits = "".join(ch for ch in word if ch.isdigit())
        hit = hay.str.contains(r"(?<![A-Z0-9])" + re.escape(word), regex=True)  # início de palavra
        if len(digits) >= 4 and len(digits) == len("".join(ch for ch in word if ch.isalnum())):
            hit |= ids.str.contains(digits, regex=False)
        mask &= hit
    return mask


# Filtros simples (painel à esquerda). Grupos: dentro do grupo, OU; entre grupos, E.
# Regras sobre classificação ANBIMA, nome e benchmark (texto sem acentos, maiúsculo).
_RF = r"^(?:RENDA FIXA|PREVIDENCIA RF)"
QUICK_GROUPS: list[tuple[str, list[tuple[str, str]]]] = [
    ("Tipo", [
        ("DI / pós-fixado", "Renda fixa que acompanha o CDI/Selic (referenciado DI, simples, pós)."),
        ("Prefixado", "Renda fixa com taxa prefixada (títulos pré, IRF-M)."),
        ("Inflação (IPCA)", "Renda fixa atrelada à inflação (IPCA, IMA-B, NTN-B)."),
        ("Crédito privado", "Renda fixa com títulos de empresas (debêntures, CDBs, crédito livre)."),
        ("Multimercado", "Mistura classes e estratégias (juros, moedas, bolsa); inclui balanceados."),
        ("Ações", "Investe principalmente em ações (bolsa)."),
        ("Exterior e câmbio", "Investe no exterior ou acompanha o dólar."),
        ("Previdência", "Fundos de previdência: você investe por um plano PGBL/VGBL."),
    ]),
    ("Risco (oscilação em 12 meses)", [
        ("Baixo", "Volatilidade anual abaixo de 1,5% (típico de DI e renda fixa curta)."),
        ("Médio", "Volatilidade anual entre 1,5% e 10% (renda fixa longa, inflação, multimercados)."),
        ("Alto", "Volatilidade anual de 10% ou mais (ações, câmbio, multimercados agressivos)."),
    ]),
    ("Histórico", [
        ("3 anos ou mais", "Cota na base há pelo menos 3 anos."),
        ("5 anos ou mais", "Cota na base há pelo menos 5 anos."),
    ]),
]  # fmt: skip
RISK_LIMITS = (0.015, 0.10)
BRAND_GROUP = "Gestor / banco"


def quick_tags(df: pd.DataFrame) -> pd.DataFrame:
    """Uma coluna booleana por filtro simples (nome do filtro → máscara)."""
    classe = df["classe"].fillna("").map(fold)
    text = (df["name"].fillna("") + " " + df["benchmark"].fillna("")).map(fold)
    is_rf = classe.str.contains(_RF, regex=True)

    def has(pattern: str, series: pd.Series = text) -> pd.Series:
        return series.str.contains(pattern, regex=True)

    infl = has(r"IPCA|IMA-?B|\bIMAB|INFLA|NTN-?B|IGP-?M|INPC") | has("INDEXADOS", classe)
    pre = has(r"\bPRE\b|PRE-?FIXAD|PREFIXAD|IRF-?M|JURO PREFIXADO")
    credit = has("CREDITO LIV", classe) | has(r"CREDITO PRIVADO|CRED\.? PRIV|DEBENTURE|INCENTIVAD")
    di = (
        is_rf
        & ~infl
        & ~pre
        & (
            has(r"\bDI\b|CDI|SELIC|REFERENCIADO|POS-?FIXAD|\bPOS\b|SIMPLES|TESOURO SELIC|LFT")
            | has("DURACAO BAIXA|SIMPLES", classe)
        )
    )
    years = (pd.to_datetime(df["last_date"]) - pd.to_datetime(df["first_date"])).dt.days / 365.25
    vol = df["vol_12m"].astype(float)
    lo, hi = RISK_LIMITS
    tags = {
        "DI / pós-fixado": di,
        "Prefixado": is_rf & pre,
        "Inflação (IPCA)": (is_rf | has("PREVIDENCIA RF", classe)) & infl,
        "Crédito privado": is_rf & credit,
        "Multimercado": has(r"^MULTIMERCADO|^PREVIDENCIA MULTIMERCADO|BALANCEADO", classe)
        | (~is_rf & ~has(r"ACOES|CAMBIAL", classe) & has(r"MULTIMERCADO")),
        "Ações": has(r"^ACOES|^PREVIDENCIA ACOES|MONO ACAO|FECHADOS DE ACOES", classe)
        | (~is_rf & has(r"\bACOES\b|\bFIA\b|EQUITY")),
        "Exterior e câmbio": has(r"EXTERIOR|CAMBIAL", classe)
        | has(r"DOLAR|\bUSD\b|S&P|NASDAQ|GLOBAL"),
        "Previdência": df["publico"].fillna("").str.contains("previd", case=False),
        "Baixo": vol < lo,
        "Médio": (vol >= lo) & (vol < hi),
        "Alto": vol >= hi,
        "3 anos ou mais": years >= 3,
        "5 anos ou mais": years >= 5,
    }
    return pd.DataFrame(
        {f"tag:{k}": v.fillna(False).astype(bool) for k, v in tags.items()}, index=df.index
    )


_SKIP_WORDS = {"BANCO", "BCO", "THE"}
_TWO_WORDS = {"SUL", "PORTO", "SANTA", "WEALTH", "BANK", "BNY", "WESTERN", "RIO", "VOTORANTIM"}
BRAND_NAMES = {
    "ITAU": "Itaú", "BB": "Banco do Brasil", "BTG": "BTG Pactual", "BRADESCO": "Bradesco",
    "SANTANDER": "Santander", "CAIXA": "Caixa", "SAFRA": "Safra", "XP": "XP", "SUL AMERICA": "SulAmérica",
    "PORTO SEGURO": "Porto Seguro", "BRASILPREV": "Brasilprev (BB)", "UBS": "UBS", "BNP": "BNP Paribas",
    "SPX": "SPX", "SICREDI": "Sicredi", "SICOOB": "Sicoob", "INTER": "Inter", "BANRISUL": "Banrisul",
    "ICATU": "Icatu", "KINEA": "Kinea (Itaú)", "VERDE": "Verde", "JGP": "JGP", "ARX": "ARX", "G5": "G5",
    "FRANKLIN": "Franklin Templeton", "DAYCOVAL": "Daycoval", "TIVIO": "Tivio (BV)",
}  # fmt: skip


def brand_of(gestor: str) -> str:
    """Marca do gestor ("ITAU UNIBANCO ASSET…" → "Itaú"; "BANCO BRADESCO S.A." → "Bradesco")."""
    words = [w for w in re.split(r"[^A-Z0-9&]+", fold(gestor)) if w]
    while words and words[0] in _SKIP_WORDS:
        words = words[1:]
    if not words:
        return "(não informado)"
    key = " ".join(words[:2]) if words[0] in _TWO_WORDS and len(words) > 1 else words[0]
    return BRAND_NAMES.get(key, key.title())


def short_name(name: str) -> str:
    """Nome sem o "juridiquês" repetido (o nome completo fica na dica e na cópia)."""
    s = f" {name} "
    for long, short in SHORTEN:
        s = re.sub(long, short, s, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", s).strip(" -")


SHORTEN = [
    (r"\s*-?\s*RESPONSABILIDADE\s+LIMITADA\b", ""),
    (r"\s*-?\s*RESP\.?\s+LIMITADA\b", ""),
    (r"\s*-?\s*RESP\.?\s+LIMITA\b", ""),
    (r"FUNDO DE INVESTIMENTO EM COTAS DE FUNDOS DE INVESTIMENTO", "FIC FI"),
    (r"FUNDO DE INVESTIMENTO EM COTAS DE FUNDOS? DE INVESTIMENTO", "FIC FI"),
    (r"FUNDO DE INVESTIMENTO EM COTAS( DE FI)?", "FIC"),
    (r"FUNDO DE INVESTIMENTO FINANCEIRO", "FIF"),
    (r"FUNDO DE INVESTIMENTO", "FI"),
    (r"CLASSE DE INVESTIMENTO EM COTAS", "CIC"),
    (r"CLASSE DE INVESTIMENTO", "CI"),
    (r"PREVIDENCI[AÁ]RI[OA]", "PREV"),
]


def filter_funds(
    df: pd.DataFrame,
    text: str = "",
    classe: str = "",
    publico: str = "",
    min_pl: float = 0.0,
    lamina_only: bool = False,
    quick: dict[str, set[str]] | None = None,
) -> pd.DataFrame:
    out = df
    for group, labels in (quick or {}).items():
        if group == BRAND_GROUP:
            if labels:
                brands = (
                    out["_brand"] if "_brand" in out else out["gestor"].fillna("").map(brand_of)
                )
                out = out[brands.isin(labels)]
            continue
        if labels:
            tagged = out if f"tag:{next(iter(labels))}" in out else out.join(quick_tags(out))
            mask = pd.Series(False, index=out.index)
            for label in labels:
                mask |= tagged[f"tag:{label}"]
            out = out[mask]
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


class QuickFilters(QFrame):
    """Painel à esquerda: filtros simples por tipo, risco e histórico (com contagem)."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sidePanel")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 8)
        lay.setSpacing(4)
        head = QHBoxLayout()
        title = QLabel("Filtros")
        title.setObjectName("sectionTitle")
        head.addWidget(title, 1)
        self.clear_btn = QPushButton("Limpar")
        self.clear_btn.setToolTip("Desmarca todos os filtros simples")
        self.clear_btn.clicked.connect(self.clear)
        head.addWidget(self.clear_btn)
        lay.addLayout(head)
        self.buttons: dict[str, tuple[str, QPushButton]] = {}  # rótulo → (grupo, botão)
        for group, options in QUICK_GROUPS:
            g = QLabel(group)
            g.setObjectName("muted")
            lay.addSpacing(6)
            lay.addWidget(g)
            for label, tip in options:
                b = QPushButton(label)
                b.setCheckable(True)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setToolTip(icons.tip(label, tip))
                b.setStyleSheet("text-align:left; padding:4px 8px")
                b.toggled.connect(lambda _on: self.changed.emit())
                lay.addWidget(b)
                self.buttons[label] = (group, b)
        g = QLabel(BRAND_GROUP)
        g.setObjectName("muted")
        lay.addSpacing(6)
        lay.addWidget(g)
        self.brand_search = QLineEdit()
        self.brand_search.setPlaceholderText("Filtrar gestores…")
        self.brand_search.setClearButtonEnabled(True)
        self.brand_search.textChanged.connect(self._filter_brands)
        lay.addWidget(self.brand_search)
        self.brands = QListWidget()
        self.brands.setToolTip(
            icons.tip(
                BRAND_GROUP, "Marque um ou mais gestores (agrupados pela marca: Itaú, BB, XP…)."
            )
        )
        self.brands.setMinimumHeight(220)
        self.brands.itemChanged.connect(lambda _i: self.changed.emit())
        lay.addWidget(self.brands, 1)
        lay.addSpacing(8)
        hint = QLabel("No mesmo grupo, vale qualquer um marcado; entre grupos, todos.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        lay.addWidget(hint)

    def set_brands(self, counts: pd.Series) -> None:
        """Lista de marcas (mais fundos primeiro), mantendo as já marcadas."""
        checked = self.checked_brands()
        self.brands.blockSignals(True)
        self.brands.clear()
        for brand, n in counts.items():
            item = QListWidgetItem(f"{brand}  ({int(n):,})".replace(",", "."))
            item.setData(Qt.ItemDataRole.UserRole, str(brand))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if brand in checked else Qt.CheckState.Unchecked
            )
            self.brands.addItem(item)
        self.brands.blockSignals(False)
        self._filter_brands(self.brand_search.text())

    def _filter_brands(self, text: str) -> None:
        t = fold(text.strip())
        for i in range(self.brands.count()):
            item = self.brands.item(i)
            item.setHidden(bool(t) and t not in fold(item.text()))

    def checked_brands(self) -> set[str]:
        return {
            str(self.brands.item(i).data(Qt.ItemDataRole.UserRole))
            for i in range(self.brands.count())
            if self.brands.item(i).checkState() == Qt.CheckState.Checked
        }

    def set_brand_checked(self, brand: str, on: bool = True) -> None:
        for i in range(self.brands.count()):
            item = self.brands.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == brand:
                item.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def selected(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        if brands := self.checked_brands():
            out[BRAND_GROUP] = brands
        for label, (group, b) in self.buttons.items():
            if b.isChecked():
                out.setdefault(group, set()).add(label)
        return out

    def set_counts(self, counts: dict[str, int]) -> None:
        for label, (_g, b) in self.buttons.items():
            n = counts.get(label)
            b.setText(label if n is None else f"{label}  ({n:,})".replace(",", "."))

    def clear(self) -> None:
        for _g, b in self.buttons.values():
            b.blockSignals(True)
            b.setChecked(False)
            b.blockSignals(False)
        self.brands.blockSignals(True)
        for i in range(self.brands.count()):
            self.brands.item(i).setCheckState(Qt.CheckState.Unchecked)
        self.brands.blockSignals(False)
        self.changed.emit()


class FundsPage(QWidget):
    focused = Signal(str)  # "FI:<id>" → Sobre
    add_to_chart = Signal(str)
    remove_from_chart = Signal(str)
    update_requested = Signal(list)  # escopo da atualização: ["FUNDOS"]
    message = Signal(str)  # aviso curto para a barra de status (ex.: "Copiado: …")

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
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.quick = QuickFilters()
        self.quick.changed.connect(self.apply_filters)
        self.quick.setMinimumWidth(190)
        main = QWidget()
        self.splitter.addWidget(self.quick)
        self.splitter.addWidget(main)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([220, 1100])
        outer.addWidget(self.splitter)
        lay = QVBoxLayout(main)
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
        widths = {
            "classe": 170,
            "pl": 74,
            "holders": 70,
            "taxa_adm": 52,
            "risco": 46,
            "dias_resgate": 60,
        }
        for i, (col, *_rest) in enumerate(COLUMNS[2:], start=2):
            self.table.setColumnWidth(i, widths.get(col, 62))
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setColumnWidth(0, 28)
        self.table.clicked.connect(self._clicked)
        self.table.doubleClicked.connect(self._double)
        self.table.selectionModel().currentRowChanged.connect(self._row_changed)
        lay.addWidget(self.table, 1)
        note = QLabel(
            "Fonte: CVM (informe diário, cadastro e lâminas). Retornos pela cota, já líquidos de taxas e sem "
            "impostos; fundos exclusivos ficam de fora (exceto previdência). Duplo clique copia a célula. Rentabilidade passada não garante resultados futuros."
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
            df = df.join(quick_tags(df))
            df = df.assign(_brand=df["gestor"].fillna("").map(brand_of))
            self.quick.set_brands(df["_brand"].value_counts())
            self.quick.set_counts(
                {c[4:]: int(df[c].sum()) for c in df.columns if c.startswith("tag:")}
            )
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
            self.quick.selected(),
        )  # fmt: skip
        previous = self._fund_at(self.table.currentIndex())
        self.model.set_frame(df.head(MAX_ROWS))
        self._reselect(previous)
        last = self.all["last_date"].max()
        more = f" (mostrando os {MAX_ROWS} maiores)" if len(df) > MAX_ROWS else ""
        self.status.setText(
            f"{len(df):,} fundos{more} · cotas até {last:%d/%m/%Y}".replace(",", ".")
        )

    def _reselect(self, fund_id: str | None) -> None:
        """Depois de filtrar, mantém o fundo selecionado (se ainda está na lista)."""
        if not fund_id:
            return
        hits = self.model.df.index[self.model.df["fund_id"] == fund_id]
        if len(hits):
            self.table.selectRow(int(hits[0]))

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
        """Duplo clique copia a célula (o nome sai completo) para a área de transferência."""
        if not index.isValid() or index.column() == 0:
            return
        text = self.model.copy_text(index)
        if text:
            QGuiApplication.clipboard().setText(text)
            self.message.emit(f"Copiado: {text}")
