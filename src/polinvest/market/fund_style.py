"""Análise de estilo dos fundos pelos retornos (Sharpe, 1992) e índice de comparação.

Os retornos semanais de cada fundo (até 3 anos) são explicados como uma **mistura de índices**
com pesos ≥ 0 que somam 1 (mínimos quadrados com restrição, resolvido para todos os fundos de
uma vez com gradiente projetado no simplex: numpy puro, sem LLM, ~segundos para 15 mil fundos).

Índice de comparação: o **declarado** no cadastro quando o comportamento confirma (o estilo dá
peso relevante a ele ou a um índice da mesma família); senão, o índice **dominante no estilo**,
com o aviso "declara X, se comporta como Y". Contra ele: retorno excedente em 12 meses, erro de
acompanhamento (tracking error), razão de informação e captura de alta/baixa.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np
import pandas as pd

# índices usados na regressão (pouco colineares entre si)
FACTORS = ["CDI", "IRFM1MAIS", "IMAB5", "IMAB5MAIS", "IBOV", "SMLL", "IFIX", "PTAX_USD"]
# índices que podem ser o de comparação (os da regressão + os que só aparecem como declarados)
BENCHMARKS = [*FACTORS, "IMAS", "IRFM", "IRFM1", "IMAB", "IDIV", "IHFA"]
FAMILY = {
    "CDI": "pos", "IMAS": "pos", "IRFM1": "pos",
    "IRFM": "pre", "IRFM1MAIS": "pre",
    "IMAB": "ipca", "IMAB5": "ipca", "IMAB5MAIS": "ipca",
    "IBOV": "acoes", "IDIV": "acoes", "SMLL": "acoes",
    "IFIX": "fii", "PTAX_USD": "usd", "IHFA": "mm",
}  # fmt: skip
SHORT = {"CDI": "CDI", "IRFM1MAIS": "IRF-M 1+", "IMAB5": "IMA-B 5", "IMAB5MAIS": "IMA-B 5+",
         "IBOV": "Ibovespa", "SMLL": "SMLL", "IFIX": "IFIX", "PTAX_USD": "Dólar", "IMAS": "IMA-S",
         "IRFM": "IRF-M", "IRFM1": "IRF-M 1", "IMAB": "IMA-B", "IDIV": "IDIV", "IHFA": "IHFA"}  # fmt: skip
OUTPUT_COLUMNS = [
    "fund_id", "weeks", "r2", *[f"w_{f}" for f in FACTORS], "style_main", "style_mix",
    "bench_declared", "bench", "bench_why", "bench_diverge", "te", "info_ratio",
    "up_capture", "down_capture", "bench_12m", "excess_12m",
]  # fmt: skip
MIN_WEEKS = 52
MAX_WEEKS = 156
CONFIRM = 0.25  # peso mínimo (no índice declarado ou na família dele) para aceitar o declarado
ITER = 400

# texto do benchmark no cadastro da CVM → índice (a ordem importa: o mais específico primeiro)
DECLARED = [
    (r"IMA[- ]?B ?5 ?(\+|MAIS)", "IMAB5MAIS"), (r"IMA[- ]?B ?5", "IMAB5"),
    (r"IMA[- ]?B|NTN[- ]?B", "IMAB"), (r"IMA[- ]?S\b", "IMAS"), (r"IRF[- ]?M ?1 ?(\+|MAIS)", "IRFM1MAIS"),
    (r"IRF[- ]?M ?1\b", "IRFM1"), (r"IRF[- ]?M", "IRFM"), (r"SMLL|SMALL", "SMLL"),
    (r"IDIV|DIVIDEND", "IDIV"), (r"IBOV|IBRX|IBX|IBR?-?X|IBOVESPA", "IBOV"), (r"IFIX", "IFIX"),
    (r"IHFA", "IHFA"), (r"D[OÓ]LAR|PTAX|C[AÂ]MBIO", "PTAX_USD"),
    (r"\bDI\b|CDI|DEP[OÓ]SITO INTERFINANCEIRO|SELIC", "CDI"),
]  # fmt: skip


def declared_benchmark(text: str) -> str | None:
    t = (text or "").upper()
    for pattern, key in DECLARED:
        if re.search(pattern, t):
            return key
    return None


def weekly(levels: pd.Series) -> pd.Series:
    """Nível diário → último nível de cada semana (sexta)."""
    return levels.resample("W-FRI").last().dropna()


def _project_simplex(v: np.ndarray) -> np.ndarray:
    """Projeção euclidiana de cada linha no simplex {w ≥ 0, Σw = 1} (Duchi et al., 2008)."""
    n, k = v.shape
    u = -np.sort(-v, axis=1)
    css = np.cumsum(u, axis=1) - 1.0
    ind = np.arange(1, k + 1)
    cond = u - css / ind > 0
    rho = k - 1 - np.argmax(cond[:, ::-1], axis=1)
    theta = css[np.arange(n), rho] / (rho + 1)
    out: np.ndarray = np.maximum(v - theta[:, None], 0.0)
    return out


def style_weights(y: np.ndarray, x: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Pesos de estilo para cada fundo. y: (F, T) retornos dos fundos; x: (T, K) retornos dos
    índices; mask: (F, T) semanas válidas. min ||y - x w||² com w no simplex."""
    f, _t = y.shape
    k = x.shape[1]
    ym = np.where(mask, y, 0.0)
    g = np.einsum("ft,ti,tj->fij", mask.astype(float), x, x)  # Gram por fundo (semanas dele)
    b = np.einsum("ft,ti->fi", ym, x)
    lip = np.linalg.eigvalsh(g)[:, -1] + 1e-18
    w = np.full((f, k), 1.0 / k)
    z, tk = w.copy(), 1.0
    for _ in range(ITER):  # gradiente projetado acelerado (FISTA)
        grad = np.einsum("fij,fj->fi", g, z) - b
        w_next = _project_simplex(z - grad / lip[:, None])
        t_next = (1 + np.sqrt(1 + 4 * tk * tk)) / 2
        z = w_next + ((tk - 1) / t_next) * (w_next - w)
        w, tk = w_next, t_next
    return w


