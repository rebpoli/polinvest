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
from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter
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
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from polinvest import fmt
from polinvest.data.store import DataStore, default_db_path
from polinvest.data.update import REG_WORKERS
from polinvest.gui import icons, multisort, theme, workers
from polinvest.gui.flow import FlowLayout
from polinvest.gui.managers import ManagersView
from polinvest.gui.multisort import MAX_SORT, SortBar, SortKeys, clicked_keys, header_label
from polinvest.market.fund_portfolio import CREDIT_SHORT
from polinvest.market.fund_rating import (
    BY_CODE,
    CLASSES,
    CREDIT,
    LIQUIDITY,
    MIN_PEERS,
    RISK_LEVELS,
    SHORT,
    WEIGHTS,
    star_text,
)
from polinvest.market.fund_style import SHORT as BENCH_SHORT
from polinvest.market.items import FUND_PREFIX

REG_LABEL = "Baixar regulamentos"
REG_WARN = 200  # acima disso, pede confirmação (demora: a CVM limita o ritmo)
REG_PER_MIN = 25  # ritmo médio medido do robô
# fundo aberto (linha atual) por este tempo e sem regulamento lido: consulta a CVM só para ele
AUTO_REG_MS = 1500
AUTO_REGULATION = True  # os testes desligam (não vão à CVM)

CREDIT_HINT = {
    "Soberano": "Renda fixa quase toda em títulos públicos e compromissadas lastreadas neles.",
    "Bancário": "Parte relevante em CDB, LF e DPGE de bancos; pouco crédito de empresas.",
    "Misto": "Entre 10% e 50% da renda fixa em crédito privado (debêntures, CRI/CRA, FIDC).",
    "Crédito privado": "Metade ou mais da renda fixa em crédito privado.",
    "Não informado": "Sem carteira aberta na CVM e sem classificação ANBIMA de crédito, "
                     "ou com pouca renda fixa.",
}  # fmt: skip

Index = QModelIndex | QPersistentModelIndex

# (coluna do DataFrame, título, formato, dica)
COLUMNS: list[tuple[str, str, str, str]] = [
    ("add", "", "add", "Adicionar ao gráfico"),
    ("name", "Fundo", "text", "Nome na CVM"),
    (
        "stars",
        "Nota",
        "stars",
        "Nota de 0 a 10 (uma casa) e estrelas de 1 a 5, comparando com os pares "
        "(mesmo tipo e crédito). Ordena pela nota.",
    ),
    ("tipo", "Tipo", "tipo", "Tipo efetivo (o que o fundo faz na prática). Clique direito ajusta."),
    (
        "credito",
        "Créd.",
        "credit",
        "Risco de crédito pela carteira da CVM: SOB soberano (títulos públicos), "
        "BAN bancos, MIX misto, CP crédito privado. Clique direito ajusta.",
    ),
    (
        "risco",
        "Risco",
        "risk",
        "Risco efetivo 1–5 pela oscilação real da cota. Clique direito ajusta.",
    ),
    (
        "liquidez",
        "Liq.",
        "liq",
        "Prazo do pedido de resgate até o dinheiro. Clique direito ajusta.",
    ),
    (
        "bench",
        "Índice",
        "bench",
        "Índice de comparação: o declarado, se o comportamento confirma; "
        "senão, o que domina a análise de estilo (⚠ = declara outro).",
    ),
    ("excess_12m", "vs índ.", "pct", "Retorno em 12 meses menos o do índice de comparação (p.p.)"),
    ("pl", "PL mi", "mi", "Patrimônio líquido, em milhões de reais"),
    (
        "taxa_total",
        "Taxa",
        "fee",
        "Taxa total, % a.a.: a do fundo (regulamento, lâmina, extrato ou cadastro da CVM) mais a "
        "dos fundos em que ele investe. Laranja: inclui taxas de fundos investidos; cinza: taxa "
        "antiga do histórico do cadastro.",
    ),
    ("ret_12m", "12m", "pct", "Retorno em 12 meses da cota (já líquido de taxas, sem impostos)"),
    ("ret_36m_aa", "3a a.a.", "pct", "Retorno de 3 anos, ao ano"),
    ("vol_12m", "Vol 12m", "vol", "Volatilidade anualizada dos retornos diários"),
    ("max_dd_36m", "Queda 3a", "vol", "Pior queda: maior queda desde um pico nos últimos 3 anos"),
]
SORT_KEY = {"stars": "score", "liquidez": "liq_sort"}  # ordenação por coluna auxiliar
DATA_COL_WIDTH = 70  # largura única das colunas de dados (depois de +, Fundo e Nota)
# colunas em que o 1º clique ordena do menor para o maior (texto, custo, risco, prazo)
REG_ROUND = 300  # fundos por lote do robô (a lista é atualizada ao fim de cada lote)
REFRESH_MARK = "\x00refresh"
RENAMED = {"taxa_adm": "taxa_total"}  # colunas renomeadas (ordem salva em versões anteriores)
ASC_FIRST = {"name", "tipo", "credito", "risco", "liquidez", "taxa_total", "bench", "vol_12m"}


COUNT_ROLE = int(Qt.ItemDataRole.UserRole) + 1


