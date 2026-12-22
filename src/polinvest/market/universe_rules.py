"""Universos definidos por regra (predefinidos): os ativos saem da base a cada uso.

Regras (``Universe.rule["tipo"]``):

* ``etfs`` — ETFs da B3: os curados (com índice de referência para alongar o histórico) e os mais
  negociados nos últimos ~3 meses (a mesma fonte do mosaico, tipo "ETFs"), com histórico mínimo
  de ``min_anos`` anos.
* ``prev_xp`` — fundos de previdência da XP: no nome, uma palavra que **começa** por PREV (PREV,
  PREVIDÊNCIA, PREVIDENCIÁRIO…) e a palavra **inteira** XP (o "XP" de FLEXPREV não conta); em
  funcionamento e com cotas recentes; fundos MASTER ficam de fora (o investível é o FIC). O
  público-alvo não filtra: o cotista desses fundos é a seguradora (aparecem como "Profissional").
* ``indices`` — séries de índice da base (Ibovespa, SMLL, IDIV, IFIX, IMA, IRF-M, IDKA, IHFA) e as
  taxas acumuladas (CDI, Selic), sem as referências não negociáveis (``NOT_INVESTABLE``).

Universos grandes não cabem na busca exaustiva do otimizador: ``prefilter`` escolhe os maiores
(PL ou volume), no máximo ``per_style`` por estilo e com histórico mínimo, até o grid caber.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from polinvest.data.catalog import SERIES, Kind
from polinvest.data.store import DataStore
from polinvest.market.portfolios import Holding
from polinvest.market.universe import (
    _EXTRA_ETFS,
    _KNOWN,
    DEFAULT_UNIVERSE,
    FUND_PREFIX,
    NOT_INVESTABLE,
    REAL_START,
    _load,
    _stamp,
    asset_for,
)

RULE_TYPES = ("etfs", "prev_xp", "indices")
PREFILTER_GRID = 3_000_000  # carteiras no grid depois do pré-filtro (busca em segundos)
ACTIVE_DAYS = 45  # fundo com cota até 45 dias antes da última da base: em funcionamento
_PREV = re.compile(r"\bPREV")
_XP = re.compile(r"\bXP\b")
_MASTER = re.compile(r"\bMASTER\b")
# listados no mesmo código da B3 (BDI 14) mas não são ETFs: FI-Infra, Fiagro, FIP
_NOT_ETF = re.compile(r"^(FI|FIC|FIP|FIAGRO|FII)\b")
MAX_CORR = 0.98  # correlação mensal acima disso: o mesmo ativo (ETFs do mesmo índice, FIC gêmeos)


def _norm(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c)).upper()


def _prev_and_xp(name: str) -> bool:
    n = _norm(name)
    return bool(_PREV.search(n) and _XP.search(n))


def is_master(name: str) -> bool:
    return bool(_MASTER.search(_norm(name)))


def is_prev_xp(name: str) -> bool:
    """Nome de fundo de previdência da XP (ver regra ``prev_xp``), sem os MASTER."""
    return _prev_and_xp(name) and not is_master(name)


@dataclass(frozen=True)
class Member:
    """Ativo de um universo por regra, com o que o pré-filtro do otimizador precisa."""

    key: str
    label: str
    group: str
    size: float = 0.0  # PL (fundos) ou volume médio R$/dia (ETFs); 0 = sem medida
    style: str = ""  # estilo do fundo, índice de referência do ETF… ("" = sem limite por estilo)
    start: date | None = None  # 1º dado (já alongado pelo índice, nos ETFs curados)
    end: date | None = None
    note: str = ""

    def holding(self) -> Holding:
        return Holding(self.key, 0.0, self.label, self.group)

    def years(self) -> float:
        if self.start is None or self.end is None:
            return 0.0
        return (self.end - self.start).days / 365.25


@dataclass
class Resolved:
    rule: dict[str, Any]
    members: list[Member]
    notes: list[str] = field(default_factory=list)  # o que a regra deixou de fora, avisos

    def holdings(self) -> list[Holding]:
        return [m.holding() for m in self.members]

    def common_period(self) -> tuple[date | None, date | None]:
        return common_period(self.members)


def common_period(members: list[Member]) -> tuple[date | None, date | None]:
    """Período em que todos têm dado: (maior início, menor fim)."""
    starts = [m.start for m in members if m.start is not None]
    ends = [m.end for m in members if m.end is not None]
    return (max(starts) if starts else None, min(ends) if ends else None)


def describe_rule(rule: dict[str, Any]) -> str:
    tipo = rule.get("tipo")
    years = float(rule.get("min_anos", 0) or 0)
    extra = f", com pelo menos {_years(years)} de histórico" if years > 0 else ""
    if tipo == "etfs":
        return "ETFs da B3 curados (alongados pelo índice) + os mais negociados" + extra
    if tipo == "prev_xp":
        words = "".join(f", {w}" for w in _extra_words(rule))
        return (
            f"fundos com PREV… e XP{words} (palavras inteiras) no nome, em funcionamento, sem "
            "MASTER" + extra
        )
    if tipo == "indices":
        return "índices e taxas da base (teóricos: não investíveis, sem custos)" + extra
    return f"regra desconhecida: {tipo}"


def _years(y: float) -> str:
    return "1 ano" if y == 1 else f"{y:g} anos".replace(".", ",")


# --- resolução ---------------------------------------------------------------------------------
_CACHE: dict[tuple[object, ...], Resolved] = {}


def resolve(rule: dict[str, Any], store: DataStore) -> Resolved:
    """Ativos do universo definido por ``rule`` (lê a base; chame fora da thread da interface)."""
    tipo = rule.get("tipo")
    if tipo not in RULE_TYPES:
        raise ValueError(f"regra de universo desconhecida: {tipo!r}")
    ck = (_stamp(store), tuple(sorted((str(k), str(v)) for k, v in rule.items())))
    hit = _CACHE.get(ck)
    if hit is not None:
        return Resolved(dict(hit.rule), list(hit.members), list(hit.notes))
    if tipo == "etfs":
        members, notes = _etfs(store)
    elif tipo == "prev_xp":
        members, notes = _prev_xp(store, _extra_words(rule))
    else:
        members, notes = _indices(store)
    min_years = float(rule.get("min_anos", 0) or 0)
    if min_years > 0:
        short = [m for m in members if m.years() < min_years]
        if short:
            members = [m for m in members if m.years() >= min_years]
            notes.append(
                f"{len(short)} com menos de {_years(min_years)} de histórico ficaram de fora"
            )
    out = Resolved(dict(rule), members, notes)
    if len(_CACHE) > 32:
        _CACHE.clear()
    _CACHE[ck] = out
    return Resolved(dict(rule), list(members), list(notes))


def _d(v: object) -> date | None:
    if v is None:
        return None
    try:
        ts = pd.Timestamp(v)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(ts) else ts.date()


def _etfs(store: DataStore) -> tuple[list[Member], list[str]]:
    from polinvest.market.catalog import _b3_asset, _b3_top

    top = _b3_top(store, "14", 80)
    vol = {t: v for t, _n, v, _r in top}
    try:
        rows = store.con.execute(
            "SELECT ticker, min(date), max(date) FROM b3_daily WHERE bdi = '14' GROUP BY ticker"
        ).fetchall()
    except Exception:  # base sem cotações da B3
        rows = []
    span = {str(t): (_d(a), _d(b)) for t, a, b in rows}
    stamp = _stamp(store)
    members: list[Member] = []
    seen: set[str] = set()
    for a in [*DEFAULT_UNIVERSE, *_EXTRA_ETFS]:
        if a.proxy is None or a.currency != "BRL" or a.key in seen:
            continue
        try:
            level = _load(a.key, store, chain=True, enable_yahoo=False, stamp=stamp).level
        except Exception:  # sem cotação nem índice: fica de fora
            continue
        level = level[level.index >= REAL_START]  # o painel começa no Plano Real
        if level.empty:
            continue
        seen.add(a.key)
        members.append(
            Member(a.key, a.label, a.group, vol.get(a.key, 0.0), a.proxy,
                   _d(level.index[0]), _d(level.index[-1]),
                   f"antes do início, {a.proxy} menos {a.proxy_fee:g}% a.a.")
        )  # fmt: skip
    not_etf = 0
    for t, n, v, _r in top:
        if t in seen:
            continue
        if _NOT_ETF.search(_norm(n)):
            not_etf += 1
            continue
        seen.add(t)
        a = _b3_asset(t, n, "ETF")
        start, end = span.get(t, (None, None))
        members.append(Member(t, a.label, a.group, v, "", start, end, "ETF (B3)"))
    # curados primeiro na ordem do sistema, depois por volume
    notes = [f"{not_etf} listados que não são ETF (FI-Infra, Fiagro, FIP) ficaram de fora"]
    return members, notes if not_etf else []


def _extra_words(rule: dict[str, Any]) -> list[str]:
    """Palavras inteiras que também têm de estar no nome (ex.: ["TREND"])."""
    return [_norm(str(w)) for w in rule.get("palavras", []) or [] if str(w).strip()]


def _prev_xp(store: DataStore, words: list[str] | None = None) -> tuple[list[Member], list[str]]:
    must = [re.compile(rf"\b{re.escape(w)}\b") for w in words or []]
    try:
        rows = store.con.execute(
            """SELECT s.fund_id, r.name, coalesce(nullif(l.fantasy_name, ''), r.name),
                      coalesce(st.style_main, ''), coalesce(r.classe_anbima, ''),
                      coalesce(s.pl, 0), s.first_date, s.last_date
               FROM fund_registry r
               JOIN fund_stats s ON split_part(s.fund_id, '-', 1) = r.fund_id
               LEFT JOIN fund_lamina l ON l.fund_id = r.fund_id
               LEFT JOIN fund_style st ON st.fund_id = s.fund_id
               WHERE r.name ILIKE '%PREV%' AND r.name ILIKE '%XP%'
                 AND upper(coalesce(r.situacao, '')) NOT LIKE 'CANCEL%'
                 AND s.last_date >= (SELECT max(last_date) FROM fund_stats) - ?
               ORDER BY s.pl DESC NULLS LAST""",
            [ACTIVE_DAYS],
        ).fetchall()
    except Exception:  # base sem as tabelas de fundos
        return [], ["a base não tem fundos (rode a atualização de FUNDOS)"]
    members: list[Member] = []
    masters = 0
    for fid, name, label, style, classe, pl, first, last in rows:
        name = str(name or "")
        if not _prev_and_xp(name) or not all(m.search(_norm(name)) for m in must):
            continue
        if is_master(name):
            masters += 1
            continue
        label = str(label)
        label = label if len(label) <= 48 else label[:46] + "…"
        note = f"fundo, CNPJ {fid}" + (f", {classe}" if classe else "")
        members.append(
            Member(f"{FUND_PREFIX}{fid}", label, "Fundos", float(pl or 0.0),
                   str(style or classe or ""), _d(first), _d(last), note)
        )  # fmt: skip
    notes = [f"{masters} fundos MASTER fora (entra o FIC, que é o investível)"] if masters else []
    return members, notes


def _indices(store: DataStore) -> tuple[list[Member], list[str]]:
    rows = store.con.execute(
        "SELECT series_id, min(date), max(date) FROM observations GROUP BY series_id"
    ).fetchall()
    span = {str(k): (_d(a), _d(b)) for k, a, b in rows}
    order = [a.key for a in DEFAULT_UNIVERSE] + list(SERIES)
    members: list[Member] = []
    for key in dict.fromkeys(order):
        spec = SERIES.get(key)
        if spec is None or key in NOT_INVESTABLE or key not in span:
            continue
        if spec.kind not in (Kind.INDEX_LEVEL, Kind.RATE_DAILY_PCT):
            continue
        start, end = span[key]
        if spec.kind.compounds and start is not None and start < REAL_START.date():
            start = REAL_START.date()
        a = _KNOWN.get(key) or asset_for(key)
        members.append(Member(key, a.label, a.group, 0.0, "", start, end, a.note))
    return members, ["índices não são investíveis diretamente e aqui não têm custos (referência)"]


# --- pré-filtro do otimizador ---------------------------------------------------------------
@dataclass
class Prefiltered:
    kept: list[Member]
    dropped: list[tuple[Member, str]]  # (ativo, motivo)
    max_n: int  # quantos cabem no grid (com o k pedido)
    criteria: str  # resumo legível

    def period(self) -> tuple[date | None, date | None]:
        return common_period(self.kept)


def max_assets(k: int, budget: int = PREFILTER_GRID) -> int:
    """Maior N com grid_size(N, k) ≤ budget (pelo menos k)."""
    from polinvest.market.optimizer import grid_size

    n = max(1, k)
    while n < 500 and grid_size(n + 1, k) <= budget:
        n += 1
    return n


def prefilter(
    members: list[Member],
    *,
    k: int,
    min_years: float = 0.0,
    per_style: int = 1,
    budget: int = PREFILTER_GRID,
    returns: pd.DataFrame | None = None,
    max_corr: float = MAX_CORR,
) -> Prefiltered:
    """Antes do grid: histórico mínimo, os maiores (PL/volume) primeiro, no máximo ``per_style``
    por estilo, sem quase-duplicatas (com ``returns``: correlação dos retornos acima de
    ``max_corr`` com um maior já escolhido) e no máximo N ativos, com N o maior que deixa o grid
    (até k por carteira) dentro de ``budget``. Ativos sem tamanho mantêm a ordem do universo; sem
    estilo, não há limite por estilo."""
    n_max = max_assets(k, budget)
    dropped: list[tuple[Member, str]] = []
    pool: list[Member] = []
    for m in members:
        if min_years > 0 and m.years() < min_years:
            since = f" (desde {m.start:%m/%Y})" if m.start else ""
            dropped.append((m, f"histórico curto{since}"))
        else:
            pool.append(m)
    pool.sort(key=lambda m: -m.size)  # estável: sem tamanho, fica a ordem do universo
    corr = returns.corr(min_periods=6) if returns is not None and len(returns) >= 6 else None
    per: dict[str, int] = {}
    kept: list[Member] = []
    for m in pool:
        if m.style and per_style > 0 and per.get(m.style, 0) >= per_style:
            dropped.append((m, f"já há {per_style} maior(es) do estilo {m.style}"))
            continue
        twin = _twin(m.key, [x.key for x in kept], corr, max_corr)
        if twin is not None:
            dropped.append(
                (m, f"quase igual a {twin[0]} (correlação {twin[1]:.2f})".replace(".", ","))
            )
            continue
        if len(kept) >= n_max:
            dropped.append((m, f"além dos {n_max} maiores (limite do grid com k={k})"))
            continue
        per[m.style] = per.get(m.style, 0) + 1
        kept.append(m)
    parts = []
    if min_years > 0:
        parts.append(f"histórico ≥ {_years(min_years)}")
    if any(m.size > 0 for m in members):
        parts.append("os maiores por PL/volume")
    if any(m.style for m in members) and per_style > 0:
        parts.append(f"até {per_style} por estilo")
    if corr is not None:
        parts.append(f"sem quase-duplicatas (correlação > {max_corr:.2f})".replace(".", ","))
    parts.append(f"no máximo {n_max} (grid ≤ {budget / 1e6:g} mi carteiras com k={k})")
    return Prefiltered(kept, dropped, n_max, ", ".join(parts))


def _twin(
    key: str, kept: list[str], corr: pd.DataFrame | None, max_corr: float
) -> tuple[str, float] | None:
    if corr is None or key not in corr.columns:
        return None
    for other in kept:
        if other in corr.columns:
            c = corr.at[key, other]
            if pd.notna(c) and float(c) > max_corr:
                return other, float(c)
    return None


def fmt_period(start: date | None, end: date | None) -> str:
    if start is None or end is None:
        return "período desconhecido"
    if start >= end:
        return "sem período comum"
    months = (end.year - start.year) * 12 + end.month - start.month
    span = f"{months} meses" if months < 36 else f"{months / 12:.1f} anos".replace(".", ",")
    return f"{start:%m/%Y}–{end:%m/%Y} ({span})"


def prefilter_with_data(
    members: list[Member],
    store: DataStore,
    *,
    k: int,
    min_years: float = 0.0,
    per_style: int = 1,
    budget: int = PREFILTER_GRID,
    enable_yahoo: bool = False,
) -> Prefiltered:
    """``prefilter`` com as quase-duplicatas medidas na base: carrega os retornos mensais dos
    candidatos (até 4×N, os maiores) e descarta os muito correlacionados com um maior."""
    from polinvest.market.universe import load_panel

    first = prefilter(members, k=k, min_years=min_years, per_style=per_style, budget=budget)
    overflow = [m for m, why in first.dropped if why.startswith("além")]
    pool = sorted([*first.kept, *overflow], key=lambda m: -m.size)[: 4 * first.max_n]
    returns: pd.DataFrame | None = None
    if len(pool) > 1:
        try:
            panel = load_panel([m.key for m in pool], store, freq="M", enable_yahoo=enable_yahoo)
            returns = panel.returns
        except (LookupError, ValueError):  # sem período comum: fica sem a correlação
            returns = None
    return prefilter(
        members, k=k, min_years=min_years, per_style=per_style, budget=budget, returns=returns
    )
