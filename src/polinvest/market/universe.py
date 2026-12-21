"""Universo de ativos e painel de retornos alinhado (base do simulador, do perfil e do otimizador).

CONTRATO DO MVP (docs/06-mvp.md). Implementação: agente "universe".

Todo ativo vira uma série de **retorno total** diária na moeda nativa; ``load_panel`` converte
para a moeda base (PTAX), opcionalmente desconta a inflação (real), reamostra (mensal por padrão)
e alinha todos no período comum. ETFs de histórico curto podem ser **alongados** com o índice de
referência menos a taxa do ETF (emenda marcada em ``splices``).

Premissas e fontes (transparência):

- Taxas diárias (CDI, Selic) e mensais (IPCA, IPCA+6%) viram índice acumulado a partir de
  07/1994 (Plano Real): acumular a hiperinflação distorce qualquer comparação.
- Ibovespa, SMLL, IDIV e IFIX são índices de **retorno total** da B3 (reinvestem os proventos
  na carteira teórica); os índices ANBIMA (IMA, IRF-M, IDKA) e o IHFA também são de retorno
  total. Entram como estão.
- Ativos da B3 (COTAHIST) usam o fechamento ajustado por desdobramentos e, quando a base tem os
  proventos, com os proventos reinvestidos.
- Fundos ("FI:<cnpj>") usam a cota informada à CVM, já líquida das taxas do fundo.
- Tudo antes do IR, sem custos de corretagem, spread ou come-cotas.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np
import pandas as pd

from polinvest.data.catalog import SERIES, Kind
from polinvest.data.store import DataStore

REAL_START = pd.Timestamp("1994-07-01")  # Plano Real: antes disso, moedas antigas e hiperinflação
FX_SERIES = "PTAX_USD"  # BRL por USD (PTAX venda, Banco Central)
FUND_PREFIX = "FI:"
_MONTH_TOLERANCE_BDAYS = 3  # mês "completo" se o último dado está a até 3 dias úteis do fim
_DAILY_FFILL_LIMIT = 10  # dias úteis sem dado tolerados no painel diário (feriados locais)


@dataclass(frozen=True)
class Asset:
    key: (
        str  # chave do app: série da base (IBOV, CDI, IMAB5…), ticker (BOVA11, SPX…) ou "FI:<cnpj>"
    )
    label: str
    group: str  # "Caixa", "Renda fixa", "Ações Brasil", "Ações exterior", "Imobiliário", "Alternativos", "Fundos"
    currency: str  # "BRL" ou "USD" (moeda nativa)
    proxy: str | None = None  # índice para alongar o histórico (ex.: BOVA11 → IBOV)
    proxy_fee: float = 0.0  # % a.a. descontada do proxy (taxa do ETF)
    note: str = ""


_IDX_TR = "índice de retorno total"
_ETF_FEE_NOTE = "taxa do ETF aproximada"

# ~12–16 ativos curados, um por classe principal (docs/05 §2). Só entram os que têm dado local
# sem o provedor opcional Yahoo; os de exterior aparecem quando o Yahoo está ligado.
DEFAULT_UNIVERSE: list[Asset] = [
    Asset("CDI", "Caixa (CDI)", "Caixa", "BRL",
          note="CDI diário acumulado (Banco Central); referência de caixa e de livre de risco"),
    Asset("IMAS", "Tesouro Selic (IMA-S)", "Caixa", "BRL",
          note=f"IMA-S da ANBIMA: carteira de LFTs (Tesouro Selic), {_IDX_TR}"),
    Asset("IRFM1", "Prefixado curto (IRF-M 1)", "Renda fixa", "BRL",
          note=f"IRF-M 1 da ANBIMA: LTNs/NTN-Fs até 1 ano, {_IDX_TR}"),
    Asset("IRFM", "Prefixado (IRF-M)", "Renda fixa", "BRL",
          note=f"IRF-M da ANBIMA: todos os prefixados do Tesouro, {_IDX_TR}"),
    Asset("IMAB5", "IPCA+ curto (IMA-B 5)", "Renda fixa", "BRL",
          note=f"IMA-B 5 da ANBIMA: NTN-Bs até 5 anos, {_IDX_TR}"),
    Asset("IMAB", "IPCA+ (IMA-B)", "Renda fixa", "BRL",
          note=f"IMA-B da ANBIMA: todas as NTN-Bs, {_IDX_TR}"),
    Asset("IMAB5MAIS", "IPCA+ longo (IMA-B 5+)", "Renda fixa", "BRL",
          note=f"IMA-B 5+ da ANBIMA: NTN-Bs acima de 5 anos, {_IDX_TR}"),
    Asset("BOVA11", "Ibovespa (BOVA11)", "Ações Brasil", "BRL", proxy="IBOV", proxy_fee=0.10,
          note="ETF do Ibovespa; antes dele, Ibovespa (retorno total) menos a taxa"),
    Asset("SMAL11", "Small caps (SMAL11)", "Ações Brasil", "BRL", proxy="SMLL", proxy_fee=0.50,
          note="ETF do índice SMLL; antes dele, SMLL (retorno total) menos a taxa"),
    Asset("DIVO11", "Dividendos (DIVO11)", "Ações Brasil", "BRL", proxy="IDIV", proxy_fee=0.50,
          note="ETF do IDIV (reinveste os dividendos); antes dele, IDIV menos a taxa"),
    Asset("IFIX", "Imobiliário (IFIX)", "Imobiliário", "BRL",
          note=f"IFIX da B3: fundos imobiliários, {_IDX_TR} (rendimentos reinvestidos)"),
    Asset("IVVB11", "S&P 500 em R$ (IVVB11)", "Ações exterior", "BRL", proxy="SPX",
          proxy_fee=0.23,
          note="ETF do S&P 500 em reais; antes dele, S&P 500 (preço, cache local do Yahoo) "
          "convertido pela PTAX, menos a taxa — o proxy não inclui dividendos (~1,5–2% a.a.)"),
    Asset("GOLD11", "Ouro (GOLD11)", "Alternativos", "BRL", proxy="GOLD", proxy_fee=0.30,
          note="ETF de ouro em reais; antes dele, ouro em US$ (futuro contínuo, Yahoo) "
          "convertido pela PTAX, menos a taxa"),
    Asset("PTAX_USD", "Dólar (PTAX)", "Alternativos", "BRL",
          note="dólar comercial, PTAX venda (Banco Central): variação cambial, sem juros"),
    Asset("IHFA", "Multimercados (IHFA)", "Alternativos", "BRL",
          note="IHFA da ANBIMA: média dos fundos multimercado, já líquida das taxas deles"),
    Asset("IPCA_6", "IPCA + 6% (referência)", "Renda fixa", "BRL",
          note="referência de juro real (inflação + 6% a.a.), não é um ativo negociável"),
]  # fmt: skip

# referências de comparação (não negociáveis): ficam fora das carteiras e do otimizador
NOT_INVESTABLE: frozenset[str] = frozenset({"IPCA_6"})

# Exterior em USD (provedor opcional Yahoo): só com enable_yahoo
US_UNIVERSE: list[Asset] = [
    Asset("VTI", "Ações EUA (VTI)", "Ações exterior", "USD", note="Vanguard Total Stock Market"),
    Asset("VXUS", "Ações fora dos EUA (VXUS)", "Ações exterior", "USD"),
    Asset("BND", "Renda fixa EUA (BND)", "Renda fixa", "USD", note="Vanguard Total Bond Market"),
    Asset("TLT", "Treasuries longos (TLT)", "Renda fixa", "USD"),
    Asset("TIP", "TIPS (TIP)", "Renda fixa", "USD", note="Treasuries indexados à inflação"),
    Asset("GLD", "Ouro em US$ (GLD)", "Alternativos", "USD"),
    Asset("VNQ", "REITs (VNQ)", "Imobiliário", "USD"),
    Asset("SGOV", "T-bills (SGOV)", "Caixa", "USD", note="Treasuries de 0–3 meses"),
]

# Outros ETFs da B3 com índice de referência na base (alongamento pela busca)
_EXTRA_ETFS: list[Asset] = [
    Asset("B5P211", "IMA-B 5 (B5P211)", "Renda fixa", "BRL", proxy="IMAB5", proxy_fee=0.20),
    Asset("IMAB11", "IMA-B (IMAB11)", "Renda fixa", "BRL", proxy="IMAB", proxy_fee=0.25),
    Asset("IRFM11", "IRF-M (IRFM11)", "Renda fixa", "BRL", proxy="IRFM", proxy_fee=0.20),
    Asset("LFTB11", "Tesouro Selic (LFTB11)", "Caixa", "BRL", proxy="IMAS", proxy_fee=0.10),
    Asset("XFIX11", "IFIX (XFIX11)", "Imobiliário", "BRL", proxy="IFIX", proxy_fee=0.30),
]

_KNOWN: dict[str, Asset] = {a.key: a for a in [*DEFAULT_UNIVERSE, *US_UNIVERSE, *_EXTRA_ETFS]}

_SERIES_GROUP = {
    "CDI": "Caixa", "SELIC": "Caixa", "IMAS": "Caixa",
    "IBOV": "Ações Brasil", "SMLL": "Ações Brasil", "IDIV": "Ações Brasil",
    "IFIX": "Imobiliário", "IHFA": "Alternativos", "PTAX_USD": "Alternativos",
}  # fmt: skip


@dataclass
class ReturnsPanel:
    returns: pd.DataFrame  # períodos × chaves; retorno simples por período (0,01 = 1%), moeda base
    freq: str  # "M" (mensal, fim do mês) ou "D" (dias úteis)
    currency: str  # "BRL" ou "USD"
    real: bool  # True = descontada a inflação da moeda base
    inflation: pd.Series  # inflação por período da moeda base (mesmo índice de returns)
    cash: pd.Series  # taxa livre de risco por período (CDI ou T-bill), mesmo índice
    labels: dict[str, str] = field(default_factory=dict)
    splices: dict[str, pd.Timestamp] = field(default_factory=dict)  # até quando veio do proxy
    notes: dict[str, str] = field(default_factory=dict)  # fonte e avisos por ativo
    starts: dict[str, pd.Timestamp] = field(default_factory=dict)  # 1º dado de cada ativo
    # premissas gerais do painel (moeda, inflação, caixa, cortes), para mostrar ao usuário
    premises: list[str] = field(default_factory=list)

    @property
    def periods_per_year(self) -> int:
        return 12 if self.freq == "M" else 252

    def copy(self) -> ReturnsPanel:
        return replace(
            self,
            returns=self.returns.copy(),
            inflation=self.inflation.copy(),
            cash=self.cash.copy(),
            labels=dict(self.labels),
            splices=dict(self.splices),
            notes=dict(self.notes),
            starts=dict(self.starts),
            premises=list(self.premises),
        )


# --- metadados ------------------------------------------------------------------------------
def _norm(text: str) -> str:
    """Maiúsculas sem acento, para busca."""
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c)).upper().strip()


def _history_spec(key: str) -> Any:
    from polinvest.market.history import HISTORY

    return HISTORY.get(key)


def native_currency(key: str) -> str:
    """Moeda nativa do ativo ("BRL" ou "USD")."""
    if key in _KNOWN:
        return _KNOWN[key].currency
    if key in SERIES:
        return "USD" if SERIES[key].currency == "USD" else "BRL"
    spec = _history_spec(key)
    if spec is not None and spec.currency == "USD":
        return "USD"
    return "BRL"


def asset_for(key: str, store: DataStore | None = None) -> Asset:
    """Metadados (rótulo, grupo, moeda, proxy) de qualquer chave aceita por ``load_panel``."""
    if key in _KNOWN:
        return _KNOWN[key]
    if key.startswith(FUND_PREFIX):
        label = key
        if store is not None:
            from polinvest.market.items import fund_label

            label = fund_label(store.fund_info(key.removeprefix(FUND_PREFIX)), label)
        return Asset(key, label, "Fundos", "BRL", note="fundo (cota CVM, líquida de taxas)")
    if key in SERIES:
        spec = SERIES[key]
        group = _SERIES_GROUP.get(key, "Renda fixa")
        return Asset(key, spec.name, group, native_currency(key), note=spec.description)
    spec = _history_spec(key)
    if spec is not None:
        group = "Ações exterior" if spec.currency == "USD" else "Ações Brasil"
        return Asset(key, spec.label, group, native_currency(key))
    return Asset(key, key, "Ações Brasil", "BRL")


# --- índice de retorno total ----------------------------------------------------------------
@dataclass(frozen=True)
class _Loaded:
    level: pd.Series  # índice de retorno total diário (ou fim de mês), moeda nativa
    splice: pd.Timestamp | None
    note: str
    currency: str
    monthly: bool  # série mensal (IPCA…): pontos só nos fins de mês


_CACHE: dict[tuple[object, ...], Any] = {}
_CACHE_MAX = 256


def clear_cache() -> None:
    """Esvazia o cache em memória (índices e painéis)."""
    _CACHE.clear()


def _cache_put(key: tuple[object, ...], value: Any) -> None:
    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = value


def _stamp(store: DataStore) -> tuple[object, ...]:
    """Marca barata do estado da base: muda quando chega dado novo (invalida o cache)."""
    row = store.con.execute(
        "SELECT (SELECT max(updated_at) FROM series), (SELECT max(date) FROM b3_daily), "
        "(SELECT count(*) FROM b3_events), (SELECT max(date) FROM fund_daily), "
        "(SELECT count(*) FROM observations), (SELECT count(*) FROM ohlc)"
    ).fetchone()
    return (str(store.path), *(row or ()))


def _month_end(dates: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Data → último dia útil (seg–sex) do mesmo mês."""
    me = dates.to_period("M").to_timestamp(how="end").normalize()
    wd = me.day_of_week
    shift = np.where(wd == 5, 1, np.where(wd == 6, 2, 0))
    return pd.DatetimeIndex(me - pd.to_timedelta(shift, unit="D"))