@dataclass
class StyleInputs:
    funds: pd.DataFrame  # índice: semanas (sexta); colunas: fund_id; valores: cota
    indices: pd.DataFrame  # índice: semanas; colunas: códigos de BENCHMARKS; valores: nível
    declared: dict[str, str]  # fund_id → texto do benchmark no cadastro


def analyze(inp: StyleInputs) -> pd.DataFrame:
    """Uma linha por fundo com estilo, índice de comparação e métricas contra ele."""
    idx = inp.indices.sort_index()
    funds = inp.funds.reindex(idx.index).sort_index()
    fr = np.log(funds / funds.shift(1)).iloc[-MAX_WEEKS:]
    ir = np.log(idx / idx.shift(1)).iloc[-MAX_WEEKS:]
    fr, ir = fr.iloc[1:], ir.iloc[1:]
    factors = [c for c in FACTORS if c in ir and ir[c].notna().all()]
    x = ir[factors].to_numpy()
    y = fr.to_numpy().T
    mask = np.isfinite(y)
    weeks = mask.sum(axis=1)
    ok = (weeks >= MIN_WEEKS) & (len(factors) > 0)
    rows = []
    if ok.any():
        w = style_weights(np.where(mask, y, 0.0)[ok], x, mask[ok])
    else:
        w = np.zeros((0, len(factors)))
    ids = list(fr.columns)
    pos = {fid: i for i, fid in enumerate(np.array(ids)[ok])}
    last = fr.index[-1] if len(fr) else None
    for j, fid in enumerate(ids):
        row: dict[str, object] = {"fund_id": fid, "weeks": int(weeks[j])}
        declared = declared_benchmark(inp.declared.get(fid, ""))
        row["bench_declared"] = declared or ""
        if not ok[j]:
            rows.append(row)
            continue
        wj = w[pos[fid]]
        m = mask[j]
        yj = y[j][m]
        fit = x[m] @ wj
        resid = yj - fit
        sst = float(((yj - yj.mean()) ** 2).sum())
        row["r2"] = 1 - float((resid**2).sum()) / sst if sst > 0 else np.nan
        for name, val in zip(factors, wj, strict=True):
            row[f"w_{name}"] = float(val)
        main = factors[int(np.argmax(wj))]
        row["style_main"] = main
        mix = sorted(zip(factors, wj, strict=True), key=lambda p: -p[1])
        row["style_mix"] = ", ".join(f"{SHORT[n]} {v * 100:.0f}%" for n, v in mix if v >= 0.05)
        # índice de comparação
        fam_w: dict[str, float] = {}
        for name, val in zip(factors, wj, strict=True):
            fam_w[FAMILY[name]] = fam_w.get(FAMILY[name], 0.0) + float(val)
        if declared and declared in idx and fam_w.get(FAMILY[declared], 0.0) >= CONFIRM:
            bench, why = declared, f"declarado ({SHORT[declared]}) e confirmado pelo comportamento"
        elif declared and declared in idx:
            bench = main
            why = f"declara {SHORT[declared]}, mas se comporta como {SHORT[main]} ({row['style_mix']})"
        else:
            bench, why = main, f"pelo comportamento ({row['style_mix']})"
        row["bench"], row["bench_why"] = bench, why
        row["bench_diverge"] = bool(declared and bench != declared)
        # métricas contra o índice (semanas do fundo)
        bj = ir[bench].to_numpy()[m] if bench in ir else np.full(m.sum(), np.nan)
        diff = yj - bj
        good = np.isfinite(diff)
        if good.sum() >= MIN_WEEKS // 2:
            te = float(np.std(diff[good], ddof=1) * np.sqrt(52))
            row["te"] = te
            row["info_ratio"] = float(np.mean(diff[good]) * 52 / te) if te > 1e-6 else np.nan
            up, down = bj > 0, bj < 0
            if FAMILY.get(bench) != "pos" and up.sum() > 5 and down.sum() > 5:
                row["up_capture"] = float(yj[up].sum() / bj[up].sum())
                row["down_capture"] = float(yj[down].sum() / bj[down].sum())
        # 12 meses
        if last is not None and bench in idx:
            start = last - pd.Timedelta(days=364)
            fs = funds[fid].dropna()
            bs = idx[bench].dropna()
            f0, b0 = fs[fs.index <= start], bs[bs.index <= start]
            if len(f0) and len(b0) and fs.index[-1] >= last - pd.Timedelta(days=14):
                row["bench_12m"] = float(bs.iloc[-1] / b0.iloc[-1] - 1)
                row["excess_12m"] = float(fs.iloc[-1] / f0.iloc[-1] - 1) - row["bench_12m"]  # type: ignore[operator]
        rows.append(row)
    return pd.DataFrame(rows)
