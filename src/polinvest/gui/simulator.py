"""Sessão Simulador (F2): até 4 carteiras lado a lado sobre o mesmo histórico real.

Mostra patrimônio e quedas, tabela comparativa, janelas móveis (a mesma estratégia começando em
cada mês do histórico) e o comportamento de cada carteira nas crises. Todo resultado traz, no
rodapé, o período, as fontes, as emendas de índice (proxy) e as premissas do cálculo.

O trabalho pesado (painel de retornos e simulações) roda fora da thread da interface
(``workers.Job``); o cálculo em si fica em funções puras deste módulo, testáveis sem tela.
"""

from __future__ import annotations

import html
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import QDate, QLocale, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from polinvest import fmt
from polinvest.data.store import DataStore
from polinvest.gui import icons, plotkit, theme, volcharts, workers
from polinvest.gui.volcharts import VolCharts, VolTexts
from polinvest.market import backtest, universe
from polinvest.market.backtest import Contribution, ContributionKind, Rebalance, Result
from polinvest.market.names import fund_nickname
from polinvest.market.portfolios import SavedPortfolio
from polinvest.market.universe import FUND_PREFIX, Asset, ReturnsPanel

MAX_PORTFOLIOS = 4
LETTERS = "ABCD"
COLORS = ["#4c8dff", "#f0a040", "#c678dd", "#56c2c2"]
VOL_PATH_COLOR = "#ffc533"  # linha da carteira na aba Volatilidade
DEBOUNCE_MS = 700
DISCLAIMER = (
    "Resultados antes do IR e sem custos além do informado. "
    "Rentabilidade passada não garante resultados futuros."
)

# carteiras de exemplo ao abrir; ativos ausentes na base são trocados pelos equivalentes abaixo
EXAMPLES: list[tuple[str, dict[str, float]]] = [
    ("Conservadora", {"CDI": 0.70, "IMAB5": 0.20, "BOVA11": 0.10}),
    ("60/40 Brasil", {"BOVA11": 0.60, "IMAB": 0.40}),
    ("Moderada", {"CDI": 0.40, "IMAB5": 0.25, "BOVA11": 0.25, "IFIX": 0.10}),
]
ALTERNATIVES: dict[str, list[str]] = {
    "BOVA11": ["IBOV"],
    "IBOV": ["BOVA11"],
    "IMAB5": ["IMAB", "IMAGERAL"],
    "IMAB": ["IMAB5", "IMAGERAL"],
    "IFIX": ["XFIX11"],
    "CDI": ["SELIC", "IMAS"],
}

CONTRIBUTION_KINDS: list[tuple[ContributionKind, str, str]] = [
    ("lump", "Pontual", "Um único aporte no início do período."),
    ("recurring", "Recorrente", "Valor fixo a cada N meses, sem aporte inicial."),
    ("recurring_indexed", "Recorrente corrigido", "Recorrente reajustado pela inflação ou por um % fixo ao ano."),
    ("lump_recurring", "Inicial + recorrente", "Aporte inicial e depois valor fixo a cada N meses."),
    ("dca", "Parcelado (DCA)", "O valor inicial é dividido em N parcelas mensais iguais; compare com o pontual."),
    ("value_averaging", "Value averaging", "Aporte variável para seguir uma trajetória-alvo de patrimônio."),
    ("rebalance_via_contribution", "Rebalancear via aporte", "Recorrente que vai para os ativos abaixo do peso-alvo."),
    ("flow", "Fluxo personalizado (CSV)", "Lista de datas e valores (+ aporte, − resgate) importada de um CSV 'data;valor'."),
    ("withdrawal_fixed_real", "Retirada fixa real", "Saldo inicial e retiradas fixas corrigidas pela inflação."),
    ("withdrawal_pct", "Retirada % do saldo", "Saldo inicial e retirada anual de um % do saldo."),
]  # fmt: skip
# campos do formulário de aporte que cada estratégia usa
CONTRIBUTION_FIELDS: dict[str, set[str]] = {
    "lump": {"initial"},
    "recurring": {"amount", "every"},
    "recurring_indexed": {"amount", "every", "growth"},
    "lump_recurring": {"initial", "amount", "every"},
    "dca": {"initial", "parcels"},
    "value_averaging": {"initial", "amount", "every", "target"},
    "rebalance_via_contribution": {"initial", "amount", "every"},
    "flow": {"flow"},
    "withdrawal_fixed_real": {"initial", "amount", "every"},
    "withdrawal_pct": {"initial", "withdrawal"},
}
REBALANCE_OPTIONS: list[tuple[str, Rebalance]] = [
    ("Sem rebalanceamento", Rebalance("none")),
    ("Mensal", Rebalance("periodic", every=1)),
    ("Trimestral", Rebalance("periodic", every=3)),
    ("Semestral", Rebalance("periodic", every=6)),
    ("Anual", Rebalance("periodic", every=12)),
    ("Por desvio", Rebalance("band")),
]
ROLLING_YEARS = [5, 10, 20]
FEW_INDEPENDENT = 3.0  # menos janelas independentes que isso: pouca evidência


# --- parâmetros e cálculo (sem tela) ------------------------------------------------------------
@dataclass(frozen=True)
class SimParams:
    """Parâmetros da simulação (comuns a todas as carteiras)."""

    currency: str = "BRL"
    real: bool = False
    chain: bool = True
    start: pd.Timestamp | None = None  # None = início do período comum
    end: pd.Timestamp | None = None
    rebalance: Rebalance = field(default_factory=Rebalance)
    contribution: Contribution = field(default_factory=Contribution)
    cost: float = 0.0  # fração do valor negociado
    enable_yahoo: bool = False

    def panel_key(self, keys: Sequence[str]) -> tuple[object, ...]:
        """O que exige recarregar o painel (o resto é recalculado sobre o painel em memória)."""
        return (tuple(sorted(keys)), self.currency, self.real, self.chain, self.enable_yahoo)


@dataclass(frozen=True)
class Portfolio:
    letter: str  # A…D, identifica a carteira (cor e coluna)
    name: str
    weights: dict[str, float]


@dataclass
class SimOutput:
    panel: ReturnsPanel  # período comum máximo (sem o recorte do usuário)
    returns: pd.DataFrame  # recorte simulado
    cash: pd.Series
    inflation: pd.Series
    params: SimParams
    portfolios: list[Portfolio]
    results: dict[str, Result]  # por letra
    errors: dict[str, str] = field(default_factory=dict)  # carteira que falhou → motivo
    benchmarks: dict[str, Result] = field(default_factory=dict)  # referência (CDI…) → resultado
    bench_returns: pd.DataFrame = field(default_factory=pd.DataFrame)  # mesmas datas de returns

    @property
    def ppy(self) -> int:
        return self.panel.periods_per_year


def normalized(weights: dict[str, float]) -> dict[str, float]:
    """Pesos positivos somando 1 (vazio se não houver nenhum)."""
    w = {k: float(v) for k, v in weights.items() if v and float(v) > 0}
    total = sum(w.values())
    return {k: v / total for k, v in w.items()} if total > 0 else {}


def fit_example(weights: dict[str, float], available: set[str]) -> dict[str, float]:
    """Troca ativos ausentes da base pelos equivalentes (ALTERNATIVES) e renormaliza."""
    out: dict[str, float] = {}
    for key, w in weights.items():
        use = key if key in available else None
        if use is None:
            use = next((alt for alt in ALTERNATIVES.get(key, []) if alt in available), None)
        if use is not None:
            out[use] = out.get(use, 0.0) + w
    return normalized(out)


def slice_panel(
    panel: ReturnsPanel, start: pd.Timestamp | None, end: pd.Timestamp | None
) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    """Recorte do painel entre start e end (datas de fim de período, inclusive)."""
    idx = panel.returns.index
    mask = np.ones(len(idx), dtype=bool)
    if start is not None:
        mask &= idx >= pd.Timestamp(start)
    if end is not None:
        mask &= idx <= pd.Timestamp(end)
    r = panel.returns.loc[mask]
    if r.empty:
        raise ValueError("o período escolhido não tem dados em comum para estas carteiras")
    return r, panel.cash.reindex(r.index), panel.inflation.reindex(r.index)


def load_panel_for(db_path: Path | None, keys: Sequence[str], params: SimParams) -> ReturnsPanel:
    with DataStore(db_path) as store:
        return universe.load_panel(
            list(keys),
            store,
            currency=params.currency,
            real=params.real,
            chain=params.chain,
            enable_yahoo=params.enable_yahoo,
        )


def simulate(panel: ReturnsPanel, portfolios: list[Portfolio], params: SimParams) -> SimOutput:
    """Roda o backtest de cada carteira no mesmo recorte do painel."""
    returns, cash, inflation = slice_panel(panel, params.start, params.end)
    results: dict[str, Result] = {}
    errors: dict[str, str] = {}
    for p in portfolios:
        w = normalized(p.weights)
        if not w:
            errors[p.letter] = "carteira sem ativos"
            continue
        try:
            results[p.letter] = backtest.run(
                returns[list(w)],
                w,
                rebalance=params.rebalance,
                contribution=params.contribution,
                periods_per_year=panel.periods_per_year,
                cash=cash,
                inflation=inflation,
                cost=params.cost,
            )
        except (ValueError, KeyError, LookupError) as exc:
            errors[p.letter] = str(exc)
    return SimOutput(panel, returns, cash, inflation, params, portfolios, results, errors)


# Referências de fundo no gráfico do patrimônio: a mesma regra de aportes aplicada a 100% em cada
# uma (só em BRL). Chave → (nome na legenda, cor).
BENCHMARKS: dict[str, tuple[str, str]] = {
    "CDI": ("CDI", "#8b949e"),
    "IPCA_6": ("IPCA + 6%", "#c9a227"),
}


def simulate_benchmarks(bench: ReturnsPanel, out: SimOutput) -> dict[str, Result]:
    """Cada referência como carteira de um ativo só, nas mesmas datas, aportes e custos."""
    results: dict[str, Result] = {}
    idx = out.returns.index
    out.bench_returns = bench.returns.reindex(idx)
    for key in BENCHMARKS:
        if key not in bench.returns.columns:
            continue
        r = bench.returns[[key]].reindex(idx)
        if r[key].isna().any():  # a referência não cobre o período inteiro: fica de fora
            continue
        try:
            results[key] = backtest.run(
                r,
                {key: 1.0},
                rebalance=out.params.rebalance,
                contribution=out.params.contribution,
                periods_per_year=out.ppy,
                cash=out.cash,
                inflation=out.inflation,
                cost=0.0,
            )
        except (ValueError, KeyError, LookupError):
            continue
    return results


@dataclass
class RollingSummary:
    years: int
    windows: int
    independent: float
    twr: dict[int, float]  # percentil → TWR a.a.
    final: dict[int, float]  # percentil → patrimônio final
    worst_twr: float
    worst_final: float
    pct_real_loss: float  # fração das janelas com perda real
    paths: pd.DataFrame


PERCENTILES = (5, 25, 50, 75, 95)