def rates_to_index(rates_pct: pd.Series, *, monthly: bool) -> pd.Series:
    """Taxas por período (%) → índice acumulado com base 1 no período anterior ao 1º.

    Taxa diária na data d rende de d para o dia útil seguinte; aqui ela é creditada em d (como
    o resto do app). Taxa mensal do mês m vira o índice no último dia útil de m."""
    rates = rates_pct.dropna().sort_index()
    if rates.empty:
        return pd.Series(dtype=float)
    level = (1.0 + rates.astype(float) / 100.0).cumprod()
    if monthly:
        prev = (pd.DatetimeIndex(rates.index[:1]).to_period("M") - 1).to_timestamp()
        base_date = _month_end(pd.DatetimeIndex(prev))[0]
        level.index = _month_end(pd.DatetimeIndex(level.index))
    else:
        base_date = pd.Timestamp(level.index[0]) - pd.offsets.BDay(1)
    base = pd.Series([1.0], index=pd.DatetimeIndex([base_date]))
    return pd.concat([base, level]).astype(float)


def _series_index(key: str, store: DataStore) -> _Loaded:
    spec = SERIES[key]
    s = store.get_series(key)
    if s.empty:
        raise LookupError(f"{spec.name} ({key}): série ainda não está na base local")
    monthly = spec.frequency == "M"
    if spec.kind.compounds:
        s = s[s.index >= REAL_START]
        level = rates_to_index(s, monthly=monthly)
        note = f"{spec.name}: taxa acumulada desde {REAL_START:%m/%Y} ({spec.source.upper()})"
        return _Loaded(level, None, note, native_currency(key), monthly)
    if spec.kind in (Kind.INDEX_LEVEL, Kind.PRICE):
        note = spec.description or spec.name
        if spec.kind is Kind.INDEX_LEVEL:
            note = f"{spec.name} ({spec.source.upper()}), {_IDX_TR}"
        return _Loaded(s.astype(float), None, note, native_currency(key), monthly)
    raise LookupError(
        f"{spec.name} ({key}) é uma taxa anual de referência, não um ativo com retorno: "
        "use CDI ou Selic diária"
    )