class CountDelegate(QStyledItemDelegate):
    """Item de lista com o número de fundos numa coluna à direita (alinhado)."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: Index) -> None:
        super().paint(painter, option, index)
        count = index.data(COUNT_ROLE)
        if not count:
            return
        painter.save()
        painter.setPen(QColor(theme.MUTED))
        rect = option.rect.adjusted(0, 0, -6, 0)
        painter.drawText(
            rect, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), str(count)
        )
        painter.restore()


def update_sort(keys: SortKeys, col: str, *, add: bool = False, remove: bool = False) -> SortKeys:
    """Clique: só essa coluna (de novo: inverte). Shift: acrescenta como próximo critério (já na
    lista: inverte o sentido). Ctrl: tira da lista."""
    return multisort.update_sort(keys, col, add=add, remove=remove, asc_first=ASC_FIRST)


def sort_frame(df: pd.DataFrame, keys: SortKeys) -> pd.DataFrame:
    return multisort.sort_frame(df, keys, SORT_KEY)


PCT_COLS = {"pct", "vol"}


def format_cnpj(cnpj: str) -> str:
    if len(cnpj) != 14:
        return cnpj
    return f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}"


def bench_tooltip(row: pd.Series) -> str:
    e = html.escape
    bench = row.get("bench")
    if not isinstance(bench, str) or not bench:
        return "Sem índice: menos de 1 ano de cotas semanais para a análise de estilo."
    lines = [f"<b>Índice de comparação: {e(BENCH_SHORT.get(bench, bench))}</b>",
             e(str(row.get("bench_why") or ""))]  # fmt: skip

    def pct(key: str, signed: bool = False) -> str:
        v = row.get(key)
        if v is None or pd.isna(v):
            return "—"
        return fmt.signed_pct(float(v) * 100, 1) if signed else fmt.num(float(v) * 100, 1) + "%"

    lines.append(
        f"12 meses: fundo {pct('ret_12m')} · índice {pct('bench_12m')} · diferença {pct('excess_12m', True)}"
    )
    te, ir = row.get("te"), row.get("info_ratio")
    if te is not None and not pd.isna(te):
        irt = fmt.num(float(ir), 2) if ir is not None and not pd.isna(ir) else "—"
        lines.append(
            f"Desvio contra o índice (tracking error): {pct('te')} a.a. · razão de informação {irt}"
        )
    up, down = row.get("up_capture"), row.get("down_capture")
    if up is not None and not pd.isna(up) and down is not None and not pd.isna(down):
        lines.append(
            f"Captura: {float(up) * 100:.0f}% das altas e {float(down) * 100:.0f}% das quedas do índice"
        )
    r2 = row.get("style_r2")
    if r2 is not None and not pd.isna(r2):
        lines.append(f"Estilo explica {float(r2) * 100:.0f}% da oscilação semanal")
    lines.append("<i>Clique direito → Gráfico com o índice</i>")
    return "<br>".join(lines)


def _old_fee(row: pd.Series) -> bool:
    src = row.get("taxa_propria_src") or row.get("taxa_src")
    return isinstance(src, str) and src.startswith("histórico")


def _nested_fee(row: pd.Series) -> bool:
    inv = row.get("taxa_investidas")
    return (
        isinstance(row.get("taxa_aviso"), str)
        and bool(row.get("taxa_aviso"))
        and isinstance(inv, float)
        and inv > 0
        and row.get("taxa_incluida") is not True
    )


def fee_tooltip(row: pd.Series) -> str:
    e = html.escape
    src = row.get("taxa_propria_src") or row.get("taxa_src")
    total = row.get("taxa_total")
    if not isinstance(src, str) or not src:
        if isinstance(total, float) and total == total:
            return f"Taxa só dos fundos investidos: {fmt.num(total, 2)}% a.a."
        return ("Taxa não encontrada (regulamento, lâmina, extrato e cadastro da CVM). "
                "<i>Clique direito → Buscar regulamento na CVM agora</i>")  # fmt: skip
    lines = [f"<b>Taxa total: {fmt.num(float(total), 2)}% a.a.</b>" if isinstance(total, float) else "",
             f"Taxa própria: {e(src)}"]  # fmt: skip
    if row.get("taxa_teto") is True:
        lines.append("<i>É o teto do regulamento (a cobrada pode ser menor).</i>")
    if _old_fee(row):
        lines.append("<i>Taxa antiga, de antes da adaptação à RCVM 175: pode ter mudado.</i>")
    aviso = row.get("taxa_aviso")
    if isinstance(aviso, str) and aviso:
        lines.append(f"⚠ {e(aviso)}")
    return "<br>".join(x for x in lines if x)


def score_text(row: pd.Series) -> str:
    """Nota 0–10 (uma casa) + estrelas: o número desempata fundos com as mesmas estrelas."""
    stars, score = row.get("stars"), row.get("score")
    if stars is None or pd.isna(stars) or score is None or pd.isna(score):
        return "—"
    return f"{fmt.num(float(score) * 10, 1)} {star_text(stars)}"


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
    if kind == "stars":
        return star_text(v)
    if kind == "risk":
        return str(int(v))
    return str(v)


LIQ_SHORT = {LIQUIDITY[5]: "Fechado", LIQUIDITY[6]: "?"}


def liquidity_text(row: pd.Series) -> str:
    days = row.get("liq_dias")
    if row.get("liquidez_manual") or days is None or days != days:
        return LIQ_SHORT.get(str(row.get("liquidez")), str(row.get("liquidez", "")).split(" (")[0])
    return f"D+{int(days)}"


AXIS_NAMES = {"tipo": "Tipo efetivo", "risco": "Risco efetivo", "liquidez": "Liquidez efetiva",
              "credito": "Crédito efetivo",
              "dados": "Dados da cota"}  # fmt: skip


def axis_tooltip(row: pd.Series, col: str) -> str:
    e = html.escape
    value = row.get(col)
    if col == "tipo":
        cls = BY_CODE.get(str(value))
        shown = f"{value} — {cls.name}" if cls else str(value)
        extra = f"<br>{e(cls.hint)}" if cls else ""
        extra += f"<br>Classe oficial: {e(str(row.get('classe') or '—'))}"
    elif col == "risco":
        shown = _fmt("risk", value) if value == value else "—"
        extra = ""
    else:
        shown = str(value)
        extra = ""
    lines = [f"<b>{AXIS_NAMES[col]}: {e(shown)}</b>{extra}"]
    if row.get(f"{col}_manual"):
        auto = row.get(f"{col}_auto")
        auto_txt = _fmt("risk", auto) if col == "risco" else str(auto)
        lines.append(f"✎ ajustado à mão (automático seria: {e(auto_txt)})")
    lines.append(f"Por quê: {e(str(row.get(f'{col}_why') or '—'))}")
    lines.append("<i>Clique direito para ajustar</i>")
    return "<br>".join(lines)


def stars_tooltip(row: pd.Series) -> str:
    stars = row.get("stars")
    if bool(row.get("suspeito")):
        return (
            "<b>Sem nota: dados suspeitos</b><br>"
            f"{html.escape(str(row.get('suspeito_why') or ''))}.<br>"
            "<span style='color:#8b949e'>O fundo fica fora da comparação para não distorcer os "
            "pares. Se conferiu e está tudo certo, clique direito → Dados da cota → Conferidos.</span>"
        )
    if stars is None or pd.isna(stars):  # aceita int do numpy/pandas (Int64), não só int do Python
        n = row.get("peers")
        why = (
            "menos de 12 meses de cota"
            if row.get("ret_12m") != row.get("ret_12m")
            else f"poucos pares ({n})"
        )
        return f"Sem nota: {html.escape(why)}"
    lines = [
        f"<b>Nota {fmt.num(float(row.get('score') or 0) * 10, 1)} de 10 · {star_text(stars)}</b> entre {int(row.get('peers') or 0)} fundos {html.escape(str(row.get('grupo') or row.get('tipo')))}"
    ]
    for label, (col, _hi, w) in WEIGHTS.items():
        p = row.get("p_" + col)
        if isinstance(p, float) and p == p:
            lines.append(
                f"{html.escape(label)}: melhor que {p * 100:.0f}% dos pares (peso {w * 100:.0f}%)"
            )
        else:
            lines.append(f"{html.escape(label)}: sem dado")
    return "<br>".join(lines)


class FundsModel(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self.df = pd.DataFrame(columns=[c for c, *_ in COLUMNS] + ["fund_id"])
        self.active: set[str] = set()
        self.pinned: str | None = None  # fundo de origem na lista de pares: 1ª linha, em destaque
        self.sort_keys: SortKeys = []

    def set_frame(self, df: pd.DataFrame) -> None:
        self.beginResetModel()
        self.df = self._pin_first(sort_frame(df, self.sort_keys)).reset_index(drop=True)
        self.endResetModel()

    def set_sort(self, keys: SortKeys) -> None:
        self.sort_keys = keys[:MAX_SORT]
        self.set_frame(self.df)
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(COLUMNS) - 1)

    def _pin_first(self, df: pd.DataFrame) -> pd.DataFrame:
        if self.pinned is None or "fund_id" not in df:
            return df
        top = df["fund_id"] == self.pinned
        return pd.concat([df[top], df[~top]])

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
            tip = COLUMNS[section][3] or ""
            how = ("<br><i>Clique: ordena por esta coluna · Shift+clique: acrescenta como próximo "
                   "critério (até 4) · Ctrl+clique: tira</i>")  # fmt: skip
            return (tip + how) if COLUMNS[section][2] != "add" else None
        return None

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        col, _title, kind, _tip = COLUMNS[index.column()]
        row = self.df.iloc[index.row()]
        if self.pinned is not None and row["fund_id"] == self.pinned:
            if role == Qt.ItemDataRole.BackgroundRole:
                return QColor("#3a2f12")  # âmbar escuro: o fundo comparado
            if role == Qt.ItemDataRole.FontRole:
                font = QFont()
                font.setBold(True)
                return font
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
            if kind == "stars" and bool(row.get("suspeito")):
                return "⚠ dados"
            if kind == "stars":
                return score_text(row)
            if kind == "liq":
                return liquidity_text(row) + (" ✎" if row.get("liquidez_manual") else "")
            if kind == "bench":
                if not isinstance(v, str) or not v:
                    return "—"
                return BENCH_SHORT.get(v, v) + (" ⚠" if row.get("bench_diverge") is True else "")
            if kind == "credit":
                mark = " ✎" if row.get("credito_manual") else ""
                return CREDIT_SHORT.get(str(v), "—") + mark
            if kind in ("tipo", "risk"):
                mark = " ✎" if row.get(f"{col}_manual") else ""
                return ("" if v is None or v != v else _fmt(kind, v)) + mark
            return _fmt(kind, v)
        if role == Qt.ItemDataRole.UserRole:  # ordenação numérica
            return (
                float(v)
                if isinstance(v, (int, float)) and v == v
                else (str(v) if kind == "text" else float("-inf"))
            )
        if role == Qt.ItemDataRole.TextAlignmentRole and kind not in (
            "text",
            "tipo",
            "risk",
            "liq",
            "stars",
            "credit",
        ):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole and kind == "fee" and _nested_fee(row):
            return QColor("#f0883e")  # soma taxas de fundos investidos
        if role == Qt.ItemDataRole.ForegroundRole and kind == "fee" and _old_fee(row):
            return QColor(theme.MUTED)  # taxa do histórico do cadastro: pode estar desatualizada
        if role == Qt.ItemDataRole.ForegroundRole and kind == "stars":
            return QColor("#f0883e" if bool(row.get("suspeito")) else "#e3b341")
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
            if kind == "bench":
                return bench_tooltip(row)
            if kind == "fee":
                return fee_tooltip(row)
            if kind in ("tipo", "risk", "liq", "credit"):
                return axis_tooltip(row, col)
            if kind == "stars":
                return stars_tooltip(row)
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
        """Ordena só por uma coluna (API do Qt); a tela usa set_sort com vários critérios."""
        col, _t, kind, _tip = COLUMNS[column]
        if kind != "add":
            self.set_sort([(col, order == Qt.SortOrder.AscendingOrder)])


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


# Filtros simples (painel à esquerda), sobre a classificação EFETIVA (tipo, risco, liquidez).
# Dentro do grupo, OU; entre grupos, E.
QUICK_GROUPS: list[tuple[str, list[tuple[str, str]]]] = [
    ("Tipo", [(f"{c.code} · {SHORT[c.code]}", f"{c.name}. {c.hint}") for c in CLASSES]),
    ("Crédito", [(f"{CREDIT_SHORT[c]} · {c}", CREDIT_HINT[c]) for c in CREDIT]),
    ("Risco", [(f"{n} · {name}", "Pela oscilação real da cota: volatilidade em 12 meses e pior queda em 3 anos.")
               for n, name in RISK_LEVELS.items()]),
    ("Liquidez", [(liq, "Prazo do pedido de resgate até o dinheiro na conta (extrato/lâmina CVM).")
                  for liq in LIQUIDITY]),
    ("Nota", [(star_text(n), f"{n} estrelas na comparação com os fundos do mesmo tipo") for n in (5, 4, 3, 2, 1)]),
    ("Veículo", [("Previdência", "Fundos de previdência: você investe por um plano PGBL/VGBL.")]),
    ("Histórico", [
        ("3 anos ou mais", "Cota na base há pelo menos 3 anos."),
        ("5 anos ou mais", "Cota na base há pelo menos 5 anos."),
    ]),
    ("Qualidade", [
        ("Dados suspeitos", "Cota com pico que se desfaz, salto isolado sem o mercado acompanhar, "
                            "meses sem cota ou RF-DI longe do CDI. Ficam sem nota."),
    ]),
]  # fmt: skip
BRAND_GROUP = "Gestor / banco"
GROUP_TITLES = {"Risco": "Risco (1 muito baixo … 5 muito alto)", "Nota": "Nota (estrelas)"}


def chip_text(label: str) -> str:
    """Texto curto do botão: sigla, nível, prazo ou estrelas."""
    if " · " in label:
        return label.split(" · ")[0]  # "RF-DI · pós/DI" → "RF-DI"; "1 · Muito baixo" → "1"
    if "★" in label:
        return f"★{label.count('★')}"
    short = {
        LIQUIDITY[0]: "≤D+1", LIQUIDITY[1]: "≤D+5", LIQUIDITY[2]: "≤D+30", LIQUIDITY[3]: "≤D+90",
        LIQUIDITY[4]: ">D+90", LIQUIDITY[5]: "Fechado", LIQUIDITY[6]: "?",
        "3 anos ou mais": "≥3 anos", "5 anos ou mais": "≥5 anos", "Dados suspeitos": "⚠ dados",
    }  # fmt: skip
    return short.get(label, label)


def quick_tags(df: pd.DataFrame) -> pd.DataFrame:
    """Uma coluna booleana por filtro simples (rótulo do filtro → máscara)."""
    tags: dict[str, pd.Series] = {}
    tipo = df.get("tipo", pd.Series("", index=df.index)).fillna("")
    for c in CLASSES:
        tags[f"{c.code} · {SHORT[c.code]}"] = tipo == c.code
    cred = df.get("credito", pd.Series("", index=df.index)).fillna("")
    for cr in CREDIT:
        tags[f"{CREDIT_SHORT[cr]} · {cr}"] = cred == cr
    risco = pd.to_numeric(df.get("risco", pd.Series(index=df.index, dtype=float)), errors="coerce")
    for n, name in RISK_LEVELS.items():
        tags[f"{n} · {name}"] = risco == n
    liq = df.get("liquidez", pd.Series("", index=df.index)).fillna("")
    for label in LIQUIDITY:
        tags[label] = liq == label
    stars = pd.to_numeric(df.get("stars", pd.Series(index=df.index, dtype=float)), errors="coerce")
    for n in (5, 4, 3, 2, 1):
        tags[star_text(n)] = stars == n
    tags["Previdência"] = df["publico"].fillna("").str.contains("previd", case=False)
    years = (pd.to_datetime(df["last_date"]) - pd.to_datetime(df["first_date"])).dt.days / 365.25
    tags["3 anos ou mais"] = years >= 3
    tags["5 anos ou mais"] = years >= 5
    tags["Dados suspeitos"] = (
        df.get("suspeito", pd.Series(False, index=df.index)).fillna(False).astype(bool)
    )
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
        self._tips: dict[str, str] = {}
        for group, options in QUICK_GROUPS:
            g = QLabel(GROUP_TITLES.get(group, group))
            g.setObjectName("muted")
            lay.addSpacing(4)
            lay.addWidget(g)
            box = QWidget()
            flow = FlowLayout(box, spacing=4)  # botões lado a lado, quebrando linha
            for label, tip in options:
                b = QPushButton(chip_text(label))
                b.setCheckable(True)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setStyleSheet("padding:2px 7px; min-width:0px")
                b.setToolTip(icons.tip(label, tip))
                b.toggled.connect(lambda _on: self.changed.emit())
                flow.addWidget(b)
                self.buttons[label] = (group, b)
                self._tips[label] = tip
            lay.addWidget(box)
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
        self.brands.setItemDelegate(CountDelegate(self.brands))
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
            item = QListWidgetItem(str(brand))
            item.setData(Qt.ItemDataRole.UserRole, str(brand))
            item.setData(COUNT_ROLE, f"{int(n):,}".replace(",", "."))
            item.setToolTip(f"{brand}: {int(n):,} fundos na lista".replace(",", "."))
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

    def only_brand(self, brand: str) -> None:
        """Marca só esta marca na lista de gestores (sem disparar um filtro por item)."""
        self.brands.blockSignals(True)
        for i in range(self.brands.count()):
            item = self.brands.item(i)
            on = item.data(Qt.ItemDataRole.UserRole) == brand
            item.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.brands.blockSignals(False)
        self._filter_brands(self.brand_search.text())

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
        """Contagem vai na dica (o botão fica só com a sigla); botões sem fundos ficam apagados."""
        for label, (_g, b) in self.buttons.items():
            n = counts.get(label)
            count = "" if n is None else f"<br><b>{n:,} fundos</b>".replace(",", ".")
            b.setToolTip(icons.tip(label, self._tips.get(label, "") + count))
            b.setEnabled(n is None or n > 0 or b.isChecked())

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
    reg_running = Signal(bool)  # robô de regulamentos ligado/desligado (sessão Status)
    message = Signal(str)  # aviso curto para a barra de status (ex.: "Copiado: …")
    fund_changed = Signal(str)  # classificação ajustada à mão → painel Sobre recarrega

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
        quick_scroll = QScrollArea()  # muitos filtros: rola em vez de impor altura mínima à janela
        quick_scroll.setWidget(self.quick)
        quick_scroll.setWidgetResizable(True)
        quick_scroll.setFrameShape(QFrame.Shape.NoFrame)
        quick_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        quick_scroll.setMinimumWidth(236)
        main = QWidget()
        self.splitter.addWidget(quick_scroll)
        self.splitter.addWidget(main)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([240, 1100])
        outer.addWidget(self.splitter)
        lay = QVBoxLayout(main)
        lay.setContentsMargins(14, 10, 14, 10)
        head = QHBoxLayout()
        title = QLabel("Fundos de investimento")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        self.status = QLabel(" ")
        self.status.setObjectName("muted")
        # texto longo (progresso do robô) não alarga a janela: corta e mostra inteiro na dica
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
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
        self.reg_btn = icons.button(
            REG_LABEL,
            "doc",
            "Regulamentos dos fundos filtrados (taxas)",
            "Baixa da CVM o anexo/regulamento vigente só dos fundos que estão no filtro (todos os "
            "que passam no filtro, não só as linhas visíveis) e extrai as taxas (adm., gestão, "
            "global, máxima, performance, se já inclui a dos fundos investidos). Filtre os fundos "
            "de interesse e clique; pode repetir com outros filtros. Roda em segundo plano com "
            f"{REG_WORKERS} leitores; clique de novo para parar.",
            f"A CVM limita o ritmo (~{REG_PER_MIN} fundos/min): acima de {REG_WARN} fundos o app "
            "pede confirmação. Os já lidos só são revistos após 120 dias.",
        )
        self.reg_btn.clicked.connect(self.toggle_regulations)
        self._reg_stop = False
        self._reg_running = False
        self._reg_asked: set[str] = set()  # já consultados sob demanda nesta sessão
        self._reg_timer = QTimer(self)
        self._reg_timer.setSingleShot(True)
        self._reg_timer.setInterval(AUTO_REG_MS)
        self._reg_timer.timeout.connect(self._auto_regulation)
        self._reg_focus = ""
        head.addWidget(self.reg_btn)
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
        # sub-abas: lista de fundos e comparação de gestores (mesmos filtros)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        fund_box = QWidget()
        flay = QVBoxLayout(fund_box)
        flay.setContentsMargins(0, 6, 0, 0)
        self.managers = ManagersView()
        self.managers.open_manager.connect(self.open_manager)
        self.tabs.addTab(fund_box, "Fundos")
        self.tabs.addTab(self.managers, "Gestores")
        self.tabs.setTabToolTip(1, "Compara gestores pela nota consolidada dos fundos de cada um")
        self.tabs.currentChanged.connect(lambda _i: self._refresh_managers())
        lay.addWidget(self.tabs, 1)

        self.model = FundsModel()
        self.table = QTableView()
        self.table.setModel(self.model)
        hh0 = self.table.horizontalHeader()
        hh0.setSectionsClickable(True)
        hh0.sectionClicked.connect(self._header_clicked)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(24)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        # "+", Fundo (estica) e Nota têm largura própria; as demais, todas iguais
        self.table.setColumnWidth(2, 98)
        for i in range(3, len(COLUMNS)):
            self.table.setColumnWidth(i, DATA_COL_WIDTH)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setColumnWidth(0, 28)
        self.table.clicked.connect(self._clicked)
        self.table.doubleClicked.connect(self._double)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.selectionModel().currentRowChanged.connect(self._row_changed)
        self.peer_bar = QFrame()
        self.peer_bar.setObjectName("peerBar")
        self.peer_bar.setStyleSheet("#peerBar { background:#1f2a3a; border-radius:4px; }")
        pb = QHBoxLayout(self.peer_bar)
        pb.setContentsMargins(8, 4, 8, 4)
        self.peer_label = QLabel("")
        self.peer_label.setWordWrap(True)
        pb.addWidget(self.peer_label, 1)
        back = QPushButton("Voltar à lista")
        back.setToolTip("Sai da lista de pares e volta aos filtros")
        back.clicked.connect(self.exit_peers)
        pb.addWidget(back)
        self.peer_bar.hide()
        flay.addWidget(self.peer_bar)
        self.sort_bar = SortBar("maior PL")
        self.sort_bar.changed.connect(self.set_sort)
        flay.addWidget(self.sort_bar)
        self._refresh_sort_bar()
        self.peer_of: str | None = None
        self._pending_view: dict[str, object] | None = None
        flay.addWidget(self.table, 1)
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

    def filtered_fund_ids(self) -> list[str]:
        """Todos os fundos que passam no filtro atual (não só as linhas mostradas)."""
        if self.all.empty:
            return []
        if self.peer_of is not None:
            df = self.model.df
        else:
            classe = self.classe.currentText() if self.classe.currentIndex() > 0 else ""
            df = filter_funds(
                self.all, self.search.text(), classe, self.publico.currentText(),
                PL_OPTIONS[self.min_pl.currentIndex()][1], self.lamina_only.isChecked(),
                self.quick.selected(),
            )  # fmt: skip
        return [str(x) for x in df["fund_id"]] if "fund_id" in df else []

    def toggle_regulations(self) -> None:
        if self._reg_running:
            self._reg_stop = True
            self.reg_btn.setText("Parando…")
            self.reg_btn.setEnabled(False)
            return
        ids = self.filtered_fund_ids()
        if not ids:
            self.message.emit("Nenhum fundo no filtro.")
            return
        with DataStore(self._db_path) as store:
            todo = store.regdoc_candidates(len(ids) + 1, only=ids)
        if not todo:
            self.message.emit(
                f"Os {len(ids)} fundos do filtro já têm o regulamento lido há menos de 120 dias."
            )
            return
        if len(todo) > REG_WARN:
            minutes = max(1, round(len(todo) / REG_PER_MIN))
            when = f"{minutes} min" if minutes < 90 else f"{minutes / 60:.1f} h".replace(".", ",")
            ans = QMessageBox.question(
                self,
                "Baixar regulamentos",
                f"Baixar o regulamento de {len(todo)} fundos leva cerca de {when} (a CVM limita "
                f"o ritmo a ~{REG_PER_MIN} fundos/min). Dá para parar a qualquer momento; o que "
                "já foi lido fica gravado.\n\nContinuar?",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        db_path = self._db_path
        from polinvest.data.update import RegLock

        data_dir = (db_path or default_db_path()).parent
        lock = RegLock(data_dir)
        if not lock.acquire():
            self.message.emit(
                "O robô de regulamentos já está rodando em outro processo (ex.: o comando "
                "'polinvest data regulamentos' num terminal). As taxas lidas por ele aparecem "
                "aqui ao recarregar a lista."
            )
            return
        self._reg_stop, self._reg_running = False, True
        self.reg_btn.setText("Parar leitura")
        self.reg_running.emit(True)

        def task(progress: Callable[[str], None]) -> dict[str, int]:
            from polinvest.data.update import run_regulation_loop

            try:
                return run_regulation_loop(db_path, progress, stop=lambda: self._reg_stop,
                                           on_round=lambda: progress(REFRESH_MARK),
                                           only=todo)  # fmt: skip
            finally:
                lock.release()

        job = workers.Job(task, "lendo regulamentos na CVM")
        job.signals.progress.connect(self._reg_progress)
        job.signals.done.connect(self._reg_done)
        job.signals.failed.connect(lambda m: self._reg_done({"falha: " + m: 1}))
        workers.start(job)

    def _reg_progress(self, text: str) -> None:
        if text == REFRESH_MARK:
            self.refresh()
        else:
            self.status.setText(text)

    def _reg_done(self, stats: object) -> None:
        self._reg_running = False
        self.reg_running.emit(False)
        self.reg_btn.setEnabled(True)
        self.reg_btn.setText(REG_LABEL)
        n = sum(stats.values()) if isinstance(stats, dict) else 0
        ok = stats.get("ok", 0) if isinstance(stats, dict) else 0
        self.message.emit(
            f"Regulamentos: {n} consultados, {ok} com taxa lida"
            if n else "Regulamentos: nada novo para ler (lidos há menos de 120 dias)"
        )  # fmt: skip
        self.refresh()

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
            fechado = df["liquidez"] == LIQUIDITY[5]
            df["liq_sort"] = df["liq_dias"].where(~fechado, 1e6)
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
        if self._pending_view and not df.empty:
            self._apply_pending_view()  # reabrindo o app: volta aos filtros e ao fundo de antes
        else:
            self.apply_filters()

    # gestores ------------------------------------------------------------------------------------
    def _refresh_managers(self) -> None:
        """Consolida os gestores com os filtros atuais (menos o próprio filtro de gestor)."""
        if self.tabs.currentWidget() is not self.managers or self.all.empty:
            return
        quick = {g: v for g, v in self.quick.selected().items() if g != BRAND_GROUP}
        classe = self.classe.currentText() if self.classe.currentIndex() > 0 else ""
        df = filter_funds(
            self.all, self.search.text(), classe, self.publico.currentText(),
            PL_OPTIONS[self.min_pl.currentIndex()][1], self.lamina_only.isChecked(), quick,
        )  # fmt: skip
        self.managers.set_funds(df)

    def open_manager(self, brand: str) -> None:
        """Duplo clique num gestor: lista só os fundos dele (com os demais filtros)."""
        if self.peer_of is not None:
            self.exit_peers()
        self.quick.only_brand(brand)
        self.tabs.setCurrentIndex(0)
        self.apply_filters()
        self.message.emit(f"Fundos do gestor {brand} (desmarque em Gestor / banco, à esquerda)")

    # ordenação em vários níveis ---------------------------------------------------------------
    def _header_clicked(self, section: int) -> None:
        col, _t, kind, _tip = COLUMNS[section]
        if kind != "add":
            self.set_sort(clicked_keys(self.model.sort_keys, col, ASC_FIRST))

    def set_sort(self, keys: SortKeys) -> None:
        previous = self._fund_at(self.table.currentIndex())
        self.model.sort_keys = keys[:MAX_SORT]
        self.model.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(COLUMNS) - 1)
        self._refresh_sort_bar()
        if self.peer_of is not None or self.all.empty:
            self.model.set_sort(self.model.sort_keys)
        else:
            self.apply_filters()  # ordena a lista filtrada inteira, não só as linhas visíveis
        self._reselect(previous)

    def _refresh_sort_bar(self) -> None:
        self.sort_bar.show_keys(self.model.sort_keys, {c: t for c, t, *_ in COLUMNS})

    # estado da tela (para reabrir igual) ---------------------------------------------------------
    def view_state(self) -> dict[str, object]:
        return {
            "search": self.search.text(),
            "classe": self.classe.currentText() if self.classe.currentIndex() > 0 else "",
            "publico": self.publico.currentIndex(),
            "min_pl": self.min_pl.currentIndex(),
            "lamina_only": self.lamina_only.isChecked(),
            "quick": [lb for lb, (_g, b) in self.quick.buttons.items() if b.isChecked()],
            "brands": sorted(self.quick.checked_brands()),
            "selected": self._fund_at(self.table.currentIndex()),
            "peers_of": self.peer_of,
            "sort": [[c, a] for c, a in self.model.sort_keys],
        }

    def restore_view(self, state: dict[str, object]) -> None:
        """Aplica já os filtros simples; gestores, classe, seleção e pares quando os fundos carregarem."""
        self._pending_view = dict(state)
        sort = state.get("sort")
        if isinstance(sort, list):
            self.model.sort_keys = [
                (RENAMED.get(str(k[0]), str(k[0])), bool(k[1]))
                for k in sort
                if isinstance(k, list) and len(k) == 2
            ][:MAX_SORT]
            self._refresh_sort_bar()
        for w in (self.search, self.publico, self.min_pl, self.lamina_only):
            w.blockSignals(True)
        self.search.setText(str(state.get("search") or ""))
        for combo, key in ((self.publico, "publico"), (self.min_pl, "min_pl")):
            v = state.get(key)
            if isinstance(v, int) and 0 <= v < combo.count():
                combo.setCurrentIndex(v)
        self.lamina_only.setChecked(bool(state.get("lamina_only")))
        for w in (self.search, self.publico, self.min_pl, self.lamina_only):
            w.blockSignals(False)
        quick = state.get("quick")
        for label, (_g, b) in self.quick.buttons.items():
            b.blockSignals(True)
            b.setChecked(isinstance(quick, list) and label in quick)
            b.blockSignals(False)
        if not self.all.empty:
            self._apply_pending_view()

    def _apply_pending_view(self) -> None:
        state, self._pending_view = self._pending_view, None
        if not state:
            return
        self.quick.brands.blockSignals(True)
        brands = state.get("brands")
        for b in brands if isinstance(brands, list) else []:
            self.quick.set_brand_checked(str(b))
        self.quick.brands.blockSignals(False)
        idx = self.classe.findText(str(state.get("classe") or ""))
        if idx > 0:
            self.classe.blockSignals(True)
            self.classe.setCurrentIndex(idx)
            self.classe.blockSignals(False)
        peers = state.get("peers_of")
        if isinstance(peers, str) and (self.all["fund_id"] == peers).any():
            self.show_peers(peers)
        else:
            self.apply_filters()
        selected = state.get("selected")
        if isinstance(selected, str):
            self._reselect(selected)

    def apply_filters(self) -> None:
        if self.all.empty:
            self.model.set_frame(self.all)
            return
        if self.peer_of is not None:
            self._show_peers()
            return
        classe = self.classe.currentText() if self.classe.currentIndex() > 0 else ""
        df = filter_funds(
            self.all, self.search.text(), classe, self.publico.currentText(),
            PL_OPTIONS[self.min_pl.currentIndex()][1], self.lamina_only.isChecked(),
            self.quick.selected(),
        )  # fmt: skip
        previous = self._fund_at(self.table.currentIndex())
        self.model.set_frame(sort_frame(df, self.model.sort_keys).head(MAX_ROWS))
        self._reselect(previous)
        last = self.all["last_date"].max()
        first = "primeiros na ordem escolhida" if self.model.sort_keys else "maiores"
        more = f" (mostrando os {MAX_ROWS} {first})" if len(df) > MAX_ROWS else ""
        self.status.setText(
            f"{len(df):,} fundos{more} · cotas até {last:%d/%m/%Y}".replace(",", ".")
        )
        self._refresh_managers()

    # pares usados na nota ---------------------------------------------------------------------
    def peers_of(self, fund_id: str) -> pd.DataFrame:
        """Os fundos com que este foi comparado: mesmo tipo efetivo e com 12 meses de cota
        (mesmo critério de fund_rating.rate), do melhor para o pior."""
        hit = self.all[self.all["fund_id"] == fund_id]
        if hit.empty:
            return hit
        key = "grupo" if "grupo" in self.all else "tipo"
        grupo = hit.iloc[0][key]
        df = self.all
        ok = df["ret_12m"].notna() & df["vol_12m"].notna()
        if "suspeito" in df:
            ok &= ~df["suspeito"].fillna(False).astype(bool)
        peers = df[(df[key] == grupo) & ok]
        if not (peers["fund_id"] == fund_id).any():
            peers = pd.concat([hit, peers])  # o próprio fundo (sem nota) aparece no topo
        return peers.sort_values("score", ascending=False, na_position="last", kind="stable")

    def show_peers(self, fund_id: str) -> None:
        self.peer_of = fund_id
        self._show_peers()

    def _show_peers(self) -> None:
        fid = self.peer_of
        assert fid is not None
        peers = self.peers_of(fid)
        if peers.empty:
            self.exit_peers()
            return
        self.model.pinned = fid
        self.model.set_frame(peers)
        self._reselect(fid)
        self.table.scrollToTop()
        row = peers[peers["fund_id"] == fid]
        name = short_name(str(row.iloc[0]["name"])) if not row.empty else fid
        tipo = str(peers.iloc[0].get("grupo") or peers.iloc[0]["tipo"])
        n = len(peers)
        if not row.empty and pd.notna(row.iloc[0]["stars"]):
            pos = int(peers.index.get_loc(row.index[0])) + 1
            where = f"está em <b>{pos}º de {n}</b> ({star_text(row.iloc[0]['stars'])})"
        else:
            where = f"não recebeu nota ({n} pares; mínimo {MIN_PEERS} e 12 meses de cota)"
        self.peer_label.setText(
            f"Pares de <b>{html.escape(name)}</b> (1ª linha, em destaque): {n} fundos <b>{tipo}</b> "
            f"com 12 meses de cota, do melhor para o pior. Ele {where}. "
            "Os filtros ficam desligados nesta lista."
        )
        self.peer_bar.show()
        self.status.setText(f"{n:,} pares".replace(",", "."))

    def exit_peers(self) -> None:
        keep = self.peer_of
        self.peer_of = None
        self.model.pinned = None
        self.peer_bar.hide()
        self.apply_filters()
        self._reselect(keep)

    def _reselect(self, fund_id: str | None) -> None:
        """Depois de filtrar, mantém o fundo selecionado (se ainda está na lista)."""
        if not fund_id:
            return
        hits = self.model.df.index[self.model.df["fund_id"] == fund_id]
        if len(hits):
            row = int(hits[0])
            self.table.selectRow(row)
            self.table.scrollTo(self.model.index(row, 1), QTableView.ScrollHint.PositionAtCenter)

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
            self._reg_focus = fid
            self._reg_timer.start()  # espera parar num fundo (setas passam rápido por vários)

    def _auto_regulation(self) -> None:
        """Fundo aberto sem regulamento lido (ou lido há mais de 120 dias): consulta a CVM só
        para ele. É assim que os fundos são atualizados fora do arquivo publicado: sob demanda."""
        fid = self._reg_focus
        if not AUTO_REGULATION or not fid or fid in self._reg_asked or self._reg_running:
            return
        self._reg_asked.add(fid)
        db_path = self._db_path

        def task(_p: Callable[[str], None]) -> str:
            from polinvest.data.update import fetch_fund_regulation

            with DataStore(db_path) as store:
                if not store.regdoc_candidates(1, only=[fid]):
                    return ""  # já lido e recente
                status = fetch_fund_regulation(store, fid)
                store.compute_fee_total()
                store.rate_funds()
            return status

        job = workers.Job(task, "buscando o regulamento do fundo na CVM")
        job.signals.done.connect(lambda st: self._auto_regulation_done(fid, str(st)))
        workers.start(job)

    def _clicked(self, index: QModelIndex) -> None:
        fid = self._fund_at(index)
        if fid is None:
            return
        self.focused.emit(FUND_PREFIX + fid)
        if index.column() == 0:
            (self.remove_from_chart if fid in self.model.active else self.add_to_chart).emit(
                FUND_PREFIX + fid
            )

    # ajuste manual da classificação efetiva --------------------------------------------------
    def _context_menu(self, pos: QPoint) -> None:
        index = self.table.indexAt(pos)
        fid = self._fund_at(index)
        if fid is None:
            return
        row = self.model.df.iloc[index.row()]
        menu = QMenu(self)
        title = menu.addAction(short_name(str(row["name"]))[:60])
        title.setEnabled(False)
        tipo = row.get("grupo") or row.get("tipo")
        peers_act = menu.addAction(f"Ver pares (fundos {tipo} comparados na nota)")
        peers_act.triggered.connect(lambda _c=False: self.show_peers(fid))
        reg = menu.addAction("Buscar regulamento na CVM agora (taxas)")
        reg.setToolTip("Baixa o anexo/regulamento vigente na CVM, lê as taxas e recalcula")
        reg.triggered.connect(lambda _c=False: self.fetch_regulation(fid))
        bench = row.get("bench")
        if isinstance(bench, str) and bench:
            vs = menu.addAction(f"Gráfico com o índice ({BENCH_SHORT.get(bench, bench)})")
            vs.triggered.connect(lambda _c=False, b=bench: self.chart_with_index(fid, b))
        if index.column() == next(i for i, c in enumerate(COLUMNS) if c[0] == "stars"):
            menu.setActiveAction(peers_act)  # clicou nas estrelas: "Ver pares" já destacado
        menu.addSeparator()
        options: dict[str, list[tuple[str, str]]] = {
            "tipo": [(c.code, f"{c.code} · {c.name}") for c in CLASSES],
            "risco": [(str(n), f"{n} · {name}") for n, name in RISK_LEVELS.items()],
            "liquidez": [(liq, liq) for liq in LIQUIDITY],
            "credito": [(c, c) for c in CREDIT],
        }
        for field, choices in options.items():
            sub = menu.addMenu(AXIS_NAMES[field])
            auto = row.get(f"{field}_auto")
            auto_txt = _fmt("risk", auto) if field == "risco" else str(auto)
            manual = bool(row.get(f"{field}_manual"))
            act = sub.addAction(f"Automático ({auto_txt})")
            act.setCheckable(True)
            act.setChecked(not manual)
            act.triggered.connect(lambda _c=False, f=field: self.set_override(fid, f, None))
            sub.addSeparator()
            current = (
                str(int(row[field]))
                if field == "risco" and row.get(field) == row.get(field)
                else str(row.get(field))
            )
            for value, label in choices:
                a = sub.addAction(label)
                a.setCheckable(True)
                a.setChecked(manual and value == current)
                a.triggered.connect(lambda _c=False, f=field, v=value: self.set_override(fid, f, v))
        sub = menu.addMenu("Dados da cota")
        auto_ok = not bool(row.get("dados_manual"))
        a = sub.addAction("Checagem automática de saltos e lacunas")
        a.setCheckable(True)
        a.setChecked(auto_ok)
        a.triggered.connect(lambda _c=False: self.set_override(fid, "dados", None))
        a = sub.addAction("Conferidos: dar nota mesmo com alerta")
        a.setCheckable(True)
        a.setChecked(not auto_ok)
        a.triggered.connect(lambda _c=False: self.set_override(fid, "dados", "ok"))
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def fetch_regulation(self, fund_id: str) -> None:
        """Consulta a CVM só para este fundo (em segundo plano) e recalcula taxa total e notas."""
        db_path = self._db_path

        def task(_p: Callable[[str], None]) -> str:
            from polinvest.data.update import fetch_fund_regulation

            with DataStore(db_path) as store:
                status = fetch_fund_regulation(store, fund_id)
                store.compute_fee_total()
                store.rate_funds()
            return status

        self.status.setText("Buscando o regulamento na CVM (anexo da classe e regulamento)…")
        job = workers.Job(task, "buscando regulamento na CVM")
        job.signals.done.connect(lambda st: self._regulation_done(fund_id, str(st)))
        job.signals.failed.connect(
            lambda m: self.status.setText(f"Falha ao buscar regulamento: {m}")
        )
        workers.start(job)

    def _auto_regulation_done(self, fund_id: str, status: str) -> None:
        if status:  # vazio: já estava lido e recente, nada a avisar
            self._regulation_done(fund_id, status)

    def _regulation_done(self, fund_id: str, status: str) -> None:
        msg = {"ok": "taxas lidas", "parcial": "só o teto das taxas foi lido",
               "falhou": "o texto não trouxe taxas legíveis (fica para revisão)",
               "igual": "documentos iguais aos já lidos", "não achado": "fundo não achado na CVM"}  # fmt: skip
        self.message.emit(f"Regulamento: {msg.get(status, status)}")
        self._override_saved(fund_id)

    def chart_with_index(self, fund_id: str, bench: str) -> None:
        """Fundo e índice de comparação juntos no gráfico (base 100)."""
        self.add_to_chart.emit(FUND_PREFIX + fund_id)
        self.add_to_chart.emit(bench)

    def set_override(self, fund_id: str, field: str, value: str | None) -> None:
        """Grava o ajuste (None = volta ao automático) e recalcula classificação e estrelas."""
        db_path = self._db_path

        def task(_p: Callable[[str], None]) -> str:
            with DataStore(db_path) as store:
                store.set_fund_override(fund_id, field, value)
                store.rate_funds()
            return fund_id

        what = "automático" if value is None else value
        self.status.setText(
            f"Salvando {AXIS_NAMES[field].lower()} = {what} e recalculando as notas…"
        )
        job = workers.Job(task, "recalculando classificação dos fundos")
        job.signals.done.connect(lambda _r: self._override_saved(fund_id))
        job.signals.failed.connect(lambda m: self.status.setText(f"Falha ao salvar: {m}"))
        workers.start(job)

    def _override_saved(self, fund_id: str) -> None:
        self.refresh()
        self.fund_changed.emit(FUND_PREFIX + fund_id)

    def _double(self, index: QModelIndex) -> None:
        """Duplo clique copia a célula (o nome sai completo) para a área de transferência."""
        if not index.isValid() or index.column() == 0:
            return
        text = self.model.copy_text(index)
        if text:
            QGuiApplication.clipboard().setText(text)
            self.message.emit(f"Copiado: {text}")