def rolling_for(out: SimOutput, letter: str, years: int) -> backtest.RollingResult:
    """Janelas móveis de uma carteira (letra) ou de uma referência (chave de BENCHMARKS)."""
    if letter in BENCHMARKS:
        w = {letter: 1.0}
        returns = out.bench_returns
    else:
        p = next(x for x in out.portfolios if x.letter == letter)
        w = normalized(p.weights)
        returns = out.returns
    return backtest.rolling(
        returns[list(w)],
        w,
        years=years,
        rebalance=out.params.rebalance,
        contribution=out.params.contribution,
        periods_per_year=out.ppy,
        cash=out.cash,
        inflation=out.inflation,
    )


def summarize_rolling(
    rr: backtest.RollingResult, inflation: pd.Series, *, real: bool, ppy: int
) -> RollingSummary:
    """Percentis, pior caso e % de janelas com perda real (descontada a inflação da janela)."""
    t = rr.table
    twr = pd.to_numeric(t.get("twr_pa", pd.Series(dtype=float)), errors="coerce").to_numpy(float)
    final = pd.to_numeric(t.get("final", pd.Series(dtype=float)), errors="coerce").to_numpy(float)
    n = len(t)
    if n == 0:
        nan = float("nan")
        return RollingSummary(rr.years, 0, rr.independent, {}, {}, nan, nan, nan, rr.paths)
    if real:
        real_twr = twr
    else:
        # inflação anualizada de cada janela (mesmo início e duração)
        infl = inflation.fillna(0.0).to_numpy(float)
        acc = np.concatenate([[0.0], np.cumsum(np.log1p(infl))])
        span = rr.years * ppy
        pos = inflation.index.get_indexer(pd.DatetimeIndex(t.index))
        real_twr = np.full(n, np.nan)
        for i, p0 in enumerate(pos):
            if p0 < 0:
                continue
            p1 = min(p0 + span, len(infl))
            yrs = (p1 - p0) / ppy
            if yrs > 0:
                infl_pa = math.exp((acc[p1] - acc[p0]) / yrs) - 1
                real_twr[i] = (1 + twr[i]) / (1 + infl_pa) - 1
    valid = real_twr[np.isfinite(real_twr)]
    loss = float(np.mean(valid < 0)) if len(valid) else float("nan")
    return RollingSummary(
        rr.years,
        n,
        float(rr.independent),
        {q: float(np.nanpercentile(twr, q)) for q in PERCENTILES},
        {q: float(np.nanpercentile(final, q)) for q in PERCENTILES},
        float(np.nanmin(twr)),
        float(np.nanmin(final)),
        loss,
        rr.paths,
    )


@dataclass
class CrisisRow:
    letter: str
    covered: bool
    note: str = ""
    max_dd: float = float(
        "nan"
    )  # pior queda do pico ao vale, do início da crise até N meses depois
    crisis_return: float = float("nan")  # retorno do início ao fim da crise
    after_return: float = float("nan")  # do início da crise até N meses depois do fim
    recovery_months: float = float("nan")  # do vale até voltar ao pico anterior (nan = não voltou)
    path: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))  # base 100


def replay_crisis(
    returns: pd.DataFrame,
    weights: dict[str, float],
    crisis: backtest.Crisis,
    *,
    after_months: int,
    rebalance: Rebalance,
    ppy: int = 12,
    letter: str = "",
) -> CrisisRow:
    """Carteira durante a crise e N meses depois (aporte único de 100, sem fluxos)."""
    w = normalized(weights)
    r = returns[list(w)].dropna()
    if r.empty or r.index[0] > crisis.start + pd.offsets.MonthEnd(1):
        first = f"{r.index[0]:%m/%Y}" if not r.empty else "—"
        return CrisisRow(letter, False, f"histórico começa em {first}")
    r = r[r.index > crisis.start - pd.offsets.MonthEnd(1)]
    if r.empty:
        return CrisisRow(letter, False, "sem dados depois do início da crise")
    res = backtest.run(
        r,
        w,
        rebalance=rebalance,
        contribution=Contribution("lump", initial=100.0),
        periods_per_year=ppy,
    )
    wealth = res.wealth.astype(float)
    if len(wealth) == len(r):  # o motor pode ou não incluir o ponto inicial (d₀)
        start_point = pd.Series([100.0], index=[r.index[0] - pd.offsets.MonthEnd(1)])
        full = pd.concat([start_point, wealth])
    else:
        full = wealth
    stop = crisis.end + pd.offsets.MonthEnd(after_months)
    window = full[full.index <= stop]
    peak = window.cummax()
    dd = window / peak - 1
    max_dd = float(dd.min())
    trough_at = dd.idxmin()
    peak_before = float(peak.loc[trough_at])
    later = full[full.index > trough_at]
    back = later[later >= peak_before - 1e-9]
    if max_dd > -1e-9:
        recovery = 0.0
    elif back.empty:
        recovery = float("nan")
    else:
        recovery = float(full.index.get_loc(back.index[0]) - full.index.get_loc(trough_at))
        recovery *= 12 / ppy
    at_end = full[full.index <= crisis.end + pd.offsets.MonthEnd(0)]
    crisis_ret = float(at_end.iloc[-1] / 100 - 1) if len(at_end) > 1 else float("nan")
    note = "" if full.index[-1] >= stop else f"dados só até {full.index[-1]:%m/%Y}"
    return CrisisRow(
        letter,
        True,
        note,
        max_dd,
        crisis_ret,
        float(window.iloc[-1] / 100 - 1),
        recovery,
        window,
    )


def parse_flow_csv(text: str) -> tuple[tuple[pd.Timestamp, float], ...]:
    """Lê 'data;valor' por linha (dd/mm/aaaa ou aaaa-mm-dd; vírgula decimal). Ignora cabeçalho
    e linhas vazias; lança ValueError com a linha problemática."""
    out: list[tuple[pd.Timestamp, float]] = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in (line.split(";") if ";" in line else line.split("\t"))]
        if len(parts) < 2:
            raise ValueError(f"linha {n}: esperado 'data;valor', veio {line!r}")
        d, v = parts[0], parts[1]
        try:
            ts = pd.Timestamp(pd.to_datetime(d, dayfirst="/" in d))
        except (ValueError, TypeError):
            if not out and n == 1:
                continue  # cabeçalho
            raise ValueError(f"linha {n}: data inválida {d!r}") from None
        v = v.replace("R$", "").replace(" ", "")
        if "," in v:
            v = v.replace(".", "").replace(",", ".")
        try:
            out.append((ts, float(v)))
        except ValueError:
            raise ValueError(f"linha {n}: valor inválido {parts[1]!r}") from None
    if not out:
        raise ValueError("o arquivo não tem lançamentos 'data;valor'")
    return tuple(sorted(out, key=lambda x: x[0]))


# --- formatação -------------------------------------------------------------------------------
def money(value: float, currency: str) -> str:
    if not math.isfinite(value):
        return "—"
    sym = "US$" if currency == "USD" else "R$"
    return f"{'−' if value < 0 else ''}{sym} {fmt.num(abs(value), 0)}"


def pct(value: float, *, signed: bool = False, decimals: int = 2) -> str:
    if not math.isfinite(value):
        return "—"
    return fmt.signed_pct(value * 100, decimals) if signed else f"{fmt.num(value * 100, decimals)}%"


def months_text(months: float) -> str:
    if not math.isfinite(months):
        return "não recuperou"
    m = round(months)
    if m == 0:
        return "sem queda"
    if m < 12:
        return f"{m} {'mês' if m == 1 else 'meses'}"
    return f"{m} meses ({fmt.num(m / 12, 1)} anos)"


def _fraction(value: float) -> float:
    """% de 12m positivos pode vir como fração (0–1) ou percentual (0–100)."""
    return value / 100 if value > 1.0 else value


# (chave em Result.metrics, rótulo, tipo, direção: +1 maior é melhor, −1 menor é melhor, 0 neutro)
METRIC_ROWS: list[tuple[str, str, str, int, str]] = [
    ("final", "Patrimônio final", "money", 1, "Saldo ao fim do período."),
    ("invested", "Total aportado", "money", 0, "Aportes menos resgates no período."),
    ("gain", "Ganho", "money", 1, "Patrimônio final menos o total aportado."),
    ("twr_pa", "TWR a.a.", "pct", 1, "Retorno ponderado pelo tempo: mede a carteira, sem o efeito das datas dos aportes."),
    ("irr_pa", "TIR a.a.", "pct", 1, "Retorno ponderado pelo dinheiro: o que o investidor de fato obteve com seus aportes."),
    ("vol_pa", "Volatilidade a.a.", "pct0", -1, "Desvio-padrão anualizado dos retornos mensais."),
    ("sharpe", "Sharpe", "num", 1, "Retorno acima do CDI (ou T-bill) por unidade de volatilidade."),
    ("max_dd", "Pior queda", "dd", 1, "Maior queda do pico ao vale (em %)."),
    ("max_dd_money", "Pior queda (valor)", "ddmoney", 1, "Maior perda do pico ao vale, em dinheiro."),
    ("recovery_periods", "Tempo de recuperação", "months", -1, "Do vale da pior queda até voltar ao pico anterior."),
    ("worst_12m", "Pior 12 meses", "pct", 1, "Pior retorno em 12 meses seguidos."),
    ("best_12m", "Melhor 12 meses", "pct", 1, "Melhor retorno em 12 meses seguidos."),
    ("pct_positive_12m", "12 meses positivos", "frac", 1, "% das janelas de 12 meses com retorno positivo."),
]  # fmt: skip


def metric_text(kind: str, value: float, currency: str, ppy: int = 12) -> str:
    if kind == "money":
        return money(value, currency)
    if kind == "ddmoney":
        return money(-abs(value), currency) if math.isfinite(value) else "—"
    if kind == "pct":
        return pct(value, signed=True)
    if kind == "pct0":
        return pct(value)
    if kind == "dd":
        return pct(-abs(value), signed=True) if math.isfinite(value) else "—"
    if kind == "num":
        return fmt.num(value, 2) if math.isfinite(value) else "—"
    if kind == "months":
        return months_text(value * 12 / ppy if math.isfinite(value) else value)
    if kind == "frac":
        return pct(_fraction(value), decimals=0) if math.isfinite(value) else "—"
    return str(value)


def _score(kind: str, direction: int, value: float) -> float:
    """Valor comparável (maior = melhor) para destacar a melhor carteira em cada linha."""
    if not math.isfinite(value):
        return -math.inf if kind != "months" else -1e12
    if kind in ("dd", "ddmoney"):
        return -abs(value)
    return value * direction