def _b3_index(key: str, store: DataStore) -> _Loaded | None:
    from polinvest.market.history import b3_history, spec_for

    hist = b3_history(key, spec_for(key), store)
    if hist is None:
        return None
    tr = hist.total_return["close"] if hist.total_return is not None else hist.frame["close"]
    level = tr.astype(float).dropna()
    level = level[level > 0]
    return _Loaded(level, None, f"{key}: {hist.note} ({hist.source})", "BRL", False)


def _yahoo_index(key: str, store: DataStore, *, enable_yahoo: bool, cache_only: bool) -> _Loaded:
    """Série do Yahoo: com ele ligado, atualiza; como proxy, aceita o cache local já baixado."""
    spec = _history_spec(key)
    if spec is None or spec.provider != "yahoo" or spec.currency not in ("USD", "BRL"):
        raise LookupError(f"{key}: ativo desconhecido (não é série da base, ticker nem fundo)")
    if enable_yahoo and not cache_only:
        from polinvest.market.history import load_history

        load_history(key, store, enable_yahoo=True, live=False)
    frame = store.get_ohlc(key)
    if frame.empty:
        if not enable_yahoo:
            raise LookupError(
                f"{spec.label} ({key}) vem do provedor opcional Yahoo: ative-o para usar"
            )
        raise LookupError(f"{spec.label} ({key}): sem histórico guardado")
    close = frame["close"].astype(float)
    if "adj_close" in frame and frame["adj_close"].notna().any():
        close = frame["adj_close"].astype(float).fillna(close)
        how = "fechamento ajustado (proventos reinvestidos)"
    else:
        how = "fechamento (sem proventos)"
    src = "Yahoo" if enable_yahoo else "cache local do Yahoo"
    level = close.dropna()
    return _Loaded(level[level > 0], None, f"{spec.label}: {how}, {src}", spec.currency, False)


