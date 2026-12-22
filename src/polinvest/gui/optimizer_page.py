"""Tela do Otimizador (F4): procura no histórico as carteiras simples (até k ativos, pesos em
múltiplos de 5%) que respeitam os limites do Perfil e mede com que frequência elas ficaram dentro
da faixa esperada em janelas de 5, 10, 20 e 30 anos.

Transparência: mostra quantas carteiras foram testadas e quantas sobreviveram, o período e as
premissas, e compara sempre com 1/N dos mesmos ativos e com a carteira-modelo do perfil.
"""

from __future__ import annotations

import dataclasses
import html
import math
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QBrush, QColor, QFont, QKeySequence, QShortcut, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QSplitter,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from polinvest import fmt
from polinvest.data.store import DataStore
from polinvest.gui import icons, plotkit, theme, workers
from polinvest.gui.basis import BasisBar
from polinvest.gui.pie import pie_html
from polinvest.market import exposure as expo
from polinvest.market import optimizer as opt
from polinvest.market import profile
from polinvest.market.names import fund_nickname
from polinvest.market.profile import Bands
from polinvest.market.universe import FUND_PREFIX

Index = QModelIndex | QPersistentModelIndex
WINDOWS = (5, 10, 20, 30)
COMPARE_BG = "#2a2638"  # fundo das linhas de comparação (1/N e carteira-modelo)
REBALANCE = [("Anual", 12), ("Semestral", 6), ("Trimestral", 3), ("Mensal", 1)]


def pct(v: Any, decimals: int = 1) -> str:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "—"
    return "—" if not math.isfinite(x) else f"{fmt.num(x * 100, decimals)}%"


def short_label(key: str, labels: dict[str, str] | None = None) -> str:
    """Rótulo curto de um ativo na tabela: o código (CDI, BOVA11) ou, para fundo, o apelido."""
    if key.startswith(FUND_PREFIX):
        nick = fund_nickname((labels or {}).get(key, ""))
        return nick or key
    return key


def describe(weights: dict[str, float], labels: dict[str, str] | None = None) -> str:
    """ "60% CDI · 40% IBOV" (maior peso primeiro); fundos pelo apelido."""
    parts = sorted(((k, w) for k, w in weights.items() if w > 1e-9), key=lambda kv: (-kv[1], kv[0]))
    return " · ".join(f"{fmt.num(w * 100, 0)}% {short_label(k, labels)}" for k, w in parts)


def bands_summary(b: Bands) -> str:
    base = "real" if b.real else "nominal"
    parts = [
        f"volatilidade ≤ {pct(b.vol[1], 0)} a.a.",
        f"pior queda ≤ {pct(b.max_dd, 0)}",
        f"até {b.k} ativos",
        f"horizonte {b.horizon_years} anos ({base}, {b.currency})",
    ]
    if b.recovery_months is not None:
        parts.append(f"recuperação ≤ {b.recovery_months} meses")
    if b.worst_12m is not None:
        parts.append(f"pior 12 meses ≥ −{pct(b.worst_12m, 0)}")
    lv = profile.levels(b)
    caps = {**expo.caps(lv), **expo.floors(lv)}
    if caps:
        parts.append("aversão a riscos: " + ", ".join(
            f"{expo.label_lower(k)} {expo.fmt_limit(k, v)}" for k, v in caps.items()
        ))  # fmt: skip
    try:
        label = profile.nearest_label(b)
    except Exception:  # o rótulo é só um apoio de leitura
        label = ""
    head = f"<b>Perfil{': ' + label if label else ''}</b> — "
    return head + " · ".join(parts)


# ------------------------------------------------------------------ dados (fora da GUI)


def _universe(db_path: Path | None, enable_yahoo: bool) -> list[Any]:
    from polinvest.market import universe

    with DataStore(db_path) as store:
        return list(universe.available_universe(store, enable_yahoo=enable_yahoo))


def _prepare_rule(
    db_path: Path | None,
    rule: dict[str, Any],
    k: int,
    min_years: float,
    per_style: int,
    enable_yahoo: bool,
) -> tuple[Any, Any]:
    """Universo por regra: ativos da base (``Resolved``) e o pré-filtro para o grid."""
    from polinvest.market import universe_rules

    with DataStore(db_path, wait_seconds=5) as store:
        resolved = universe_rules.resolve(rule, store)
        pref = universe_rules.prefilter_with_data(
            resolved.members, store, k=k, min_years=min_years, per_style=per_style,
            enable_yahoo=enable_yahoo,
        )  # fmt: skip
        return resolved, pref


def _full_names(db_path: Path | None, keys: list[str]) -> dict[str, str]:
    """Nome completo (cadastro CVM) dos fundos, para a dica e o painel Sobre."""
    out: dict[str, str] = {}
    with DataStore(db_path) as store:
        for k in keys:
            if k.startswith(FUND_PREFIX):
                info = store.fund_info(k.removeprefix(FUND_PREFIX))
                name = info.get("registry.name") or info.get("lamina.fantasy_name")
                if name:
                    out[k] = str(name)
    return out


def _load_exposures(db_path: Path | None, keys: list[str]) -> dict[str, Any]:
    """Vetor de exposições (com a origem de cada número) de cada ativo: fundos pela base (CDA,
    lâmina, classe, regressão, extrato), índices pela tabela curada e a duration da ANBIMA."""
    with DataStore(db_path) as store:
        return dict(expo.assets(keys, store))


def _search(db_path: Path | None, text: str) -> list[Any]:
    from polinvest.market import universe

    with DataStore(db_path) as store:
        return list(universe.search_assets(text, store, limit=30))


def _load_panel(db_path: Path | None, keys: list[str], bands: Bands, enable_yahoo: bool) -> Any:
    """Painel dos ativos escolhidos; acrescenta (se cobrirem o mesmo período) os ativos da
    carteira-modelo do rótulo, só para a comparação — o grid usa apenas ``keys``."""
    from polinvest.market import universe

    with DataStore(db_path) as store:
        panel = universe.load_panel(keys, store, currency=bands.currency, real=bands.real,
                                    freq="M", enable_yahoo=enable_yahoo)  # fmt: skip
        try:
            label = profile.nearest_label(bands)
            ref = next((profile.REFERENCE_PORTFOLIOS[lb] for lb in profile.LABELS
                        if lb in label), None)  # fmt: skip
        except Exception:
            ref = None
        if not ref:
            return panel
        cols = list(panel.returns.columns)
        extra: list[str] = []
        for key in ref:
            if key in cols or any(a in cols for a in profile.ALTERNATES.get(key, ())):
                continue
            extra.append(key)
        if not extra:
            return panel
        idx = panel.returns.index
        try:
            more = universe.load_panel(extra, store, currency=bands.currency, real=bands.real,
                                       freq="M", start=idx[0], end=idx[-1],
                                       enable_yahoo=enable_yahoo)  # fmt: skip
        except (LookupError, ValueError):
            return panel
        add = more.returns.reindex(idx)
        if add.isna().any().any():
            return panel  # não cobre o período: a comparação com o modelo fica de fora (nota)
        labels = {**panel.labels, **more.labels}
        notes = {**more.notes, **panel.notes}
        splices = {**more.splices, **panel.splices}
        return dataclasses.replace(panel, returns=pd.concat([panel.returns, add], axis=1),
                                   labels=labels, notes=notes, splices=splices)  # fmt: skip


# ------------------------------------------------------------------ tabela de candidatas

COLUMNS = [  # chave, título, formato, dica
    ("_decision", "Decisão", "decision", "Aprovada (vai para Carteiras) ou rejeitada por você"),
    ("name", "Carteira", "text", "Posição no ranking, ou a comparação obrigatória (1/N e modelo)"),
    ("weights", "Pesos", "text", "Pesos-alvo (múltiplos de 5%), rebalanceados conforme a premissa"),
    ("n_assets", "Nº", "int", "Número de ativos (simplicidade)"),
    ("potential", "Retorno esp.", "pct", "Retorno esperado: mediana do retorno anualizado nas "
     "janelas do tamanho do horizonte do perfil (é o que o otimizador maximiza)"),
    ("worst_horizon", "Pior janela", "pct", "Pior retorno anualizado entre as janelas do "
     "horizonte"),
    ("vol", "Volat.", "pct", "Volatilidade anual dos retornos mensais"),
    ("max_dd", "Pior queda", "dd", "Maior queda do pico ao vale no período"),
    ("recovery", "Recup.", "months", "Maior tempo abaixo do pico (meses); conta o mergulho em curso"),
    ("worst_12m", "Pior 12m", "pct", "Pior retorno em uma janela de 12 meses"),
    ("exp_duration_br", "Duration", "years", "Duration dos juros brasileiros da carteira, em anos "
     "(soma ponderada da duration de cada ativo; detalhes no painel Sobre)"),
    ("sharpe", "Sharpe", "num2", "Retorno acima do CDI/T-bill por unidade de risco (não deflacionado)"),
    ("neighbors_ok", "Robustez", "pct0", "Parte das vizinhas (±5% em um par de ativos) que também "
     "respeitam os limites de risco: platô (alto) é melhor que pico (baixo)"),
    *[(f"adh_{y}", f"Ader. {y}a", "pct0", f"% do tempo dentro da faixa de 80% do cone da própria "
       f"carteira (retorno e volatilidade dela), nas janelas de {y} anos (≈80% seria o "
       f"esperado pelo modelo)") for y in WINDOWS],
    ("rank_reason", "Por quê", "text", "Critério da posição"),
]  # fmt: skip


