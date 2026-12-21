"""Perfil por métricas (F3): rótulo tradicional ↔ faixas (sliders), simplicidade e faixa esperada.

CONTRATO DO MVP (docs/06-mvp.md, docs/05-perfil-e-otimizacao.md §1 e §3). Implementação: agente
"profile".

Ideias principais (todas visíveis ao usuário na tela de Perfil):

- Cada rótulo (Ultraconservador … Agressivo) tem faixas padrão de volatilidade e de pior queda
  (tabela do docs/05 §1.2) e uma **carteira-modelo** simples e transparente
  (``REFERENCE_PORTFOLIOS``), usada como âncora e para calibrar o potencial de ganho.
- O **potencial** não é fixado à mão: vem do histórico das carteiras-modelo (faixa p25–p75 do
  retorno anualizado nas janelas móveis de 5 anos). Sem calibração, valores conservadores
  documentados em ``DEFAULT_POTENTIAL``.
- O **cone** (faixa esperada) é um modelo log-normal de fórmula fechada (docs/05 §3.1); ele é
  barato o bastante para ser redesenhado a cada movimento de slider.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, replace
from typing import Any

import numpy as np
import pandas as pd

LABELS = ["Ultraconservador", "Conservador", "Moderado", "Arrojado", "Agressivo"]


@dataclass(frozen=True)
class Bands:
    vol: tuple[float, float]  # volatilidade anual (0,05 = 5%)
    max_dd: float  # limite da pior queda (0,15 = 15%)
    potential: tuple[float, float]  # retorno anual esperado (real se `real`, senão nominal)
    k: int = 4  # simplicidade: nº máximo de ativos
    recovery_months: int | None = None
    worst_12m: float | None = None  # pior perda em 12 meses (0,10 = −10%)
    fx: tuple[float, float] | None = None  # exposição fora da moeda base
    currency: str = "BRL"
    real: bool = True
    horizon_years: int = 10


# carteiras-modelo transparentes por rótulo (chaves do universo) — âncora e calibração.
# Só ativos com dado local sem o Yahoo e histórico longo (desde 2003): CDI (caixa), IMA-B 5
# (Tesouro IPCA+ curto), IMA-B (Tesouro IPCA+ todos os prazos) e BOVA11 (alongado com o
# Ibovespa). Ações: 0% → 10% → 25% → 45% → 70%.
REFERENCE_PORTFOLIOS: dict[str, dict[str, float]] = {
    "Ultraconservador": {"CDI": 1.0},
    "Conservador": {"CDI": 0.60, "IMAB5": 0.30, "BOVA11": 0.10},
    "Moderado": {"CDI": 0.35, "IMAB5": 0.25, "IMAB": 0.15, "BOVA11": 0.25},
    "Arrojado": {"CDI": 0.15, "IMAB5": 0.15, "IMAB": 0.25, "BOVA11": 0.45},
    "Agressivo": {"IMAB": 0.30, "BOVA11": 0.70},
}

# chaves equivalentes (índice ↔ ETF que o replica), tentadas quando a chave não está no painel
ALTERNATES: dict[str, tuple[str, ...]] = {
    "IBOV": ("BOVA11",),
    "BOVA11": ("IBOV",),
    "IMAB5": ("IMAB11", "B5P211"),
    "IMAB": ("IMAB11",),
    "IMAB11": ("IMAB",),
    "B5P211": ("IMAB5",),
    "IRFM": ("IRFM11",),
    "IRFM11": ("IRFM",),
    "CDI": ("SELIC",),
}

# docs/05 §1.2 — faixas ilustrativas de volatilidade (a.a.) e pior queda por rótulo
DEFAULT_VOL: dict[str, tuple[float, float]] = {
    "Ultraconservador": (0.00, 0.03),
    "Conservador": (0.02, 0.06),
    "Moderado": (0.05, 0.10),
    "Arrojado": (0.09, 0.16),
    "Agressivo": (0.14, 0.25),
}
DEFAULT_DD: dict[str, float] = {
    "Ultraconservador": 0.03,
    "Conservador": 0.08,
    "Moderado": 0.15,
    "Arrojado": 0.30,
    "Agressivo": 0.50,
}
DEFAULT_K: dict[str, int] = {
    "Ultraconservador": 2,
    "Conservador": 3,
    "Moderado": 4,
    "Arrojado": 4,
    "Agressivo": 5,
}

# Potencial (retorno REAL a.a.) quando não há calibração com a base: valores conservadores,
# crescentes com o risco, abaixo do que o CDI real entregou no Brasil desde 2000 (~4–6% a.a.)
# para não prometer demais. Em dólar, o caixa real foi perto de zero.
DEFAULT_POTENTIAL: dict[str, dict[str, tuple[float, float]]] = {
    "BRL": {
        "Ultraconservador": (0.020, 0.045),
        "Conservador": (0.025, 0.055),
        "Moderado": (0.030, 0.065),
        "Arrojado": (0.035, 0.080),
        "Agressivo": (0.040, 0.095),
    },
    "USD": {
        "Ultraconservador": (0.000, 0.010),
        "Conservador": (0.005, 0.025),
        "Moderado": (0.015, 0.040),
        "Arrojado": (0.025, 0.055),
        "Agressivo": (0.030, 0.070),
    },
}
# inflação anual suposta para passar o potencial padrão de real para nominal (premissa explícita)
ASSUMED_INFLATION: dict[str, float] = {"BRL": 0.045, "USD": 0.025}
# caixa real suposto (regra prática de coerência sem fronteira)
ASSUMED_REAL_CASH: dict[str, float] = {"BRL": 0.045, "USD": 0.005}

Z_INNER = 1.2816  # ≈ 80% central de uma normal
Z_OUTER = 1.9600  # ≈ 95%
CALIBRATION_YEARS = 5


# ---------------------------------------------------------------------------------------------
# rótulos ↔ faixas


def default_bands(
    label: str,
    calibration: dict[str, tuple[float, float]] | None = None,
    *,
    currency: str = "BRL",
    real: bool = True,
    horizon_years: int = 10,
) -> Bands:
    """Faixas padrão do rótulo. O potencial vem de ``calibration`` (mesma moeda e base
    nominal/real do painel calibrado) ou, sem ela, de ``DEFAULT_POTENTIAL`` (real; somada a
    inflação suposta em ``ASSUMED_INFLATION`` quando ``real`` é False)."""
    if label not in LABELS:
        raise ValueError(f"rótulo desconhecido: {label!r} (use um de {', '.join(LABELS)})")
    if calibration and label in calibration:
        lo, hi = calibration[label]
        potential = (float(min(lo, hi)), float(max(lo, hi)))
    else:
        table = DEFAULT_POTENTIAL.get(currency, DEFAULT_POTENTIAL["BRL"])
        lo, hi = table[label]
        if not real:
            infl = ASSUMED_INFLATION.get(currency, 0.03)
            lo, hi = (1 + lo) * (1 + infl) - 1, (1 + hi) * (1 + infl) - 1
        potential = (round(lo, 4), round(hi, 4))
    return Bands(
        vol=DEFAULT_VOL[label],
        max_dd=DEFAULT_DD[label],
        potential=potential,
        k=DEFAULT_K[label],
        currency=currency,
        real=real,
        horizon_years=horizon_years,
    )


def label_position(bands: Bands) -> float:
    """Posição contínua na escala de rótulos (0 = Ultraconservador … 4 = Agressivo), pela
    média da posição da volatilidade (centro da faixa) e da pior queda. O potencial não entra:
    ele depende da moeda e do período."""
    idx = np.arange(len(LABELS), dtype=float)
    vol_mid = np.array([sum(DEFAULT_VOL[lb]) / 2 for lb in LABELS])
    dds = np.array([DEFAULT_DD[lb] for lb in LABELS])
    pv = float(np.interp(sum(bands.vol) / 2, vol_mid, idx))
    pd_ = float(np.interp(bands.max_dd, dds, idx))
    return (pv + pd_) / 2


def nearest_label(bands: Bands) -> str:
    """Rótulo mais próximo, ou "entre Moderado e Arrojado"."""
    pos = label_position(bands)
    near = round(pos)
    if abs(pos - near) <= 0.2:
        return LABELS[int(near)]
    lo = math.floor(pos)
    return f"entre {LABELS[lo]} e {LABELS[lo + 1]}"


# ---------------------------------------------------------------------------------------------
# faixa esperada


def cone(bands: Bands, *, years: int | None = None, v0: float = 100.0,
         periods_per_year: int = 12, dd_floor: bool = True) -> pd.DataFrame:  # fmt: skip
    """Faixa esperada: colunas t (anos), center, in_lo, in_hi (≈80%), out_lo, out_hi (≈95%)
    e, se ``dd_floor``, o piso de pior queda (pico acumulado do centro × (1 − DD máx.)).

    Modelo log-normal (docs/05 §3.1): μ_log = ln(1 + centro da faixa de potencial) e
    σ = centro da faixa de volatilidade; V(t) = V0·exp(μ_log·t ± z·σ·√t)."""
    n_years = bands.horizon_years if years is None else years
    n = max(1, round(n_years * periods_per_year))
    t = np.arange(n + 1, dtype=float) / periods_per_year
    mu = sum(bands.potential) / 2
    mu_log = math.log1p(max(mu, -0.99))
    sigma = max(0.0, sum(bands.vol) / 2)
    drift = mu_log * t
    spread = sigma * np.sqrt(t)
    out = pd.DataFrame({
        "t": t,
        "center": v0 * np.exp(drift),
        "in_lo": v0 * np.exp(drift - Z_INNER * spread),
        "in_hi": v0 * np.exp(drift + Z_INNER * spread),
        "out_lo": v0 * np.exp(drift - Z_OUTER * spread),
        "out_hi": v0 * np.exp(drift + Z_OUTER * spread),
    })  # fmt: skip
    if dd_floor:
        out["dd_floor"] = np.maximum.accumulate(out["center"].to_numpy()) * (1 - bands.max_dd)
    return out


def fit_paths(paths: pd.DataFrame, bands: Bands, *, periods_per_year: int = 12) -> dict[str, float]:
    """Compara trajetórias históricas (colunas = janelas, linhas = 0..n períodos, base 100) com
    o cone das faixas (docs/05 §5): % do tempo dentro da faixa de 80%, janelas que terminam
    dentro, que respeitam o DD máx., e % abaixo/acima quando fora."""
    empty = {"windows": 0.0, "pct_time_inside": math.nan, "end_inside": 0.0,
             "pct_end_inside": math.nan, "dd_ok": 0.0, "pct_dd_ok": math.nan,
             "pct_below": math.nan, "pct_above": math.nan}  # fmt: skip
    if paths.empty or paths.shape[0] < 2:
        return empty
    n = paths.shape[0] - 1
    c = cone(replace(bands, horizon_years=max(1, math.ceil(n / periods_per_year))),
             periods_per_year=periods_per_year, dd_floor=False).iloc[: n + 1]  # fmt: skip
    if len(c) < n + 1:  # pragma: no cover - defensivo
        return empty
    v = paths.to_numpy(dtype=float)
    v = v / v[0:1, :] * 100.0  # normaliza em 100 no início
    lo = c["in_lo"].to_numpy()[:, None]
    hi = c["in_hi"].to_numpy()[:, None]
    valid = np.isfinite(v)
    cols_ok = valid.all(axis=0)
    v = v[:, cols_ok]
    if v.shape[1] == 0:
        return empty
    body = v[1:]  # t = 0 está sempre dentro
    inside = (body >= lo[1:]) & (body <= hi[1:])
    below = body < lo[1:]
    above = body > hi[1:]
    out_n = int((~inside).sum())
    peak = np.maximum.accumulate(v, axis=0)
    worst = (v / peak - 1).min(axis=0)
    end_in = inside[-1]
    windows = v.shape[1]
    return {
        "windows": float(windows),
        "pct_time_inside": float(inside.mean()),
        "end_inside": float(end_in.sum()),
        "pct_end_inside": float(end_in.mean()),
        "dd_ok": float((worst >= -bands.max_dd).sum()),
        "pct_dd_ok": float((worst >= -bands.max_dd).mean()),
        "pct_below": float(below.sum() / out_n) if out_n else 0.0,
        "pct_above": float(above.sum() / out_n) if out_n else 0.0,
    }


# ---------------------------------------------------------------------------------------------
# calibração com o histórico


def resolve_weights(weights: dict[str, float], columns: list[str]) -> dict[str, float] | None:
    """Troca cada chave da carteira-modelo pela disponível no painel (ou uma equivalente de
    ``ALTERNATES``). None se alguma não tiver equivalente."""
    cols = set(columns)
    out: dict[str, float] = {}
    for key, w in weights.items():
        found = (
            key if key in cols else next((a for a in ALTERNATES.get(key, ()) if a in cols), None)
        )
        if found is None:
            return None
        out[found] = out.get(found, 0.0) + w
    return out


def reference_keys(with_alternates: bool = False) -> list[str]:
    """Todas as chaves usadas pelas carteiras-modelo (ordem estável)."""
    keys: list[str] = []
    for weights in REFERENCE_PORTFOLIOS.values():
        for key in weights:
            if key not in keys:
                keys.append(key)
            if with_alternates:
                keys.extend(a for a in ALTERNATES.get(key, ()) if a not in keys)
    return keys


def describe_portfolio(weights: dict[str, float], labels: dict[str, str] | None = None) -> str:
    """ "60% CDI · 30% IMAB5 · 10% IBOV"."""
    names = labels or {}
    parts = sorted(weights.items(), key=lambda kv: -kv[1])
    return " · ".join(f"{w * 100:.0f}% {names.get(k, k)}" for k, w in parts)


def _panel_parts(panel: object) -> tuple[pd.DataFrame, int, pd.Series | None, pd.Series | None]:
    returns = getattr(panel, "returns", None)
    if not isinstance(returns, pd.DataFrame):
        raise TypeError("calibrate espera um ReturnsPanel (com .returns)")
    ppy = int(getattr(panel, "periods_per_year", 12))
    cash = getattr(panel, "cash", None)
    infl = getattr(panel, "inflation", None)
    return (returns, ppy, cash if isinstance(cash, pd.Series) else None,
            infl if isinstance(infl, pd.Series) else None)  # fmt: skip


def calibrate_details(panel: object, *, years: int = CALIBRATION_YEARS,
                      labels: list[str] | None = None) -> pd.DataFrame:  # fmt: skip
    """Histórico das carteiras-modelo no painel: uma linha por rótulo com p25/p50/p75 do retorno
    anualizado nas janelas móveis de ``years`` anos, nº de janelas (e independentes),
    volatilidade e pior queda no período inteiro, período e composição usada.
    Rótulos cujos ativos não estão no painel, ou sem janela completa, ficam de fora."""
    from polinvest.market import backtest

    returns, ppy, cash, infl = _panel_parts(panel)
    rows: list[dict[str, Any]] = []
    for label in labels or LABELS:
        weights = resolve_weights(REFERENCE_PORTFOLIOS[label], list(returns.columns))
        if weights is None:
            continue
        sub = returns[list(weights)].dropna()
        if len(sub) < years * ppy + 1:
            continue
        roll = backtest.rolling(sub, weights, years=years, periods_per_year=ppy,
                                cash=cash, inflation=infl)  # fmt: skip
        col = "twr_pa" if "twr_pa" in roll.table else "cagr"
        ann = pd.to_numeric(roll.table[col], errors="coerce").dropna()
        if ann.empty:
            continue
        full = backtest.run(sub, weights, periods_per_year=ppy, cash=cash, inflation=infl)
        rows.append({
            "label": label, "p25": float(ann.quantile(0.25)), "p50": float(ann.median()),
            "p75": float(ann.quantile(0.75)), "worst": float(ann.min()), "best": float(ann.max()),
            "windows": len(ann), "independent": float(roll.independent),
            "vol": float(full.metrics.get("vol_pa", math.nan)),
            "max_dd": float(abs(full.metrics.get("max_dd", math.nan))),
            "cagr": float(full.metrics.get("cagr", math.nan)),
            "start": sub.index[0], "end": sub.index[-1],
            "portfolio": describe_portfolio(weights, getattr(panel, "labels", None)),
            "years": years,
        })  # fmt: skip
    return pd.DataFrame(rows).set_index("label") if rows else pd.DataFrame()


def calibrate(panel: object) -> dict[str, tuple[float, float]]:
    """Potencial (faixa) por rótulo a partir do histórico das carteiras-modelo (ReturnsPanel):
    p25–p75 do retorno anualizado nas janelas móveis de 5 anos, na moeda e base (nominal/real)
    do painel."""
    det = calibrate_details(panel)
    if det.empty:
        return {}
    return {str(lb): (float(r["p25"]), float(r["p75"])) for lb, r in det.iterrows()}


# ---------------------------------------------------------------------------------------------
# coerência


def coherence(bands: Bands, frontier: pd.DataFrame | None = None) -> str | None:
    """Aviso se a combinação é historicamente impossível ("nenhuma carteira entregou isso; a mais
    próxima entregou X"). frontier: colunas vol, potential, max_dd de carteiras avaliadas
    (opcional: coluna name)."""
    msgs: list[str] = []
    vlo, vhi = bands.vol
    plo, phi = bands.potential
    if vlo > vhi or plo > phi:
        msgs.append("O mínimo de uma faixa está acima do máximo.")
    if bands.max_dd < 0.8 * vlo and vlo > 0.02:
        msgs.append(
            f"Pior queda de até {_pct(bands.max_dd)} com volatilidade de pelo menos {_pct(vlo)} é "
            "improvável: historicamente a pior queda costuma ser de 1 a 3 vezes a volatilidade anual."
        )
    if bands.worst_12m is not None and bands.worst_12m > bands.max_dd + 1e-9:
        msgs.append(
            f"A perda em 12 meses ({_pct(bands.worst_12m)}) passa da pior queda permitida "
            f"({_pct(bands.max_dd)}): o limite de 12 meses não restringe nada."
        )
    if frontier is not None and not frontier.empty:
        msg = _frontier_check(bands, frontier)
        if msg:
            msgs.append(msg)
    else:
        cash = ASSUMED_REAL_CASH.get(bands.currency, 0.02)
        if not bands.real:
            cash = (1 + cash) * (1 + ASSUMED_INFLATION.get(bands.currency, 0.03)) - 1
        ceiling = cash + 0.6 * vhi  # regra prática: prêmio de ~0,6 × vol já é otimista
        if plo > ceiling:
            msgs.append(
                f"Potencial mínimo de {_pct(plo)} a.a. com volatilidade de até {_pct(vhi)} é "
                f"historicamente raro (regra prática: caixa ≈ {_pct(cash)} + 0,6 × volatilidade "
                f"≈ {_pct(ceiling)}). Aceite mais oscilação ou reduza o potencial."
            )
    return " ".join(msgs) if msgs else None


def _frontier_check(bands: Bands, frontier: pd.DataFrame) -> str | None:
    f = frontier.dropna(subset=["vol", "potential", "max_dd"])
    if f.empty:
        return None
    vlo, vhi = bands.vol
    plo = bands.potential[0]
    vol = f["vol"].to_numpy(dtype=float)
    pot = f["potential"].to_numpy(dtype=float)
    dd = np.abs(f["max_dd"].to_numpy(dtype=float))
    # entregar MAIS potencial que o pedido não é problema: só o mínimo conta
    ok = (vol >= vlo) & (vol <= vhi) & (dd <= bands.max_dd) & (pot >= plo)
    if ok.any():
        return None
    # distância normalizada até a caixa-alvo
    gap_v = np.maximum(vlo - vol, 0) + np.maximum(vol - vhi, 0)
    gap_p = np.maximum(plo - pot, 0)
    gap_d = np.maximum(dd - bands.max_dd, 0)
    dist = gap_v / 0.05 + gap_p / 0.02 + gap_d / 0.10
    i = int(np.argmin(dist))
    row = f.iloc[i]
    name = str(row["name"]) if "name" in f.columns else "a mais próxima"
    return (
        f"Nenhuma das {len(f)} carteiras avaliadas entregou essa combinação. A mais próxima "
        f"({name}) teve potencial de {_pct(float(row['potential']))} a.a., volatilidade de "
        f"{_pct(float(row['vol']))} e pior queda de {_pct(abs(float(row['max_dd'])))}."
    )


def _pct(x: float) -> str:
    from polinvest import fmt

    return f"{fmt.num(x * 100, 1)}%"


# ---------------------------------------------------------------------------------------------
# persistência


def to_dict(bands: Bands) -> dict[str, Any]:
    """Bands → dicionário serializável em JSON (tuplas viram listas)."""
    d = asdict(bands)
    for key in ("vol", "potential", "fx"):
        if d[key] is not None:
            d[key] = [float(x) for x in d[key]]
    return d


def from_dict(data: dict[str, Any]) -> Bands:
    """Inverso de ``to_dict``; ignora chaves desconhecidas e usa o padrão das que faltam."""
    base = default_bands("Moderado")
    d = to_dict(base)
    d.update({k: v for k, v in data.items() if k in d})

    def pair(v: Any) -> tuple[float, float]:
        a, b = v
        return float(a), float(b)

    return Bands(
        vol=pair(d["vol"]),
        max_dd=float(d["max_dd"]),
        potential=pair(d["potential"]),
        k=int(d["k"]),
        recovery_months=None if d["recovery_months"] is None else int(d["recovery_months"]),
        worst_12m=None if d["worst_12m"] is None else float(d["worst_12m"]),
        fx=None if d["fx"] is None else pair(d["fx"]),
        currency=str(d["currency"]),
        real=bool(d["real"]),
        horizon_years=int(d["horizon_years"]),
    )
