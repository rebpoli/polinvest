"""Otimizador em grade (F4): pesos em múltiplos de 5%, até k ativos, filtrado pelas faixas do perfil,
com aderência por janelas (5/10/20/30 anos) e robustez de vizinhança.

CONTRATO DO MVP (docs/06-mvp.md, docs/05-perfil-e-otimizacao.md §4–§6). Implementação: agente
"optimizer".

Como funciona (docs/05 §4.2):

1. **Estágio 1 — filtro barato** (todas as carteiras do grid, em blocos de ~200 mil): retorno e
   volatilidade estimados por μ e Σ mensais; descarta quem está longe das faixas (com tolerância).
2. **Estágio 2 — trajetória** (sobreviventes): patrimônio com rebalanceamento periódico
   (``wealth = cumprod(R @ Wᵀ)`` por bloco), potencial (retorno anualizado), volatilidade, pior
   queda, recuperação e pior janela de 12 meses; aplica as faixas sem tolerância.
3. **Robustez de vizinhança**: cada pré-finalista é comparada com as vizinhas (±5% em um par de
   ativos); a nota é a média do critério entre ela e as vizinhas (prefere platôs a picos).
0. **Aversão a riscos** (antes do estágio 1): a exposição de cada carteira (pesos × vetor de
   exposições de cada ativo, ``exposure``) precisa ficar abaixo dos tetos dos níveis do perfil, e
   nenhum ativo pode passar do peso máximo (concentração). Quem passa é descartado — filtro
   vetorizado no bloco do grid (``units @ E ≤ teto``).
4. **Estágio 3 — aderência por janelas** (finalistas, §5) e comparação obrigatória com 1/N dos
   mesmos ativos e com a carteira-modelo do rótulo mais próximo.

Premissas: retornos do painel (moeda e base nominal/real do painel), antes do IR, sem custos de
transação, rebalanceamento a cada ``rebalance_every`` períodos. Mesmos dados e parâmetros →
mesmo resultado (amostras com semente fixa).

Convenções dos números (frações): ``potential`` e ``vol`` anuais (0,08 = 8% a.a.); ``max_dd`` é a
**magnitude** da pior queda (0,15 = queda de 15%, como em ``Bands.max_dd``); ``worst_12m`` é o
retorno da pior janela de 12 meses (−0,10 = perda de 10%); ``recovery`` em meses (maior tempo
abaixo do pico, contando um mergulho ainda não recuperado até o fim dos dados).
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

from polinvest import fmt
from polinvest.market import exposure as expo
from polinvest.market.profile import Bands, levels

STEP = 0.05
BLOCK = 200_000  # carteiras por bloco no estágio 1
PATH_BLOCK = 20_000  # carteiras por bloco no estágio 2 (T × bloco floats)
MAX_GRID = 60_000_000  # acima disso a busca exaustiva fica lenta demais para a interface
FRONTIER_SAMPLE = 3_000  # amostra das avaliadas para o gráfico vol × potencial
STAGE1_KEEP = 40_000  # melhores do filtro rápido (pela estimativa) que seguem para o estágio 2
OBJECTIVES = {
    "max_potential": "maior retorno esperado dentro dos limites",
    "min_dd": "menor queda dentro dos limites",
}
METRICS = ["potential", "vol", "max_dd", "recovery", "worst_12m", "worst_horizon", "sharpe"]


class Cancelled(Exception):
    """Otimização interrompida pelo usuário."""


# ------------------------------------------------------------------ grid


def _units(step: float) -> int:
    m = round(1 / step)
    if m < 1 or abs(m * step - 1) > 1e-9:
        raise ValueError(f"passo {step} não divide 100% em partes inteiras")
    return m


def grid_size(n: int, k: int, step: float = STEP) -> int:
    """Σ_{j=1..k} C(n, j)·C(1/step − 1, j − 1)."""
    m = _units(step)
    return sum(math.comb(n, j) * math.comb(m - 1, j - 1) for j in range(1, min(k, n, m) + 1))


def _compositions(m: int, j: int) -> np.ndarray:
    """Todas as formas de escrever m como soma ordenada de j inteiros ≥ 1 (C(m−1, j−1) × j)."""
    if j == 1:
        return np.array([[m]], dtype=np.int16)
    cuts = np.array(list(itertools.combinations(range(1, m), j - 1)), dtype=np.int16)
    edges = np.hstack([
        np.zeros((len(cuts), 1), np.int16), cuts, np.full((len(cuts), 1), m, np.int16)
    ])  # fmt: skip
    return np.diff(edges, axis=1).astype(np.int16)


def iter_grid(n: int, k: int, step: float = STEP, block: int = BLOCK) -> Iterator[np.ndarray]:
    """Blocos do grid em **unidades** de ``step`` (uint8, linhas × n; cada linha soma 1/step).
    Ordem: 1 ativo, 2 ativos… (combinações de ativos × composições inteiras)."""
    m = _units(step)
    if m > 255:
        raise ValueError("passo pequeno demais para o grid")
    for j in range(1, min(k, n, m) + 1):
        comps = _compositions(m, j)
        per = max(1, block // len(comps))
        combos_it = itertools.combinations(range(n), j)
        while True:
            chunk = list(itertools.islice(combos_it, per))
            if not chunk:
                break
            combos = np.array(chunk, dtype=np.intp)
            rows = len(combos) * len(comps)
            out = np.zeros((rows, n), dtype=np.uint8)
            cols = np.repeat(combos, len(comps), axis=0)
            vals = np.tile(comps, (len(combos), 1))
            out[np.arange(rows)[:, None], cols] = vals
            yield out


def enumerate_grid(n: int, k: int, step: float = STEP) -> np.ndarray:
    """Todas as carteiras (linhas × n colunas, somam 1, ≤ k pesos > 0). Use em blocos se grande."""
    m = _units(step)
    blocks = list(iter_grid(n, k, step))
    if not blocks:
        return np.zeros((0, n))
    return np.vstack(blocks).astype(np.float64) / m


# ------------------------------------------------------------------ trajetórias


def wealth_paths(r: np.ndarray, w: np.ndarray, every: int = 12) -> np.ndarray:
    """Patrimônio (T+1 × P, começa em 1) de P carteiras (w: P × N) sobre os retornos r (T × N),
    rebalanceando para os pesos-alvo a cada ``every`` períodos (1 = todo período; ≤ 0 = nunca)."""
    t_len = len(r)
    if every == 1:
        port = r @ w.T
        return np.vstack([np.ones((1, len(w))), np.cumprod(1 + port, axis=0)])
    every = t_len if every <= 0 else every
    out = np.empty((t_len + 1, len(w)))
    out[0] = 1.0
    level = np.ones(len(w))
    for s in range(0, t_len, every):
        growth = np.cumprod(1 + r[s : s + every], axis=0) @ w.T
        out[s + 1 : s + 1 + len(growth)] = growth * level
        level = out[s + len(growth)]
    return out


def _longest_run(mask: np.ndarray) -> np.ndarray:
    """Maior sequência de True em cada coluna (T × P)."""
    cur = np.zeros(mask.shape[1])
    best = np.zeros(mask.shape[1])
    for row in mask:
        cur = (cur + 1) * row
        np.maximum(best, cur, out=best)
    return best


def path_metrics(
    wealth: np.ndarray,
    periods_per_year: int,
    cash: np.ndarray | None = None,
    horizon_periods: int | None = None,
) -> dict[str, np.ndarray]:
    """Métricas vetorizadas de trajetórias (T+1 × P): ver convenções no topo do módulo.

    Com ``horizon_periods`` (e histórico mais longo que ele), ``potential`` é a **mediana** do
    retorno anualizado nas janelas desse tamanho (uma por mês de início) e ``worst_horizon`` a
    pior delas; sem ele, ``potential`` é o retorno anualizado do período todo."""
    t_len = len(wealth) - 1
    ppy = periods_per_year
    r = wealth[1:] / wealth[:-1] - 1
    years = t_len / ppy
    h = horizon_periods or 0
    with np.errstate(invalid="ignore", divide="ignore"):
        if 0 < h < t_len:
            ann = np.power(np.maximum(wealth[h:] / wealth[:-h], 0.0), ppy / h) - 1
            potential = np.median(ann, axis=0)
            worst_h = ann.min(axis=0)
        else:
            potential = np.power(np.maximum(wealth[-1], 0.0), 1 / years) - 1
            worst_h = potential.copy()
    vol = r.std(axis=0, ddof=1) * math.sqrt(ppy) if t_len > 1 else np.full(r.shape[1], np.nan)
    peak = np.maximum.accumulate(wealth, axis=0)
    dd = wealth / peak - 1
    max_dd = -dd.min(axis=0)
    recovery = _longest_run(dd < -1e-12) * 12 / ppy
    if t_len >= ppy:
        worst = (wealth[ppy:] / wealth[:-ppy] - 1).min(axis=0)
    else:
        worst = np.full(r.shape[1], np.nan)
    if cash is not None and len(cash) == t_len and t_len > 1:
        ex = r - np.nan_to_num(cash)[:, None]
        sd = ex.std(axis=0, ddof=1)
        with np.errstate(invalid="ignore", divide="ignore"):
            sharpe = np.where(sd > 0, ex.mean(axis=0) / sd * math.sqrt(ppy), np.nan)
    else:
        sharpe = np.full(r.shape[1], np.nan)
    return {"potential": potential, "vol": vol, "max_dd": max_dd, "recovery": recovery,
            "worst_12m": worst, "worst_horizon": worst_h, "sharpe": sharpe}  # fmt: skip


def in_bands(m: dict[str, np.ndarray], bands: Bands, eps: float = 1e-9) -> np.ndarray:
    """Quem cumpre todos os limites de risco do perfil (sem tolerância). O retorno não é
    limite: é o que se maximiza."""
    ok = (m["vol"] >= bands.vol[0] - eps) & (m["vol"] <= bands.vol[1] + eps)
    ok &= m["max_dd"] <= bands.max_dd + eps
    if bands.recovery_months is not None:
        ok &= m["recovery"] <= bands.recovery_months + eps
    if bands.worst_12m is not None:
        ok &= ~(m["worst_12m"] < -bands.worst_12m - eps)
    return np.asarray(ok, dtype=bool)


def robust_ok(m: dict[str, np.ndarray], bands: Bands, eps: float = 1e-9) -> np.ndarray:
    """Para a robustez: a vizinha continua aceitável se respeita os limites de **risco**
    (volatilidade máx., pior queda, recuperação, pior 12 meses)."""
    ok = m["vol"] <= bands.vol[1] + eps
    ok &= m["max_dd"] <= bands.max_dd + eps
    if bands.recovery_months is not None:
        ok &= m["recovery"] <= bands.recovery_months + eps
    if bands.worst_12m is not None:
        ok &= ~(m["worst_12m"] < -bands.worst_12m - eps)
    return np.asarray(ok, dtype=bool)


def _box_distance(vol: np.ndarray, bands: Bands) -> np.ndarray:
    return np.asarray(np.maximum(0, np.maximum(bands.vol[0] - vol, vol - bands.vol[1])))


# ------------------------------------------------------------------ resultado


@dataclass
class OptimizeResult:
    candidates: pd.DataFrame  # uma linha por carteira: pesos (colunas = chaves), n_assets,
    # potential, vol, max_dd, recovery, worst_12m, sharpe, robust_score, rank_reason
    # (+ neighbors_ok: fração das vizinhas que respeitam os limites de risco e o potencial mínimo; adh_<anos>: % do tempo na
    # faixa de 80% do cone nas janelas daquele tamanho; in_bands: se cumpre as faixas)
    tested: int  # quantas carteiras avaliadas (transparência contra sobreajuste)
    survivors: int  # quantas passaram as faixas
    equal_weight: dict[str, float] = field(default_factory=dict)  # métricas do 1/N
    reference: dict[str, float] = field(default_factory=dict)  # métricas da carteira-modelo
    frontier: pd.DataFrame | None = None  # vol, potential, max_dd (amostra p/ o gráfico)
    notes: list[str] = field(default_factory=list)
    # acréscimos (opcionais) para a tela e o relatório
    keys: list[str] = field(default_factory=list)  # colunas de pesos de `candidates`
    comparison: pd.DataFrame | None = None  # linhas "1/N" e carteira-modelo (mesmas colunas)
    stage1: int = 0  # passaram no filtro barato
    cancelled: bool = False
    objective: str = "max_potential"
    period: tuple[pd.Timestamp, pd.Timestamp] | None = None
    premises: list[str] = field(default_factory=list)
    # aversão a riscos: tetos ativos (risco → fração; "concentracao" = peso máx. por ativo),
    # quantas carteiras cada um excluiu (uma pode violar vários), total excluído, os que
    # "seguraram" a melhor carteira (ela está no teto) e os ativos com exposição estimada
    exposure_caps: dict[str, float] = field(default_factory=dict)
    exposure_excluded: dict[str, int] = field(default_factory=dict)
    excluded_by_exposure: int = 0
    exposure_binding: list[str] = field(default_factory=list)
    exposure_estimated: list[str] = field(default_factory=list)


def _panel_parts(panel: object, keys: list[str] | None) -> tuple[pd.DataFrame, int, np.ndarray]:
    returns: pd.DataFrame = panel.returns  # type: ignore[attr-defined]
    cols = list(returns.columns) if keys is None else [c for c in keys if c in returns.columns]
    missing = [] if keys is None else [c for c in keys if c not in returns.columns]
    if missing:
        raise LookupError(f"ativos fora do painel: {', '.join(missing)}")
    if not cols:
        raise ValueError("nenhum ativo para otimizar")
    rets = returns[cols].dropna()
    if len(rets) < 3:
        raise ValueError("histórico comum curto demais para otimizar")
    ppy = int(getattr(panel, "periods_per_year", 12))
    cash_s = getattr(panel, "cash", None)
    cash = (
        pd.Series(cash_s).reindex(rets.index).to_numpy(dtype=float)
        if isinstance(cash_s, pd.Series) and len(cash_s)
        else np.full(len(rets), np.nan)
    )
    return rets, ppy, cash


def _metrics_row(
    w: np.ndarray, r: np.ndarray, every: int, ppy: int, cash: np.ndarray, hz: int = 0
) -> dict[str, float]:
    m = path_metrics(wealth_paths(r, w[None, :], every), ppy, cash, hz)
    return {k: float(v[0]) for k, v in m.items()}


def _neighbors(units: np.ndarray, k: int) -> np.ndarray:
    """Vizinhas: 5% (uma unidade) passa de um ativo da carteira para outro, sem passar de k."""
    held = np.flatnonzero(units)
    out = []
    for i in held:
        for j in range(len(units)):
            if j == i or (units[j] == 0 and len(held) >= k and units[i] > 1):
                continue
            nb = units.copy()
            nb[i] -= 1
            nb[j] += 1
            out.append(nb)
    return np.array(out, dtype=np.uint8).reshape(-1, len(units))


def optimize(
    panel: object,  # ReturnsPanel
    bands: Bands,
    *,
    objective: str = "max_potential",  # "max_potential" | "min_dd"
    top: int = 20,
    progress: Callable[[str], None] | None = None,
    stop: Callable[[], bool] | None = None,
    keys: list[str] | None = None,  # ativos do grid (padrão: todas as colunas do painel)
    k: int | None = None,  # padrão: bands.k
    rebalance_every: int = 12,  # períodos entre rebalanceamentos (1 = mensal no painel mensal)
    tolerance: float = 0.25,  # folga relativa do filtro barato
    windows: tuple[int, ...] = (5, 10, 20),
    reference_weights: dict[str, float] | None = None,  # padrão: REFERENCE_PORTFOLIOS do rótulo
    reference_name: str | None = None,
    seed: int = 0,
    extra_comparisons: list[tuple[str, dict[str, float]]] | None = None,  # ex.: pesos atuais
    exposures: pd.DataFrame | None = None,  # ativos × exposure.KEYS (padrão: tabela curada)
) -> OptimizeResult:
    """Busca exaustiva no grid de 5% (até k ativos): entre as carteiras que respeitam os limites
    de risco do perfil (volatilidade, pior queda, k, opcionais), as de maior retorno esperado no
    horizonte (ou as de menor queda, com ``objective="min_dd"``). As carteiras que passam dos
    tetos de exposição da aversão a riscos (``bands.aversion``) ficam de fora.

    ``exposures``: matriz ativos × riscos (``exposure.matrix`` com a base, para os fundos); sem
    ela, a tabela curada (fundos sem a base contam como expostos a tudo)."""
    if objective not in OBJECTIVES:
        raise ValueError(f"objetivo desconhecido: {objective}")
    say = progress or (lambda _t: None)
    halt = stop or (lambda: False)
    from polinvest.market.universe import NOT_INVESTABLE

    rets, ppy, cash = _panel_parts(panel, keys)
    dropped = [c for c in rets.columns if c in NOT_INVESTABLE]
    if dropped:  # referência de comparação (ex.: IPCA + 6%) não se compra
        rets = rets.drop(columns=dropped)
        if rets.empty or not len(rets.columns):
            raise ValueError("nenhum ativo negociável para otimizar")
    names = list(rets.columns)
    r = rets.to_numpy(dtype=float)
    n = len(names)
    kk = max(1, min(k if k is not None else bands.k, n))
    m_units = _units(STEP)
    total = grid_size(n, kk)
    if total > MAX_GRID:
        raise ValueError(
            f"{fmt_int(total)} carteiras (N={n}, k={kk}) é demais para a busca exaustiva; "
            "reduza k ou o universo"
        )
    notes: list[str] = []
    if dropped:
        notes.append(f"Fora da busca (referência, não negociável): {', '.join(dropped)}.")
    period = (rets.index[0], rets.index[-1])
    premises = [
        f"período {period[0]:%m/%Y}–{period[1]:%m/%Y} ({len(r)} meses comuns a todos os ativos)"
        if ppy == 12
        else f"período {period[0]:%d/%m/%Y}–{period[1]:%d/%m/%Y}",
        f"moeda {getattr(panel, 'currency', '?')}, "
        + ("retornos reais (descontada a inflação)" if getattr(panel, "real", False) else "retornos nominais"),
        "antes do IR, sem custos de transação",
        "rebalanceamento " + {1: "mensal", 3: "trimestral", 6: "semestral", 12: "anual"}.get(
            rebalance_every, f"a cada {rebalance_every} períodos") if rebalance_every > 0
        else "sem rebalanceamento",
        "pesos em múltiplos de 5%, aporte único no início",
    ]  # fmt: skip
    hz = max(1, int(bands.horizon_years)) * ppy
    if hz < len(r):
        premises.append(f"retorno esperado = mediana do retorno anualizado nas janelas de "
                        f"{bands.horizon_years} anos do histórico")  # fmt: skip
    else:
        hz = 0
        premises.append(f"histórico mais curto que o horizonte de {bands.horizon_years} anos: "
                        "retorno esperado = retorno anualizado do período todo")  # fmt: skip
    if getattr(panel, "currency", bands.currency) != bands.currency or bool(
        getattr(panel, "real", bands.real)
    ) != bool(bands.real):
        notes.append("Atenção: moeda/base do painel diferente da das faixas do perfil.")
    splices = getattr(panel, "splices", {}) or {}
    by_date: dict[str, list[str]] = {}
    for key in names:
        if key in splices:
            by_date.setdefault(f"{pd.Timestamp(splices[key]):%m/%Y}", []).append(key)
    for when, ks in by_date.items():
        notes.append(f"Histórico alongado pelo índice de referência (menos a taxa) até {when}: "
                     f"{', '.join(ks)}.")  # fmt: skip

    # ---------- aversão a riscos: matriz de exposições, tetos ("até") e pisos ("ao menos")
    lv = levels(bands)
    caps = {**expo.caps(lv), **expo.floors(lv)}  # risco → limite (o IPCA é piso)
    emat = _exposure_matrix(exposures, names)
    exp_keys = [kx for kx in caps if kx != expo.CONCENTRATION]
    sign = np.array([-1.0 if expo.is_floor(kx) else 1.0 for kx in exp_keys])
    e_cap = emat[exp_keys].to_numpy(float) * sign  # n × X; piso vira teto de −exposição
    cap_v = np.array([caps[kx] for kx in exp_keys]) * sign
    conc_units = (
        math.floor(caps[expo.CONCENTRATION] * m_units + 1e-9)
        if expo.CONCENTRATION in caps
        else m_units
    )
    conc_cols = np.array([nm not in expo.CONCENTRATION_EXEMPT for nm in names], bool)
    groups = expo.manager_groups(names, dict(emat.attrs.get("manager", {})))
    g_mat = np.zeros((n, len(groups)))
    for j, ix in enumerate(groups.values()):
        g_mat[ix, j] = 1.0
    excluded = dict.fromkeys(caps, 0)
    n_excluded = 0
    estimated = [kx for kx in emat.attrs.get("estimated", []) if kx in names]
    labels = dict(getattr(panel, "labels", {}) or {})
    if caps:
        premises.append("aversão a riscos: " + "; ".join(
            f"{expo.label_lower(kx)} {expo.fmt_limit(kx, v)}" for kx, v in caps.items()
        ))  # fmt: skip
        if estimated:
            notes.append("Exposição estimada (sem carteira medida, pela classe/regressão ou sem "
                         f"dado — conta como exposta): "
                         f"{_names_text(estimated, labels)}.")  # fmt: skip
        if caps.get(expo.CONCENTRATION, 1.0) * kk < 1 - 1e-9 and conc_cols.all():
            notes.append(f"Concentração ≤ {fmt.num(caps[expo.CONCENTRATION] * 100, 0)}% com até "
                         f"{kk} ativos não fecha 100%: nenhuma carteira é possível.")  # fmt: skip

    def exposure_ok(units: np.ndarray, w: np.ndarray, count: bool) -> np.ndarray:
        nonlocal n_excluded
        ok = np.ones(len(units), bool)
        if len(exp_keys):
            viol = (w @ e_cap) > cap_v + 1e-9
            ok &= ~viol.any(axis=1)
            if count:
                for j, kx in enumerate(exp_keys):
                    excluded[kx] += int(viol[:, j].sum())
        if conc_units < m_units:
            over = units[:, conc_cols].max(axis=1, initial=0) > conc_units
            if len(groups):  # fundos da mesma gestora somados
                over |= (units.astype(np.float64) @ g_mat).max(axis=1) > conc_units + 1e-9
            ok &= ~over
            if count:
                excluded[expo.CONCENTRATION] += int(over.sum())
        if count:
            n_excluded += int((~ok).sum())
        return ok

    # ---------- estágio 1: filtro barato por μ e Σ
    mu = r.mean(axis=0)
    sigma = np.cov(r, rowvar=False).reshape(n, n)
    vlo = bands.vol[0] * (1 - tolerance) - 0.01
    vhi = bands.vol[1] * (1 + tolerance) + 0.01
    best_u = np.zeros((0, n), np.uint8)
    best_s = np.zeros(0)
    rng = np.random.default_rng(seed)
    frac = min(1.0, FRONTIER_SAMPLE / max(total, 1))
    sample_u: list[np.ndarray] = []
    near_u = np.zeros((0, n), np.uint8)
    near_d = np.zeros(0)
    tested = 0
    for units in iter_grid(n, kk):
        if halt():
            return _cancelled(names, tested, notes, objective, period, premises)
        n_block = len(units)
        w = units.astype(np.float64) / m_units
        if caps:
            allowed = exposure_ok(units, w, True)
            units, w = units[allowed], w[allowed]
        mean_p = w @ mu
        var_p = np.einsum("ij,ij->i", w @ sigma, w)
        vol_e = np.sqrt(np.maximum(var_p, 0) * ppy)
        pot_e = np.expm1(ppy * (np.log1p(mean_p) - var_p / 2))
        keep = (vol_e >= vlo) & (vol_e <= vhi)
        # só as melhores pela estimativa seguem (o retorno não tem mais faixa que corte)
        score = (pot_e if objective == "max_potential" else -vol_e)[keep]
        best_u = np.vstack([best_u, units[keep]])
        best_s = np.concatenate([best_s, score])
        if len(best_s) > STAGE1_KEEP:
            top_i = np.argpartition(-best_s, STAGE1_KEEP)[:STAGE1_KEEP]
            best_u, best_s = best_u[top_i], best_s[top_i]
        sample_u.append(units[rng.random(len(units)) < frac])
        dist = _box_distance(vol_e, bands)
        idx = np.argpartition(dist, 2000)[:2000] if len(dist) > 2000 else np.arange(len(dist))
        near_u = np.vstack([near_u, units[idx]])
        near_d = np.concatenate([near_d, dist[idx]])
        if len(near_d) > 2000:
            keep_n = np.argpartition(near_d, 2000)[:2000]
            near_u, near_d = near_u[keep_n], near_d[keep_n]
        tested += n_block
        say(f"Estágio 1 (filtro rápido): {fmt_int(tested)} de {fmt_int(total)} carteiras")
    stage1_u = best_u
    stage1 = len(stage1_u)

    # ---------- estágio 2: trajetórias dos sobreviventes
    def evaluate(units: np.ndarray, label: str) -> dict[str, np.ndarray]:
        parts: list[dict[str, np.ndarray]] = []
        for s in range(0, len(units), PATH_BLOCK):
            if halt():
                raise Cancelled
            w = units[s : s + PATH_BLOCK].astype(np.float64) / m_units
            parts.append(path_metrics(wealth_paths(r, w, rebalance_every), ppy, cash, hz))
            if label:
                say(f"Estágio 2 ({label}): {fmt_int(min(s + PATH_BLOCK, len(units)))} de "
                    f"{fmt_int(len(units))}")  # fmt: skip
        if not parts:
            return {key: np.zeros(0) for key in METRICS}
        return {key: np.concatenate([p[key] for p in parts]) for key in METRICS}

    try:
        met = evaluate(stage1_u, "trajetórias")
        ok = in_bands(met, bands) if len(stage1_u) else np.zeros(0, bool)
        survivors = int(ok.sum())
        pool_u = stage1_u[ok]
        pool_m = {key: v[ok] for key, v in met.items()}
        fallback = survivors == 0
        if caps and n_excluded >= tested:
            notes.append(
                "Nenhuma carteira do universo respeitou a aversão a riscos do perfil (exposições "
                "e concentração): " + _excluded_text(excluded, tested) + ". Afrouxe esses níveis "
                "no Perfil ou mude o universo."
            )
        elif fallback:
            notes.append(
                "Nenhuma carteira do universo respeitou todos os limites no período; abaixo, as mais "
                "próximas deles (volatilidade e pior queda). Afrouxe os limites ou mude o universo."
            )
            pool_u = np.unique(np.vstack([near_u, stage1_u[:5000]]), axis=0)
            pool_m = evaluate(pool_u, "")
        # amostra para o gráfico (com métricas exatas)
        samp_u = np.vstack(sample_u) if sample_u else np.zeros((0, n), np.uint8)
        if survivors > 1500:
            pick = np.sort(rng.choice(survivors, 1500, replace=False))
            samp_u = np.vstack([samp_u, pool_u[pick]])
        elif not fallback:
            samp_u = np.vstack([samp_u, pool_u])
        samp_m = evaluate(samp_u, "")

        # ---------- pré-finalistas e robustez de vizinhança
        say("Robustez de vizinhança (±5% em um par de ativos)…")
        if fallback:
            raw = -_box_distance(pool_m["vol"], bands) - np.maximum(
                0.0, pool_m["max_dd"] - bands.max_dd
            )
        elif objective == "min_dd":
            raw = -pool_m["max_dd"]
        else:
            raw = pool_m["potential"]
        n_pre = min(len(pool_u), max(10 * top, 150))
        pre = np.argsort(-raw, kind="stable")[:n_pre]
        pre_u = pool_u[pre]
        nbs = [_neighbors(u, kk) for u in pre_u]
        nb_all = np.vstack(nbs) if nbs and sum(len(x) for x in nbs) else np.zeros((0, n), np.uint8)
        nb_m = evaluate(nb_all, "")
        nb_ok = robust_ok(nb_m, bands) if len(nb_all) else np.zeros(0, bool)
        if caps and len(nb_all):  # a vizinha que passa de um teto de exposição não é aceitável
            nb_ok &= exposure_ok(nb_all, nb_all.astype(np.float64) / m_units, False)
        rows = []
        pos = 0
        for i, idx in enumerate(pre):
            cnt = len(nbs[i])
            sl = slice(pos, pos + cnt)
            pos += cnt
            own = {key: float(pool_m[key][idx]) for key in METRICS}
            avg = {key: float(np.nanmean(np.r_[own[key], nb_m[key][sl]])) for key in METRICS}
            row: dict[str, object] = {
                nm: float(pre_u[i][j]) / m_units for j, nm in enumerate(names)
            }
            row.update(own)
            row["n_assets"] = int(np.count_nonzero(pre_u[i]))
            row["neighbors_ok"] = float(nb_ok[sl].mean()) if cnt else np.nan
            row["n_neighbors"] = cnt
            row["avg_potential"] = avg["potential"]
            row["avg_max_dd"] = avg["max_dd"]
            row["in_bands"] = not fallback
            if fallback:
                row["robust_score"] = float(raw[idx])
            elif objective == "min_dd":
                row["robust_score"] = -avg["max_dd"]
            else:
                row["robust_score"] = avg["potential"]
            rows.append(row)
        cand = pd.DataFrame(rows)

        # ---------- estágio 3: aderência por janelas
        adh_cols = [f"adh_{y}" for y in windows]
        if not cand.empty:
            cand["_score"] = cand["robust_score"].round(3)
            cand = cand.sort_values(["_score", "n_assets", "robust_score"],
                                    ascending=[False, True, False], kind="stable")  # fmt: skip
            cand = cand.drop(columns="_score").head(top).reset_index(drop=True)
            cand = _with_adherence(cand, names, panel, bands, windows, rebalance_every, rets, say)
            cand["rank_reason"] = [_reason(row, objective, fallback) for _, row in cand.iterrows()]
        else:
            cand = pd.DataFrame(columns=[*names, "n_assets", *METRICS, "robust_score", "rank_reason",
                                         "neighbors_ok", *adh_cols])  # fmt: skip
    except Cancelled:
        return _cancelled(names, tested, notes, objective, period, premises)
    cand = _with_exposures(cand, names, emat)
    if len(cand) and "exp_duration_br" in cand.columns:
        best_d = float(cand.iloc[0]["exp_duration_br"])
        premises.append(
            f"duration Brasil da melhor carteira: {expo.fmt_value('duration_br', best_d)}"
        )
    binding: list[str] = []
    if caps and len(cand) and not fallback:
        top_row = cand.iloc[0]
        for kx, v in caps.items():
            col = f"exp_{kx}"
            if col not in cand.columns:
                continue
            got = float(top_row[col])
            tol = 0.25 if kx == "duration_br" else STEP / 2  # meio passo do grid
            if (got <= v + tol + 1e-9) if expo.is_floor(kx) else (got >= v - tol - 1e-9):
                binding.append(kx)
        if binding:
            notes.append("Limitaram a melhor carteira (ela está no limite): " + ", ".join(
                f"{expo.label_lower(kx)} {expo.fmt_limit(kx, caps[kx])}" for kx in binding
            ) + ".")  # fmt: skip
    if caps and 0 < n_excluded < tested:
        notes.append("Aversão a riscos excluiu " + _excluded_text(excluded, tested) + ".")

    # ---------- comparações obrigatórias: 1/N e carteira-modelo
    say("Comparando com 1/N e com a carteira-modelo…")
    comp_rows = []
    ew = np.full(n, 1.0 / n)
    eq = _metrics_row(ew, r, rebalance_every, ppy, cash, hz)
    eq_row: dict[str, object] = {nm: 1.0 / n for nm in names}
    eq_row.update(eq, n_assets=n, rank_reason=f"1/N: pesos iguais nos {n} ativos", kind="1/N",
                  name="1/N (pesos iguais)")  # fmt: skip
    eq_row["in_bands"] = bool(in_bands({k2: np.array([v]) for k2, v in eq.items()}, bands)[0])
    comp_rows.append(eq_row)
    ref_metrics: dict[str, float] = {}
    ref_w, ref_name = _reference(bands, reference_weights, reference_name)
    comp_cols = list(names)
    comp_rets = rets
    if ref_w:
        all_ret: pd.DataFrame = panel.returns.reindex(rets.index)  # type: ignore[attr-defined]
        resolved = _resolve(ref_w, list(all_ret.columns))
        if resolved is None:
            miss = [kx for kx in ref_w if kx not in all_ret.columns]
            notes.append(f"Carteira-modelo {ref_name}: sem {', '.join(miss)} no painel; "
                         "comparação omitida (inclua esses ativos no universo).")  # fmt: skip
        elif all_ret[list(resolved)].isna().any().any():
            notes.append(f"Carteira-modelo {ref_name}: sem dados em todo o período; comparação "
                         "omitida.")  # fmt: skip
        else:
            comp_cols += [kx for kx in resolved if kx not in comp_cols]
            comp_rets = all_ret[comp_cols]
            wv = np.array([resolved.get(nm, 0.0) for nm in comp_cols])
            wv = wv / wv.sum()
            ref_metrics = _metrics_row(
                wv, comp_rets.to_numpy(float), rebalance_every, ppy, cash, hz
            )
            ref_row: dict[str, object] = {nm: float(wv[j]) for j, nm in enumerate(comp_cols)}
            ref_row.update(ref_metrics, n_assets=int(np.count_nonzero(wv)), kind="modelo",
                           rank_reason=f"carteira-modelo do perfil {ref_name}",
                           name=f"Modelo {ref_name}")  # fmt: skip
            ref_row["in_bands"] = bool(
                in_bands({k2: np.array([v]) for k2, v in ref_metrics.items()}, bands)[0]
            )
            comp_rows.append(ref_row)
    for cname, cw in extra_comparisons or []:  # ex.: "Atual: <carteira>" (realocação)
        miss = [kx for kx, v in cw.items() if v > 0 and kx not in comp_cols]
        wv = np.array([max(float(cw.get(nm, 0.0)), 0.0) for nm in comp_cols])
        if miss or wv.sum() <= 0:
            notes.append(f"{cname}: fora da comparação (sem {', '.join(miss) or 'pesos'}).")
            continue
        wv = wv / wv.sum()
        em = _metrics_row(wv, comp_rets.to_numpy(float), rebalance_every, ppy, cash, hz)
        ex_row: dict[str, object] = {nm: float(wv[j]) for j, nm in enumerate(comp_cols)}
        ex_row.update(em, n_assets=int(np.count_nonzero(wv)), kind="atual", name=cname,
                      rank_reason=f"comparação: {cname}")  # fmt: skip
        ex_row["in_bands"] = bool(in_bands({k2: np.array([v]) for k2, v in em.items()}, bands)[0])
        comp_rows.append(ex_row)
    comparison = pd.DataFrame(comp_rows)
    comparison[comp_cols] = comparison.reindex(columns=comp_cols).fillna(0.0)
    missing = [kx for kx in comp_cols if kx not in emat.index]
    cmat = pd.concat([emat, expo.matrix(missing)]) if missing else emat
    cmat.attrs["manager"] = dict(emat.attrs.get("manager", {}))
    comparison = _with_exposures(comparison, comp_cols, cmat)
    try:
        comparison = _with_adherence(comparison, comp_cols, panel, bands, windows, rebalance_every,
                                     comp_rets, lambda _t: None)  # fmt: skip
    except Exception as exc:  # o cone vem do módulo do perfil: não derruba a otimização
        notes.append(f"Aderência das comparações indisponível: {exc}")
    eq_d = {kx: float(v) for kx, v in comparison.iloc[0].items()
            if kx in METRICS or str(kx).startswith("adh_")}  # fmt: skip
    model = comparison[comparison["kind"] == "modelo"]
    if len(model):
        ref_metrics = {kx: float(v) for kx, v in model.iloc[0].items()
                       if kx in METRICS or str(kx).startswith("adh_")}  # fmt: skip

    # ---------- amostra para o gráfico + fronteira
    frontier = pd.DataFrame({
        "vol": samp_m["vol"], "potential": samp_m["potential"], "max_dd": samp_m["max_dd"],
        "n_assets": np.count_nonzero(samp_u, axis=1) if len(samp_u) else np.zeros(0, int),
    })  # fmt: skip
    frontier["in_band"] = in_bands(samp_m, bands) if len(samp_u) else np.zeros(0, bool)
    frontier["pareto"] = _pareto(frontier["vol"].to_numpy(), frontier["potential"].to_numpy())
    notes.append(
        f"Foram testadas {fmt_int(tested)} carteiras; {fmt_int(stage1)} passaram no filtro rápido "
        f"e {fmt_int(survivors)} respeitaram todos os limites. Escolher a melhor entre muitas no mesmo "
        "histórico favorece quem teve sorte no passado (sobreajuste): compare com 1/N e com a "
        "carteira-modelo, e prefira as de boa robustez e aderência."
    )
    say("Pronto.")
    return OptimizeResult(
        candidates=cand, tested=tested, survivors=survivors, equal_weight=eq_d,
        reference=ref_metrics, frontier=frontier, notes=notes, keys=names, comparison=comparison,
        stage1=stage1, objective=objective, period=period, premises=premises,
        exposure_caps=caps, exposure_excluded={kx: v for kx, v in excluded.items() if v},
        excluded_by_exposure=n_excluded, exposure_binding=binding,
        exposure_estimated=estimated,
    )  # fmt: skip


def _exposure_matrix(given: pd.DataFrame | None, names: list[str]) -> pd.DataFrame:
    """Matriz ativos × riscos na ordem de ``names`` (completa com a tabela curada)."""
    if given is None:
        return expo.matrix(names)
    missing = [kx for kx in names if kx not in given.index]
    est = list(given.attrs.get("estimated", []))
    managers = dict(given.attrs.get("manager", {}))
    out = given.reindex(columns=expo.KEYS).fillna(0.0)
    if missing:
        more = expo.matrix(missing)
        est += list(more.attrs.get("estimated", []))
        managers.update(more.attrs.get("manager", {}))
        out = pd.concat([out, more])
    out = out.loc[names]
    out.attrs["estimated"] = est
    out.attrs["manager"] = managers
    return out


def _with_exposures(df: pd.DataFrame, cols: list[str], emat: pd.DataFrame) -> pd.DataFrame:
    """Colunas exp_<risco> (pesos × vetores; duration em anos) e exp_concentracao (maior peso de
    um ativo ou de uma gestora, fora o caixa)."""
    df = df.copy()
    if df.empty:
        for kx in expo.ALL_KEYS:
            df[f"exp_{kx}"] = pd.Series(dtype=float)
        return df
    w = df.reindex(columns=cols).fillna(0.0).to_numpy(float)
    ex = w @ emat.reindex(cols).fillna(0.0)[expo.KEYS].to_numpy(float)
    for j, kx in enumerate(expo.KEYS):
        df[f"exp_{kx}"] = ex[:, j]
    managers = dict(emat.attrs.get("manager", {}))
    df[f"exp_{expo.CONCENTRATION}"] = [
        expo.concentration(dict(zip(cols, row, strict=True)), managers) for row in w
    ]
    return df


def _short(key: str, labels: dict[str, str]) -> str:
    """Nome curto do ativo para as notas (fundos: o rótulo do painel, sem o CNPJ)."""
    text = labels.get(key, key)
    return text if len(text) <= 28 else text[:27] + "…"


def _names_text(keys: list[str], labels: dict[str, str], most: int = 3) -> str:
    """Até ``most`` nomes curtos e "e mais N" (a lista inteira fica no Sobre de cada carteira)."""
    names = ", ".join(_short(kx, labels) for kx in keys[:most])
    return names + (f" e mais {len(keys) - most}" if len(keys) > most else "")


def _excluded_text(excluded: dict[str, int], tested: int) -> str:
    parts = [f"{expo.label_lower(kx)}: {fmt_int(v)}" for kx, v in excluded.items() if v]
    return f"de {fmt_int(tested)} carteiras, por limite ({'; '.join(parts) or 'nenhuma'})"


def _cancelled(
    names: list[str],
    tested: int,
    notes: list[str],
    objective: str,
    period: tuple[pd.Timestamp, pd.Timestamp],
    premises: list[str],
) -> OptimizeResult:
    return OptimizeResult(
        candidates=pd.DataFrame(columns=[*names, "n_assets", *METRICS, "robust_score", "rank_reason"]),
        tested=tested, survivors=0, notes=[*notes, "Otimização interrompida pelo usuário."],
        keys=names, cancelled=True, objective=objective, period=period, premises=premises,
    )  # fmt: skip


def _reference(
    bands: Bands, weights: dict[str, float] | None, name: str | None
) -> tuple[dict[str, float], str]:
    if weights:
        return dict(weights), name or "de referência"
    try:
        from polinvest.market import profile

        label = profile.nearest_label(bands)
        refs = profile.REFERENCE_PORTFOLIOS
        if label in refs:
            return dict(refs[label]), label
        for lb in profile.LABELS:  # "entre Moderado e Arrojado" → o primeiro citado
            if lb in label and lb in refs:
                return dict(refs[lb]), lb
    except NotImplementedError:
        pass
    return {}, ""


def _resolve(weights: dict[str, float], columns: list[str]) -> dict[str, float] | None:
    """Chaves da carteira-modelo no painel (com equivalentes índice ↔ ETF do módulo do perfil)."""
    from polinvest.market import profile

    fn = getattr(profile, "resolve_weights", None)
    if fn is not None:
        out = fn(weights, columns)
        return None if out is None else dict(out)
    return dict(weights) if all(kx in columns for kx in weights) else None


def _pareto(vol: np.ndarray, pot: np.ndarray) -> np.ndarray:
    """Fronteira: ninguém com volatilidade menor ou igual tem potencial maior."""
    out = np.zeros(len(vol), bool)
    if not len(vol):
        return out
    order = np.lexsort((-pot, vol))
    best = -np.inf
    for i in order:
        if np.isfinite(pot[i]) and pot[i] > best:
            out[i] = True
            best = pot[i]
    return out


def _reason(row: pd.Series, objective: str, fallback: bool) -> str:
    if fallback:
        return "fora dos limites: entre as mais próximas deles"
    nb = row.get("neighbors_ok", np.nan)
    tail = (
        f"; {fmt.num(nb * 100, 0)}% das vizinhas também respeitam os limites"
        if pd.notna(nb)
        else ""
    )
    if objective == "min_dd":
        return f"queda média da vizinhança {fmt.num(row['avg_max_dd'] * 100, 1)}%" + tail
    return (
        f"retorno esperado médio da vizinhança {fmt.num(row['avg_potential'] * 100, 1)}% a.a."
        + tail
    )


def _with_adherence(
    cand: pd.DataFrame,
    names: list[str],
    panel: object,
    bands: Bands,
    windows: tuple[int, ...],
    every: int,
    rets: pd.DataFrame,
    say: Callable[[str], None],
) -> pd.DataFrame:
    cand = cand.copy()
    for y in windows:
        cand[f"adh_{y}"] = np.nan
    sub = _SubPanel(rets, panel)
    for i in range(len(cand)):
        say(f"Estágio 3 (aderência por janelas): carteira {i + 1} de {len(cand)}")
        row = cand.iloc[i]
        w = {nm: float(row[nm]) for nm in names if float(row[nm]) > 0}
        own = bands
        if pd.notna(row.get("potential")) and pd.notna(row.get("vol")):
            # cone da própria carteira (retorno esperado e volatilidade dela), não do perfil
            p, v = float(row["potential"]), float(row["vol"])
            own = replace(bands, potential=(p, p), vol=(v, v))
        tab = adherence(sub, w, own, windows=windows, rebalance_every=every)
        for y in windows:
            cand.loc[cand.index[i], f"adh_{y}"] = tab.loc[y, "pct_time_in_band"]
    return cand


@dataclass
class _SubPanel:
    returns: pd.DataFrame
    panel: object

    @property
    def periods_per_year(self) -> int:
        return int(getattr(self.panel, "periods_per_year", 12))


def fmt_int(v: int) -> str:
    return f"{v:,}".replace(",", ".")


# ------------------------------------------------------------------ aderência por janelas


def _window_wealth(r: np.ndarray, w: np.ndarray, length: int, every: int) -> np.ndarray:
    """Patrimônio relativo (S × length+1) de cada janela de `length` períodos, uma por início,
    rebalanceando a cada `every` períodos contados do início da janela."""
    starts = len(r) - length + 1
    x = np.lib.stride_tricks.sliding_window_view(r, (length, r.shape[1]))[:, 0]  # S × L × N
    out = np.empty((starts, length + 1))
    out[:, 0] = 1.0
    every = length if every <= 0 else every
    level = np.ones(starts)
    for s in range(0, length, every):
        g = np.cumprod(1 + x[:, s : s + every, :], axis=1) @ w  # S × seg
        out[:, s + 1 : s + 1 + g.shape[1]] = g * level[:, None]
        level = out[:, s + g.shape[1]]
    return out


def _cone_on(bands: Bands, years: int, ppy: int, length: int) -> tuple[np.ndarray, np.ndarray]:
    from polinvest.market import profile

    c = profile.cone(bands, years=years, v0=100.0, periods_per_year=ppy)
    t = np.arange(length + 1) / ppy
    lo = np.interp(t, c["t"].to_numpy(float), c["in_lo"].to_numpy(float))
    hi = np.interp(t, c["t"].to_numpy(float), c["in_hi"].to_numpy(float))
    return lo, hi


def window_paths(
    panel: object, weights: dict[str, float], years: int, *, rebalance_every: int = 12
) -> pd.DataFrame:
    """Trajetórias (×100 no início) da carteira em todas as janelas de `years` anos: índice = t
    em anos; colunas = data do início (fim do período anterior ao 1º retorno)."""
    returns: pd.DataFrame = panel.returns  # type: ignore[attr-defined]
    ppy = int(getattr(panel, "periods_per_year", 12))
    keys = [kx for kx, v in weights.items() if v > 0]
    rets = returns[keys].dropna()
    length = years * ppy
    if len(rets) < length:
        return pd.DataFrame(index=np.arange(length + 1) / ppy)
    w = np.array([weights[kx] for kx in keys], dtype=float)
    w = w / w.sum()
    paths = _window_wealth(rets.to_numpy(float), w, length, rebalance_every) * 100
    starts = rets.index[: len(paths)]
    return pd.DataFrame(paths.T, index=np.arange(length + 1) / ppy, columns=starts)


def adherence(
    panel: object,
    weights: dict[str, float],
    bands: Bands,
    *,
    windows: tuple[int, ...] = (5, 10, 20, 30),
    rebalance_every: int = 12,
) -> pd.DataFrame:
    """Uma linha por janela: pct_time_in_band, pct_end_in_band, pct_dd_ok, pct_below, pct_above,
    worst_pa, median_pa, best_pa, n_windows, n_independent; "dados insuficientes" vira NaN + nota.

    pct_below/pct_above são frações do tempo **fora** da faixa (somam 1; NaN se nunca saiu),
    como em ``profile.fit_paths``. Coluna extra ``note``; notas também em ``attrs["notes"]``."""
    returns: pd.DataFrame = panel.returns  # type: ignore[attr-defined]
    ppy = int(getattr(panel, "periods_per_year", 12))
    keys = [kx for kx, v in weights.items() if v > 0]
    rets = returns[keys].dropna()
    r = rets.to_numpy(float)
    w = np.array([weights[kx] for kx in keys], dtype=float)
    w = w / w.sum()
    cols = ["pct_time_in_band", "pct_end_in_band", "pct_dd_ok", "pct_below", "pct_above",
            "worst_pa", "median_pa", "best_pa", "n_windows", "n_independent", "note"]  # fmt: skip
    rows = []
    have_years = len(r) / ppy
    for y in windows:
        length = y * ppy
        if len(r) < length or length < 1:
            row: dict[str, object] = {c: np.nan for c in cols}
            row.update(n_windows=0, n_independent=round(len(r) / max(length, 1), 2),
                       note=f"dados insuficientes: {fmt.num(have_years, 1)} anos de histórico comum, "
                       f"a janela pede {y}")  # fmt: skip
            rows.append(row)
            continue
        paths = _window_wealth(r, w, length, rebalance_every) * 100  # S × L+1
        lo, hi = _cone_on(bands, y, ppy, length)
        body = paths[:, 1:]
        below = body < lo[1:]
        above = body > hi[1:]
        inside = ~(below | above)
        end_in = inside[:, -1]
        n_out = int((~inside).sum())  # % abaixo/acima: onde esteve quando saiu da faixa
        peak = np.maximum.accumulate(paths, axis=1)
        dd = -(paths / peak - 1).min(axis=1)
        pa = np.power(paths[:, -1] / 100, 1 / y) - 1
        rows.append({
            "pct_time_in_band": float(inside.mean()), "pct_end_in_band": float(end_in.mean()),
            "pct_dd_ok": float((dd <= bands.max_dd + 1e-9).mean()),
            "pct_below": float(below.sum() / n_out) if n_out else np.nan,
            "pct_above": float(above.sum() / n_out) if n_out else np.nan,
            "worst_pa": float(pa.min()), "median_pa": float(np.median(pa)), "best_pa": float(pa.max()),
            "n_windows": len(paths), "n_independent": round(len(r) / length, 2),
            "note": "" if len(r) / length >= 2 else
            "poucas janelas independentes: evidência fraca",
        })  # fmt: skip
    out = pd.DataFrame(rows, index=pd.Index(list(windows), name="years"), columns=cols)
    out.attrs["notes"] = [
        f"{y} anos: {nt}" for y, nt in zip(windows, out["note"], strict=True) if nt
    ]
    return out
