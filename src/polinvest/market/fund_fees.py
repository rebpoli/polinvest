"""Taxa total de um fundo: a própria mais a cobrada pelos fundos em que ele investe.

Um fundo de cotas paga a sua taxa e, indiretamente, as taxas dos fundos investidos (que já saem
da cota deles). Pela RCVM 175, quando o regulamento diz que a taxa máxima **já inclui** as dos
investidos (fundos do mesmo grupo), não se soma de novo: a total é a maior entre a própria e a
dos investidos. Fundos investidos sem taxa conhecida entram como "cobertura" incompleta.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

MIN_PCT = 0.05  # abaixo de 5% do patrimônio em fundos, não vale aviso
ROUNDS = 6  # níveis de fundos investidos seguidos em cascata


def consolidate(own: pd.DataFrame, edges: pd.DataFrame) -> pd.DataFrame:
    """own: fund_id, taxa (% a.a., pode faltar), src, incluida. edges: fund_id, child, w (parte do
    patrimônio). Devolve as colunas da tabela ``fund_fee_total``."""
    own = own.drop_duplicates("fund_id").set_index("fund_id")
    e = edges[edges["w"] > 0].copy()
    pct = e.groupby("fund_id")["w"].sum()
    ids = own.index.union(pct.index).union(pd.Index(e["child"].unique()))
    own = own.reindex(ids)
    rate = own["taxa"].astype(float)
    incl = own["incluida"].fillna(False).astype(bool)
    total = rate.copy()
    inv = pd.Series(0.0, index=pct.index)
    cov = pd.Series(np.nan, index=pct.index)
    for _ in range(ROUNDS):
        child = e["child"].map(total)
        known = child.notna()
        inv = (
            (e["w"] * child.fillna(0.0))
            .groupby(e["fund_id"])
            .sum()
            .reindex(pct.index, fill_value=0.0)
        )
        wk = e["w"].where(known, 0.0).groupby(e["fund_id"]).sum().reindex(pct.index, fill_value=0.0)
        cov = (wk / pct).where(pct > 0)
        base = rate.reindex(pct.index)
        has_incl = incl.reindex(pct.index, fill_value=False)
        new = np.where(has_incl, np.fmax(base, inv), base + inv)
        updated = total.copy()
        updated.loc[pct.index] = pd.Series(new, index=pct.index).where(base.notna())
        if updated.equals(total):
            break
        total = updated
    out = pd.DataFrame(index=ids)
    out["taxa_propria"] = rate
    out["taxa_propria_src"] = own["src"]
    out["taxa_teto"] = own["src"].fillna("").str.contains("teto")
    out["pct_fundos"] = pct
    out["taxa_investidas"] = inv
    out["cobertura"] = cov
    out["incluida"] = incl
    out["taxa_total"] = total
    out["aviso"] = [_warning(r) for r in out.itertuples()]
    out = out.reset_index().rename(columns={"index": "fund_id"})
    cols = ["fund_id", "taxa_propria", "taxa_propria_src", "taxa_teto", "pct_fundos",
            "taxa_investidas", "cobertura", "incluida", "taxa_total", "aviso"]  # fmt: skip
    out["taxa_teto"] = out["taxa_teto"].fillna(False).astype(bool)
    out["incluida"] = out["incluida"].fillna(False).astype(bool)
    return out[cols]


def _num(v: float) -> str:
    return f"{v:.2f}".replace(".", ",")


def _warning(r: object) -> str:
    pct = getattr(r, "pct_fundos", np.nan)
    if not isinstance(pct, float) or np.isnan(pct) or pct < MIN_PCT:
        return ""
    inv = float(getattr(r, "taxa_investidas", 0.0) or 0.0)
    cov = getattr(r, "cobertura", np.nan)
    own = getattr(r, "taxa_propria", np.nan)
    total = getattr(r, "taxa_total", np.nan)
    known_pct = pct * (cov if isinstance(cov, float) and not np.isnan(cov) else 0.0)
    head = f"Investe {pct * 100:.0f}% em outros fundos"
    if known_pct > 0:
        head += f", que cobram em média {_num(inv / known_pct)}% a.a."
    parts = [head]
    if bool(getattr(r, "incluida", False)):
        parts.append(
            f"o regulamento diz que a taxa máxima já inclui as dos investidos (≈{_num(inv)}% neles)"
        )
    elif inv > 0 and isinstance(own, float) and not np.isnan(own):
        parts.append(
            f"taxa própria {_num(own)}% + {_num(inv)}% nos investidos = {_num(total)}% a.a."
        )
    elif isinstance(own, float) and np.isnan(own):
        parts.append(f"taxa própria desconhecida; {_num(inv)}% a.a. só nos investidos")
    if isinstance(cov, float) and not np.isnan(cov) and cov < 0.95:
        parts.append(f"sem taxa conhecida em {(1 - cov) * pct * 100:.0f}% do patrimônio")
    return "; ".join(p.rstrip(".") for p in parts) + "."