def transparency_text(out: SimOutput, assets: dict[str, Asset], *, extra: str = "") -> str:
    """Rodapé: período, moeda, premissas, fontes e emendas de proxy usadas no recorte."""
    p = out.params
    r = out.returns
    yrs = len(r) / out.ppy
    freq = "mensal" if out.panel.freq == "M" else "diário"
    cur = "R$" if p.currency == "BRL" else "US$"
    infl = "IPCA" if p.currency == "BRL" else "CPI"
    value_kind = f"reais (descontado o {infl})" if p.real else "nominais"
    rb = next((lbl for lbl, rb in REBALANCE_OPTIONS if rb == p.rebalance), "")
    if p.rebalance.kind == "band":
        rb = f"por desvio de {fmt.num(p.rebalance.band * 100, 1)} p.p."
    parts = [
        f"<b>Período:</b> {r.index[0]:%m/%Y} a {r.index[-1]:%m/%Y} "
        f"({fmt.num(yrs, 1)} anos, {freq}, {len(r)} períodos)",
        f"valores em {cur} {value_kind}",
        f"rebalanceamento: {rb.lower() if rb else '—'}",
        f"custo por giro: {fmt.num(p.cost * 100, 2)}%",
        "livre de risco: " + ("CDI" if p.currency == "BRL" else "T-bill 3m"),
    ]
    used = sorted({k for pf in out.portfolios for k in normalized(pf.weights)})
    sources = []
    for k in used:
        label = out.panel.labels.get(k) or (assets[k].label if k in assets else k)
        # a emenda vai na linha própria; aqui só a fonte
        note = out.panel.notes.get(k, "").split("; antes de ")[0]
        sources.append(f"{label}: {note}" if note else label)
    splices = []
    for k in used:
        ts = out.panel.splices.get(k)
        if ts is None or ts < r.index[0]:
            continue
        a = assets.get(k)
        label = out.panel.labels.get(k) or (a.label if a else k)
        if a is not None and a.proxy:
            fee = a.proxy_fee  # já em % a.a. (0,10 = 0,10%)
            proxy = out.panel.labels.get(a.proxy) or a.proxy
            splices.append(f"{label} antes de {ts:%m/%Y}: {proxy} − {fmt.num(fee, 2)}% a.a.")
        else:
            splices.append(f"{label} antes de {ts:%m/%Y}: índice de referência")
    html = " · ".join(parts)
    if sources:
        html += "<br><b>Fontes:</b> " + "; ".join(sources)
    if splices:
        html += "<br><b>Histórico alongado:</b> " + "; ".join(splices)
    notes: list[str] = []
    for res in out.results.values():
        for line in getattr(res, "assumptions", []):
            if line not in notes and not line.startswith("Período:"):
                notes.append(line)
    if notes:
        html += "<br><b>Premissas:</b> " + " ".join(notes)
    if extra:
        html += "<br>" + extra
    html += f"<br><b>{DISCLAIMER}</b>"
    return html


# --- carteira (somente leitura: definida na sessão Carteiras) ---------------------------------
def display_name(name: str) -> str:
    """Nome para rótulos e legendas: sem a composição que nomes antigos do Otimizador traziam
    ("Otimizada #1: 55% BOVA11 · …" → "Otimizada #1")."""
    head, sep, tail = name.partition(": ")
    return head if sep and "%" in tail else name


class Slot:
    """Carteira da sessão Carteiras posta na simulação (letra e cor), com os nomes dos ativos."""

    def __init__(self, letter: str, pid: str, name: str, weights: dict[str, float],
                 labels: dict[str, str] | None = None) -> None:  # fmt: skip
        self.letter = letter
        self.pid = pid
        self._name = name
        self._weights: dict[str, float] = {}
        self._labels: dict[str, str] = {}
        self._full: dict[str, str] = {}  # nome da base (o rótulo guardado pode ser apelido)
        self.update_from(name, weights, labels)

    def update_from(self, name: str, weights: dict[str, float],
                    labels: dict[str, str] | None = None) -> None:  # fmt: skip
        self._name = name
        self._weights = normalized(weights) if weights else {}
        self._labels = {k: v for k, v in (labels or {}).items() if v and v != k}

    def refine_labels(self, labels: dict[str, str]) -> bool:
        """Nomes vindos da base (fundos guardados só com a chave FI:cnpj, nome completo)."""
        known = {k: v for k, v in labels.items() if k in self._weights and v and v != k}
        changed = any(self._full.get(k) != v for k, v in known.items())
        self._full.update(known)
        for k, v in known.items():
            self._labels.setdefault(k, v)
        return changed

    def short(self, key: str) -> str:
        """Rótulo curto (fundo: apelido)."""
        full = self._labels.get(key, key)
        if key.startswith(FUND_PREFIX):
            return fund_nickname(full) if full != key else key
        return full

    def full(self, key: str) -> str:
        return self._full.get(key) or self._labels.get(key, key)

    def display_name(self) -> str:
        return display_name(self._name) or f"Carteira {self.letter}"

    def weights(self) -> dict[str, float]:
        return dict(self._weights)


def portfolio_html(title: str, weights: dict[str, float], short: Callable[[str], str],
                   full: Callable[[str], str], note: str = "") -> str:  # fmt: skip
    """Painel Sobre: composição de uma carteira com pizza e os nomes completos."""
    import html as _html

    from polinvest.gui.pie import pie_html

    w = sorted(((k, v) for k, v in normalized(weights).items()), key=lambda kv: -kv[1])
    pie = pie_html([(short(k), v) for k, v in w])
    items = "".join(
        f"<li><b>{fmt.num(v * 100, 1)}%</b> {_html.escape(full(k))}"
        f"<br><span style='color:#8b949e'>{_html.escape(k)}</span></li>"
        for k, v in w
    )
    extra = f"<p style='color:#8b949e'>{note}</p>" if note else ""
    return (f"<h3>{_html.escape(title)}</h3>{pie}<p><b>Composição</b> ({len(w)} ativos)</p>"
            f"<ul>{items}</ul>{extra}")  # fmt: skip


def _money_spin(maximum: float = 1e10) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setLocale(QLocale(QLocale.Language.Portuguese, QLocale.Country.Brazil))
    s.setRange(0, maximum)
    s.setDecimals(2)
    s.setGroupSeparatorShown(True)
    s.setSingleStep(1000)
    s.setPrefix("R$ ")
    return s


def _pct_spin(lo: float, hi: float, value: float, step: float = 0.5) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setLocale(QLocale(QLocale.Language.Portuguese, QLocale.Country.Brazil))
    s.setRange(lo, hi)
    s.setDecimals(2)
    s.setSingleStep(step)
    s.setSuffix(" %")
    s.setValue(value)
    return s


def _item(
    text: str, *, color: str | None = None, bold: bool = False, tip: str = ""
) -> QTableWidgetItem:
    it = QTableWidgetItem(text)
    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
    if color:
        it.setForeground(QColor(color))
    if bold:
        f = QFont()
        f.setBold(True)
        it.setFont(f)
    if tip:
        it.setToolTip(tip)
    return it


def _table(rows: int = 0, cols: int = 0) -> QTableWidget:
    t = QTableWidget(rows, cols)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    t.verticalHeader().setDefaultSectionSize(22)
    t.setAlternatingRowColors(False)
    t.setShowGrid(False)
    return t


def _header(
    t: QTableWidget, i: int, *, vertical: bool = False, color: str | None = None, tip: str = ""
) -> None:
    """Cor e dica no cabeçalho (o texto já foi posto com set*HeaderLabels)."""
    it = t.verticalHeaderItem(i) if vertical else t.horizontalHeaderItem(i)
    if it is None:
        return
    if color:
        it.setForeground(QColor(color))
    if tip:
        it.setToolTip(tip)


def _muted(text: str = " ") -> QLabel:
    lb = QLabel(text)
    lb.setObjectName("muted")
    lb.setWordWrap(True)
    return lb