def _fund_index(key: str, store: DataStore) -> _Loaded:
    fund_id = key.removeprefix(FUND_PREFIX)
    q = store.get_fund_quota(fund_id)
    if q.empty:
        raise LookupError(f"fundo {fund_id} sem cotas na base (rode a atualização de FUNDOS)")
    note = "cota diária informada à CVM (já líquida de taxas de administração e performance)"
    q = q.astype(float)
    return _Loaded(q[q > 0], None, note, "BRL", False)


def _raw(key: str, store: DataStore, *, enable_yahoo: bool, cache_only: bool = False) -> _Loaded:
    if key in SERIES:
        return _series_index(key, store)
    if key.startswith(FUND_PREFIX):
        return _fund_index(key, store)
    spec = _history_spec(key)
    if spec is not None and spec.provider == "local" and spec.symbol in SERIES:
        return _series_index(spec.symbol, store)  # ex.: USDBRL → PTAX_USD
    b3 = _b3_index(key, store)
    if b3 is not None:
        return b3
    return _yahoo_index(key, store, enable_yahoo=enable_yahoo, cache_only=cache_only)


def _fx(store: DataStore) -> pd.Series:
    fx = store.get_series(FX_SERIES)
    fx = fx[fx.index >= REAL_START].astype(float)
    if fx.empty:
        raise LookupError(
            "dólar PTAX (PTAX_USD) não está na base: necessário para converter moedas"
        )
    return fx


def _convert(level: pd.Series, src: str, dst: str, fx: pd.Series) -> pd.Series:
    """Índice em ``src`` → ``dst`` com a PTAX do mesmo dia (ou a anterior mais próxima)."""
    if src == dst:
        return level
    rate = fx.reindex(fx.index.union(level.index)).ffill().reindex(level.index)
    out = level * rate if src == "USD" else level / rate
    return out.dropna()


def chain_index(
    etf: pd.Series, proxy: pd.Series, fee_pa: float
) -> tuple[pd.Series, pd.Timestamp | None]:
    """Alonga ``etf`` para trás com ``proxy`` descontado de ``fee_pa`` (% a.a.), sem salto.

    Antes do 1º dado do ETF, o índice segue o proxy multiplicado por (1 + taxa)^−anos (em dias
    corridos/365,25) e reescalado para coincidir com o ETF na 1ª data dele. Devolve (série,
    emenda): a emenda é a 1ª data do ETF; os retornos até ela vêm do proxy."""
    etf = etf.dropna().sort_index()
    proxy = proxy.dropna().sort_index()
    if etf.empty:
        return etf, None
    first = pd.Timestamp(etf.index[0])
    before = proxy[proxy.index <= first]
    if len(before) < 2 or before.index[0] >= first:
        return etf, None
    years = (before.index - before.index[0]).days / 365.25
    adj = before * (1.0 + fee_pa / 100.0) ** (-np.asarray(years))
    adj = adj * (float(etf.iloc[0]) / float(adj.iloc[-1]))  # coincide com o ETF na emenda
    head = adj[adj.index < first]
    if head.empty:
        return etf, None
    return pd.concat([head, etf]).astype(float), first


