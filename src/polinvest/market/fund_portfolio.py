"""Carteira efetiva dos fundos a partir da CDA da CVM (sem LLM: só regras e aritmética).

1. ``latest_positions``: para cada fundo, as posições do mês mais recente disponível.
2. ``look_through``: fundos que compram cotas de outros fundos (FIC/FC, feeders) herdam a
   carteira do fundo investido, proporcionalmente, até ``MAX_DEPTH`` níveis.
3. ``summarize``: % por grupo (títulos públicos, bancos, crédito privado, ações, exterior...),
   maiores posições e o eixo **Crédito** (Soberano, Bancário, Misto, Crédito privado).
"""

from __future__ import annotations

import pandas as pd

MAX_DEPTH = 4  # FIC → FIC → master → ...: na prática 2 ou 3 níveis
KEEP_LABELS = 25  # por fundo e grupo, ao repassar a carteira para quem investe nele
TOP_N = 10
BUCKETS = ["SOB", "BAN", "CRED", "ACOES", "EXT", "CAIXA", "FUNDO", "CONF", "OUTRO"]

# eixo Crédito: proporções dentro da parte de renda fixa (títulos públicos + bancos + crédito)
CREDIT = ["Soberano", "Bancário", "Misto", "Crédito privado", "Não informado"]
CREDIT_SHORT = {"Soberano": "SOB", "Bancário": "BAN", "Misto": "MIX", "Crédito privado": "CP",
                "Não informado": "?"}  # fmt: skip
CRED_PRIVATE = 0.5  # crédito ≥ 50% da renda fixa
CRED_MIXED = 0.1  # crédito entre 10% e 50%
BANK_MIN = 0.2  # bancos ≥ 20% (e crédito < 10%)
RF_MIN = 0.3  # só classifica crédito se renda fixa for ≥ 30% do que se conhece da carteira
UNKNOWN_MAX = 0.4  # com mais de 40% em fundos sem carteira ou confidencial, não decide


OPEN_MAX = 0.01  # carteira "aberta": até 1% em posições confidenciais
_CONF_LABEL = "Posição confidencial"


def _all(months: list[pd.DataFrame]) -> pd.DataFrame:
    if not months:
        return pd.DataFrame(
            columns=["fund_id", "date", "bucket", "label", "child", "fidc_like", "value"]
        )
    allm = pd.concat(months, ignore_index=True)
    allm["date"] = pd.to_datetime(allm["date"]).dt.date
    return allm


def confidential_share(pos: pd.DataFrame) -> pd.DataFrame:
    """Parte de cada carteira mensal (fund_id, date) em posições confidenciais."""
    hidden = pos["value"].where(pos["label"].str.startswith(_CONF_LABEL), 0.0)
    keys = [pos["fund_id"], pos["date"]]
    share = hidden.groupby(keys).sum() / pos["value"].groupby(keys).sum()
    return share.rename("conf").reset_index()


def latest_positions(months: list[pd.DataFrame]) -> pd.DataFrame:
    """Cada fundo com o mês mais recente que tem (base do resumo: a carteira de hoje)."""
    allm = _all(months)
    last = allm.groupby("fund_id")["date"].transform("max")
    return allm[allm["date"] == last].reset_index(drop=True)


def open_positions(months: list[pd.DataFrame]) -> pd.DataFrame:
    """Cada fundo com a **última carteira aberta** (até 1% confidencial): base da lista detalhada.
    A regra permite omitir posições por até 6 meses; vencido o prazo, a CVM republica o mês com o
    detalhe. Sem mês aberto na janela, fica o mês com menos sigilo (o mais recente, no empate)."""
    allm = _all(months)
    if allm.empty:
        return allm
    conf = confidential_share(allm)
    conf["open"] = conf["conf"] <= OPEN_MAX
    conf["neg_conf"] = -conf["conf"].round(3)
    conf = conf.sort_values(["fund_id", "open", "neg_conf", "date"])
    pick = conf.drop_duplicates("fund_id", keep="last")[["fund_id", "date"]]
    return allm.merge(pick, on=["fund_id", "date"]).reset_index(drop=True)


def _weights(pos: pd.DataFrame) -> pd.DataFrame:
    total = pos.groupby("fund_id")["value"].transform("sum")
    w = pos.assign(w=pos["value"] / total)
    # fundo investido sem carteira mas com nome de FIDC/CRI/infra: conta como crédito privado
    w.loc[(w["bucket"] == "FUNDO") & w["fidc_like"], "bucket"] = "CRED"
    return w[["fund_id", "bucket", "label", "child", "w"]]


def _compress(w: pd.DataFrame) -> pd.DataFrame:
    """Carteira resumida para repassar a quem investe no fundo: as maiores posições de cada
    grupo + uma linha "outros" por grupo (os % por grupo continuam exatos)."""
    w = w.sort_values("w", ascending=False)
    rank = w.groupby(["fund_id", "bucket"]).cumcount()
    top = w[rank < KEEP_LABELS]
    rest = (
        w[rank >= KEEP_LABELS]
        .groupby(["fund_id", "bucket"], as_index=False)["w"]
        .sum()
        .assign(label=lambda d: "outros (" + d["bucket"] + ")", child="")
    )
    return pd.concat([top, rest], ignore_index=True)