class CandidatesModel(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[dict[str, Any]] = []
        self.bands: Bands | None = None

    def refresh_row(self, i: int) -> None:
        self.dataChanged.emit(self.index(i, 0), self.index(i, len(COLUMNS) - 1))

    def set_rows(self, rows: list[dict[str, Any]], bands: Bands | None) -> None:
        self.beginResetModel()
        self.rows = rows
        self.bands = bands
        self.endResetModel()

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.rows)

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
            return COLUMNS[section][3]
        return None

    def _out_of_band(self, key: str, v: float) -> bool:
        b = self.bands
        if b is None or not math.isfinite(v):
            return False
        if key == "vol":
            return not b.vol[0] - 1e-9 <= v <= b.vol[1] + 1e-9
        if key == "max_dd":
            return v > b.max_dd + 1e-9
        if key == "recovery" and b.recovery_months is not None:
            return v > b.recovery_months + 1e-9
        if key == "worst_12m" and b.worst_12m is not None:
            return v < -b.worst_12m - 1e-9
        return False

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        key, _title, kind, _tip = COLUMNS[index.column()]
        v = row.get(key)
        compare = bool(row.get("_compare"))
        rejected = row.get("_decision") == "rejected"
        if kind == "decision":
            if role == Qt.ItemDataRole.DisplayRole:
                return {"approved": "✓ aprovada", "rejected": "✗ rejeitada"}.get(str(v or ""), "")
            if role == Qt.ItemDataRole.ForegroundRole:
                return QBrush(QColor(theme.UP if v == "approved" else theme.MUTED))
            if role == Qt.ItemDataRole.ToolTipRole and v == "approved":
                return f"Salva em Carteiras como “{row.get('_saved_as', '')}”"
            if role == Qt.ItemDataRole.BackgroundRole and compare:
                return QBrush(QColor(COMPARE_BG))
            return None
        if role == Qt.ItemDataRole.ForegroundRole and rejected:
            return QBrush(QColor("#5c636b"))  # rejeitada: apagada, mas ainda legível
        if role == Qt.ItemDataRole.DisplayRole:
            if kind == "text":
                return str(v or "")
            if v is None or (isinstance(v, float) and not math.isfinite(v)):
                return "—"
            if kind == "int":
                return str(int(v))
            if kind == "pct":
                return pct(v)
            if kind == "pct0":
                return pct(v, 0)
            if kind == "dd":
                return pct(-float(v))
            if kind == "months":
                return f"{round(float(v))} m"
            if kind == "years":
                return f"{fmt.num(float(v), 1)} a"
            return fmt.num(float(v), 2)
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if kind == "text":
                return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.BackgroundRole and compare:
            return QBrush(QColor(COMPARE_BG))
        if role == Qt.ItemDataRole.ForegroundRole:
            if (kind not in ("text", "int") and isinstance(v, (int, float))
                    and self._out_of_band(key, float(v))):  # fmt: skip
                return QBrush(QColor(theme.DOWN))
            if compare:
                return QBrush(QColor("#c8b8ff"))
            return None
        if role == Qt.ItemDataRole.FontRole and compare and key == "name":
            f = QFont()
            f.setItalic(True)
            return f
        if role == Qt.ItemDataRole.ToolTipRole:
            if key == "weights":
                return row.get("weights_long", v)
            if key == "rank_reason":
                return str(v or "")
            if (kind not in ("text", "int") and isinstance(v, (int, float))
                    and self._out_of_band(key, float(v))):  # fmt: skip
                return "Fora da faixa do perfil"
        return None


def heat_color(v: float) -> QColor:
    """0% → vermelho escuro; 80% (o esperado pelo modelo) ou mais → verde."""
    if not math.isfinite(v):
        return QColor("#262b31")
    x = max(0.0, min(1.0, v / 0.8))
    lo, hi = np.array([92, 33, 38]), np.array([30, 110, 70])
    c = lo + (hi - lo) * x
    return QColor(int(c[0]), int(c[1]), int(c[2]))


# ------------------------------------------------------------------ página