def _load(
    key: str,
    store: DataStore,
    *,
    chain: bool,
    enable_yahoo: bool,
    stamp: tuple[object, ...] | None = None,
) -> _Loaded:
    ck = ("idx", stamp or _stamp(store), key, chain, enable_yahoo)
    hit = _CACHE.get(ck)
    if hit is not None:
        return hit  # type: ignore[no-any-return]
    base = _raw(key, store, enable_yahoo=enable_yahoo)
    out = base
    asset = _KNOWN.get(key)
    if chain and asset is not None and asset.proxy:
        try:
            proxy = _raw(asset.proxy, store, enable_yahoo=enable_yahoo, cache_only=True)
        except LookupError:
            proxy = None
        if proxy is not None:
            plevel = _convert(proxy.level, proxy.currency, base.currency, _fx(store))
            level, splice = chain_index(base.level, plevel, asset.proxy_fee)
            if splice is not None:
                fx_note = " convertido pela PTAX" if proxy.currency != base.currency else ""
                note = (
                    f"{base.note}; antes de {splice:%d/%m/%Y}: {asset.proxy}{fx_note} menos "
                    f"{_pct(asset.proxy_fee)} a.a. ({_ETF_FEE_NOTE}) — {proxy.note}"
                )
                out = _Loaded(level, splice, note, base.currency, False)
    _cache_put(ck, out)
    return out


def _pct(value: float) -> str:
    from polinvest import fmt

    return f"{fmt.num(value, 2)}%"


def total_return_index(
    key: str, store: DataStore, *, chain: bool = True, enable_yahoo: bool = False
) -> tuple[pd.Series, pd.Timestamp | None, str]:
    """Índice de retorno total diário na moeda nativa (base 1 no início): (série, emenda, nota).
    Taxas (CDI, Selic, IPCA+x) viram índice acumulado; fundos usam a cota; B3 usa o fechamento
    com proventos reinvestidos quando houver."""
    loaded = _load(key, store, chain=chain, enable_yahoo=enable_yahoo)
    level = loaded.level
    if level.empty:
        raise LookupError(f"{key}: sem dados")
    return (level / float(level.iloc[0])).rename(key), loaded.splice, loaded.note


# --- universo -------------------------------------------------------------------------------
def available_universe(
    store: DataStore, *, enable_yahoo: bool = False, min_years: float = 10.0
) -> list[Asset]:
    """DEFAULT_UNIVERSE filtrado pelo que tem dado (local, ou Yahoo se ligado).

    ``min_years``: descarta ativos cujo histórico (já alongado pelo proxy) é mais curto que isso,
    para o período comum do painel não encolher (ex.: GOLD11 sem a série do ouro em US$)."""
    candidates = [*DEFAULT_UNIVERSE, *(US_UNIVERSE if enable_yahoo else [])]
    out: list[Asset] = []
    stamp = _stamp(store)
    for asset in candidates:
        try:
            loaded = _load(asset.key, store, chain=True, enable_yahoo=enable_yahoo, stamp=stamp)
        except (LookupError, ValueError):
            continue
        except Exception:  # provedor remoto falhou: o ativo só fica de fora
            continue
        if loaded.level.empty:
            continue
        span = (loaded.level.index[-1] - loaded.level.index[0]).days / 365.25
        if span >= min_years:
            out.append(asset)
    return out


# --- busca ----------------------------------------------------------------------------------
def _b3_listing(store: DataStore) -> list[tuple[str, str, str]]:
    """(ticker, nome, bdi) de ações, FIIs e ETFs negociados nos últimos ~2 anos (cache)."""
    ck = ("b3list", str(store.path), store.b3_range()[1])
    hit = _CACHE.get(ck)
    if hit is not None:
        return hit  # type: ignore[no-any-return]
    rows = store.con.execute(
        "SELECT ticker, any_value(name), any_value(bdi) FROM b3_daily "
        "WHERE bdi IN ('02', '12', '14') AND date >= (SELECT max(date) FROM b3_daily) - 730 "
        "GROUP BY ticker ORDER BY ticker"
    ).fetchall()
    out = [(str(t), str(n or ""), str(b or "")) for t, n, b in rows]
    _cache_put(ck, out)
    return out


def _local_series(store: DataStore) -> list[str]:
    rows = store.con.execute("SELECT series_id FROM series").fetchall()
    return [str(r[0]) for r in rows if str(r[0]) in SERIES]


_TOKEN = re.compile(r"[^0-9A-Z]+")


def _score(text: str, key: str, label: str) -> int | None:
    """Menor = melhor. None = não casa (todas as palavras precisam aparecer)."""
    k, lb = _norm(key), _norm(label)
    if k == text:
        return 0
    if k.startswith(text):
        return 1
    tokens = _TOKEN.split(f"{k} {lb}")
    if all(any(t.startswith(w) for t in tokens) for w in _TOKEN.split(text) if w):
        return 2 if lb.startswith(text) else 3
    return None