def look_through(pos: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    """Pesos por fundo depois de abrir os fundos investidos. Devolve (pesos, níveis abertos)."""
    w = _weights(pos)
    base = _compress(w)
    known = set(base["fund_id"])
    depth = pd.Series(0, index=pd.Index(sorted(known), name="fund_id"))
    for _ in range(MAX_DEPTH):
        open_ = (w["bucket"] == "FUNDO") & w["child"].isin(known) & (w["child"] != w["fund_id"])
        if not open_.any():
            break
        parents = w[open_]
        expanded = parents.merge(base, left_on="child", right_on="fund_id", suffixes=("", "_c"))
        expanded = pd.DataFrame({
            "fund_id": expanded["fund_id"], "bucket": expanded["bucket_c"],
            "label": expanded["label_c"], "child": expanded["child_c"],
            "w": expanded["w"] * expanded["w_c"],
        })  # fmt: skip
        depth.loc[depth.index.isin(parents["fund_id"].unique())] += 1
        w = pd.concat([w[~open_], expanded], ignore_index=True)
        w = w.groupby(["fund_id", "bucket", "label", "child"], as_index=False)["w"].sum()
    return w, depth


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def credit_class(row: pd.Series) -> tuple[str, str]:
    """Eixo Crédito a partir dos % por grupo; devolve (classe, motivo)."""
    sob, ban, cred = (float(row.get(b, 0.0) or 0.0) for b in ("SOB", "BAN", "CRED"))
    unknown = float(row.get("FUNDO", 0.0) or 0.0) + float(row.get("CONF", 0.0) or 0.0)
    rf = sob + ban + cred
    if unknown > UNKNOWN_MAX:
        return (
            "Não informado",
            f"{_pct(unknown)} em fundos sem carteira aberta ou posições confidenciais",
        )
    if rf < RF_MIN * max(1e-9, 1 - unknown):
        return "Não informado", f"renda fixa é só {_pct(rf)} da carteira"
    why = (f"da renda fixa: {_pct(sob / rf)} títulos públicos, {_pct(ban / rf)} bancos, "
           f"{_pct(cred / rf)} crédito privado")  # fmt: skip
    if cred / rf >= CRED_PRIVATE:
        return "Crédito privado", why
    if cred / rf >= CRED_MIXED:
        return "Misto", why
    if ban / rf >= BANK_MIN:
        return "Bancário", why
    return "Soberano", why


ANBIMA_CREDIT = [
    ("Soberano", "Soberano"),
    ("Grau de Inv", "Misto"),
    ("Crédito Liv", "Crédito privado"),
]


def credit_from_anbima(classe_anbima: str) -> str | None:
    for key, value in ANBIMA_CREDIT:
        if key.lower() in (classe_anbima or "").lower():
            return value
    return None


def chain_dates(pos: pd.DataFrame, min_weight: float = 0.05) -> pd.Series:
    """Data mais antiga entre a carteira do fundo e as dos fundos investidos relevantes (≥5%)
    que foram abertos com ela: é a data da lista detalhada."""
    own = pos.groupby("fund_id")["date"].max()
    w = _weights(pos)
    edges = w[(w["bucket"] == "FUNDO") & w["child"].isin(own.index) & (w["child"] != w["fund_id"])
              & (w["w"] >= min_weight)][["fund_id", "child"]].drop_duplicates()  # fmt: skip
    dates = own.copy()
    for _ in range(MAX_DEPTH):
        child_min = edges.assign(d=edges["child"].map(dates)).groupby("fund_id")["d"].min()
        merged = pd.concat([dates, child_min.reindex(dates.index)], axis=1).min(axis=1)
        if merged.equals(dates):
            break
        dates = merged
    return dates


def summarize(
    pos: pd.DataFrame, detail: pd.DataFrame | None = None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(resumo por fundo, maiores posições). O resumo (% por grupo, crédito) usa ``pos`` — a
    carteira mais recente; as maiores posições usam ``detail`` — a última carteira aberta de cada
    fundo (padrão: a mesma). Resumo: fund_id, date, níveis, % por grupo, credito, credito_why,
    detail_date (data da lista detalhada) e sigilo (parte confidencial na carteira mais recente)."""
    cols = [
        "fund_id",
        "date",
        "levels",
        *BUCKETS,
        "credito",
        "credito_why",
        "detail_date",
        "sigilo",
    ]
    if pos.empty:
        return (pd.DataFrame(columns=cols),
                pd.DataFrame(columns=["fund_id", "rank", "label", "bucket", "weight"]))  # fmt: skip
    detail = pos if detail is None or detail.empty else detail
    dates = pos.groupby("fund_id")["date"].max()
    w, depth = look_through(pos)
    by = w.pivot_table(index="fund_id", columns="bucket", values="w", aggfunc="sum", fill_value=0.0)
    for b in BUCKETS:
        if b not in by:
            by[b] = 0.0
    by = by[BUCKETS]
    cls = [credit_class(r) for _i, r in by.iterrows()]
    hidden = w["w"].where(w["label"].str.startswith(_CONF_LABEL), 0.0).groupby(w["fund_id"]).sum()
    wd, _depth = look_through(detail) if detail is not pos else (w, depth)
    summary = by.assign(
        credito=[c[0] for c in cls], credito_why=[c[1] for c in cls],
        date=dates.reindex(by.index), levels=depth.reindex(by.index).fillna(0).astype(int),
        detail_date=chain_dates(detail).reindex(by.index),
        sigilo=hidden.reindex(by.index).fillna(0.0),
    ).reset_index()  # fmt: skip
    top = (
        wd[wd["bucket"] != "CAIXA"]
        .groupby(["fund_id", "label", "bucket"], as_index=False)["w"]
        .sum()
        .sort_values(["fund_id", "w"], ascending=[True, False])
    )
    top["rank"] = top.groupby("fund_id").cumcount() + 1
    top = top[top["rank"] <= TOP_N].rename(columns={"w": "weight"})
    return summary[cols], top[["fund_id", "rank", "label", "bucket", "weight"]].reset_index(
        drop=True
    )
