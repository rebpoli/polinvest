"""Classe efetiva e avaliação (1 a 5 estrelas) dos fundos.

Classe efetiva
--------------
A classificação oficial (ANBIMA/CVM) nem sempre diz o que o fundo faz na prática: muitos fundos de
previdência que só compram títulos pós-fixados (como o TREND PÓS II XP SEGUROS PREV) são
registrados como "Previdência Multimercado Livre" — o regulamento fica mais flexível (pode usar
outras classes, outros fundos, crédito), mas a carteira real é de renda fixa DI, e a volatilidade
(~0,1% a.a.) mostra isso. A rotina parte da classificação oficial e só a contraria quando ela é
genérica (multimercado livre, renda fixa "livre", vazia) e o nome, o benchmark e a oscilação da cota
apontam claramente para outra coisa. O usuário pode corrigir à mão (tabela ``fund_class_override``).

Estrelas
--------
Cada fundo é comparado só com os da mesma classe efetiva (pares). Para cada critério calcula-se o
percentil entre os pares (0 = pior, 1 = melhor); a nota é a média ponderada dos critérios disponíveis
e as estrelas seguem a distribuição usual: 10% melhores = 5, 22,5% seguintes = 4, 35% do meio = 3,
22,5% = 2, 10% piores = 1. Fundos com menos de 12 meses de cota ou com poucos pares ficam sem nota.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class EffClass:
    code: str
    name: str
    hint: str


CLASSES: list[EffClass] = [
    EffClass("RF-DI", "Renda fixa pós (DI/Selic)", "Acompanha o CDI/Selic; oscila muito pouco."),
    EffClass("RF-CP", "Renda fixa crédito privado", "Títulos de empresas (debêntures, CDBs, FIDCs); risco de crédito."),
    EffClass("RF-IPCA", "Renda fixa inflação", "Títulos atrelados ao IPCA (NTN-B, IMA-B); oscila com os juros reais."),
    EffClass("RF-PRE", "Renda fixa prefixada", "Títulos prefixados (LTN, NTN-F, IRF-M); oscila com os juros nominais."),
    EffClass("RF-LP", "Renda fixa longa/livre", "Renda fixa com prazo médio/longo ou mandato livre (vários indexadores)."),
    EffClass("RF-EXT", "Renda fixa no exterior", "Títulos de renda fixa fora do Brasil."),
    EffClass("MM", "Multimercado", "Combina juros, moedas, bolsa e outros; estratégias variadas."),
    EffClass("MM-EXT", "Multimercado no exterior", "Multimercado com carteira principalmente fora do Brasil."),
    EffClass("BAL", "Balanceado / data-alvo", "Mistura fixa de renda fixa e ações (comum na previdência)."),
    EffClass("RV", "Ações Brasil", "Investe principalmente em ações da B3."),
    EffClass("RV-EXT", "Ações no exterior", "Ações fora do Brasil (ex.: S&P 500, Nasdaq, globais)."),
    EffClass("CAMB", "Cambial", "Acompanha uma moeda estrangeira (dólar, euro)."),
    EffClass("OUTRO", "Outros", "Não foi possível classificar."),
]  # fmt: skip
BY_CODE = {c.code: c for c in CLASSES}
SHORT = {"RF-DI": "pós/DI", "RF-CP": "crédito", "RF-IPCA": "inflação", "RF-PRE": "prefixado",
         "RF-LP": "longa/livre", "RF-EXT": "exterior", "MM": "multimercado", "MM-EXT": "MM exterior",
         "BAL": "balanceado", "RV": "ações", "RV-EXT": "ações exterior", "CAMB": "cambial", "OUTRO": "outros"}  # fmt: skip

# limites de volatilidade anual (12 meses) usados para reconhecer fundos "DI de fato"
DI_MAX_VOL = 0.008
MIN_PEERS = 8

WEIGHTS = {  # critério → (coluna, maior é melhor?, peso)
    "Retorno 3 anos": ("ret_36m_aa", True, 0.20),
    "Retorno 12 meses": ("ret_12m", True, 0.10),
    "Retorno por risco": ("sharpe_12m", True, 0.20),
    "Contra o índice": ("info_ratio", True, 0.15),  # ganho sobre o índice por unidade de desvio
    "Volatilidade": ("vol_12m", False, 0.15),
    "Pior queda": ("max_dd_36m", True, 0.10),  # menos negativo = melhor
    "Custo (taxa)": ("taxa_total", False, 0.10),  # inclui a dos fundos investidos
}
STAR_CUTS = [(0.90, 5), (0.675, 4), (0.325, 3), (0.10, 2), (0.0, 1)]


def _pt(x: float) -> str:
    return f"{x:.1f}".replace(".", ",")


def fold(text: object) -> str:
    norm = unicodedata.normalize("NFKD", str(text or "").upper())
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


_DI = re.compile(
    r"\bDI\b|\bCDI\b|SELIC|\bPOS\b|POS-?FIXAD|REFERENCIADO|SIMPLES|\bLFT\b|LIQUIDEZ|CAIXA\b|SOBERANO"
)
_IPCA = re.compile(r"IPCA|IMA-?B|\bIMAB|INFLA|NTN-?B|\bIGP|\bINPC|JUROS REAIS")
_PRE = re.compile(r"\bPRE\b|PRE-?FIXAD|PREFIXAD|IRF-?M|\bLTN\b|NTN-?F")
_CREDIT = re.compile(
    r"CREDITO PRIVADO|CRED\.? PRIV|\bCP\b|DEBENTURE|INCENTIVAD|CREDITO ESTRUTURADO|HIGH YIELD|\bFIDC\b"
)
_RV = re.compile(r"\bACOES\b|\bFIA\b|EQUITY|IBOVESPA|DIVIDEND|SMALL CAP")
_EXT = re.compile(r"EXTERIOR|GLOBAL|S&P|NASDAQ|\bUSD\b|DOLAR|\bMSCI\b|INTERNACIONAL")


def guess_class(classe: str, name: str, benchmark: str, vol: float) -> tuple[str, str]:
    """(sigla, motivo). Preferência para a classificação oficial; nome/benchmark/oscilação só
    desempatam classes genéricas."""
    c, n, b = fold(classe), fold(name), fold(benchmark)
    text = f"{n} {b}"
    v = vol if vol == vol else None  # NaN → None
    low = v is not None and v < DI_MAX_VOL
    vtxt = f"{_pt(v * 100)}% a.a." if v is not None else "sem histórico"

    def rf_by_name(default: str, why: str) -> tuple[str, str]:
        if _IPCA.search(text):
            return "RF-IPCA", f"{why}; nome/benchmark indica inflação"
        if _PRE.search(text):
            return "RF-PRE", f"{why}; nome/benchmark indica prefixado"
        if _CREDIT.search(text):
            return "RF-CP", f"{why}; nome indica crédito privado"
        if low and (_DI.search(text) or "DI DE UM DIA" in b):
            return "RF-DI", f"{why}; acompanha o DI (volatilidade {vtxt})"
        return default, why

    if "EXTERIOR" in c:
        if "ACOES" in c:
            return "RV-EXT", "classe oficial: ações no exterior"
        if "RENDA FIXA" in c:
            return "RF-EXT", "classe oficial: renda fixa no exterior"
        return "MM-EXT", "classe oficial: multimercado no exterior"
    if "CAMBIAL" in c:
        return "CAMB", "classe oficial: cambial"
    if re.search(r"^ACOES|^PREVIDENCIA ACOES|MONO ACAO|FECHADOS DE ACOES|FMP", c):
        return "RV", "classe oficial: ações"
    if re.search(r"^RENDA FIXA|^PREVIDENCIA RF", c):
        if "INDEXADOS" in c:
            return "RF-IPCA", "classe oficial: renda fixa indexada"
        if "CREDITO LIV" in c:
            return "RF-CP", "classe oficial: renda fixa crédito livre"
        if "SIMPLES" in c or "DURACAO BAIXA" in c:
            code, why = rf_by_name("RF-DI", "classe oficial: renda fixa de duração baixa")
            return (
                (code, why)
                if code != "RF-CP"
                else ("RF-DI", "classe oficial: renda fixa de duração baixa")
            )
        if "DATA ALVO" in c:
            return "RF-IPCA", "classe oficial: renda fixa data-alvo (em geral NTN-B)"
        return rf_by_name("RF-LP", "classe oficial: renda fixa de duração média/alta/livre")
    if re.search(r"BALANCEADO|DATA ALVO", c):
        return "BAL", "classe oficial: balanceado/data-alvo"
    if re.search(r"MULTIMERCADO", c) or not c:
        origin = "classe oficial: multimercado" if c else "sem classe oficial"
        if low and (_DI.search(text) or "DI DE UM DIA" in b or "RENDA FIXA" in n):
            if _CREDIT.search(text):
                return (
                    "RF-CP",
                    f"{origin}, mas o nome indica crédito privado e a volatilidade é {vtxt}",
                )
            return "RF-DI", f"{origin}, mas na prática acompanha o DI (volatilidade {vtxt})"
        if "RENDA FIXA" in n and v is not None and v < 0.05:
            code, why = rf_by_name(
                "RF-LP", f"{origin}, mas o nome diz renda fixa (volatilidade {vtxt})"
            )
            return code, why
        if not c:
            if _RV.search(text) and not _EXT.search(text):
                return "RV", "sem classe oficial; nome indica ações"
            if _EXT.search(text):
                return "MM-EXT", "sem classe oficial; nome indica exterior"
            if "MULTIMERCADO" in n:
                return "MM", "sem classe oficial; nome diz multimercado"
            if low:
                return "RF-DI", f"sem classe oficial; volatilidade de {vtxt} típica de DI"
            return "OUTRO", "sem classe oficial e sem pistas no nome"
        return "MM", origin
    return "OUTRO", f"classe oficial não reconhecida ({classe})"


def by_portfolio(
    code: str, why: str, cart: object, cart_date: object, name: str, benchmark: str, vol: float
) -> tuple[str, str]:
    """O que o fundo tem (carteira CDA da CVM) corrige o que o regulamento permite: classe
    "crédito livre" ou nome "crédito privado" com carteira em títulos públicos não é RF-CP;
    RF-DI/RF-LP com metade da renda fixa em crédito privado é RF-CP."""
    if not isinstance(cart, str) or cart in ("", "Não informado"):
        return code, why
    when = f" ({cart_date:%m/%Y})" if hasattr(cart_date, "strftime") else ""
    if code == "RF-CP" and cart in ("Soberano", "Bancário"):
        text = f"{fold(name)} {fold(benchmark)}"
        what = "títulos públicos" if cart == "Soberano" else "títulos de bancos"
        if _IPCA.search(text):
            new = "RF-IPCA"
        elif _PRE.search(text):
            new = "RF-PRE"
        elif vol == vol and vol < DI_MAX_VOL:
            new = "RF-DI"
        else:
            new = "RF-LP"
        return new, f"{why}, mas a carteira CVM{when} é quase só {what} (crédito: {cart.lower()})"
    if code in ("RF-DI", "RF-LP") and cart == "Crédito privado":
        return (
            "RF-CP",
            f"{why}, mas a carteira CVM{when} tem metade ou mais da renda fixa em crédito privado",
        )
    return code, why


def classify(df: pd.DataFrame) -> pd.DataFrame:
    """Colunas classe_auto e classe_auto_why para cada fundo (classe oficial, nome, oscilação
    e, quando há, a carteira da CVM)."""
    none = pd.Series(None, index=df.index, dtype=object)
    rows = [
        by_portfolio(*guess_class(c, n, b, v), cart, cd, n, b, v)
        for c, n, b, v, cart, cd in zip(
            df["classe"].fillna(""), df["name"].fillna(""), df["benchmark"].fillna(""),
            df["vol_12m"].astype(float), df.get("cart_credito", none), df.get("cart_date", none),
            strict=True,
        )
    ]  # fmt: skip
    return pd.DataFrame(rows, columns=["classe_auto", "classe_auto_why"], index=df.index)


def rate(df: pd.DataFrame, exclude: pd.Series | None = None) -> pd.DataFrame:
    """Nota e estrelas por classe efetiva. Espera colunas: classe_ef, ret_12m, ret_36m_aa,
    vol_12m, max_dd_36m, taxa_adm, cdi_12m. Devolve score, stars, peers e p_<critério>."""
    d = df.copy()
    vol = d["vol_12m"].astype(float)
    d["sharpe_12m"] = (d["ret_12m"].astype(float) - d["cdi_12m"].astype(float)) / vol.where(
        vol > 1e-4
    )
    eligible = d["ret_12m"].notna() & vol.notna()
    if exclude is not None:  # dados suspeitos: sem nota e fora dos pares
        eligible &= ~exclude.reindex(d.index, fill_value=False).astype(bool)
    out = pd.DataFrame(index=d.index)
    out["peers"] = 0
    out["score"] = np.nan
    out["stars"] = pd.array([pd.NA] * len(d), dtype="Int64")
    pcols = {}
    for label, (col, _higher, _w) in WEIGHTS.items():
        key = "p_" + col
        pcols[label] = key
        out[key] = np.nan
    for _code, idx in d[eligible].groupby("classe_ef").groups.items():
        group = d.loc[idx]
        n = len(group)
        out.loc[idx, "peers"] = n
        if n < MIN_PEERS:
            continue
        total = pd.Series(0.0, index=idx)
        wsum = pd.Series(0.0, index=idx)
        for label, (col, higher, w) in WEIGHTS.items():
            if col not in group:
                continue  # critério sem dado nesta base (ex.: sem análise de estilo)
            values = group[col].astype(float)
            if values.notna().sum() < MIN_PEERS:
                continue
            pct = values.rank(pct=True, ascending=higher)
            out.loc[idx, pcols[label]] = pct
            ok = pct.notna()
            total[ok] += pct[ok] * w
            wsum[ok] += w
        score = total / wsum.where(wsum > 0)
        out.loc[idx, "score"] = score
        rank = score.rank(pct=True)
        stars = pd.Series(pd.NA, index=idx, dtype="Int64")
        for cut, s in STAR_CUTS:  # "acima de" cada corte: com 40 pares, 4 ficam com 5 estrelas
            stars[((rank > cut) | (cut == 0.0)) & stars.isna()] = s
        out.loc[idx, "stars"] = stars
    return out


def star_text(stars: object) -> str:
    if not isinstance(stars, (int, float, np.integer)) or stars != stars:
        return ""
    n = int(stars)
    return "★" * n + "☆" * (5 - n)


# --- Risco efetivo (1 a 5) ---------------------------------------------------------------------
RISK_LEVELS = {1: "Muito baixo", 2: "Baixo", 3: "Médio", 4: "Alto", 5: "Muito alto"}
# (volatilidade 12m máxima, pior queda 3a mínima) para cada nível; acima disso, o próximo
RISK_LIMITS = [(1, 0.008, -0.01), (2, 0.03, -0.05), (3, 0.08, -0.15), (4, 0.18, -0.30)]
RISK_BY_TYPE = {"RF-DI": 1, "RF-CP": 2, "RF-IPCA": 3, "RF-PRE": 3, "RF-LP": 2, "RF-EXT": 3, "MM": 3,
                "MM-EXT": 4, "BAL": 3, "RV": 5, "RV-EXT": 5, "CAMB": 4, "OUTRO": 3}  # fmt: skip


def guess_risk(tipo: str, vol: float, dd: float) -> tuple[int, str]:
    """Nível 1–5 pela oscilação real da cota (volatilidade 12 meses e pior queda em 3 anos).
    Crédito privado tem piso 2: a cota oscila pouco, mas há risco de calote que a volatilidade não mostra."""
    has_vol, has_dd = vol == vol, dd == dd
    if not has_vol:
        lvl = RISK_BY_TYPE.get(tipo, 3)
        return lvl, f"estimado pelo tipo {tipo} (menos de 12 meses de cota)"
    by_vol = next((lv for lv, v, _d in RISK_LIMITS if vol < v), 5)
    by_dd = next((lv for lv, _v, d in RISK_LIMITS if dd > d), 5) if has_dd else by_vol
    lvl = max(by_vol, by_dd)
    why = f"volatilidade {_pt(vol * 100)}% a.a."
    if has_dd:
        why += f", pior queda {_pt(dd * 100)}%"
    if tipo == "RF-CP" and lvl < 2:
        lvl, why = 2, why + "; mínimo 2 por ser crédito privado"
    return lvl, why


# --- Liquidez efetiva -------------------------------------------------------------------------
LIQUIDITY = ["Diária (até D+1)", "Curta (D+2 a D+5)", "Média (D+6 a D+30)", "Longa (D+31 a D+90)",
             "Muito longa (acima de D+90)", "Fechado (sem resgate)", "Não informada"]  # fmt: skip
TYPICAL_DAYS = {"RF-DI": 0, "RF-CP": 30, "RF-IPCA": 1, "RF-PRE": 1, "RF-LP": 1, "MM": 30, "MM-EXT": 5,
                "BAL": 1, "RV": 30, "RV-EXT": 5, "CAMB": 1}  # fmt: skip


def liquidity_bucket(days: float) -> str:
    if days <= 1:
        return LIQUIDITY[0]
    if days <= 5:
        return LIQUIDITY[1]
    if days <= 30:
        return LIQUIDITY[2]
    if days <= 90:
        return LIQUIDITY[3]
    return LIQUIDITY[4]


def guess_liquidity(
    condominio: str, ext_days: float, ext_kind: str, ext_date: object, lam_days: float, tipo: str
) -> tuple[str, float, str]:
    """(faixa, dias, motivo). Fonte oficial primeiro: extrato anual da CVM, depois a lâmina."""
    if fold(condominio).startswith("FECHADO"):
        return LIQUIDITY[5], float("nan"), "condomínio fechado (extrato CVM): não aceita resgate"
    if ext_days == ext_days:
        kind = "corridos" if "corrid" in str(ext_kind) else "úteis"
        when = f" de {ext_date:%m/%Y}" if hasattr(ext_date, "strftime") else ""
        return (
            liquidity_bucket(ext_days),
            ext_days,
            f"D+{int(ext_days)} ({kind}), extrato CVM{when}",
        )
    if lam_days == lam_days:
        return liquidity_bucket(lam_days), lam_days, f"D+{int(lam_days)}, lâmina CVM"
    typical = TYPICAL_DAYS.get(tipo)
    hint = f"; típico de {tipo}: D+{typical}" if typical is not None else ""
    return (
        LIQUIDITY[6],
        float("nan"),
        "prazo de resgate não informado à CVM em arquivos abertos" + hint,
    )


# --- montagem ---------------------------------------------------------------------------------
FIELDS = ("tipo", "risco", "liquidez", "credito")
CREDIT = ["Soberano", "Bancário", "Misto", "Crédito privado", "Não informado"]
ANBIMA_CREDIT = [
    ("Soberano", "Soberano"),
    ("Grau de Inv", "Misto"),
    ("Crédito Liv", "Crédito privado"),
]


def guess_credit(cart: object, cart_why: object, cart_date: object, classe: str) -> tuple[str, str]:
    """Eixo Crédito: pela carteira da CVM (CDA) quando houver; senão pela classificação ANBIMA."""
    if isinstance(cart, str) and cart and cart != "Não informado":
        when = f" (carteira CVM {cart_date:%m/%Y})" if hasattr(cart_date, "strftime") else ""
        return cart, f"{cart_why}{when}"
    for key, value in ANBIMA_CREDIT:
        if key.lower() in (classe or "").lower():
            return value, f"classificação ANBIMA: {classe}"
    if isinstance(cart_why, str) and cart_why:
        return "Não informado", cart_why
    return (
        "Não informado",
        "sem carteira na CVM nos últimos meses nem classificação ANBIMA de crédito",
    )


def peer_group(tipo: pd.Series, credito: pd.Series, eligible: pd.Series) -> pd.Series:
    """Grupo de comparação: renda fixa compara dentro do mesmo tipo **e** crédito (um RF-DI
    soberano não concorre com um RF-DI de crédito privado), se o grupo tiver pares suficientes."""
    fine = tipo.where(
        ~tipo.str.startswith("RF") | (credito == "Não informado"), tipo + " · " + credito
    )
    size = fine[eligible].value_counts()
    small = fine.map(size).fillna(0) < MIN_PEERS
    return fine.where(~small, tipo)


# --- Dados suspeitos --------------------------------------------------------------------------
# A CVM publica o que o administrador envia: há cotas com saltos (erro de digitação, troca de
# unidade, eventos não ajustados) e meses faltando. Um fundo com dados suspeitos fica sem nota
# e fora da comparação dos pares, para não distorcer os percentis dos outros.
JUMP_MIN = 0.02  # pico que se desfaz no dia seguinte: a partir de 2%
JUMP_ISOLATED = 0.05  # salto que fica (num dia calmo): a partir de 5%
JUMP_SIGMAS = 15.0  # ... e acima de 15 desvios "normais" (robustos) do próprio fundo
VOL_RATIO = 4.0  # risco: volatilidade em dias calmos > 4x a robusta = erro, usa a robusta
FLAT_MAX = 0.3  # mais de 30% dos dias com cota parada: precificação esparsa, não erro
GAP_DAYS = 30  # buraco na série de cotas nos últimos 12 meses
RF_STABLE = ("RF-DI",)  # tipos em que a cota deve andar colada no CDI
CDI_BAND = 0.04  # |retorno 12m − CDI| acima disso num RF-DI é incoerente


def suspicion(row: Mapping[str, Any], tipo: str) -> str:
    """Motivo para desconfiar da série de cotas ("" quando parece boa).
    Só contam saltos em dias calmos do mercado (num dia de crise todos caem juntos: é real)."""
    why = []
    jump, robust, flat = (
        _f(row.get("max_jump")),
        _f(row.get("vol_robust")),
        _f(row.get("frac_flat")),
    )
    sparse = flat == flat and flat > FLAT_MAX  # cota que só anda de tempos em tempos
    daily = robust / np.sqrt(252) if robust == robust and not sparse else float("nan")
    spike = bool(row.get("has_spike"))
    if jump == jump and daily == daily and jump > JUMP_SIGMAS * max(daily, 1e-4):
        when = row.get("max_jump_date")
        quando = f" em {when:%d/%m/%Y}" if hasattr(when, "strftime") and pd.notna(when) else ""
        if spike and jump >= JUMP_MIN:
            why.append(f"pico de {_pt(jump * 100)}% na cota{quando} que se desfaz no dia seguinte")
        elif jump >= JUMP_ISOLATED:
            why.append(
                f"salto isolado de {_pt(jump * 100)}% na cota{quando}, sem o mercado acompanhar"
            )
    gap = _f(row.get("max_gap_days"))
    if gap == gap and gap > GAP_DAYS:
        why.append(f"{int(gap)} dias sem cota nos últimos 12 meses")
    ret, cdi = _f(row.get("ret_12m")), _f(row.get("cdi_12m"))
    if tipo in RF_STABLE and ret == ret and cdi == cdi and abs(ret - cdi) > CDI_BAND:
        why.append(f"{tipo} rendeu {_pt(ret * 100)}% em 12 meses com o CDI em {_pt(cdi * 100)}%")
    return "; ".join(why)


def _f(v: object) -> float:
    try:
        x = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return float("nan")
    return x


def build(df: pd.DataFrame, overrides: dict[tuple[str, str], str]) -> pd.DataFrame:
    """Classificação efetiva (tipo, risco, liquidez) + estrelas de todos os fundos.
    `df`: tabela-base (estatísticas, cadastro, lâmina, extrato). `overrides`: (fund_id, campo) → valor."""
    out = pd.DataFrame({"fund_id": df["fund_id"]}, index=df.index)
    cls = classify(df)
    out["tipo_auto"], out["tipo_why"] = cls["classe_auto"], cls["classe_auto_why"]
    out["tipo"] = [
        overrides.get((f, "tipo"), a) for f, a in zip(df["fund_id"], out["tipo_auto"], strict=True)
    ]
    auto = [suspicion(r, t) for r, t in zip(df.to_dict("records"), out["tipo"], strict=True)]
    out["suspeito_why"] = [
        "" if overrides.get((f, "dados")) == "ok" else w
        for f, w in zip(df["fund_id"], auto, strict=True)
    ]
    out["suspeito"] = out["suspeito_why"] != ""
    out["dados_manual"] = [(f, "dados") in overrides for f in df["fund_id"]]
    vol, dd = df["vol_12m"].astype(float), df["max_dd_36m"].astype(float)
    if "vol_robust" in df and "vol_quiet" in df:  # erro isolado não pode jogar um DI para risco 4
        robust, quiet = df["vol_robust"].astype(float), df["vol_quiet"].astype(float)
        jumpy = pd.Series([("pico" in w or "salto" in w) for w in auto], index=df.index)
        bad = ((quiet > 0.01) & (quiet > VOL_RATIO * robust.clip(lower=1e-4))) | jumpy
        vol = vol.where(~bad | robust.isna(), robust)
        dd = dd.where(~jumpy)  # a pior queda do pico não é real
    risk = [guess_risk(t, v, d) for t, v, d in zip(out["tipo"], vol, dd, strict=True)]
    out["risco_auto"] = [r[0] for r in risk]
    out["risco_why"] = [r[1] for r in risk]
    out["risco"] = [
        int(overrides.get((f, "risco"), a))
        for f, a in zip(df["fund_id"], out["risco_auto"], strict=True)
    ]
    liq = [
        guess_liquidity(c, ed, ek, edt, ld, t)
        for c, ed, ek, edt, ld, t in zip(
            df["condominio"].fillna(""), df["ext_dias"].astype(float), df["ext_tipo_dia"].fillna(""),
            df["ext_date"], df["lam_dias"].astype(float), out["tipo"], strict=True,
        )
    ]  # fmt: skip
    out["liquidez_auto"] = [x[0] for x in liq]
    out["liq_dias"] = [x[1] for x in liq]
    out["liquidez_why"] = [x[2] for x in liq]
    out["liquidez"] = [
        overrides.get((f, "liquidez"), a)
        for f, a in zip(df["fund_id"], out["liquidez_auto"], strict=True)
    ]
    for field in FIELDS:
        out[f"{field}_manual"] = [(f, field) in overrides for f in df["fund_id"]]
    cols = {
        c: df.get(c, pd.Series(None, index=df.index, dtype=object))
        for c in ("cart_credito", "cart_credito_why", "cart_date")
    }
    cred = [guess_credit(a, b, c, k) for a, b, c, k in zip(cols["cart_credito"], cols["cart_credito_why"],
            cols["cart_date"], df["classe"].fillna(""), strict=True)]  # fmt: skip
    out["credito_auto"] = [c[0] for c in cred]
    out["credito_why"] = [c[1] for c in cred]
    out["credito"] = [
        overrides.get((f, "credito"), a)
        for f, a in zip(df["fund_id"], out["credito_auto"], strict=True)
    ]
    out["credito_manual"] = [(f, "credito") in overrides for f in df["fund_id"]]
    eligible = df["ret_12m"].notna() & df["vol_12m"].notna() & ~out["suspeito"]
    out["grupo"] = peer_group(out["tipo"], out["credito"], eligible)
    rated = rate(df.assign(classe_ef=out["grupo"]), exclude=out["suspeito"])
    return out.join(rated)