def search_assets(
    text: str, store: DataStore, *, limit: int = 50, enable_yahoo: bool = False
) -> list[Asset]:
    """Busca para o seletor: séries da base, tickers da B3/indicadores e fundos (nome ou CNPJ)."""
    q = _norm(text)
    if not q:
        return []
    found: dict[str, tuple[int, int, Asset]] = {}

    def add(asset: Asset, score: int, order: int) -> None:
        if asset.key not in found or found[asset.key][0] > score:
            found[asset.key] = (score, order, asset)

    for i, a in enumerate(_KNOWN.values()):
        if a.currency == "USD" and not enable_yahoo:
            continue
        sc = _score(q, a.key, f"{a.label} {a.group}")
        if sc is not None:
            add(a, sc, i)
    for sid in _local_series(store):
        spec = SERIES[sid]
        if not (spec.kind.compounds or spec.kind in (Kind.INDEX_LEVEL, Kind.PRICE)):
            continue
        sc = _score(q, sid, spec.name)
        if sc is not None:
            add(asset_for(sid), sc, 100)
    if enable_yahoo:
        from polinvest.market.history import HISTORY

        for h in HISTORY.values():
            if (
                h.provider == "yahoo"
                and h.currency in ("USD", "BRL")
                and not h.symbol.endswith(".SA")
            ):
                sc = _score(q, h.key, h.label)
                if sc is not None:
                    add(asset_for(h.key), sc, 200)
    group_by_bdi = {"02": "Ações Brasil", "12": "Imobiliário", "14": "Ações Brasil"}
    if len(q) >= 2:
        for ticker, name, bdi in _b3_listing(store):
            sc = _score(q, ticker, name)
            if sc is None:
                continue
            asset = _KNOWN.get(ticker) or Asset(
                ticker,
                f"{ticker} — {name.strip().title()}" if name.strip() else ticker,
                group_by_bdi.get(bdi, "Ações Brasil"),
                "BRL",
                note={"12": "fundo imobiliário", "14": "ETF"}.get(bdi, "ação") + " (B3)",
            )
            add(asset, sc, 300)
    if len(q) >= 3:
        for asset, sc in _search_funds(q, store, limit):
            add(asset, sc, 400)
    ranked = sorted(found.values(), key=lambda t: (t[0], t[1], t[2].key))
    return [a for _, _, a in ranked[:limit]]


def warm_search(store: DataStore) -> None:
    """Pré-carrega as listas da busca (tickers e fundos); chame fora da thread da interface."""
    _b3_listing(store)
    _fund_listing(store)


def _fund_listing(store: DataStore) -> list[tuple[str, str, str, str, str]]:
    """(cnpj, nome, classe, início das cotas, texto de busca) dos fundos com cotas, por PL (cache)."""
    ck = ("fundlist", str(store.path), store.fund_last_date())
    hit = _CACHE.get(ck)
    if hit is not None:
        return hit  # type: ignore[no-any-return]
    try:
        rows = store.con.execute(
            """SELECT s.fund_id, coalesce(nullif(l.fantasy_name, ''), r.name, s.fund_id),
                      coalesce(r.classe_anbima, ''), s.first_date,
                      coalesce(l.fantasy_name, '') || ' ' || coalesce(r.name, '')
               FROM fund_stats s
               LEFT JOIN fund_registry r ON r.fund_id = split_part(s.fund_id, '-', 1)
               LEFT JOIN fund_lamina l ON l.fund_id = split_part(s.fund_id, '-', 1)
               ORDER BY s.pl DESC NULLS LAST"""
        ).fetchall()
    except Exception:  # base antiga sem as tabelas de fundos
        rows = []
    out = [
        (
            str(fid),
            str(name),
            str(classe),
            "" if first is None else f"{pd.Timestamp(first):%m/%Y}",
            " " + " ".join(_TOKEN.split(_norm(str(hay)))),
        )
        for fid, name, classe, first, hay in rows
    ]
    _cache_put(ck, out)
    return out


def _search_funds(q: str, store: DataStore, limit: int) -> list[tuple[Asset, int]]:
    """Fundos com cotas (fund_stats) por nome, nome fantasia (início das palavras) ou CNPJ."""
    digits = "".join(c for c in q.removeprefix(FUND_PREFIX) if c.isdigit())
    by_cnpj = len(digits) >= 4 and len(digits) >= len(q.replace(" ", "")) - 4
    words = [" " + w for w in _TOKEN.split(q) if w]
    if not words and not by_cnpj:
        return []
    out: list[tuple[Asset, int]] = []
    for fid, name, classe, first, hay in _fund_listing(store):
        if not ((by_cnpj and fid.startswith(digits)) or (words and all(w in hay for w in words))):
            continue
        label = name if len(name) <= 48 else name[:46] + "…"
        note = f"fundo, CNPJ {fid}"
        if classe:
            note += f", {classe}"
        if first:
            note += f", cotas desde {first}"
        out.append((Asset(f"{FUND_PREFIX}{fid}", label, "Fundos", "BRL", note=note), 4))
        if len(out) >= limit:
            break
    return out


# --- painel ---------------------------------------------------------------------------------
def _to_monthly(level: pd.Series, monthly: bool) -> pd.Series:
    """Índice diário → último valor de cada mês, rotulado no último dia útil do mês.

    O último mês só entra se estiver completo (dado a até 3 dias úteis do fim do mês)."""
    if level.empty:
        return level
    if monthly:
        out = level.copy()
        out.index = _month_end(pd.DatetimeIndex(out.index))
        return out[~out.index.duplicated(keep="last")]
    last_date = pd.Timestamp(level.index[-1])
    per = level.groupby(level.index.to_period("M")).last()
    per.index = _month_end(per.index.to_timestamp())
    if len(per) and last_date < per.index[-1] - pd.offsets.BDay(_MONTH_TOLERANCE_BDAYS):
        per = per.iloc[:-1]
    return per