class SimulatorPage(QWidget):
    """Sessão Simulador: simula só as carteiras definidas na sessão Carteiras. Contrato com a
    janela principal: ``set_library``, ``show_portfolio(id)``, ``refresh_from_library`` e
    ``set_enable_yahoo``."""

    manage_portfolios = Signal()  # ir para a sessão Carteiras
    edit_portfolio = Signal(str)  # id da carteira → editar na sessão Carteiras
    details = Signal(str, str)  # chave, HTML da carteira selecionada → painel Sobre

    def __init__(self, db_path: Path | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._library: Callable[[], list[SavedPortfolio]] | None = None
        self._bench_cache: dict[tuple[object, ...], ReturnsPanel] = {}
        self._yahoo = False
        self._assets: list[Asset] = []
        self._started = False
        self._busy = False
        self._rerun = False
        self._seq = 0
        self._panel_cache: dict[tuple[object, ...], ReturnsPanel] = {}
        self._out: SimOutput | None = None
        self._rolling_cache: dict[tuple[int, int, str], RollingSummary] = {}
        self._crisis_rows: list[CrisisRow] = []
        self._flow: tuple[tuple[pd.Timestamp, float], ...] = ()
        self._pending: list[str] = []  # ids pedidos antes de a tela abrir
        self.editors: list[Slot] = []  # carteiras na simulação (letra A–D)
        self._focus = ""  # letra da carteira selecionada na lista (destaque nos gráficos)
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(DEBOUNCE_MS)
        self._debounce.timeout.connect(self.simulate)
        pg.setConfigOptions(antialias=True, background="#16191d", foreground="#c9d1d9")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 8)
        outer.setSpacing(6)
        outer.addLayout(self._build_header())
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self._build_left())
        split.addWidget(self._build_results())
        split.setStretchFactor(1, 1)
        split.setSizes([430, 1300])
        outer.addWidget(split, 1)
        self.footer = QLabel(DISCLAIMER)
        self.footer.setObjectName("muted")
        self.footer.setWordWrap(True)
        self.footer.setTextFormat(Qt.TextFormat.RichText)
        self.footer.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.footer.setStyleSheet("QLabel { border-top: 1px solid #2b3036; padding-top: 4px; }")
        outer.addWidget(self.footer)
        self._update_contribution_fields()

    # --- montagem -----------------------------------------------------------------------------
    def _build_header(self) -> QHBoxLayout:
        head = QHBoxLayout()
        title = QLabel("Simulador")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        sub = _muted("histórico real, até 4 carteiras no mesmo período")
        sub.setWordWrap(False)
        head.addWidget(sub)
        self.status = QLabel(" ")
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(self.status, 1)
        self.auto_btn = icons.toggle(
            "Recalcular ao mudar",
            "refresh",
            "Recalcular sozinho",
            "Refaz a simulação logo depois de qualquer mudança nas carteiras ou nos parâmetros.",
            "Desligue para mudar várias coisas e simular uma vez só.",
            checked=True,
        )
        head.addWidget(self.auto_btn)
        self.run_btn = icons.button(
            "Simular",
            "chart",
            "Simular as carteiras",
            "Carrega da base local o histórico dos ativos (retorno total, na moeda escolhida), "
            "alinha no período comum e simula cada carteira com a mesma estratégia de aporte e "
            "rebalanceamento.",
            "Roda em segundo plano; acompanhe em Status → Atividades.",
        )
        self.run_btn.clicked.connect(self.simulate)
        head.addWidget(self.run_btn)
        return head

    def _build_left(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 8, 0)
        lay.setSpacing(6)
        top = QHBoxLayout()
        sect0 = QLabel("Carteiras")
        sect0.setStyleSheet("font-weight: 600; font-size: 11pt;")
        top.addWidget(sect0)
        top.addStretch(1)
        self.edit_btn = icons.button("Editar", "grid", "Editar em Carteiras",
                                     "Abre a carteira selecionada na sessão Carteiras, onde se "
                                     "criam e mudam as carteiras.")  # fmt: skip
        self.edit_btn.clicked.connect(self._edit_current)
        top.addWidget(self.edit_btn)
        lay.addLayout(top)
        lay.addWidget(_muted(f"Marque até {MAX_PORTFOLIOS} para comparar nos gráficos; clique numa "
                             "para ver a composição (com a pizza) no painel Sobre."))  # fmt: skip
        self.plist = QListWidget()
        self.plist.setMinimumHeight(150)
        self.plist.itemChanged.connect(self._check_changed)
        self.plist.currentItemChanged.connect(lambda cur, _prev: self._current_changed(cur))
        lay.addWidget(self.plist, 1)
        self.empty_note = QLabel()
        self.empty_note.setWordWrap(True)
        self.empty_note.setObjectName("muted")
        self.empty_note.hide()
        lay.addWidget(self.empty_note)
        divider = QFrame()
        divider.setFixedHeight(2)
        divider.setStyleSheet(f"background: {theme.ACCENT}; border: none; margin-top: 6px;")
        lay.addSpacing(6)
        lay.addWidget(divider)

        params = QWidget()
        form = QFormLayout(params)
        form.setContentsMargins(0, 4, 0, 0)
        form.setVerticalSpacing(5)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.form = form
        sect = QLabel("Parâmetros da simulação")
        sect.setStyleSheet("font-weight: 600; font-size: 11pt; padding-top: 4px;")
        form.addRow(sect)

        self.currency = QComboBox()
        self.currency.addItems(["BRL", "USD"])
        self.currency.setToolTip(
            icons.tip("Moeda", "Converte tudo pela PTAX do dia para a moeda escolhida.")
        )
        self.real = QComboBox()
        self.real.addItems(["Nominal", "Real (descontada a inflação)"])
        self.real.setToolTip(
            icons.tip(
                "Nominal ou real", "Real: desconta o IPCA (BRL) ou o CPI (USD) de cada período."
            )
        )
        cur_row = QHBoxLayout()
        cur_row.addWidget(self.currency)
        cur_row.addWidget(self.real, 1)
        form.addRow("Moeda", cur_row)

        self.start = QDateEdit()
        self.end = QDateEdit()
        for d in (self.start, self.end):
            d.setDisplayFormat("MM/yyyy")
            d.setDateRange(QDate(1980, 1, 1), QDate(2100, 12, 31))
            d.dateChanged.connect(self._dates_edited)
        self.max_period = icons.toggle(
            "Máx",
            "calendar",
            "Período comum máximo",
            "Usa todo o período em que todos os ativos de todas as carteiras têm dado.",
            "Mudar as datas desliga esta opção.",
            checked=True,
        )
        self.max_period.toggled.connect(self._param_changed)
        per = QHBoxLayout()
        per.addWidget(self.start)
        per.addWidget(QLabel("a"))
        per.addWidget(self.end)
        per.addWidget(self.max_period)
        form.addRow("Período", per)

        self.chain = icons.toggle(
            "Alongar histórico com índice",
            "accum",
            "Alongar com o índice de referência",
            "ETFs e fundos de histórico curto usam, antes do 1º dado, o índice que replicam menos a "
            "taxa do ETF (ex.: BOVA11 ← Ibovespa). A emenda aparece no rodapé.",
            checked=True,
        )
        self.chain.toggled.connect(self._param_changed)
        form.addRow("", self.chain)

        self.rebalance = QComboBox()
        for label, _rb in REBALANCE_OPTIONS:
            self.rebalance.addItem(label)
        self.rebalance.setCurrentIndex(4)
        self.rebalance.setToolTip(
            icons.tip(
                "Rebalanceamento",
                "Volta aos pesos-alvo periodicamente ou quando algum ativo se desviar do alvo.",
            )
        )
        self.band = _pct_spin(0.5, 50, 5.0, 1.0)
        self.band.setSuffix(" p.p.")
        self.band.setToolTip(
            icons.tip(
                "Desvio que dispara",
                "Rebalanceia quando algum peso se afasta do alvo mais que isso (pontos percentuais).",
            )
        )
        rb_row = QHBoxLayout()
        rb_row.addWidget(self.rebalance, 1)
        rb_row.addWidget(self.band)
        form.addRow("Rebalancear", rb_row)

        self.cost = _pct_spin(0, 5, 0.0, 0.05)
        self.cost.setToolTip(
            icons.tip(
                "Custo por giro",
                "Corretagem, spread e emolumentos sobre o valor negociado em cada rebalanceamento.",
            )
        )
        form.addRow("Custo por giro", self.cost)

        self.kind = QComboBox()
        for i, (_k, label, desc) in enumerate(CONTRIBUTION_KINDS):
            self.kind.addItem(label)
            self.kind.setItemData(i, desc, Qt.ItemDataRole.ToolTipRole)
        self.kind.setToolTip(
            icons.tip("Estratégia de aporte", "A mesma estratégia vale para todas as carteiras.")
        )
        form.addRow("Aporte", self.kind)
        self.initial = _money_spin()
        self.initial.setValue(10_000)
        self.amount = _money_spin()
        self.amount.setValue(1_000)
        self.every = QSpinBox()
        self.every.setRange(1, 120)
        self.every.setValue(1)
        self.every.setSuffix(" mês(es)")
        self.parcels = QSpinBox()
        self.parcels.setRange(2, 240)
        self.parcels.setValue(12)
        self.parcels.setSuffix(" parcelas")
        self.growth = _pct_spin(-0.01, 30, -0.01, 0.5)
        self.growth.setSpecialValueText("pela inflação")
        self.growth.setToolTip(
            icons.tip(
                "Reajuste do aporte",
                "Mínimo = reajuste pela inflação do período (IPCA/CPI); ou um % fixo ao ano (ex.: crescimento do salário).",
            )
        )
        self.target = _pct_spin(0, 50, 10.0)
        self.target.setToolTip(
            icons.tip(
                "Meta de crescimento",
                "Trajetória-alvo do value averaging: o patrimônio-alvo cresce este % ao ano.",
            )
        )
        self.withdrawal = _pct_spin(0.1, 30, 4.0, 0.25)
        self.withdrawal.setToolTip(icons.tip("Retirada anual", "% do saldo retirado por ano."))
        flow_row = QHBoxLayout()
        self.flow_btn = icons.button(
            "Importar CSV…",
            "doc",
            "Fluxo personalizado",
            "Arquivo de texto com uma linha por lançamento: data;valor (ex.: 05/01/2010;1.000,00). "
            "Valor positivo = aporte, negativo = resgate.",
        )
        self.flow_btn.clicked.connect(self._import_flow)
        self.flow_label = _muted("nenhum arquivo")
        flow_row.addWidget(self.flow_btn)
        flow_row.addWidget(self.flow_label, 1)
        self._fields: dict[str, QWidget | QHBoxLayout] = {
            "initial": self.initial,
            "amount": self.amount,
            "every": self.every,
            "parcels": self.parcels,
            "growth": self.growth,
            "target": self.target,
            "withdrawal": self.withdrawal,
            "flow": flow_row,
        }
        labels = {"initial": "Inicial", "amount": "Valor", "every": "A cada", "parcels": "Parcelas",
                  "growth": "Reajuste", "target": "Meta", "withdrawal": "Retirada", "flow": "Fluxo"}  # fmt: skip
        for key, w in self._fields.items():
            if isinstance(w, QHBoxLayout):
                form.addRow(labels[key], w)
            else:
                form.addRow(labels[key], w)
        for sig in (self.currency.currentIndexChanged, self.real.currentIndexChanged,
                    self.rebalance.currentIndexChanged, self.kind.currentIndexChanged):  # fmt: skip
            sig.connect(self._param_changed)
        for spin in (self.band, self.cost, self.initial, self.amount, self.growth, self.target,
                     self.withdrawal):  # fmt: skip
            spin.valueChanged.connect(self._param_changed)
        self.every.valueChanged.connect(self._param_changed)
        self.parcels.valueChanged.connect(self._param_changed)
        self.currency.currentIndexChanged.connect(self._update_money_prefix)
        self.kind.currentIndexChanged.connect(self._update_contribution_fields)
        self.rebalance.currentIndexChanged.connect(self._update_contribution_fields)

        scroll = QScrollArea()
        scroll.setWidget(params)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumHeight(400)
        lay.addWidget(scroll, 1)
        box.setMinimumWidth(380)
        return box

    def _build_results(self) -> QWidget:
        self.rtabs = QTabWidget()
        self.rtabs.setDocumentMode(True)
        self.rtabs.addTab(self._build_wealth_tab(), "Patrimônio")
        self.rtabs.addTab(self._build_rolling_tab(), "Janelas móveis")
        self.rtabs.addTab(self._build_crisis_tab(), "Crises")
        self.rtabs.addTab(self._build_vol_tab(), "Volatilidade")
        self.rtabs.setTabToolTip(1, "A mesma estratégia começando em cada mês do histórico")
        self.rtabs.setTabToolTip(2, "Cada carteira durante crises históricas e depois delas")
        self.rtabs.currentChanged.connect(lambda _i: self._refresh_tab())
        return self.rtabs

    def _build_wealth_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        lay.setSpacing(4)
        bar = QHBoxLayout()
        self.log_btn = icons.toggle(
            "Escala log",
            "log",
            "Escala logarítmica",
            "Distâncias iguais = variações percentuais iguais; ajuda a comparar períodos longos.",
        )
        self.log_btn.toggled.connect(lambda _c: self._draw_wealth())
        bar.addWidget(self.log_btn)
        self.bench_btn = icons.toggle(
            "Referências",
            "compare",
            "Referências ao fundo",
            "CDI e IPCA + 6% a.a. com os mesmos aportes, em linhas finas: a carteira precisa "
            "bater o CDI (risco zero) e, no longo prazo, um juro real decente.",
            "Só em BRL.",
            checked=True,
        )
        self.bench_btn.toggled.connect(self._bench_toggled)
        bar.addWidget(self.bench_btn)
        self.readout = QLabel(" ")
        self.readout.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bar.addWidget(self.readout, 1)
        lay.addLayout(bar)
        vsplit = QSplitter(Qt.Orientation.Vertical)
        self.glw = pg.GraphicsLayoutWidget()
        self.plot = self.glw.addPlot(row=0, col=0, axisItems=plotkit.new_plot_item(sessions=True))
        self.plot.showGrid(x=True, y=True, alpha=0.15)
        self.plot.setMouseEnabled(x=True, y=False)
        self.plot.getViewBox().setAutoVisible(y=True)
        self.legend = self.plot.addLegend(offset=(10, 10))
        self.plot.setLabel("left", "patrimônio")
        self.dd_plot = self.glw.addPlot(
            row=1, col=0, axisItems=plotkit.new_plot_item(sessions=True)
        )
        self.dd_plot.setXLink(self.plot)
        self.dd_plot.setMouseEnabled(x=True, y=False)
        self.dd_plot.setMaximumHeight(150)
        self.plot.getAxis("bottom").setStyle(showValues=False)  # as datas ficam no de quedas
        self.dd_plot.showGrid(x=True, y=True, alpha=0.15)
        self.dd_plot.setLabel("left", "queda %")
        self.cross = plotkit.Crosshair(self.plot, self.readout)
        vsplit.addWidget(self.glw)
        self.table = _table()
        vsplit.addWidget(self.table)
        vsplit.setStretchFactor(0, 3)
        vsplit.setStretchFactor(1, 2)
        self.table.setMinimumHeight(24 + 22 * len(METRIC_ROWS) + 4)
        vsplit.setSizes([440, 340])
        lay.addWidget(vsplit, 1)
        return w

    def _build_rolling_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Janela"))
        self.roll_years = QComboBox()
        for y in ROLLING_YEARS:
            self.roll_years.addItem(f"{y} anos", y)
        self.roll_years.setCurrentIndex(1)
        self.roll_years.currentIndexChanged.connect(lambda _i: self._refresh_rolling())
        bar.addWidget(self.roll_years)
        bar.addWidget(QLabel("Gráfico"))
        self.roll_pf = QComboBox()
        self.roll_pf.currentIndexChanged.connect(lambda _i: self._draw_rolling())
        bar.addWidget(self.roll_pf)
        self.roll_info = QLabel(" ")
        self.roll_info.setWordWrap(True)
        bar.addWidget(self.roll_info, 1)
        lay.addLayout(bar)
        self.roll_table = _table()
        self.roll_table.setMaximumHeight(24 + 22 * MAX_PORTFOLIOS + 6)
        lay.addWidget(self.roll_table)
        self.roll_plot = pg.PlotWidget(
            axisItems={"bottom": plotkit.PlainAxis("bottom"), "left": plotkit.PlainAxis("left")}
        )
        self.roll_plot.showGrid(x=True, y=True, alpha=0.15)
        self.roll_plot.setLabel("bottom", "anos desde o início da janela")
        self.roll_plot.setLabel("left", "patrimônio / total aportado × 100")
        self.roll_legend = self.roll_plot.addLegend(offset=(10, 10))
        lay.addWidget(self.roll_plot, 1)
        lay.addWidget(
            _muted(
                "Cada linha fina é uma janela começando num mês diferente; as grossas são os "
                "percentis 5, 50 e 95 de cada ponto. Janelas que se sobrepõem não são "
                "independentes: o nº de janelas independentes ≈ anos de histórico ÷ duração."
            )
        )
        return w

    def _build_vol_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Horizonte"))
        self.vol_years = QComboBox()
        for y in ROLLING_YEARS:
            self.vol_years.addItem(f"{y} anos", y)
        self.vol_years.setCurrentIndex(1)
        self.vol_years.currentIndexChanged.connect(lambda _i: self._draw_vol())
        bar.addWidget(self.vol_years)
        self.vol_info = QLabel(" ")
        self.vol_info.setWordWrap(True)
        self.vol_info.setTextFormat(Qt.TextFormat.RichText)
        bar.addWidget(self.vol_info, 1)
        lay.addLayout(bar)
        self.vol_charts = VolCharts(
            VolTexts(center="retorno médio (selecionada)", floor="pior queda (selecionada)"),
            window_paths=False,
        )
        lay.addWidget(self.vol_charts.top, 1)
        lay.addWidget(self.vol_charts.bottom, 1)
        lay.addWidget(
            _muted(
                "Em cima: o retorno de 12 meses de cada carteira marcada, mês a mês. Embaixo: o "
                "retorno médio por ano desde o início do período — tende a se acomodar com o "
                "tempo. As faixas (± 1 e ± 2 volatilidades; embaixo ÷ √anos) são as da carteira "
                "selecionada na lista, medidas no período simulado. Retornos por cota (TWR): "
                "aportes e resgates não entram."
            )
        )
        return w

    def _draw_vol(self) -> None:
        out = self._out
        if out is None or not out.results:
            return
        ppy = out.ppy
        years = int(self.vol_years.currentData())
        names = self._names()
        letters = list(out.results)
        series = []
        for letter in letters:
            r = out.results[letter]
            m = r.metrics
            level = (1.0 + r.twr.fillna(0.0)).cumprod()
            level = pd.concat([pd.Series([1.0]), level.reset_index(drop=True)], ignore_index=True)
            series.append(volcharts.Series(
                names[letter], COLORS[LETTERS.index(letter)], level,
                float(m.get("twr_pa", m.get("cagr", 0.0))), float(m.get("vol_pa", 0.0)),
            ))  # fmt: skip
        focus = letters.index(self._focus) if self._focus in letters else 0
        fr = out.results[letters[focus]].metrics
        dd = abs(float(fr.get("max_dd", 0.0) or 0.0))
        self.vol_charts.set_style(None, band_alpha=0.35)
        volcharts.show_multi(self.vol_charts, series, focus, years, floor=dd, ppy=ppy)
        f = series[focus]
        hist = (len(f.level) - 1) / ppy
        self.vol_info.setText(
            f"Faixas de <b>{html.escape(f.name)}</b> (selecione outra na lista): retorno médio "
            f"{pct(f.mu, decimals=1)} a.a., volatilidade {pct(f.sigma, decimals=1)} → 2 em 3 anos "
            f"entre {pct(f.mu - f.sigma, decimals=1)} e {pct(f.mu + f.sigma, decimals=1)} · pior "
            f"queda −{pct(dd, decimals=0)} · período de {fmt.num(hist, 1)} anos"
        )

    def _build_crisis_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        left = QVBoxLayout()
        self.crisis_list = QListWidget()
        self.crisis_list.setFixedWidth(290)
        self.crisis_list.setWordWrap(True)
        self.crisis_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.crisis_list.setSpacing(2)
        self.crisis_list.currentRowChanged.connect(lambda _r: self._refresh_crisis())
        left.addWidget(self.crisis_list, 1)
        after = QHBoxLayout()
        after.addWidget(QLabel("Depois do fim"))
        self.crisis_after = QSpinBox()
        self.crisis_after.setRange(0, 120)
        self.crisis_after.setValue(24)
        self.crisis_after.setSuffix(" meses")
        self.crisis_after.valueChanged.connect(lambda _v: self._refresh_crisis())
        after.addWidget(self.crisis_after)
        left.addLayout(after)
        lay.addLayout(left)
        right = QVBoxLayout()
        self.crisis_desc = QLabel(" ")
        self.crisis_desc.setWordWrap(True)
        right.addWidget(self.crisis_desc)
        self.crisis_table = _table()
        self.crisis_table.setMaximumHeight(24 + 22 * MAX_PORTFOLIOS + 6)
        right.addWidget(self.crisis_table)
        self.crisis_plot = pg.PlotWidget(axisItems=plotkit.new_plot_item(sessions=True))
        self.crisis_plot.showGrid(x=True, y=True, alpha=0.15)
        self.crisis_plot.setLabel("left", "base 100 no início")
        self.crisis_legend = self.crisis_plot.addLegend(offset=(10, 10))
        right.addWidget(self.crisis_plot, 1)
        right.addWidget(
            _muted(
                "Aporte único de 100 no início da crise, mesmo rebalanceamento, sem aportes. Faixa "
                "sombreada = a crise. Cada carteira usa todo o histórico dos seus ativos (com o "
                "alongamento por índice, se ligado)."
            )
        )
        lay.addLayout(right, 1)
        for c in backtest.CRISES:
            item = QListWidgetItem(f"{c.name}\n{c.start:%m/%Y} a {c.end:%m/%Y}")
            item.setToolTip(c.description)
            self.crisis_list.addItem(item)
        return w

    # --- contrato com a janela principal ------------------------------------------------------
    def set_library(self, provider: Callable[[], list[SavedPortfolio]]) -> None:
        """De onde vêm as carteiras (sessão Carteiras): só elas são simuladas aqui."""
        self._library = provider

    def _saved(self) -> list[SavedPortfolio]:
        return list(self._library()) if self._library is not None else []

    # --- lista de carteiras -----------------------------------------------------------------
    def _fill_list(self) -> None:
        cur = self.plist.currentItem()
        cur_pid = cur.data(Qt.ItemDataRole.UserRole) if cur is not None else None
        slots = {e.pid: e for e in self.editors}
        self.plist.blockSignals(True)
        self.plist.clear()
        for sp in self._saved():
            slot = slots.get(sp.id)
            name = display_name(sp.name)
            it = QListWidgetItem(f"{slot.letter} · {name}" if slot else name)
            it.setData(Qt.ItemDataRole.UserRole, sp.id)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if slot else Qt.CheckState.Unchecked)
            it.setToolTip(f"{sp.name}\n{len(sp.holdings)} ativos")
            if slot is not None:
                it.setForeground(QColor(COLORS[LETTERS.index(slot.letter)]))
            self.plist.addItem(it)
            if sp.id == cur_pid:
                self.plist.setCurrentItem(it)
        self.plist.blockSignals(False)
        self.edit_btn.setEnabled(self.plist.currentItem() is not None)

    def _item_for(self, pid: str) -> QListWidgetItem | None:
        for i in range(self.plist.count()):
            it = self.plist.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == pid:
                return it
        return None

    def _check_changed(self, item: QListWidgetItem) -> None:
        pid = str(item.data(Qt.ItemDataRole.UserRole))
        on = item.checkState() == Qt.CheckState.Checked
        slot = next((e for e in self.editors if e.pid == pid), None)
        if on and slot is None:
            sp = next((p for p in self._saved() if p.id == pid), None)
            if sp is None or len(self.editors) >= MAX_PORTFOLIOS:
                self.status.setText(f"No máximo {MAX_PORTFOLIOS} carteiras lado a lado: "
                                    "desmarque uma antes.")  # fmt: skip
                QTimer.singleShot(0, self._fill_list)
                return
            self.add_portfolio(sp)
        elif not on and slot is not None:
            self.remove_slot(pid)
        QTimer.singleShot(0, self._fill_list)

    def _current_changed(self, item: QListWidgetItem | None) -> None:
        self.edit_btn.setEnabled(item is not None)
        if item is None:
            return
        pid = str(item.data(Qt.ItemDataRole.UserRole))
        slot = next((e for e in self.editors if e.pid == pid), None)
        self._focus = slot.letter if slot else ""
        if slot is not None:
            for combo in (self.roll_pf,):
                i = combo.findData(slot.letter)
                if i >= 0:
                    combo.setCurrentIndex(i)
            if self._out is not None:
                self._draw_wealth()
                if self.rtabs.currentIndex() == 3:
                    self._draw_vol()
        self._emit_details(pid)

    def _emit_details(self, pid: str) -> None:
        sp = next((p for p in self._saved() if p.id == pid), None)
        if sp is None:
            return
        slot = next((e for e in self.editors if e.pid == pid), None)
        if slot is None:
            slot = Slot("", sp.id, sp.name, sp.weights(), self._labels(sp))
            note = "Fora da simulação: marque na lista para comparar nos gráficos."
        else:
            note = f"Na simulação como <b>{slot.letter}</b>."
        self.details.emit(f"sim:{pid}", portfolio_html(display_name(sp.name), slot.weights(),
                                                       slot.short, slot.full, note))  # fmt: skip

    def _edit_current(self) -> None:
        it = self.plist.currentItem()
        if it is not None:
            self.edit_portfolio.emit(str(it.data(Qt.ItemDataRole.UserRole)))

    def show_portfolio(self, pid: str) -> None:
        """Põe na simulação a carteira ``pid`` da sessão Carteiras (se já há 4, troca a última)."""
        if not self._started:
            self._pending.append(pid)
            self._ensure_started()
            return
        sp = next((p for p in self._saved() if p.id == pid), None)
        if sp is None:
            self.status.setText("Carteira não encontrada na sessão Carteiras.")
            return
        target = next((e for e in self.editors if e.pid == pid), None)
        if target is None and len(self.editors) >= MAX_PORTFOLIOS:
            self.remove_slot(self.editors[-1].pid, run=False)
        if target is None:
            self.add_portfolio(sp, run=False)
        else:
            target.update_from(sp.name, sp.weights(), self._labels(sp))
        self._fill_list()
        it = self._item_for(pid)
        if it is not None:
            self.plist.setCurrentItem(it)
        self.rtabs.setCurrentIndex(0)
        self.simulate()

    def refresh_from_library(self) -> None:
        """A sessão Carteiras mudou: atualiza as abas (ou tira as de carteiras apagadas)."""
        saved = {p.id: p for p in self._saved()}
        changed = False
        for ed in list(self.editors):
            sp = saved.get(ed.pid)
            if sp is None:
                self.remove_slot(ed.pid, run=False)
                changed = True
            elif (
                display_name(sp.name) != ed.display_name()
                or normalized(sp.weights()) != ed.weights()
            ):
                ed.update_from(sp.name, sp.weights(), self._labels(sp))
                changed = True
        if changed:
            self._param_changed()
        self._fill_list()
        self._update_empty()

    @staticmethod
    def _labels(sp: SavedPortfolio) -> dict[str, str]:
        return {h.key: h.label for h in sp.holdings if h.label}

    def set_enable_yahoo(self, on: bool) -> None:
        if on == self._yahoo:
            return
        self._yahoo = on
        self._panel_cache.clear()
        if self._started:
            self._load_universe(then_simulate=self._out is not None)

    # --- ciclo de vida -------------------------------------------------------------------------
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._ensure_started()

    def _ensure_started(self) -> None:
        if self._started:
            return
        self._started = True
        self._load_universe(then_simulate=True, examples=True)

    def _load_universe(self, *, then_simulate: bool, examples: bool = False) -> None:
        db, yahoo = self._db_path, self._yahoo
        self.status.setText("Carregando o universo de ativos…")

        def task(_p: Callable[[str], None]) -> list[Asset]:
            with DataStore(db) as store:
                return universe.available_universe(store, enable_yahoo=yahoo)

        job = workers.Job(task, "simulador: carregando ativos", owner=self)
        job.signals.done.connect(lambda r: self._universe_loaded(r, then_simulate, examples))
        job.signals.failed.connect(lambda m: self._universe_loaded([], then_simulate, examples, m))
        workers.start(job)

    def _universe_loaded(
        self, assets: object, then_simulate: bool, examples: bool, error: str = ""
    ) -> None:
        self._assets = list(cast(list[Asset], assets))
        if error:
            self.status.setText(f"Universo de ativos indisponível: {_readable(error)}")
        if examples and not self.editors and not self._pending:
            # abre com as carteiras mais recentes da sessão Carteiras
            recent = sorted(self._saved(), key=lambda p: p.updated, reverse=True)
            for sp in recent[: MAX_PORTFOLIOS - 1]:
                if sp.holdings:
                    self.add_portfolio(sp, run=False)
        self._update_empty()
        pending, self._pending = self._pending, []
        for pid in pending:
            self.show_portfolio(pid)
        if then_simulate and not pending:
            self.simulate()

    # --- carteiras ----------------------------------------------------------------------------
    def add_portfolio(self, sp: SavedPortfolio, *, run: bool = True) -> Slot | None:
        if len(self.editors) >= MAX_PORTFOLIOS:
            self.status.setText(f"No máximo {MAX_PORTFOLIOS} carteiras lado a lado.")
            return None
        used = {e.letter for e in self.editors}
        letter = next(ch for ch in LETTERS if ch not in used)
        slot = Slot(letter, sp.id, sp.name, sp.weights(), self._labels(sp))
        self.editors.append(slot)
        self.editors.sort(key=lambda e: e.letter)
        self._fill_list()
        self._update_empty()
        if run:
            self._param_changed()
        return slot

    def _update_empty(self) -> None:
        empty = not self.editors
        self.empty_note.setVisible(empty)
        if empty:
            self.empty_note.setText(
                "Nenhuma carteira na simulação: marque uma na lista."
                if self._saved()
                else "Nenhuma carteira definida ainda: crie na sessão <b>Carteiras</b> e volte aqui."
            )

    def remove_slot(self, pid: str, *, run: bool = True) -> None:
        slot = next((e for e in self.editors if e.pid == pid), None)
        if slot is None:
            return
        self.editors.remove(slot)
        if self._focus == slot.letter:
            self._focus = ""
        self._fill_list()
        self._update_empty()
        if run:
            self._param_changed()

    def portfolios(self) -> list[Portfolio]:
        return [Portfolio(e.letter, e.display_name(), e.weights()) for e in self.editors]

    # --- parâmetros ---------------------------------------------------------------------------
    def _param_changed(self, *_a: object) -> None:
        if self._started and self.auto_btn.isChecked():
            self._debounce.start()

    def _dates_edited(self, *_a: object) -> None:
        if self.max_period.isChecked():
            self.max_period.blockSignals(True)
            self.max_period.setChecked(False)
            self.max_period.blockSignals(False)
        self._param_changed()

    def _update_money_prefix(self) -> None:
        prefix = "US$ " if self.currency.currentText() == "USD" else "R$ "
        self.initial.setPrefix(prefix)
        self.amount.setPrefix(prefix)

    def _update_contribution_fields(self) -> None:
        kind = CONTRIBUTION_KINDS[self.kind.currentIndex()][0]
        show = CONTRIBUTION_FIELDS[kind]
        for key, w in self._fields.items():
            self.form.setRowVisible(cast(Any, w), key in show)
        self.amount.setToolTip(
            icons.tip("Retirada", "Valor de cada retirada (corrigido pela inflação).")
            if kind == "withdrawal_fixed_real"
            else icons.tip("Valor do aporte", "Valor de cada aporte recorrente.")
        )
        rb = REBALANCE_OPTIONS[self.rebalance.currentIndex()][1]
        self.band.setVisible(rb.kind == "band")

    def _import_flow(self) -> None:
        path, _f = QFileDialog.getOpenFileName(
            self, "Fluxo de aportes e resgates (data;valor)", "", "CSV (*.csv *.txt);;Todos (*)"
        )
        if path:
            self.load_flow_file(Path(path))

    def load_flow_file(self, path: Path) -> None:
        try:
            self._flow = parse_flow_csv(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            self.flow_label.setText(f"erro: {exc}")
            return
        total = sum(v for _d, v in self._flow)
        self.flow_label.setText(
            f"{path.name}: {len(self._flow)} lançamentos, líquido {fmt.num(total, 0)}"
        )
        self._param_changed()

    def params(self) -> SimParams:
        kind = CONTRIBUTION_KINDS[self.kind.currentIndex()][0]
        growth = None if self.growth.value() < 0 else self.growth.value() / 100
        contribution = Contribution(
            kind=kind,
            initial=self.initial.value() if "initial" in CONTRIBUTION_FIELDS[kind] else 0.0,
            amount=self.amount.value(),
            every=self.every.value(),
            parcels=self.parcels.value(),
            growth_pa=growth,
            target_growth_pa=self.target.value() / 100,
            withdrawal_pct_pa=self.withdrawal.value() / 100,
            flow=self._flow,
        )
        rb = REBALANCE_OPTIONS[self.rebalance.currentIndex()][1]
        if rb.kind == "band":
            rb = replace(rb, band=self.band.value() / 100)
        start = end = None
        if not self.max_period.isChecked():
            start = pd.Timestamp(self.start.date().toPython()) + pd.offsets.MonthEnd(0)
            end = pd.Timestamp(self.end.date().toPython()) + pd.offsets.MonthEnd(0)
        return SimParams(
            currency=self.currency.currentText(),
            real=self.real.currentIndex() == 1,
            chain=self.chain.isChecked(),
            start=start,
            end=end,
            rebalance=rb,
            contribution=contribution,
            cost=self.cost.value() / 100,
            enable_yahoo=self._yahoo,
        )

    # --- simulação ----------------------------------------------------------------------------
    def simulate(self) -> None:
        self._debounce.stop()
        if not self._started:
            self._ensure_started()
            return
        if self._busy:
            self._rerun = True
            return
        portfolios = [p for p in self.portfolios() if normalized(p.weights)]
        if not portfolios:
            self.status.setText("Escolha ao menos uma carteira da sessão Carteiras (+ carteira).")
            return
        params = self.params()
        if params.contribution.kind == "flow" and not params.contribution.flow:
            self.status.setText("Importe o CSV do fluxo personalizado (data;valor).")
            return
        keys = sorted({k for p in portfolios for k in normalized(p.weights)})
        pkey = params.panel_key(keys)
        cached = self._panel_cache.get(pkey)
        bench_cache = self._bench_cache
        db = self._db_path
        self._busy, self._rerun = True, False
        self._seq += 1
        seq = self._seq
        self.run_btn.setEnabled(False)
        self.status.setText(
            "carregando o histórico e simulando…" if cached is None else "simulando…"
        )

        def task(progress: Callable[[str], None]) -> tuple[ReturnsPanel, SimOutput]:
            panel = cached
            if panel is None:
                progress(f"carregando {len(keys)} ativos da base local")
                panel = load_panel_for(db, keys, params)
            progress("simulando as carteiras")
            out = simulate(panel, portfolios, params)
            if params.currency == "BRL":
                bkey = params.panel_key(list(BENCHMARKS))
                bench = bench_cache.get(bkey)
                try:
                    if bench is None:
                        bench = load_panel_for(db, list(BENCHMARKS), params)
                        bench_cache.clear()
                        bench_cache[bkey] = bench
                    out.benchmarks = simulate_benchmarks(bench, out)
                except (ValueError, LookupError):
                    pass  # sem as referências na base: o gráfico mostra só as carteiras
            return panel, out

        job = workers.Job(task, "simulador: simulando carteiras", owner=self)
        job.signals.done.connect(lambda r: self._simulated(seq, pkey, r))
        job.signals.failed.connect(lambda m: self._failed(seq, m))
        workers.start(job)

    def _finish_job(self) -> None:
        self._busy = False
        self.run_btn.setEnabled(True)
        if self._rerun:
            self._rerun = False
            QTimer.singleShot(0, self.simulate)

    def _failed(self, seq: int, message: str) -> None:
        self._finish_job()
        if seq != self._seq:
            return
        stale = " Os resultados abaixo são da simulação anterior." if self._out else ""
        text = f"Não foi possível simular: {_readable(message)}.{stale}".replace("..", ".")
        self.status.setText(f"<span style='color:{theme.DOWN}'>{text}</span>")
        self.status.setToolTip(text)

    def _simulated(self, seq: int, pkey: tuple[object, ...], result: object) -> None:
        panel, out = cast(tuple[ReturnsPanel, SimOutput], result)
        self._panel_cache = {pkey: panel}
        self._finish_job()
        if seq != self._seq:
            return
        self._out = out
        self._rolling_cache.clear()
        if self.max_period.isChecked() and not panel.returns.empty:
            for d, ts in (
                (self.start, panel.returns.index[0]),
                (self.end, panel.returns.index[-1]),
            ):
                d.blockSignals(True)
                d.setDate(QDate(ts.year, ts.month, 1))
                d.blockSignals(False)
        msg = f"Simulado: {len(out.results)} carteira(s), {out.returns.index[0]:%m/%Y} a {out.returns.index[-1]:%m/%Y}."
        if out.errors:
            names = {p.letter: p.name for p in out.portfolios}
            msg += " Falhou: " + "; ".join(f"{names[k]} ({v})" for k, v in out.errors.items())
        self.status.setText(msg)
        self.footer.setText(transparency_text(out, {a.key: a for a in self._assets}))
        self.roll_pf.blockSignals(True)
        self.roll_pf.clear()
        for p in out.portfolios:
            if p.letter in out.results:
                self.roll_pf.addItem(p.name, p.letter)
        self.roll_pf.blockSignals(False)
        self._draw_wealth()
        self._fill_table()
        self._refresh_tab()
        full = {k: n.split(" — ")[0] for k, n in panel.notes.items()
                if k.startswith(FUND_PREFIX) and " — " in n}  # fmt: skip
        names = {**dict(panel.labels), **full}
        if any([slot.refine_labels(names) for slot in self.editors]):
            cur = self.plist.currentItem()
            if cur is not None:
                self._emit_details(str(cur.data(Qt.ItemDataRole.UserRole)))

    # --- resultados: patrimônio ----------------------------------------------------------------
    def _names(self) -> dict[str, str]:
        names = {p.letter: p.name for p in self._out.portfolios} if self._out else {}
        names.update({k: f"{label} (ref.)" for k, (label, _c) in BENCHMARKS.items()})
        return names

    @staticmethod
    def _color(x: str) -> str:
        """Cor de uma carteira (letra) ou de uma referência (chave)."""
        return BENCHMARKS[x][1] if x in BENCHMARKS else COLORS[LETTERS.index(x)]

    def _bench_toggled(self, _on: bool) -> None:
        self._draw_wealth()
        self._refresh_tab()

    def _show_bench(self) -> bool:
        return self.bench_btn.isChecked()

    def _draw_wealth(self) -> None:
        out = self._out
        self.plot.clear()
        self.dd_plot.clear()
        self.legend.clear()
        if out is None or not out.results:
            return
        # o motor pode incluir o ponto inicial (d₀, antes do 1º retorno): une os índices
        dates = pd.DatetimeIndex(out.returns.index)
        for res in out.results.values():
            dates = dates.union(pd.DatetimeIndex(res.wealth.index))
        for pi in (self.plot, self.dd_plot):
            cast(plotkit.SessionAxis, pi.getAxis("bottom")).set_dates(dates)
        x = np.arange(len(dates), dtype=float)
        log = self.log_btn.isChecked()
        self.plot.setLogMode(y=log)
        names = self._names()
        series: dict[str, tuple[pd.Series, str]] = {}
        invested = [r.invested.reindex(dates).to_numpy(float) for r in out.results.values()]
        same_invested = all(np.allclose(v, invested[0], equal_nan=True) for v in invested)

        def y_of(v: np.ndarray) -> np.ndarray:
            return np.where(v > 0, v, np.nan) if log else v

        if self.bench_btn.isChecked():
            for key, res in out.benchmarks.items():
                label, bcolor = BENCHMARKS[key]
                bv = res.wealth.reindex(dates).to_numpy(float)
                item = self.plot.plot(
                    x, y_of(bv), name=f"{label} (referência)", connect="finite",
                    pen=pg.mkPen(bcolor, width=1.2, style=Qt.PenStyle.DotLine),
                )  # fmt: skip
                item.setZValue(-5)
                series[f"{label} (ref.)"] = (res.wealth.astype(float), bcolor)
        for letter, res in out.results.items():
            color = COLORS[LETTERS.index(letter)]
            wv = res.wealth.reindex(dates).to_numpy(float)
            width = 3.2 if letter == self._focus else 1.8  # selecionada na lista: destaque
            self.plot.plot(x, y_of(wv), pen=pg.mkPen(color, width=width), name=names[letter],
                           connect="finite")  # fmt: skip
            series[names[letter]] = (res.wealth.astype(float), color)
            if not same_invested:
                iv = res.invested.reindex(dates).to_numpy(float)
                self.plot.plot(x, y_of(iv), pen=pg.mkPen(color, width=1, style=Qt.PenStyle.DashLine),
                               connect="finite")  # fmt: skip
            dd = res.drawdown.reindex(dates).to_numpy(float) * 100
            self.dd_plot.plot(x, dd, pen=pg.mkPen(color, width=1.3))
        first = next(iter(out.results.values()))
        if same_invested:
            self.plot.plot(x, y_of(invested[0]), name="Total aportado", connect="finite",
                           pen=pg.mkPen(theme.MUTED, width=1.2, style=Qt.PenStyle.DashLine))  # fmt: skip
            series["Aportado"] = (first.invested.astype(float), theme.MUTED)
        else:
            self.legend.addItem(pg.PlotDataItem(pen=pg.mkPen(theme.MUTED, style=Qt.PenStyle.DashLine)),
                                "aportado (tracejado, cor da carteira)")  # fmt: skip
        self.cross.attach()
        self.cross.set_series(series)
        self.plot.enableAutoRange()
        self.dd_plot.enableAutoRange()
        self.readout.setText(
            f"<span style='color:{theme.MUTED}'>passe o mouse no gráfico para ler os valores</span>"
        )

    def _fill_table(self) -> None:
        out = self._out
        t = self.table
        t.clear()
        if out is None:
            return
        letters = [p.letter for p in out.portfolios if p.letter in out.results]
        names = self._names()
        t.setRowCount(len(METRIC_ROWS))
        t.setColumnCount(len(letters))
        t.setHorizontalHeaderLabels([names[x] for x in letters])
        for j, letter in enumerate(letters):
            _header(t, j, color=COLORS[LETTERS.index(letter)])
        t.setVerticalHeaderLabels([lbl for _k, lbl, _t, _d, _h in METRIC_ROWS])
        for i, (key, label, kind, direction, hint) in enumerate(METRIC_ROWS):
            _header(t, i, vertical=True, tip=icons.tip(label, hint))
            values = [float(out.results[x].metrics.get(key, float("nan"))) for x in letters]
            scores = [_score(kind, direction, v) for v in values]
            best = max(scores) if direction and len(letters) > 1 else None
            for j, v in enumerate(values):
                bold = best is not None and scores[j] == best and math.isfinite(v)
                color = None
                if kind in ("pct", "dd", "ddmoney") or key == "gain":
                    color = theme.DOWN if v < 0 or kind in ("dd", "ddmoney") else None
                t.setItem(i, j, _item(metric_text(kind, v, out.params.currency, out.ppy),
                                      color=color, bold=bold))  # fmt: skip
        t.verticalHeader().setDefaultSectionSize(22)
        hh = t.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

    # --- resultados: janelas móveis ------------------------------------------------------------
    def _refresh_tab(self) -> None:
        i = self.rtabs.currentIndex()
        if i == 1:
            self._refresh_rolling()
        elif i == 3:
            self._draw_vol()
        elif i == 2:
            if self.crisis_list.currentRow() < 0 and self.crisis_list.count():
                self.crisis_list.setCurrentRow(self._default_crisis())  # dispara _refresh_crisis
            else:
                self._refresh_crisis()

    def _refresh_rolling(self) -> None:
        out = self._out
        if out is None:
            return
        years = int(self.roll_years.currentData())
        letters = list(out.results) + list(out.benchmarks)
        missing = [x for x in letters if (self._seq, years, x) not in self._rolling_cache]
        if not missing:
            self._fill_rolling()
            return
        span = len(out.returns) / out.ppy
        if span < years:
            self.roll_info.setText(
                f"<span style='color:{theme.DOWN}'>O período simulado tem {fmt.num(span, 1)} anos: "
                f"não cabe nenhuma janela de {years} anos. Escolha uma janela menor ou um período "
                "maior.</span>"
            )
            self.roll_table.clear()
            self.roll_table.setRowCount(0)
            self.roll_plot.clear()
            return
        seq = self._seq
        self.roll_info.setText("calculando as janelas móveis…")

        def task(_p: Callable[[str], None]) -> dict[str, RollingSummary]:
            res = {}
            for x in missing:
                rr = rolling_for(out, x, years)
                res[x] = summarize_rolling(rr, out.inflation, real=out.params.real, ppy=out.ppy)
            return res

        job = workers.Job(task, f"simulador: janelas móveis de {years} anos", owner=self)
        job.signals.done.connect(lambda r: self._rolling_done(seq, years, r))
        job.signals.failed.connect(
            lambda m: self.roll_info.setText(f"Falha nas janelas móveis: {_readable(m)}")
        )
        workers.start(job)

    def _rolling_done(self, seq: int, years: int, result: object) -> None:
        if seq != self._seq:
            return
        for x, s in cast(dict[str, RollingSummary], result).items():
            self._rolling_cache[(seq, years, x)] = s
        if int(self.roll_years.currentData()) == years:
            self._fill_rolling()

    def _summaries(self) -> dict[str, RollingSummary]:
        if self._out is None:
            return {}
        years = int(self.roll_years.currentData())
        keys = list(self._out.results) + (list(self._out.benchmarks) if self._show_bench() else [])
        return {
            x: s for x in keys if (s := self._rolling_cache.get((self._seq, years, x))) is not None
        }

    def _fill_rolling(self) -> None:
        out = self._out
        sums = self._summaries()
        if out is None or not sums:
            return
        cur = out.params.currency
        names = self._names()
        cols = (["Janelas"] + [f"TWR P{q}" for q in PERCENTILES] + ["Pior TWR"]
                + [f"Final P{q}" for q in (5, 50, 95)] + ["Pior final", "Perda real"])  # fmt: skip
        t = self.roll_table
        t.clear()
        t.setColumnCount(len(cols))
        t.setRowCount(len(sums))
        t.setHorizontalHeaderLabels(cols)
        t.setVerticalHeaderLabels([names[x] for x in sums])
        tips = {
            "Perda real": "% das janelas em que a carteira rendeu menos que a inflação (IPCA/CPI).",
            "Pior TWR": "Pior retorno anualizado entre todas as janelas.",
            "Pior final": "Menor patrimônio final entre todas as janelas (mesma estratégia de aporte).",
        }
        for j, c in enumerate(cols):
            if c in tips:
                _header(t, j, tip=icons.tip(c, tips[c]))
        for i, (x, s) in enumerate(sums.items()):
            _header(t, i, vertical=True, color=self._color(x))
            vals = ([str(s.windows)] + [pct(s.twr[q], signed=True) for q in PERCENTILES]
                    + [pct(s.worst_twr, signed=True)] + [money(s.final[q], cur) for q in (5, 50, 95)]
                    + [money(s.worst_final, cur), pct(s.pct_real_loss, decimals=0)])  # fmt: skip
            for j, v in enumerate(vals):
                bad = cols[j] == "Pior TWR" and s.worst_twr < 0
                t.setItem(i, j, _item(v, color=theme.DOWN if bad else None))
        t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        first = next(iter(sums.values()))
        independent = min(s.independent for s in sums.values())
        info = (
            f"{first.windows} janelas de {first.years} anos (início mês a mês), "
            f"≈ {fmt.num(independent, 1)} independentes."
        )
        if independent < FEW_INDEPENDENT:
            info += (
                f" <span style='color:{theme.DOWN}'>Pouca evidência: com menos de "
                f"{int(FEW_INDEPENDENT)} janelas independentes, percentis e pior caso dizem pouco "
                "sobre o futuro.</span>"
            )
        self.roll_info.setText(info)
        self._draw_rolling()

    def _draw_rolling(self) -> None:
        self.roll_plot.clear()
        self.roll_legend.clear()
        out = self._out
        sums = self._summaries()
        letter = self.roll_pf.currentData()
        if out is None or letter not in sums:
            return
        s = sums[letter]
        paths = s.paths.astype(float)
        if paths.empty:
            return
        color = QColor(COLORS[LETTERS.index(letter)])
        x = np.arange(len(paths), dtype=float) / out.ppy
        thin = QColor(color)
        thin.setAlpha(28 if paths.shape[1] > 60 else 60)
        xs = np.concatenate([np.append(x, np.nan) for _ in range(paths.shape[1])])
        ys = np.concatenate([np.append(paths[c].to_numpy(float), np.nan) for c in paths.columns])
        self.roll_plot.plot(xs, ys, pen=pg.mkPen(thin, width=1), connect="finite")
        arr = paths.to_numpy(float)
        for q, style, w in ((5, Qt.PenStyle.DashLine, 1.6), (50, Qt.PenStyle.SolidLine, 2.4),
                            (95, Qt.PenStyle.DashLine, 1.6)):  # fmt: skip
            line = np.nanpercentile(arr, q, axis=1)
            self.roll_plot.plot(x, line, pen=pg.mkPen(color.lighter(130), width=w, style=style),
                                name=f"percentil {q}")  # fmt: skip
        # referências: mediana das janelas (mesmos aportes), pontilhada
        for key, bs in sums.items():
            if key not in BENCHMARKS or bs.paths.empty:
                continue
            barr = bs.paths.astype(float).to_numpy(float)
            bx = np.arange(barr.shape[0], dtype=float) / out.ppy
            label, bcolor = BENCHMARKS[key]
            item = self.roll_plot.plot(
                bx, np.nanpercentile(barr, 50, axis=1), name=f"{label} (ref., mediana)",
                pen=pg.mkPen(bcolor, width=1.6, style=Qt.PenStyle.DotLine),
            )  # fmt: skip
            item.setZValue(5)
        self.roll_plot.addItem(
            pg.InfiniteLine(pos=100, angle=0, pen=pg.mkPen(theme.MUTED, width=1))
        )
        self.roll_plot.enableAutoRange()

    # --- resultados: crises --------------------------------------------------------------------
    def _default_crisis(self) -> int:
        """1ª crise dentro do período das carteiras (senão a última da lista)."""
        first = self._out.panel.returns.index[0] if self._out is not None else None
        for i, c in enumerate(backtest.CRISES):
            if first is not None and c.start >= first:
                return i
        return max(0, len(backtest.CRISES) - 1)

    def _refresh_crisis(self) -> None:
        out = self._out
        row = self.crisis_list.currentRow()
        if out is None or row < 0 or row >= len(backtest.CRISES):
            return
        crisis = backtest.CRISES[row]
        self.crisis_desc.setText(
            f"<b>{crisis.name}</b> — {crisis.start:%m/%Y} a {crisis.end:%m/%Y}. {crisis.description}"
        )
        after = self.crisis_after.value()
        params = out.params
        portfolios = [p for p in out.portfolios if p.letter in out.results]
        cache = dict(self._panel_cache)
        db = self._db_path
        seq = self._seq
        bench_keys = list(out.benchmarks) if self._show_bench() else []
        bench_cache = self._bench_cache

        def task(
            _p: Callable[[str], None],
        ) -> tuple[list[CrisisRow], dict[tuple[object, ...], ReturnsPanel]]:
            rows: list[CrisisRow] = []
            for p in portfolios:
                w = normalized(p.weights)
                key = params.panel_key(list(w))
                panel = cache.get(key)
                if panel is None:
                    # o painel conjunto corta no período comum; cada carteira usa todo o seu
                    panel = load_panel_for(db, list(w), params)
                    cache[key] = panel
                rows.append(replay_crisis(panel.returns, w, crisis, after_months=after,
                                          rebalance=params.rebalance, ppy=panel.periods_per_year,
                                          letter=p.letter))  # fmt: skip
            if bench_keys:
                bkey = params.panel_key(list(BENCHMARKS))
                bench = bench_cache.get(bkey)
                if bench is None:
                    bench = load_panel_for(db, list(BENCHMARKS), params)
                for bk in bench_keys:
                    if bk in bench.returns.columns:
                        rows.append(replay_crisis(bench.returns, {bk: 1.0}, crisis,
                                                  after_months=after, rebalance=params.rebalance,
                                                  ppy=bench.periods_per_year, letter=bk))  # fmt: skip
            return rows, cache

        self.crisis_table.clear()
        self.crisis_table.setRowCount(0)
        self.crisis_plot.clear()
        self.crisis_desc.setText(self.crisis_desc.text() + "<br>calculando…")
        job = workers.Job(task, f"simulador: crise {crisis.name}", owner=self)
        job.signals.done.connect(lambda r: self._crisis_done(seq, row, after, r))
        job.signals.failed.connect(
            lambda m: self.crisis_desc.setText(f"Falha na crise: {_readable(m)}")
        )
        workers.start(job)

    def _crisis_done(self, seq: int, row: int, after: int, result: object) -> None:
        rows, cache = cast(tuple[list[CrisisRow], dict[tuple[object, ...], ReturnsPanel]], result)
        if seq == self._seq:
            self._panel_cache.update(cache)
        if (
            seq != self._seq
            or row != self.crisis_list.currentRow()
            or after != self.crisis_after.value()
        ):
            return
        crisis = backtest.CRISES[row]
        self.crisis_desc.setText(
            f"<b>{crisis.name}</b> — {crisis.start:%m/%Y} a {crisis.end:%m/%Y}. {crisis.description}"
        )
        self._crisis_rows = rows
        names = self._names()
        cols = [
            "Pior queda",
            "Retorno na crise",
            f"Retorno até {after} m depois",
            "Recuperação",
            "Obs.",
        ]
        t = self.crisis_table
        t.clear()
        t.setColumnCount(len(cols))
        t.setRowCount(len(rows))
        t.setHorizontalHeaderLabels(cols)
        t.setVerticalHeaderLabels([names.get(r.letter, r.letter) for r in rows])
        self.crisis_plot.clear()
        self.crisis_legend.clear()
        all_dates: pd.DatetimeIndex = pd.DatetimeIndex([])
        for r in rows:
            if r.covered:
                all_dates = all_dates.union(pd.DatetimeIndex(r.path.index))
        axis = cast(plotkit.SessionAxis, self.crisis_plot.getAxis("bottom"))
        axis.set_dates(all_dates)
        for i, r in enumerate(rows):
            _header(t, i, vertical=True, color=self._color(r.letter))
            if not r.covered:
                vals = ["—", "—", "—", "—", f"sem dados: {r.note}"]
            else:
                vals = [pct(r.max_dd, signed=True), pct(r.crisis_return, signed=True),
                        pct(r.after_return, signed=True), months_text(r.recovery_months), r.note]  # fmt: skip
            for j, v in enumerate(vals):
                neg = j < 3 and v.startswith("-")
                it = _item(v, color=theme.DOWN if neg else None)
                if j == 4:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                t.setItem(i, j, it)
            if r.covered and len(r.path):
                x = plotkit.positions(pd.DatetimeIndex(r.path.index), all_dates)
                ref = r.letter in BENCHMARKS
                pen = pg.mkPen(self._color(r.letter), width=1.4 if ref else 1.8,
                               style=Qt.PenStyle.DotLine if ref else Qt.PenStyle.SolidLine)  # fmt: skip
                item = self.crisis_plot.plot(x, r.path.to_numpy(float),
                                             name=names.get(r.letter, r.letter), pen=pen)  # fmt: skip
                item.setZValue(-5 if ref else 0)
        hh = t.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(len(cols) - 1, QHeaderView.ResizeMode.Stretch)
        if not any(r.covered for r in rows):
            msg = pg.TextItem(
                "Nenhuma carteira tem dados neste período.\nEscolha outra crise ou ativos com "
                "histórico mais longo (ou ligue o alongamento por índice).",
                color=theme.MUTED,
                anchor=(0.5, 0.5),
            )
            self.crisis_plot.addItem(msg)
            msg.setPos(0.5, 0.5)
            self.crisis_plot.setRange(xRange=(0, 1), yRange=(0, 1))
        if len(all_dates):
            lo = int(all_dates.searchsorted(crisis.start))
            hi = int(all_dates.searchsorted(crisis.end + pd.offsets.MonthEnd(0)))
            region = pg.LinearRegionItem(values=(lo, min(hi, len(all_dates) - 1)), movable=False,
                                         brush=pg.mkBrush(229, 83, 75, 30))  # fmt: skip
            region.setZValue(-10)
            for ln in region.lines:
                ln.setPen(pg.mkPen(theme.DOWN, width=1, style=Qt.PenStyle.DotLine))
            self.crisis_plot.addItem(region)
            self.crisis_plot.addItem(pg.InfiniteLine(pos=100, angle=0, pen=pg.mkPen(theme.MUTED)))
            self.crisis_plot.enableAutoRange()


def _readable(message: str) -> str:
    """'LookupError: série X não está na base' → 'série X não está na base'."""
    head, sep, rest = message.partition(": ")
    if sep and head.replace("_", "").isalnum() and head[:1].isupper() and " " not in head:
        return rest
    return message