class OptimizerPage(QWidget):
    """Otimizador em grade: universo, simplicidade (k), objetivo → candidatas e diagnósticos."""

    send_to_simulator = Signal(dict, str)  # pesos, nome
    details = Signal(str, str)  # chave, HTML para o painel Sobre
    approved = Signal(dict, str, str, str)  # pesos, nome, anotações, id do universo
    save_subset = Signal(str, str, list)  # id do universo, nome, chaves

    def __init__(self, db_path: Path | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._yahoo = False
        self._stop = False
        self._job: workers.Job | None = None
        self._loaded_universe = False
        self.assets: list[Any] = []
        self.bands: Bands = self._initial_bands()
        self.result: opt.OptimizeResult | None = None
        self._job_bands: Bands = self.bands
        self.panel: Any = None
        self.rows: list[dict[str, Any]] = []
        self.full_names: dict[str, str] = {}
        self.exposures: dict[str, Any] = {}  # chave → exposure.AssetExposure (última busca)
        self.library: Any = None  # PortfolioLibrary (universos salvos), dado pela janela
        self.universe_id = ""  # "" = padrão do sistema
        self.portfolio_id = ""  # carteira cujos pesos são realocados ("" = modo universo)
        self.rule_kept: list[str] | None = None  # universo por regra: chaves do pré-filtro
        self.prefiltered: Any = None  # universe_rules.Prefiltered do universo por regra
        self._rule_token = 0  # descarta resultados de pré-filtro velhos
        self._rule_timer = QTimer(self)
        self._rule_timer.setSingleShot(True)
        self._rule_timer.setInterval(350)
        self._rule_timer.timeout.connect(self._run_prefilter)
        pg.setConfigOptions(antialias=True, background="#16191d", foreground="#c9d1d9")

        root = QHBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.addWidget(self._build_left())
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self._build_top())
        split.addWidget(self._build_charts())
        split.setSizes([520, 420])
        root.addWidget(split, 1)
        self._show_bands()
        self.refresh_universes()
        self._mode_changed()
        self._update_count()

    # ---------------------------------------------------------- construção
    @staticmethod
    def _initial_bands() -> Bands:
        try:
            return profile.default_bands("Moderado")
        except Exception:
            return Bands(vol=(0.05, 0.10), max_dd=0.15, potential=(0.03, 0.06))

    def _build_left(self) -> QWidget:
        left = QFrame()
        left.setFixedWidth(300)
        lay = QVBoxLayout(left)
        lay.setContentsMargins(0, 0, 8, 0)
        title = QLabel("Otimizador")
        title.setObjectName("pageTitle")
        lay.addWidget(title)
        self.basis_bar = BasisBar(self)
        lay.addWidget(self.basis_bar)
        self.bands_label = QLabel()
        self.bands_label.setWordWrap(True)
        self.bands_label.setTextFormat(Qt.TextFormat.RichText)
        self.bands_label.setToolTip(icons.tip(
            "Faixas do perfil",
            "Vêm da tela Perfil. O otimizador só aceita carteiras que cumpriram todas elas no "
            "período comum dos ativos.",
        ))  # fmt: skip
        lay.addWidget(self.bands_label)

        lay.addWidget(self._section("Universo ou carteira"))
        self.universe_combo = QComboBox()
        self.universe_combo.setToolTip(icons.tip(
            "Universo ou carteira",
            "Um universo (o padrão do sistema, os predefinidos ou os que você definiu na sessão "
            "Carteiras): o otimizador escolhe os ativos e os pesos. Uma carteira: os ativos ficam "
            "os dela e o otimizador só realoca os pesos.",
        ))  # fmt: skip
        self.universe_combo.activated.connect(lambda _i: self._source_chosen())
        lay.addWidget(self.universe_combo)
        self.portfolio_label = QLabel("")
        self.portfolio_label.setWordWrap(True)
        self.portfolio_label.setTextFormat(Qt.TextFormat.RichText)
        self.portfolio_label.setVisible(False)
        lay.addWidget(self.portfolio_label)
        self.rule_box = self._build_rule_box()
        lay.addWidget(self.rule_box)
        self.mode_best = QRadioButton("Achar o melhor subconjunto")
        self.mode_best.setToolTip(icons.tip(
            "Melhor subconjunto",
            "O otimizador combina livremente os ativos do universo (até k por carteira) e mostra "
            "as melhores combinações.",
        ))  # fmt: skip
        self.mode_subset = QRadioButton("Otimizar num subconjunto que eu escolho")
        self.mode_subset.setToolTip(icons.tip(
            "Subconjunto escolhido",
            "Marque os ativos (ou escolha um subconjunto salvo): o otimizador só usa estes.",
        ))  # fmt: skip
        self.mode_best.setChecked(True)
        self.mode_best.toggled.connect(lambda _on: self._mode_changed())
        lay.addWidget(self.mode_best)
        lay.addWidget(self.mode_subset)
        subset_row = QHBoxLayout()
        self.subset_combo = QComboBox()
        self.subset_combo.setToolTip("Subconjuntos salvos neste universo")
        self.subset_combo.activated.connect(lambda _i: self._apply_subset())
        subset_row.addWidget(self.subset_combo, 1)
        self.save_subset_btn = icons.button("", "save", "Salvar subconjunto",
                                            "Guarda os ativos marcados com um nome, neste "
                                            "universo.")  # fmt: skip
        self.save_subset_btn.clicked.connect(self._save_subset_clicked)
        subset_row.addWidget(self.save_subset_btn)
        self.subset_box = QWidget()
        self.subset_box.setLayout(subset_row)
        subset_row.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.subset_box)
        self.universe_list = QListWidget()
        self.universe_list.setToolTip(icons.tip(
            "Ativos considerados",
            "Marque os ativos que podem entrar nas carteiras. Mais ativos = mais combinações "
            "(e mais risco de achar uma carteira só por sorte).",
        ))  # fmt: skip
        self.universe_list.itemChanged.connect(lambda _i: self._user_picked())
        lay.addWidget(self.universe_list, 1)
        sel = QHBoxLayout()
        all_b = QPushButton("Todos")
        none_b = QPushButton("Nenhum")
        all_b.clicked.connect(lambda: self._user_check_all(True))
        none_b.clicked.connect(lambda: self._user_check_all(False))
        sel.addWidget(all_b)
        sel.addWidget(none_b)
        self.sel_buttons = (all_b, none_b)
        sel.addStretch(1)
        lay.addLayout(sel)
        add = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Acrescentar: série, ticker, fundo ou CNPJ")
        self.search_edit.returnPressed.connect(self._search)
        add.addWidget(self.search_edit, 1)
        find = icons.button("", "plus", "Acrescentar ativo",
                            "Busca na base (séries, tickers da B3 e fundos) e acrescenta ao "
                            "universo.")  # fmt: skip
        find.clicked.connect(self._search)
        add.addWidget(find)
        self.add_button = find
        lay.addLayout(add)

        lay.addWidget(self._section("Parâmetros"))
        row = QHBoxLayout()
        row.addWidget(QLabel("Máx. de ativos (k)"))
        self.k_spin = QSpinBox()
        self.k_spin.setRange(1, 8)
        self.k_spin.setValue(self.bands.k)
        self.k_spin.setToolTip(icons.tip(
            "Simplicidade", "Número máximo de ativos por carteira. Em empate, o otimizador prefere "
            "a mais simples.",
        ))  # fmt: skip
        self.k_spin.valueChanged.connect(lambda _v: self._k_changed())
        row.addWidget(self.k_spin)
        row.addStretch(1)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Objetivo"))
        self.objective = QComboBox()
        for key, text in opt.OBJECTIVES.items():
            self.objective.addItem(text[0].upper() + text[1:], key)
        row2.addWidget(self.objective, 1)
        lay.addLayout(row2)
        row3 = QHBoxLayout()
        row3.addWidget(QLabel("Rebalanceamento"))
        self.rebalance = QComboBox()
        for text, every in REBALANCE:
            self.rebalance.addItem(text, every)
        row3.addWidget(self.rebalance, 1)
        lay.addLayout(row3)
        self.count_label = QLabel()
        self.count_label.setObjectName("muted")
        self.count_label.setWordWrap(True)
        lay.addWidget(self.count_label)

        buttons = QHBoxLayout()
        self.run_button = icons.button("Otimizar", "grid", "Otimizar",
                                       "Testa todas as carteiras do grid (passos de 5%) e mostra "
                                       "as de maior retorno esperado que respeitam os limites do perfil.")  # fmt: skip
        self.run_button.clicked.connect(self.run)
        self.stop_button = icons.button("Parar", "minus", "Parar", "Interrompe a otimização.")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self._request_stop)
        buttons.addWidget(self.run_button, 1)
        buttons.addWidget(self.stop_button)
        lay.addLayout(buttons)
        self.progress_label = QLabel(" ")
        self.progress_label.setObjectName("muted")
        self.progress_label.setWordWrap(True)
        lay.addWidget(self.progress_label)
        return left

    def _build_rule_box(self) -> QWidget:
        """Pré-filtro dos universos por regra (grandes demais para a busca exaustiva)."""
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)
        row = QHBoxLayout()
        row.addWidget(QLabel("Histórico mín."))
        self.min_years = QDoubleSpinBox()
        self.min_years.setRange(0.0, 30.0)
        self.min_years.setSingleStep(0.5)
        self.min_years.setDecimals(1)
        self.min_years.setSuffix(" anos")
        self.min_years.setToolTip(icons.tip(
            "Histórico mínimo",
            "Ativos com menos dados que isso ficam fora do grid. Mais anos = período comum mais "
            "longo (mais crises no teste), menos ativos.",
        ))  # fmt: skip
        self.min_years.valueChanged.connect(lambda _v: self._rule_timer.start())
        row.addWidget(self.min_years)
        row.addWidget(QLabel("Por estilo"))
        self.per_style = QSpinBox()
        self.per_style.setRange(0, 9)
        self.per_style.setValue(1)
        self.per_style.setSpecialValueText("livre")
        self.per_style.setToolTip(icons.tip(
            "Por estilo",
            "No máximo quantos ativos do mesmo estilo (fundos: estilo medido na tela Fundos; "
            "ETFs curados: índice de referência). Fica o maior (PL ou volume).",
        ))  # fmt: skip
        self.per_style.valueChanged.connect(lambda _v: self._rule_timer.start())
        row.addWidget(self.per_style)
        lay.addLayout(row)
        self.prefilter_label = QLabel(" ")
        self.prefilter_label.setObjectName("muted")
        self.prefilter_label.setWordWrap(True)
        self.prefilter_label.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.prefilter_label)
        box.setVisible(False)
        return box

    @staticmethod
    def _section(text: str) -> QLabel:
        lb = QLabel(text.upper())
        lb.setStyleSheet(f"color: {theme.MUTED}; font-weight: 600; padding-top: 8px;")
        return lb

    def _build_top(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        self.summary = QLabel("Escolha o universo e clique em Otimizar.")
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.summary)
        self.table_model = CandidatesModel()
        self.table = QTableView()
        self.table.setModel(self.table_model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(22)
        self.table.setAlternatingRowColors(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setStretchLastSection(True)
        self.table.selectionModel().selectionChanged.connect(lambda *_a: self._selection_changed())
        self.table.doubleClicked.connect(lambda _i: self._send())
        lay.addWidget(self.table, 1)
        bottom = QHBoxLayout()
        self.notes_label = QLabel(" ")
        self.notes_label.setObjectName("muted")
        self.notes_label.setWordWrap(True)
        self.notes_label.setTextFormat(Qt.TextFormat.RichText)
        bottom.addWidget(self.notes_label, 1)
        self.send_button = icons.button("Levar para o Simulador", "chart", "Levar para o Simulador",
                                        "Abre a carteira selecionada no Simulador, para testar "
                                        "aportes, retiradas e crises.")  # fmt: skip
        self.send_button.setEnabled(False)
        self.send_button.clicked.connect(self._send)
        self.approve_button = QPushButton("✓ Aprovar")
        self.approve_button.setToolTip(icons.tip(
            "Aprovar (tecla A)",
            "A carteira entra no conjunto de carteiras do sistema (sessão Carteiras), com as "
            "métricas e o perfil anotados. A seleção passa para a próxima ainda não decidida.",
        ))  # fmt: skip
        self.approve_button.setStyleSheet(f"color: {theme.UP}; font-weight: 600;")
        self.approve_button.clicked.connect(self.approve_selected)
        self.reject_button = QPushButton("✗ Rejeitar")
        self.reject_button.setToolTip(icons.tip(
            "Rejeitar (tecla R)",
            "Marca a carteira como descartada (fica apagada na lista) e passa para a próxima.",
            "Clicar de novo numa decisão desfaz.",
        ))  # fmt: skip
        self.reject_button.clicked.connect(self.reject_selected)
        for b in (self.approve_button, self.reject_button):
            b.setEnabled(False)
            bottom.addWidget(b, 0, Qt.AlignmentFlag.AlignTop)
        bottom.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignTop)
        QShortcut(QKeySequence("A"), self.table, self.approve_selected)
        QShortcut(QKeySequence("R"), self.table, self.reject_selected)
        lay.addLayout(bottom)
        return w

    def _build_charts(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 0)
        # mapa de calor carteira × janela
        heat_box = QVBoxLayout()
        heat_title = QLabel("<b>Aderência</b>: % do tempo na faixa")
        heat_title.setToolTip(icons.tip(
            "Mapa de calor carteira × janela",
            "Para cada tamanho de janela, a carteira é simulada começando em cada mês do histórico; "
            "a célula mostra a fração de (janela × mês) dentro da faixa de 80% do cone do perfil. "
            "Pelo próprio modelo, ~80% seria o esperado.",
            "“—” = dados insuficientes para a janela.",
        ))  # fmt: skip
        heat_box.addWidget(heat_title)
        self.heat = QTableWidget(0, len(WINDOWS))
        self.heat.setHorizontalHeaderLabels([f"{y} anos" for y in WINDOWS])
        self.heat.verticalHeader().setDefaultSectionSize(20)
        self.heat.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.heat.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.heat.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.heat.setFixedWidth(270)
        heat_box.addWidget(self.heat, 1)
        lay.addLayout(heat_box)
        # dispersão vol × potencial
        sc_box = QVBoxLayout()
        self.scatter_title = QLabel(
            "<b>Volatilidade × retorno esperado</b> (amostra das avaliadas)"
        )
        sc_box.addWidget(self.scatter_title)
        self.scatter = pg.PlotWidget(axisItems={"left": plotkit.PlainAxis("left"),
                                                "bottom": plotkit.PlainAxis("bottom")})  # fmt: skip
        self.scatter.showGrid(x=True, y=True, alpha=0.15)
        self.scatter.setLabel("bottom", "volatilidade (% a.a.)")
        self.scatter.setLabel("left", "retorno esperado (% a.a.)")
        self.scatter_legend = self.scatter.addLegend(
            offset=(-6, -6), brush=pg.mkBrush(22, 25, 29, 200)
        )
        sc_box.addWidget(self.scatter, 1)
        lay.addLayout(sc_box, 1)
        # spaghetti sobre o cone
        sp_box = QVBoxLayout()
        head = QHBoxLayout()
        self.spaghetti_title = QLabel("<b>Janelas sobre o cone</b>")
        head.addWidget(self.spaghetti_title, 1)
        self.window_combo = QComboBox()
        for y in WINDOWS:
            self.window_combo.addItem(f"{y} anos", y)
        self.window_combo.setCurrentIndex(1)
        self.window_combo.currentIndexChanged.connect(lambda _i: self._draw_spaghetti())
        head.addWidget(self.window_combo)
        sp_box.addLayout(head)
        self.spaghetti = pg.PlotWidget(axisItems={"left": plotkit.PlainAxis("left"),
                                                  "bottom": plotkit.PlainAxis("bottom")})  # fmt: skip
        self.spaghetti.showGrid(x=True, y=True, alpha=0.15)
        self.spaghetti.setLabel("bottom", "anos desde o início da janela")
        self.spaghetti.setLabel("left", "patrimônio (início = 100)")
        sp_box.addWidget(self.spaghetti, 1)
        self.spaghetti_note = QLabel(" ")
        self.spaghetti_note.setObjectName("muted")
        self.spaghetti_note.setWordWrap(True)
        sp_box.addWidget(self.spaghetti_note)
        lay.addLayout(sp_box, 1)
        return w

    # ---------------------------------------------------------- entradas externas
    def set_bands(self, bands: Bands) -> None:
        """Faixas vindas do Perfil (moeda, base real/nominal e k incluídos)."""
        self.bands = bands
        if not self.portfolio_id:  # na realocação, k = nº de ativos da carteira
            self.k_spin.blockSignals(True)
            self.k_spin.setValue(max(1, min(8, bands.k)))
            self.k_spin.blockSignals(False)
        self._show_bands()
        self._update_count()

    def set_enable_yahoo(self, on: bool) -> None:
        if on != self._yahoo:
            self._yahoo = on
            if self._rule_params() is not None:
                self._run_prefilter()
            elif self._loaded_universe and not self.universe_id:
                self.reload_universe()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._loaded_universe:
            self._loaded_universe = True
            QTimer.singleShot(0, self.reload_universe)

    def reload_universe(self, sync: bool = False) -> None:
        self._loaded_universe = True
        db, yahoo = self._db_path, self._yahoo
        if sync:
            self._fill_universe(_universe(db, yahoo))
            return
        job = workers.Job(
            lambda _p: _universe(db, yahoo), "otimizador: lendo o universo", owner=self
        )
        job.signals.done.connect(self._fill_universe)
        job.signals.failed.connect(lambda m: self.progress_label.setText(f"Universo: {m}"))
        workers.start(job)

    def _fill_universe(self, assets: object) -> None:
        checked = {a.key for a in self.assets if self._is_checked(a.key)} if self.assets else None
        from polinvest.market.universe import NOT_INVESTABLE

        self.assets = (
            [a for a in assets if a.key not in NOT_INVESTABLE] if isinstance(assets, list) else []
        )
        self.universe_list.blockSignals(True)
        self.universe_list.clear()
        for a in self.assets:
            self._add_item(a, checked is None or a.key in checked)
        self.universe_list.blockSignals(False)
        self._update_count()

    def _add_item(self, asset: Any, checked: bool) -> None:
        item = QListWidgetItem(f"{asset.label}  ·  {asset.key}")
        item.setData(Qt.ItemDataRole.UserRole, asset.key)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        tip = f"<b>{asset.label}</b> ({asset.key})<br>{asset.group} · {asset.currency}"
        if getattr(asset, "proxy", None):
            tip += f"<br>histórico alongado com {asset.proxy}"
        if getattr(asset, "note", ""):
            tip += f"<br><span style='color:{theme.MUTED}'>{asset.note}</span>"
        item.setToolTip(tip)
        self.universe_list.addItem(item)

    def _is_checked(self, key: str) -> bool:
        for i in range(self.universe_list.count()):
            it = self.universe_list.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == key:
                return it.checkState() == Qt.CheckState.Checked
        return False

    def _check_all(self, on: bool) -> None:
        self.universe_list.blockSignals(True)
        for i in range(self.universe_list.count()):
            self.universe_list.item(i).setCheckState(
                Qt.CheckState.Checked if on else Qt.CheckState.Unchecked
            )
        self.universe_list.blockSignals(False)
        self._update_count()

    def selected_keys(self) -> list[str]:
        out = []
        for i in range(self.universe_list.count()):
            it = self.universe_list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                out.append(str(it.data(Qt.ItemDataRole.UserRole)))
        return out

    def _search(self) -> None:
        text = self.search_edit.text().strip()
        if len(text) < 2:
            return
        db = self._db_path
        job = workers.Job(
            lambda _p: _search(db, text), f"otimizador: buscando “{text}”", owner=self
        )
        job.signals.done.connect(self._show_search)
        job.signals.failed.connect(lambda m: self.progress_label.setText(f"Busca: {m}"))
        workers.start(job)

    def _show_search(self, found: object) -> None:
        assets = list(found) if isinstance(found, list) else []
        have = {a.key for a in self.assets}
        menu = QMenu(self)
        for a in assets[:30]:
            if a.key in have:
                continue
            act = menu.addAction(f"{a.label} · {a.key} ({a.group})")
            act.triggered.connect(lambda _c=False, a=a: self._add_asset(a))
        if menu.isEmpty():
            menu.addAction("Nada novo encontrado").setEnabled(False)
        menu.popup(self.search_edit.mapToGlobal(self.search_edit.rect().bottomLeft()))

    def _add_asset(self, asset: Any) -> None:
        self.assets.append(asset)
        self._add_item(asset, True)
        self.search_edit.clear()
        self._update_count()

    # ---------------------------------------------------------- execução
    def _show_bands(self) -> None:
        self.bands_label.setText(bands_summary(self.bands))

    def _update_count(self) -> None:
        n = len(self.selected_keys())
        k = self.k_spin.value()
        total = opt.grid_size(n, k) if n else 0
        text = (f"{n} ativos, até {k} por carteira → <b>{opt.fmt_int(total)}</b> carteiras no "
                "grid de 5%")  # fmt: skip
        if total > opt.MAX_GRID:
            hint = ("reduza k ou escolha um subconjunto (modo “Otimizar num subconjunto que eu "
                    "escolho”)") if self.mode_best.isChecked() else "reduza k ou desmarque ativos"  # fmt: skip
            text += (
                f"<br><span style='color:{theme.DOWN}'>demais para a busca exaustiva: {hint}</span>"
            )
        elif total > 3_000_000:
            text += "<br>pode levar alguns minutos"
        self.count_label.setText(text)
        self.run_button.setEnabled(0 < total <= opt.MAX_GRID and self._job is None)

    def _request_stop(self) -> None:
        self._stop = True
        self.progress_label.setText("Parando…")

    def _make_work(self) -> Any:
        """Lê os parâmetros na thread da GUI e devolve a função que roda no worker."""
        keys = self.selected_keys()
        bands = dataclasses.replace(self.bands, k=self.k_spin.value())
        objective = str(self.objective.currentData())
        every = int(self.rebalance.currentData())
        db, yahoo = self._db_path, self._yahoo
        self._job_bands = bands
        src = self._portfolio()
        extra = [(f"Atual: {src.name}", src.weights())] if src is not None else None

        def work(progress_cb: Any) -> tuple[Any, opt.OptimizeResult, dict[str, Any]]:
            progress_cb("Carregando o painel de retornos…")
            panel = _load_panel(db, keys, bands, yahoo)
            progress_cb("Classificando as exposições a riscos dos ativos…")
            items = _load_exposures(db, list(panel.returns.columns))
            res = opt.optimize(panel, bands, objective=objective, top=20, keys=keys,
                               rebalance_every=every, windows=WINDOWS, progress=progress_cb,
                               stop=lambda: self._stop, extra_comparisons=extra,
                               exposures=expo.frame(items))  # fmt: skip
            return panel, res, items

        return work

    def run(self) -> None:
        keys = self.selected_keys()
        if not keys or self._job is not None:
            return
        self._stop = False
        self.run_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.progress_label.setText("Começando…")
        job = workers.Job(self._make_work(), "otimizador", owner=self)
        job.signals.progress.connect(self.progress_label.setText)
        job.signals.done.connect(self._finished)
        job.signals.failed.connect(self._failed)
        self._job = job
        workers.start(job)

    def run_sync(self) -> None:
        """Roda na thread atual (testes e captura de tela)."""
        self._stop = False
        self._finished(self._make_work()(lambda _t: None))

    def _failed(self, message: str) -> None:
        self._job = None
        self.stop_button.setEnabled(False)
        self.progress_label.setText(f"<span style='color:{theme.DOWN}'>Falhou: {message}</span>")
        self._update_count()

    def _finished(self, out: object) -> None:
        self._job = None
        self.stop_button.setEnabled(False)
        self._update_count()
        if not isinstance(out, tuple):
            return
        panel, res, items = out
        self.panel, self.result, self.exposures = panel, res, items
        self._sync_windows()
        bands = self._job_bands
        self.progress_label.setText("Interrompida." if res.cancelled else "Pronto.")
        self._show_result(res, bands)

    # ---------------------------------------------------------- resultados
    def _show_result(self, res: opt.OptimizeResult, bands: Bands) -> None:
        rows: list[dict[str, Any]] = []
        labels = dict(getattr(self.panel, "labels", {}) or {})

        def as_row(
            rec: dict[str, Any], keys: list[str], name: str, compare: bool
        ) -> dict[str, Any]:
            w = {k: float(rec.get(k, 0.0) or 0.0) for k in keys}
            w = {k: v for k, v in w.items() if v > 1e-9}
            out = dict(rec)
            out["name"] = name
            out["weights"] = describe(w, labels)
            out["weights_long"] = self._weights_long(w)
            out["_w"] = w
            out["_compare"] = compare
            return out

        if res.comparison is not None:
            comp_keys = [c for c in res.comparison.columns if c not in _NON_WEIGHT]
            for rec in res.comparison.to_dict("records"):
                rows.append(as_row(rec, comp_keys, str(rec.get("name", "")), True))
        for i, rec in enumerate(res.candidates.to_dict("records")):
            rows.append(as_row(rec, res.keys, f"#{i + 1}", False))
        self.rows = rows
        self.table_model.set_rows(rows, bands)
        self._request_full_names(sorted({k for r in rows for k in r["_w"]}))
        self.table.resizeColumnsToContents()
        for c, (key, *_r) in enumerate(COLUMNS):
            if key == "weights":
                self.table.setColumnWidth(c, min(330, self.table.columnWidth(c)))
            if key == "rank_reason":
                self.table.setColumnWidth(c, 360)
        first = sum(1 for r in rows if r["_compare"])
        if len(rows) > first:
            self.table.selectRow(first)
        elif rows:
            self.table.selectRow(0)
        self._fill_heat(rows)
        self._draw_scatter(res, bands, rows)
        self._show_summary(res, bands)
        self._draw_spaghetti()

    def _show_summary(self, res: opt.OptimizeResult, bands: Bands) -> None:
        objective = opt.OBJECTIVES.get(res.objective, res.objective)
        head = (
            f"<b>{opt.fmt_int(res.tested)}</b> carteiras testadas · "
            f"<b>{opt.fmt_int(res.stage1)}</b> passaram no filtro rápido · "
            f"<b>{opt.fmt_int(res.survivors)}</b> respeitaram os limites · "
            f"critério: {objective}"
        )
        if res.exposure_caps:
            head += (f" · <b>{opt.fmt_int(res.excluded_by_exposure)}</b> excluídas pela aversão "
                     "a riscos")  # fmt: skip
        warn = (
            f"<span style='color:#e3b341'>Sobreajuste:</span> a melhor entre "
            f"{opt.fmt_int(res.tested)} tentativas no mesmo histórico parece ótima no passado por "
            "construção. Compare com 1/N e com a carteira-modelo (linhas destacadas) e prefira "
            "robustez e aderência altas. Resultado histórico não é promessa."
        )
        prem = " · ".join(res.premises)
        self.summary.setText(f"{head}<br>{warn}<br><span style='color:{theme.MUTED}'>{prem}</span>")
        notes = [n for n in res.notes if "Foram testadas" not in n]
        sources = getattr(self.panel, "notes", {}) or {}
        used = [k for k in res.keys if k in sources]
        if used:
            notes.append("<u>Fontes e emendas</u> (passe o mouse)")
        self.notes_label.setText("<br>".join(notes) or " ")
        self.notes_label.setToolTip(
            "<div style='max-width:640px'>"
            + "<br>".join(f"<b>{k}</b>: {sources[k]}" for k in used)
            + "</div>"
            if used
            else ""
        )

    def _fill_heat(self, rows: list[dict[str, Any]]) -> None:
        self.heat.setRowCount(len(rows))
        self.heat.setVerticalHeaderLabels([str(r["name"]).replace("(pesos iguais)", "").strip()
                                           for r in rows])  # fmt: skip
        for i, r in enumerate(rows):
            for j, y in enumerate(WINDOWS):
                v = r.get(f"adh_{y}")
                x = float(v) if isinstance(v, (int, float)) else math.nan
                item = QTableWidgetItem(pct(x, 0))
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item.setBackground(QBrush(heat_color(x)))
                what = (f"{pct(x, 0)} do tempo dentro da faixa de 80%" if math.isfinite(x)
                        else "dados insuficientes")  # fmt: skip
                item.setToolTip(f"{r['name']} · janelas de {y} anos: {what}")
                self.heat.setItem(i, j, item)

    def _draw_scatter(
        self, res: opt.OptimizeResult, bands: Bands, rows: list[dict[str, Any]]
    ) -> None:
        p = self.scatter
        p.clear()
        self.scatter_legend.clear()
        fr = res.frontier
        if fr is not None and len(fr):
            out = fr[~fr["in_band"]]
            inside = fr[fr["in_band"]]
            p.addItem(pg.ScatterPlotItem(out["vol"].to_numpy(float) * 100, out["potential"].to_numpy(float) * 100, size=3,
                                         pen=None, brush=pg.mkBrush(139, 148, 158, 70),
                                         name="avaliadas (amostra)"))  # fmt: skip
            p.addItem(pg.ScatterPlotItem(inside["vol"].to_numpy(float) * 100, inside["potential"].to_numpy(float) * 100, size=4,
                                         pen=None, brush=pg.mkBrush(76, 141, 255, 120),
                                         name="respeitam os limites"))  # fmt: skip
            par = fr[fr["pareto"]].sort_values("vol")
            p.addItem(pg.PlotDataItem(par["vol"].to_numpy(float) * 100, par["potential"].to_numpy(float) * 100,
                                      pen=pg.mkPen("#e3b341", width=1.5), name="fronteira"))  # fmt: skip
        limit = pg.InfiniteLine(pos=bands.vol[1] * 100, angle=90,
                                pen=pg.mkPen(theme.UP, width=1.5, style=Qt.PenStyle.DashLine))  # fmt: skip
        p.addItem(limit)
        self.scatter_legend.addItem(pg.PlotDataItem(pen=pg.mkPen(theme.UP, style=Qt.PenStyle.DashLine)),
                                    "volatilidade máxima do perfil")  # fmt: skip
        cands = [r for r in rows if not r["_compare"]]
        if cands:
            p.addItem(pg.ScatterPlotItem([r["vol"] * 100 for r in cands],
                                         [r["potential"] * 100 for r in cands], size=9,
                                         symbol="o", pen=pg.mkPen("#ffffff", width=1),
                                         brush=pg.mkBrush(theme.UP), name="candidatas"))  # fmt: skip
        sym = {"1/N": ("t", "#c8b8ff"), "modelo": ("s", "#ff9f43")}
        for r in rows:
            if r["_compare"]:
                s, color = sym.get(str(r.get("kind")), ("d", "#c8b8ff"))
                p.addItem(pg.ScatterPlotItem([r["vol"] * 100], [r["potential"] * 100], size=13,
                                             symbol=s, pen=pg.mkPen("#ffffff", width=1),
                                             brush=pg.mkBrush(color), name=str(r["name"])))  # fmt: skip
        self._sel_marker = pg.ScatterPlotItem(size=18, symbol="o", pen=pg.mkPen("#ffffff", width=2),
                                              brush=pg.mkBrush(0, 0, 0, 0))  # fmt: skip
        p.addItem(self._sel_marker)
        p.enableAutoRange()

    def _selected_row(self) -> dict[str, Any] | None:
        idx = self.table.selectionModel().selectedRows()
        if not idx:
            return None
        i = idx[0].row()
        return self.rows[i] if 0 <= i < len(self.rows) else None

    def asset_labels(self, keys: list[str]) -> dict[str, str]:
        """Rótulos para guardar a carteira: fundos pelo apelido (nome completo fica no Sobre)."""
        labels = dict(getattr(self.panel, "labels", {}) or {})
        out: dict[str, str] = {}
        for k in keys:
            if k.startswith(FUND_PREFIX):
                nick = fund_nickname(self._full_label(k))
                if nick and nick != k:
                    out[k] = nick
            elif labels.get(k):
                out[k] = labels[k]
        return out

    def _full_label(self, key: str) -> str:
        labels = dict(getattr(self.panel, "labels", {}) or {})
        return self.full_names.get(key) or labels.get(key, key)

    def _weights_long(self, w: dict[str, float]) -> str:
        return "<br>".join(
            f"{fmt.num(v * 100, 0)}% {html.escape(self._full_label(k))} ({k})"
            for k, v in sorted(w.items(), key=lambda kv: -kv[1])
        )

    def _request_full_names(self, keys: list[str]) -> None:
        missing = [k for k in keys if k.startswith(FUND_PREFIX) and k not in self.full_names]
        if not missing:
            return
        job = workers.Job(lambda _p: _full_names(self._db_path, missing), "nomes dos fundos",
                          owner=self)  # fmt: skip
        job.signals.done.connect(self._full_names_ready)
        workers.start(job)

    def _full_names_ready(self, names: object) -> None:
        if not isinstance(names, dict):
            return
        self.full_names.update({str(k): str(v) for k, v in names.items()})
        for row in self.rows:
            row["weights_long"] = self._weights_long(row["_w"])
        self._selection_changed()

    def details_html(self, row: dict[str, Any]) -> str:
        """Painel Sobre: a carteira selecionada, cada ativo com o nome completo."""
        w = sorted(row["_w"].items(), key=lambda kv: -kv[1])
        pie = pie_html([(short_label(k, self._labels_for_pie()), v) for k, v in w])
        items = "".join(
            f"<li><b>{fmt.num(v * 100, 0)}%</b> {html.escape(self._full_label(k))}"
            f"<br><span style='color:#8b949e'>{html.escape(k)}</span></li>"
            for k, v in w
        )
        return (f"<h3>Carteira {html.escape(str(row.get('name', '')))}</h3>{pie}"
                f"<p><b>Nome completo</b></p><ul>{items}</ul>"
                f"{self._exposure_html(row)}")  # fmt: skip

    def _exposure_html(self, row: dict[str, Any]) -> str:
        """Mapa de riscos da carteira (exposição × teto do perfil) e, por ativo, de onde veio cada
        número: medida (carteira CDA, tabela, extrato) ou estimada (classe, regressão…)."""
        if "exp_bolsa" not in row:
            return ""
        caps = self.result.exposure_caps if self.result is not None else {}
        lines = []
        for k in expo.ALL_KEYS:
            v = row.get(f"exp_{k}")
            if not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                continue
            x = float(v)
            cap = caps.get(k)
            limit = f" (limite {expo.fmt_limit(k, cap)})" if cap is not None else ""
            floor = expo.is_floor(k)
            tol = 0.25 if k == "duration_br" else 0.025
            out = cap is not None and (x < cap - 1e-9 if floor else x > cap + 1e-9)
            near = cap is not None and (x <= cap + tol if floor else x >= cap - tol)
            color = theme.DOWN if out else ("#e3b341" if near else "inherit")
            lines.append(f"<tr><td>{html.escape(expo.label_of(k))}</td><td align='right' "
                         f"style='color:{color}'><b>{expo.fmt_value(k, x)}</b>{limit}</td></tr>")  # fmt: skip
        per_asset = []
        for k, _w in sorted(row["_w"].items(), key=lambda kv: -kv[1]):
            it = self.exposures.get(k)
            if it is None:
                continue
            vals = ", ".join(
                f"{expo.label_lower(e)} {expo.fmt_value(e, it.values[e])} "
                f"<span style='color:#8b949e'>{html.escape(it.source_text(e))}</span>"
                for e in expo.KEYS if it.values.get(e, 0.0) > 0.005
            ) or "nenhuma exposição mapeada"  # fmt: skip
            extra = "".join(f"<br><i>{html.escape(n)}</i>" for n in it.notes)
            per_asset.append(f"<li><b>{html.escape(short_label(k, self._labels_for_pie()))}"
                             f"</b>: {vals}{extra}</li>")  # fmt: skip
        return (
            "<p><b>Mapa de riscos</b> <span style='color:#8b949e'>(soma dos pesos × exposição de "
            "cada ativo; não soma 100%; duration em anos)</span></p>"
            f"<table cellspacing='2'>{''.join(lines)}</table>"
            + (
                f"<p><b>Exposição de cada ativo</b> <span style='color:#8b949e'>(medida = "
                "carteira CDA, tabela, extrato; estimada = classe, regressão, limite da lâmina"
                f")</span></p><ul>{''.join(per_asset)}</ul>"
                if per_asset
                else ""
            )
        )

    def _labels_for_pie(self) -> dict[str, str]:
        labels = dict(getattr(self.panel, "labels", {}) or {})
        return {**labels, **self.full_names}

    def _selection_changed(self) -> None:
        row = self._selected_row()
        if row is not None:
            self.details.emit(f"otim:{row.get('name', '')}", self.details_html(row))
        self.send_button.setEnabled(row is not None)
        self.approve_button.setEnabled(row is not None)
        self.reject_button.setEnabled(row is not None)
        if row is not None:
            d = row.get("_decision")
            self.approve_button.setText("Desfazer aprovação" if d == "approved" else "✓ Aprovar")
            self.reject_button.setText("Desfazer rejeição" if d == "rejected" else "✗ Rejeitar")
        if row is not None and hasattr(self, "_sel_marker"):
            self._sel_marker.setData([row["vol"] * 100], [row["potential"] * 100])
        self._draw_spaghetti()

    def _cone_bands(self, row: dict[str, Any]) -> Bands:
        """O cone sai da carteira (retorno esperado e volatilidade medidos), não de um retorno
        escolhido antes: o perfil só limita o risco."""
        b = self._job_bands
        p, v = row.get("potential"), row.get("vol")
        if isinstance(p, (int, float)) and isinstance(v, (int, float)) and math.isfinite(p + v):
            return replace(b, potential=(float(p), float(p)), vol=(float(v), float(v)))
        return b

    def _history_info(self) -> tuple[float, str]:
        """Anos do histórico comum do painel e o ativo que começa por último (o que o limita)."""
        panel = self.panel
        if panel is None or len(panel.returns) == 0:
            return 0.0, ""
        years = len(panel.returns) / panel.periods_per_year
        starts = getattr(panel, "starts", {}) or {}
        cols = [c for c in panel.returns.columns if c in starts]
        if not cols:
            return years, ""
        key = max(cols, key=lambda c: pd.Timestamp(starts[c]))
        label = (getattr(panel, "labels", {}) or {}).get(key, key)
        return years, f"{label} (dados desde {pd.Timestamp(starts[key]):%m/%Y})"

    def _sync_windows(self) -> None:
        """Desabilita as janelas maiores que o histórico comum; escolhe a maior que cabe."""
        years, limit = self._history_info()
        model = self.window_combo.model()
        best = 0
        for i in range(self.window_combo.count()):
            ok = int(self.window_combo.itemData(i)) <= years + 1e-9
            item = model.item(i) if hasattr(model, "item") else None
            if item is not None:
                item.setEnabled(ok)
                item.setToolTip("" if ok else f"O histórico comum tem só {fmt.num(years, 1)} anos"
                                + (f"; limitado por {limit}." if limit else "."))  # fmt: skip
            if ok:
                best = i
        cur = self.window_combo.currentIndex()
        if cur < 0 or int(self.window_combo.itemData(cur)) > years + 1e-9:
            self.window_combo.setCurrentIndex(best)

    def _draw_spaghetti(self) -> None:
        p = self.spaghetti
        p.clear()
        row = self._selected_row()
        if row is None or self.panel is None:
            self.spaghetti_note.setText(" ")
            return
        bands = self._cone_bands(row)
        years = int(self.window_combo.currentData())
        every = int(self.rebalance.currentData())
        try:
            paths = opt.window_paths(self.panel, row["_w"], years, rebalance_every=every)
        except Exception as exc:
            self.spaghetti_note.setText(f"Sem trajetórias: {exc}")
            return
        self.spaghetti_title.setText(f"<b>Janelas sobre o cone</b> — {row['name']}")
        if paths.shape[1] == 0:
            have, limit = self._history_info()
            self.spaghetti_note.setText(
                f"Sem janelas de {years} anos: o histórico comum dos ativos do universo tem "
                f"{fmt.num(have, 1)} anos"
                + (f", limitado por {limit}" if limit else "")
                + ". Para janelas longas, use um universo com ativos de histórico longo (CDI, "
                'Ibovespa, IPCA, dólar, ETFs alongados pelo índice) ou suba o "Histórico mín.", '
                "que tira do grid os ativos com menos anos. Fundos da CVM têm dados só desde 2015."
            )
            return
        t = paths.index.to_numpy(float)
        try:
            c = profile.cone(bands, years=years, periods_per_year=12)
            ct = c["t"].to_numpy(float)
            outer = pg.FillBetweenItem(pg.PlotDataItem(ct, c["out_lo"].to_numpy(float)),
                                       pg.PlotDataItem(ct, c["out_hi"].to_numpy(float)),
                                       brush=pg.mkBrush(76, 141, 255, 28))  # fmt: skip
            inner = pg.FillBetweenItem(pg.PlotDataItem(ct, c["in_lo"].to_numpy(float)),
                                       pg.PlotDataItem(ct, c["in_hi"].to_numpy(float)),
                                       brush=pg.mkBrush(76, 141, 255, 55))  # fmt: skip
            p.addItem(outer)
            p.addItem(inner)
            lo = np.interp(t[-1], ct, c["in_lo"].to_numpy(float))
            hi = np.interp(t[-1], ct, c["in_hi"].to_numpy(float))
        except Exception:
            c = None
            lo, hi = -np.inf, np.inf
        step = max(1, paths.shape[1] // 250)  # até ~250 trajetórias, para o gráfico seguir leve
        ends = paths.iloc[-1].to_numpy(float)
        inside = (ends >= lo) & (ends <= hi)
        for j in range(0, paths.shape[1], step):
            color = (63, 178, 127, 60) if inside[j] else (229, 83, 75, 60)
            p.addItem(pg.PlotDataItem(t, paths.iloc[:, j].to_numpy(float),
                                      pen=pg.mkPen(color, width=1)))  # fmt: skip
        if c is not None:
            p.addItem(pg.PlotDataItem(c["t"].to_numpy(float), c["center"].to_numpy(float),
                                      pen=pg.mkPen("#c9d1d9", width=1.5, style=Qt.PenStyle.DashLine)))  # fmt: skip
        n = paths.shape[1]
        first, last = paths.columns[0], paths.columns[-1]
        self.spaghetti_note.setText(
            f"{n} janelas de {years} anos (inícios de {pd.Timestamp(first):%m/%Y} a "
            f"{pd.Timestamp(last):%m/%Y}); {fmt.num(inside.mean() * 100, 0)}% terminam dentro da "
            f"faixa de 80% (verde). Cone: retorno esperado de {pct(bands.potential[0])} a.a. e "
            f"volatilidade de {pct(bands.vol[1])} a.a. desta carteira, medidos no histórico (não "
            f"fixados antes). Janelas independentes ≈ "
            f"{fmt.num(len(self.panel.returns) / (12 * years), 1)}."
        )
        p.enableAutoRange()

    def _send(self) -> None:
        picked = self._picked()
        if picked is not None:
            self.send_to_simulator.emit(*picked)

    # ---------------------------------------------------------- aprovar / rejeitar
    def approve_selected(self) -> None:
        row = self._selected_row()
        picked = self._picked()
        if row is None or picked is None:
            return
        if row.get("_decision") == "approved":  # desfazer: a carteira salva continua em Carteiras
            row["_decision"] = ""
            self.progress_label.setText(
                f"Aprovação desfeita; “{row.get('_saved_as', '')}” continua em Carteiras "
                "(apague lá se quiser)."
            )
        else:
            weights, _name = picked
            name = self._approved_name(row)
            row["_decision"] = "approved"
            row["_saved_as"] = name
            self.approved.emit(weights, name, self._approval_notes(row), self.universe_id)
            self.progress_label.setText(f"✓ “{name}” foi para Carteiras.")
        self._decided(row)

    def reject_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        row["_decision"] = "" if row.get("_decision") == "rejected" else "rejected"
        self._decided(row)

    def _decided(self, row: dict[str, Any]) -> None:
        i = self.rows.index(row)
        self.table_model.refresh_row(i)
        if row.get("_decision"):  # vai para a próxima ainda sem decisão
            nxt = next((j for j in range(i + 1, len(self.rows))
                        if not self.rows[j].get("_decision")), None)  # fmt: skip
            if nxt is not None:
                self.table.selectRow(nxt)
                return
        self._selection_changed()

    def _approved_name(self, row: dict[str, Any]) -> str:
        bands = self._job_bands or self.bands
        label = profile.nearest_label(bands)
        src = self._portfolio()
        if src is not None and not row.get("_compare"):
            return f"{src.name} realocada {row['name']}"
        if row.get("_compare"):
            return f"{row['name']} ({label})"
        return f"{label} {row['name']} — {row['weights']}"

    def _approval_notes(self, row: dict[str, Any]) -> str:
        bands = self._job_bands or self.bands
        idx = self.panel.returns.index if self.panel is not None else None
        period = f"{idx[0]:%m/%Y} a {idx[-1]:%m/%Y}" if idx is not None and len(idx) else "?"

        def num(key: str, kind: str) -> str:
            v = row.get(key)
            if not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                return "—"
            v = float(v)
            return {"pct": pct(v), "dd": pct(-v), "pct0": pct(v, 0),
                    "months": f"{round(v)} meses"}.get(kind, fmt.num(v, 2))  # fmt: skip

        adh = ", ".join(f"{y} anos {num(f'adh_{y}', 'pct0')}" for y in WINDOWS
                        if isinstance(row.get(f"adh_{y}"), (int, float)))  # fmt: skip
        u = self._universe()
        src = self._portfolio()
        where = f"universo “{u.name}”" if u is not None else "universo padrão do sistema"
        mode = "melhor subconjunto" if self.mode_best.isChecked() else "subconjunto escolhido"
        if src is not None:
            where = f"carteira de origem “{src.name}” ({describe(src.weights())})"
            mode = "só realocação dos pesos (a carteira de origem não foi alterada)"
        universe_keys = f"{where}, {mode}: " + ", ".join(self.selected_keys())
        if self.prefiltered is not None and self.mode_best.isChecked():
            universe_keys += f" (pré-filtro: {self.prefiltered.criteria})"
        return (
            f"Aprovada no Otimizador em {pd.Timestamp.now():%d/%m/%Y %H:%M}.\n"
            f"Perfil ({profile.nearest_label(bands)}): {bands_summary(bands)}.\n"
            f"No histórico {period}: retorno esperado {num('potential', 'pct')} a.a., volatilidade "
            f"{num('vol', 'pct')}, pior queda {num('max_dd', 'dd')}, pior 12 meses "
            f"{num('worst_12m', 'pct')}, recuperação {num('recovery', 'months')}, robustez "
            f"{num('neighbors_ok', 'pct0')}.\n"
            f"Aderência ao cone: {adh or '—'}.\n"
            f"Critério: {row.get('rank_reason') or row.get('name')}.\n"
            f"Ativos considerados — {universe_keys}.\n"
            "Resultado histórico não é promessa."
        )

    # ---------------------------------------------------------- universos e subconjuntos
    def set_library(self, library: Any) -> None:
        """Universos salvos (sessão Carteiras)."""
        self.library = library
        self.refresh_universes()

    def refresh_universes(self) -> None:
        """Combo em dois grupos: universos (padrão, predefinidos, salvos) e carteiras."""
        combo = self.universe_combo
        combo.blockSignals(True)
        combo.clear()
        self._combo_header("Universos")
        combo.addItem("Padrão do sistema", "")
        for u in self.library.all_universes() if self.library is not None else []:
            if u.predefined:
                combo.addItem(f"◆ {u.name} (predefinido)", u.id)
            else:
                combo.addItem(f"{u.name} ({len(u.assets)} ativos)", u.id)
        items = list(self.library.items) if self.library is not None else []
        if items:
            self._combo_header("Carteiras (realocar os pesos)")
            for p in items:
                n = len(p.holdings)
                combo.addItem(f"{p.name} · {n} ativo{'s' if n != 1 else ''}", f"pf:{p.id}")
        if self.portfolio_id and self._portfolio() is None:  # a carteira foi apagada
            combo.blockSignals(False)
            self.select_universe(self.universe_id if self._universe() is not None else "")
            return
        i = combo.findData(f"pf:{self.portfolio_id}" if self.portfolio_id else self.universe_id)
        if i < 0:  # o universo escolhido foi apagado
            self.universe_id = ""
            i = combo.findData("")
        combo.setCurrentIndex(i)
        combo.blockSignals(False)
        self._fill_subsets()

    def _combo_header(self, text: str) -> None:
        combo = self.universe_combo
        combo.addItem(f"— {text} —", None)
        model = combo.model()
        item = model.item(combo.count() - 1) if hasattr(model, "item") else None
        if item is not None:
            item.setEnabled(False)  # título do grupo, não se escolhe

    def _source_chosen(self) -> None:
        data = self.universe_combo.currentData()
        if isinstance(data, str) and data.startswith("pf:"):
            self.select_portfolio(data.removeprefix("pf:"))
        elif isinstance(data, str):
            self.select_universe(data)

    def _portfolio(self) -> Any:
        if self.library is None or not self.portfolio_id:
            return None
        return self.library.get(self.portfolio_id)

    def select_portfolio(self, pid: str) -> None:
        """Modo realocação: os ativos são os da carteira e só os pesos mudam (k = nº de ativos);
        os pesos atuais entram como linha de comparação. A aprovada vira uma carteira nova, no
        universo da de origem."""
        p = self.library.get(pid) if self.library is not None else None
        if p is None or not p.holdings:
            return
        from polinvest.market.universe import Asset, asset_for

        self.portfolio_id = pid
        self.universe_id = p.universe_id if self.library.universe(p.universe_id) else ""
        i = self.universe_combo.findData(f"pf:{pid}")
        if i >= 0:
            self.universe_combo.setCurrentIndex(i)
        self.rule_kept = None
        self.prefiltered = None
        self.rule_box.setVisible(False)
        assets = []
        for h in p.holdings:
            try:
                a = asset_for(h.key)
            except Exception:  # chave desconhecida: rótulo guardado na carteira
                a = Asset(h.key, h.label or h.key, h.group or "Outros", "BRL")
            if a.label == a.key and h.label:
                a = Asset(h.key, h.label, h.group or a.group, a.currency, a.proxy,
                          a.proxy_fee, a.note)  # fmt: skip
            assets.append(a)
        self.assets = []
        self._loaded_universe = True
        self._fill_universe(assets)
        n = len(assets)
        self.k_spin.blockSignals(True)
        self.k_spin.setMaximum(max(8, n))
        self.k_spin.setValue(n)
        self.k_spin.blockSignals(False)
        self.portfolio_label.setText(
            f"<b>Realocar os pesos de “{p.name}”</b> ({n} ativos): mesmos ativos, pesos em "
            "múltiplos de 5% (pode zerar algum). Os pesos atuais aparecem como comparação."
        )
        self._fill_subsets()
        self._mode_changed()

    def _universe(self) -> Any:
        if self.library is None or not self.universe_id:
            return None
        return self.library.universe(self.universe_id)

    def select_universe(self, uid: str) -> None:
        """Troca o universo da lista de ativos (todos marcados)."""
        if self.portfolio_id:  # sai do modo realocação
            self.portfolio_id = ""
            self.k_spin.blockSignals(True)
            self.k_spin.setMaximum(8)
            self.k_spin.setValue(max(1, min(8, self.bands.k)))
            self.k_spin.blockSignals(False)
        self.universe_id = uid
        i = self.universe_combo.findData(uid)
        if i >= 0:
            self.universe_combo.setCurrentIndex(i)
        u = self._universe()
        self.rule_kept = None
        self.prefiltered = None
        self.rule_box.setVisible(u is not None and u.predefined)
        if u is None:
            self.universe_id = ""
            self._loaded_universe = True
            self.reload_universe()
        elif u.predefined:
            self.assets = []
            self.universe_list.clear()
            self._loaded_universe = True
            self.min_years.blockSignals(True)
            self.min_years.setValue(float((u.rule or {}).get("min_anos_otim", 0.0)))
            self.min_years.blockSignals(False)
            self._run_prefilter()
        else:
            from polinvest.market.universe import Asset, asset_for

            assets = []
            for h in u.assets:
                try:
                    a = asset_for(h.key)
                except Exception:  # chave desconhecida: rótulo guardado no universo
                    a = Asset(h.key, h.label or h.key, h.group or "Outros", "BRL")
                if a.label == a.key and h.label:
                    a = Asset(h.key, h.label, h.group or a.group, a.currency, a.proxy,
                              a.proxy_fee, a.note)  # fmt: skip
                assets.append(a)
            self.assets = []
            self._loaded_universe = True
            self._fill_universe(assets)
            self._check_all(True)
        self._fill_subsets()
        self._mode_changed()

    def _fill_subsets(self) -> None:
        u = self._universe()
        self.subset_combo.clear()
        self.subset_combo.addItem("Subconjuntos salvos…", None)
        for name, keys in u.subsets.items() if u is not None else []:
            self.subset_combo.addItem(f"{name} ({len(keys)})", keys)
        self.subset_combo.setEnabled(u is not None and bool(u.subsets))
        self.save_subset_btn.setEnabled(u is not None and not u.predefined)
        self.save_subset_btn.setToolTip(
            "Universo predefinido: duplique-o em Carteiras para salvar subconjuntos."
            if u is not None and u.predefined
            else "Guarda os ativos marcados com um nome, neste universo."
        )

    def _mode_changed(self) -> None:
        realloc = bool(self.portfolio_id)
        self.portfolio_label.setVisible(realloc)
        self.search_edit.setEnabled(not realloc)  # realocação: só os ativos da carteira
        self.add_button.setEnabled(not realloc)
        for w in (self.mode_best, self.mode_subset):
            w.setVisible(not realloc)
        if realloc:  # todos os ativos da carteira, sem subconjuntos
            self._check_all(True)
            self.universe_list.setEnabled(False)
            for b in self.sel_buttons:
                b.setEnabled(False)
            self.subset_box.setVisible(False)
            self._update_count()
            return
        best = self.mode_best.isChecked()
        if best and self.rule_kept is not None:
            self._check_keys(set(self.rule_kept))
        elif best:
            self._check_all(True)
        # a lista fica sempre clicável: mexer nela passa para "subconjunto que eu escolho"
        self.universe_list.setEnabled(True)
        for b in self.sel_buttons:
            b.setEnabled(True)
        self.subset_box.setVisible(not best)
        self._update_count()

    def _to_subset_mode(self) -> None:
        if self.mode_best.isChecked() and not self.portfolio_id:
            self.mode_subset.setChecked(True)  # mantém as marcações atuais

    def _user_picked(self) -> None:
        """O usuário marcou/desmarcou um ativo."""
        self._to_subset_mode()
        self._update_count()

    def _user_check_all(self, on: bool) -> None:
        self._to_subset_mode()
        self._check_all(on)

    def _check_keys(self, keys: set[str]) -> None:
        self.universe_list.blockSignals(True)
        for i in range(self.universe_list.count()):
            it = self.universe_list.item(i)
            on = it.data(Qt.ItemDataRole.UserRole) in keys
            it.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.universe_list.blockSignals(False)
        self._update_count()

    # ---------------------------------------------------------- universos por regra
    def _k_changed(self) -> None:
        self._update_count()
        if self._rule_params() is not None:
            self._rule_timer.start()  # o limite de ativos do pré-filtro depende de k

    def _rule_params(self) -> tuple[dict[str, Any], int, float, int] | None:
        u = self._universe()
        if u is None or not u.predefined or u.rule is None:
            return None
        return dict(u.rule), self.k_spin.value(), self.min_years.value(), self.per_style.value()

    def _run_prefilter(self, sync: bool = False) -> None:
        """Recalcula o universo por regra e o pré-filtro (fora da thread da interface)."""
        params = self._rule_params()
        if params is None:
            return
        rule, k, years, per = params
        self._rule_token += 1
        token, db, yahoo = self._rule_token, self._db_path, self._yahoo
        self.prefilter_label.setText("Lendo o universo na base e aplicando o pré-filtro…")
        if sync:
            self._rule_ready(token, _prepare_rule(db, rule, k, years, per, yahoo))
            return
        job = workers.Job(
            lambda _p: _prepare_rule(db, rule, k, years, per, yahoo),
            "otimizador: universo predefinido",
            owner=self,
        )
        job.signals.done.connect(lambda out: self._rule_ready(token, out))
        job.signals.failed.connect(
            lambda m: self.prefilter_label.setText(f"<span style='color:{theme.DOWN}'>{m}</span>")
        )
        workers.start(job)

    def _rule_ready(self, token: int, out: object) -> None:
        if token != self._rule_token or not isinstance(out, tuple):
            return  # resultado de um pedido anterior
        from polinvest.market.universe import _KNOWN, Asset

        resolved, pref = out
        u = self._universe()
        if u is not None and u.predefined:
            u.assets = resolved.holdings()  # em memória: a sessão Carteiras vê o mesmo
        self.prefiltered = pref
        self.rule_kept = [m.key for m in pref.kept]
        why = {m.key: reason for m, reason in pref.dropped}
        order = [*pref.kept, *(m for m, _r in pref.dropped)]
        seen = {m.key for m in order}
        order += [m for m in resolved.members if m.key not in seen]
        assets = []
        for m in order:
            base = _KNOWN.get(m.key)
            note = m.note + (f" · desde {m.start:%m/%Y}" if m.start else "")
            if m.size > 0:
                note += f" · {'PL' if m.key.startswith('FI:') else 'volume'} R$ {fmt.num(m.size / 1e6, 0)} mi"
            if m.style:
                note += f" · estilo {m.style}"
            if m.key in why:
                note += f"<br><b>fora do grid:</b> {why[m.key]}"
            if base is not None:
                assets.append(dataclasses.replace(base, note=note))
            else:
                assets.append(Asset(m.key, m.label, m.group, "BRL", note=note))
        self.assets = []
        self.universe_list.blockSignals(True)
        self.universe_list.clear()
        self.assets = assets
        for a in assets:
            self._add_item(a, a.key in set(self.rule_kept))
            if a.key in why:
                self.universe_list.item(self.universe_list.count() - 1).setForeground(
                    QColor(theme.MUTED)
                )
        self.universe_list.blockSignals(False)
        self._show_prefilter(resolved, pref)
        self._mode_changed()

    def _show_prefilter(self, resolved: Any, pref: Any) -> None:
        from polinvest.market import universe_rules as ur

        counts: dict[str, int] = {}
        for _m, reason in pref.dropped:
            kind = reason.split(" (")[0]
            kind = ("histórico curto" if kind.startswith("histórico") else
                    "mesmo estilo" if "estilo" in kind else
                    "quase iguais" if kind.startswith("quase") else
                    "além do limite")  # fmt: skip
            counts[kind] = counts.get(kind, 0) + 1
        out = ", ".join(f"{v} {k}" for k, v in counts.items())
        start, end = pref.period()
        period = ur.fmt_period(start, end)
        n_all = len(resolved.members)
        text = (
            f"<b>Pré-filtro: {len(pref.kept)} de {n_all}</b> ativos vão para o grid "
            f"({pref.criteria}). Período comum: <b>{period}</b>."
        )
        if out:
            text += f" Fora: {out} (passe o mouse)."
        if not pref.kept:
            text += (f"<br><span style='color:{theme.DOWN}'>nenhum ativo sobrou: reduza o "
                     "histórico mínimo</span>")  # fmt: skip
        elif start is not None and end is not None and (end - start).days < 3 * 365:
            text += ("<br><span style='color:#e3b341'>histórico curto: poucas janelas para "
                     "medir risco; trate o resultado como indicativo</span>")  # fmt: skip
        if resolved.notes:
            text += "<br>" + "; ".join(resolved.notes) + "."
        self.prefilter_label.setText(text)
        rows = [f"<b>{m.key}</b> {m.label}: {r}" for m, r in pref.dropped[:60]]
        more = f"<br>… e mais {len(pref.dropped) - 60}" if len(pref.dropped) > 60 else ""
        self.prefilter_label.setToolTip(
            "<div style='max-width:640px'>Fora do grid:<br>" + "<br>".join(rows) + more + "</div>"
            if rows
            else ""
        )

    def _apply_subset(self) -> None:
        keys = self.subset_combo.currentData()
        if not isinstance(keys, list):
            return
        self.universe_list.blockSignals(True)
        for i in range(self.universe_list.count()):
            it = self.universe_list.item(i)
            on = it.data(Qt.ItemDataRole.UserRole) in keys
            it.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.universe_list.blockSignals(False)
        self._update_count()

    def _save_subset_clicked(self) -> None:
        keys = self.selected_keys()
        if not keys or not self.universe_id:
            return
        name, ok = QInputDialog.getText(self, "Salvar subconjunto", "Nome do subconjunto:")
        if ok and name.strip():
            self.save_subset.emit(self.universe_id, name.strip(), keys)
            self._fill_subsets()

    def _picked(self) -> tuple[dict[str, float], str] | None:
        row = self._selected_row()
        if row is None:
            return None
        w = {k: float(v) for k, v in row["_w"].items()}
        total = sum(w.values())
        w = {k: v / total for k, v in w.items()}
        name = str(row["name"])
        if not row["_compare"]:
            uni = self.universe_combo.currentText().lstrip("◆ ").strip()
            name = f"Otimizada {name}" + (f" ({uni})" if uni else "")
        return w, name


_NON_WEIGHT = {"potential", "vol", "max_dd", "recovery", "worst_12m", "sharpe", "n_assets",
               "rank_reason", *opt.METRICS, "kind", "name", "in_bands", "robust_score", "neighbors_ok",
               *(f"adh_{y}" for y in WINDOWS), *(f"exp_{k}" for k in expo.ALL_KEYS)}  # fmt: skip