def _to_grid(level: pd.Series, grid: pd.DatetimeIndex, monthly: bool) -> pd.Series:
    """Índice → grade diária. Séries mensais são interpoladas (log-linear) entre fins de mês."""
    if level.empty:
        return pd.Series(np.nan, index=grid)
    inside = grid[(grid >= level.index[0]) & (grid <= level.index[-1])]
    union = level.index.union(inside)
    if monthly:
        log = np.log(level.reindex(union)).interpolate(method="time")
        out = np.exp(log)
    else:
        out = level.reindex(union).ffill(limit=_DAILY_FFILL_LIMIT)
    return out.reindex(grid)


def _inflation_level(store: DataStore, currency: str) -> tuple[pd.Series | None, str]:
    if currency == "BRL":
        s = store.get_series("IPCA")
        if s.empty:
            return None, "IPCA não está na base"
        return rates_to_index(s[s.index >= REAL_START], monthly=True), "IPCA (IBGE, via BCB)"
    for sid in ("CPI_US", "US_CPI", "CPIAUCSL", "USCPI"):
        if sid in SERIES:
            s = store.get_series(sid)
            if not s.empty:
                spec = SERIES[sid]
                if spec.kind.compounds:
                    return rates_to_index(s, monthly=spec.frequency == "M"), spec.name
                return s.astype(float), spec.name
    return None, "sem série de inflação dos EUA (CPI) na base"


def _cash_level(store: DataStore, currency: str) -> tuple[pd.Series | None, str]:
    if currency == "BRL":
        s = store.get_series("CDI")
        s = s[s.index >= REAL_START]
        if s.empty:
            return None, "CDI não está na base"
        return rates_to_index(s, monthly=False), "CDI (Banco Central)"
    tb = store.get_ohlc("US3M")  # rendimento anual (%) do T-bill de 3 meses, se baixado
    if tb.empty:
        return None, "sem série de T-bill na base: caixa em USD considerado 0%"
    y = tb["close"].astype(float).dropna()
    daily = (1.0 + y / 100.0) ** (1.0 / 252.0) - 1.0
    return (1.0 + daily).cumprod(), "T-bill 3 meses (^IRX, Yahoo), rendimento composto"


def _period_returns(level: pd.Series | None, index: pd.DatetimeIndex) -> pd.Series:
    if level is None:
        return pd.Series(np.nan, index=index)
    return level.reindex(index).pct_change()


def _fill_tail(rets: pd.Series, freq: str) -> tuple[pd.Series, int]:
    """Repete a última taxa conhecida nos últimos períodos ainda sem dado (ex.: IPCA a divulgar)."""
    valid = rets.dropna()
    if valid.empty:
        return rets.fillna(0.0), int(rets.isna().sum())
    missing = rets.index > valid.index[-1]
    n = int(missing.sum())
    if freq == "D":
        tail = valid.iloc[-21:]
        fill = float((1.0 + tail).prod() ** (1.0 / len(tail)) - 1.0)
    else:
        fill = float(valid.iloc[-1])
    out = rets.copy()
    out[missing] = fill
    return out.fillna(0.0), n


def load_panel(
    keys: list[str],
    store: DataStore,
    *,
    currency: str = "BRL",
    real: bool = False,
    freq: str = "M",
    chain: bool = True,
    start: pd.Timestamp | None = None,
    end: pd.Timestamp | None = None,
    enable_yahoo: bool = False,
) -> ReturnsPanel:
    """Painel alinhado no período comum (interseção). Lança LookupError com mensagem legível se
    um ativo não tem dado; ValueError se o período comum ficar vazio."""
    if currency not in ("BRL", "USD"):
        raise ValueError(f"moeda base {currency!r} não suportada: use BRL ou USD")
    if freq not in ("M", "D"):
        raise ValueError(f"frequência {freq!r} não suportada: use 'M' (mensal) ou 'D' (diária)")
    keys = list(dict.fromkeys(keys))
    if not keys:
        raise ValueError("nenhum ativo escolhido")
    ck = (
        "panel", _stamp(store), tuple(keys), currency, real, freq, chain,
        None if start is None else pd.Timestamp(start),
        None if end is None else pd.Timestamp(end), enable_yahoo,
    )  # fmt: skip
    hit = _CACHE.get(ck)
    if hit is not None:
        return hit.copy()  # type: ignore[no-any-return]
    panel = _build_panel(keys, store, currency, real, freq, chain, start, end, enable_yahoo, ck[1])
    _cache_put(ck, panel)
    return panel.copy()


def _build_panel(
    keys: list[str],
    store: DataStore,
    currency: str,
    real: bool,
    freq: str,
    chain: bool,
    start: pd.Timestamp | None,
    end: pd.Timestamp | None,
    enable_yahoo: bool,
    stamp: Any,
) -> ReturnsPanel:
    infl_level, infl_src = _inflation_level(store, currency)
    if real and infl_level is None:
        raise ValueError(
            f"modo real em {currency} precisa da série de inflação "
            f"({'IPCA' if currency == 'BRL' else 'CPI dos EUA'}), que não está na base: "
            "desligue o modo real ou baixe a série"
        )
    cash_level, cash_src = _cash_level(store, currency)

    loaded: dict[str, _Loaded] = {}
    errors: list[str] = []
    for k in keys:
        try:
            loaded[k] = _load(k, store, chain=chain, enable_yahoo=enable_yahoo, stamp=stamp)
        except LookupError as exc:
            errors.append(str(exc))
    if errors:
        raise LookupError("sem dados para: " + "; ".join(errors))

    fx: pd.Series | None = None
    levels: dict[str, pd.Series] = {}
    notes: dict[str, str] = {}
    for k, ld in loaded.items():
        lvl = ld.level[ld.level.index >= REAL_START]
        note = ld.note
        if ld.currency != currency:
            fx = _fx(store) if fx is None else fx
            lvl = _convert(lvl, ld.currency, currency, fx)
            note += f"; convertido de {ld.currency} para {currency} pela PTAX venda (BCB)"
        if ld.level.index[0] < REAL_START:
            note += f"; usado só a partir de {REAL_START:%m/%Y} (Plano Real)"
        if lvl.empty:
            raise LookupError(f"{k}: sem dados a partir de {REAL_START:%m/%Y}")
        levels[k] = lvl
        notes[k] = note

    # grade de datas
    if freq == "M":
        cols = {k: _to_monthly(v, loaded[k].monthly) for k, v in levels.items()}
        aux_infl = None if infl_level is None else _to_monthly(infl_level, True)
        aux_cash = None if cash_level is None else _to_monthly(cash_level, False)
    else:
        daily_keys = [k for k in levels if not loaded[k].monthly]
        lo = max(v.index[0] for v in levels.values())
        hi = min(v.index[-1] for v in levels.values())
        if daily_keys:
            grid = pd.DatetimeIndex(sorted(set().union(*(levels[k].index for k in daily_keys))))
        else:
            grid = pd.bdate_range(lo, hi)
        grid = grid[(grid >= lo) & (grid <= hi)]
        cols = {k: _to_grid(v, grid, loaded[k].monthly) for k, v in levels.items()}
        aux_infl = None if infl_level is None else _to_grid(infl_level, grid, True)
        aux_cash = None if cash_level is None else _to_grid(cash_level, grid, False)

    frame = pd.DataFrame(cols)
    first = max(frame[k].first_valid_index() or pd.Timestamp.max for k in frame)
    last = min(frame[k].last_valid_index() or pd.Timestamp.min for k in frame)
    if real and aux_infl is not None:
        first = max(first, aux_infl.first_valid_index() or pd.Timestamp.max)
        last = min(last, aux_infl.last_valid_index() or pd.Timestamp.min)
    if aux_cash is not None and aux_cash.dropna().size:
        first = max(first, aux_cash.first_valid_index() or pd.Timestamp.max)
    if start is not None:
        first = max(first, pd.Timestamp(start))
    if end is not None:
        last = min(last, pd.Timestamp(end))
    frame = frame[(frame.index >= first) & (frame.index <= last)].ffill().dropna()
    if len(frame) < 2:
        spans = ", ".join(f"{k}: {v.index[0]:%m/%Y}–{v.index[-1]:%m/%Y}" for k, v in levels.items())
        raise ValueError(
            f"período comum vazio (os ativos não têm datas em comum no intervalo pedido). "
            f"Histórico de cada um: {spans}"
        )
    idx = pd.DatetimeIndex(frame.index)
    returns = frame.pct_change().iloc[1:]
    ridx = pd.DatetimeIndex(returns.index)

    premises = [
        f"período {ridx[0]:%d/%m/%Y}–{ridx[-1]:%d/%m/%Y} ({len(returns)} "
        f"{'meses' if freq == 'M' else 'dias úteis'}, base em {idx[0]:%d/%m/%Y}): interseção "
        "dos históricos de todos os ativos",
        f"retornos totais em {currency}, antes do IR, sem custos de corretagem, spread ou "
        "come-cotas; taxas dos fundos/ETFs já descontadas na cota (ou no alongamento)",
        f"dados a partir de {REAL_START:%m/%Y} (Plano Real)",
    ]
    if freq == "M":
        premises.append("mensal: último dado de cada mês; mês corrente incompleto fica de fora")
    if any(lv.currency != currency for lv in loaded.values()):
        premises.append("câmbio: PTAX venda do Banco Central no mesmo dia (ou o anterior)")

    infl, n_tail = _fill_tail(_period_returns(aux_infl, idx).reindex(ridx), freq)
    premises.append(f"inflação: {infl_src}")
    if infl_level is None:
        premises.append("sem série de inflação: considerada 0% (modo nominal)")
    elif n_tail:
        premises.append(
            f"inflação dos últimos {n_tail} períodos ainda não divulgada: repetida a última"
        )
    if freq == "D":
        premises.append("inflação diária: interpolação geométrica do índice mensal")
    cash_r = _period_returns(aux_cash, idx).reindex(ridx).fillna(0.0)
    premises.append(f"caixa (livre de risco): {cash_src}")

    if real:
        returns = (1.0 + returns).div(1.0 + infl, axis=0) - 1.0
        cash_r = (1.0 + cash_r) / (1.0 + infl) - 1.0
        premises.append(f"valores reais: descontada a inflação ({infl_src}), inclusive do caixa")

    labels = {k: asset_for(k, store).label for k in keys}
    splices = {k: ld.splice for k, ld in loaded.items() if ld.splice is not None}
    starts = {k: pd.Timestamp(v.index[0]) for k, v in levels.items()}
    return ReturnsPanel(
        returns=returns.astype(float),
        freq=freq,
        currency=currency,
        real=real,
        inflation=infl.astype(float).rename("inflation"),
        cash=cash_r.astype(float).rename("cash"),
        labels=labels,
        splices=splices,
        notes=notes,
        starts=starts,
        premises=premises,
    )
