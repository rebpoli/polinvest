"""Histórico diário (OHLC quando disponível) de cada indicador do painel, com cache na base local.

Fontes por indicador (docs/adr/0004):
- Yahoo (opcional, ativado pelo usuário): índices, futuros, câmbio com candles.
- Bitstamp: BTC/USD diário desde 2011 (OHLC), API pública.
- Base local (fontes oficiais): índices B3, PTAX, CDI, Selic meta, IPCA, juros sintéticos.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd

from polinvest.data.download import Downloader, expect_json
from polinvest.data.store import DataStore
from polinvest.data.transforms import accumulate

YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
BITSTAMP_OHLC = "https://www.bitstamp.net/api/v2/ohlc/{pair}/"
YAHOO_START = -1_325_376_000  # 1928-01-01: cobre o início do S&P 500 no Yahoo
REFRESH_OVERLAP_DAYS = 7


@dataclass(frozen=True)
class HistorySpec:
    key: str
    label: str
    provider: str  # yahoo | bitstamp | local (série da base local) | cross (par × câmbio)
    symbol: str
    currency: str  # BRL | USD | % | -
    ohlc: bool  # se a fonte tem abertura/máxima/mínima (candles)
    note: str = ""
    yahoo: str = ""  # local + Yahoo ativado → usa o Yahoo (candles)
    fallback_local: str = ""  # Yahoo desativado → mostra esta série local (ex.: índice do ETF)


LOCAL_NOTE = "série oficial da base local"
DI_NOTE = (
    "histórico: taxa do título prefixado do Tesouro Direto mais próximo do prazo "
    "(como o TVC:BR10Y); o valor do painel vem da curva de DI futuro (DI1) da B3"
)

# ETF da B3 → índice que ele replica (mostrado quando o Yahoo está desativado)
ETF_INDEX = {
    "BOVA11": "IBOV", "SMAL11": "SMLL", "DIVO11": "IDIV", "B5P211": "IMAB5",
    "IMAB11": "IMAB", "IRFM11": "IRFM", "LFTB11": "IMAS",
}  # fmt: skip

_SPECIAL: list[HistorySpec] = [
    HistorySpec("IBOV", "Ibovespa", "local", "IBOV", "BRL", False,
                "B3 oficial desde 1968, ajustado pelas divisões de escala", yahoo="^BVSP"),
    HistorySpec("IFIX", "IFIX", "local", "IFIX", "BRL", False, LOCAL_NOTE),
    HistorySpec("SMLL", "Small caps (SMLL)", "local", "SMLL", "BRL", False, LOCAL_NOTE),
    HistorySpec("IDIV", "Dividendos (IDIV)", "local", "IDIV", "BRL", False, LOCAL_NOTE),
    HistorySpec("BTCUSD", "Bitcoin (USD)", "bitstamp", "btcusd", "USD", True),
    HistorySpec("USDBRL", "Dólar PTAX (BRL por USD)", "local", "PTAX_USD", "BRL", False,
                "PTAX oficial do Banco Central; antes de 07/1994 em moedas antigas"),
    HistorySpec("EURBRL", "Euro (EUR/BRL)", "yahoo", "EURBRL=X", "BRL", True),
    # o Yahoo não tem o histórico diário do BTC-BRL (404): BTCUSD da Bitstamp × PTAX
    HistorySpec("BTCBRL", "Bitcoin (BRL)", "cross", "BTCUSD*PTAX_USD", "BRL", True,
                "calculado: BTCUSD (Bitstamp) × dólar PTAX do dia (fim de semana e feriado: "
                "última PTAX)"),
    HistorySpec("CDI", "CDI acumulado (índice)", "local", "CDI", "BRL", False),
    HistorySpec("SELIC", "Selic meta (% a.a.)", "local", "SELIC_META", "%", False),
    HistorySpec("IPCA12", "IPCA 12 meses (%)", "local", "IPCA", "%", False),
    *[
        HistorySpec(f"BR{t}Y", f"Juro pré {t} ano{'s' if t > 1 else ''} (% a.a.)", "local", f"BR{t}Y", "%", False, DI_NOTE)
        for t in (1, 2, 5, 10)
    ],
]  # fmt: skip


def _build() -> dict[str, HistorySpec]:
    """Históricos especiais + todos os indicadores do Yahoo no catálogo do painel."""
    from polinvest.quotes.catalog import INDICATORS

    out = {h.key: h for h in _SPECIAL}
    for ind in INDICATORS.values():
        if ind.key in out:
            continue
        if ind.provider == "yahoo":
            unit = "%" if ind.unit == "%" else ("-" if ind.key in ("VIX", "DXY") else "USD")
            note = (
                "série contínua: mistura contratos nas rolagens de vencimento"
                if ind.symbol.endswith("=F")
                else ""
            )
            out[ind.key] = HistorySpec(ind.key, ind.label, "yahoo", ind.symbol, unit, True, note)
        elif ind.provider == "b3":  # ETFs da B3: preço via Yahoo (.SA); sem ele, o índice replicado
            out[ind.key] = HistorySpec(
                ind.key,
                ind.label,
                "yahoo",
                f"{ind.key}.SA",
                "BRL",
                True,
                fallback_local=ETF_INDEX.get(ind.key, ""),
            )
    return out


HISTORY: dict[str, HistorySpec] = _build()


# Índice da B3 → ETF que o replica (candles estimados quando a fonte oficial só tem fechamento)
INDEX_PROXY_ETF = {"IBOV": "BOVA11", "SMLL": "SMAL11", "IDIV": "DIVO11", "IFIX": "XFIX11"}


def candles_from_etf(index: pd.DataFrame, etf: pd.DataFrame) -> pd.DataFrame | None:
    """Abertura/máxima/mínima do índice pela razão índice ÷ ETF de cada dia.

    O fechamento continua o oficial do índice. Dias sem negócio no ETF ficam só com fechamento.
    """
    if etf.empty or index.empty:
        return None
    ratio = index["close"] / etf["close"].reindex(index.index)
    out = index.copy()
    for col in ("open", "high", "low"):
        out[col] = etf[col].reindex(index.index) * ratio
    if out["open"].notna().sum() < 20:
        return None
    # dias sem ETF (antes da criação dele, ou sem negócio): corpo do fechamento anterior ao atual
    missing = out["open"].isna()
    out.loc[missing, "open"] = out["close"].shift(1)[missing].fillna(out["close"][missing])
    # garante máxima ≥ abertura/fechamento ≥ mínima
    out["high"] = out[["high", "open", "close"]].max(axis=1)
    out["low"] = out[["low", "open", "close"]].min(axis=1)
    return out


class ProviderDisabled(Exception):
    pass


class MissingSeries(LookupError):
    """A série local necessária ainda não foi baixada."""

    def __init__(self, series_id: str) -> None:
        super().__init__(f"série {series_id} ainda não está na base local")
        self.series_id = series_id


@dataclass(frozen=True)
class History:
    spec: HistorySpec
    frame: pd.DataFrame  # índice DatetimeIndex; colunas open, high, low, close
    source: str
    note: str = ""
    total_return: pd.DataFrame | None = None  # mesmo OHLC com proventos reinvestidos (B3)

    @property
    def has_ohlc(self) -> bool:
        return bool(self.spec.ohlc and self.frame[["open", "high", "low"]].notna().any().all())


# --- parsers (puros) ------------------------------------------------------------------------
def parse_yahoo_history(payload: dict[str, Any]) -> pd.DataFrame:
    result = payload["chart"]["result"][0]
    quote = result["indicators"]["quote"][0]
    stamps = result.get("timestamp") or []
    df = pd.DataFrame(
        {
            "date": [datetime.fromtimestamp(t, UTC).date() for t in stamps],
            "open": quote.get("open"),
            "high": quote.get("high"),
            "low": quote.get("low"),
            "close": quote.get("close"),
            "adj_close": ((result["indicators"].get("adjclose") or [{}])[0].get("adjclose"))
            or None,
        }
    )
    return df.dropna(subset=["close"]).drop_duplicates("date", keep="last").reset_index(drop=True)


def parse_bitstamp(payload: dict[str, Any]) -> pd.DataFrame:
    rows = payload["data"]["ohlc"]
    df = pd.DataFrame(
        {
            "date": [datetime.fromtimestamp(int(r["timestamp"]), UTC).date() for r in rows],
            "open": [float(r["open"]) for r in rows],
            "high": [float(r["high"]) for r in rows],
            "low": [float(r["low"]) for r in rows],
            "close": [float(r["close"]) for r in rows],
        }
    )
    return df


def ipca_12m(monthly_pct: pd.Series) -> pd.Series:
    """IPCA mensal (%) → acumulado em 12 meses (%)."""
    return (
        (1 + monthly_pct / 100).rolling(12).apply(lambda x: x.prod(), raw=True) - 1
    ).dropna() * 100


# --- busca ----------------------------------------------------------------------------------
def _fetch_yahoo(dl: Downloader, spec: HistorySpec, since: date | None) -> pd.DataFrame:
    start = (
        YAHOO_START
        if since is None
        else int(datetime(since.year, since.month, since.day, tzinfo=UTC).timestamp())
    )
    params = {"period1": str(start), "period2": str(int(time.time())), "interval": "1d"}
    raw = dl.get(
        "yahoo",
        YAHOO_CHART.format(symbol=spec.symbol),
        params=params,
        name=f"{spec.key}_{since or 'inicio'}.json",
        check=expect_json,
    )
    return parse_yahoo_history(raw.json())


def _fetch_bitstamp(dl: Downloader, spec: HistorySpec, since: date | None) -> pd.DataFrame:
    start = (
        int(datetime(2011, 8, 1, tzinfo=UTC).timestamp())
        if since is None
        else int(datetime(since.year, since.month, since.day, tzinfo=UTC).timestamp())
    )
    frames = []
    now = int(time.time())
    while start < now:
        raw = dl.get(
            "bitstamp",
            BITSTAMP_OHLC.format(pair=spec.symbol),
            params={"step": "86400", "limit": "1000", "start": str(start)},
            name=f"{spec.key}_{start}.json",
            check=expect_json,
        )
        df = parse_bitstamp(raw.json())
        if df.empty:
            break
        frames.append(df)
        last = datetime(
            df["date"].iloc[-1].year, df["date"].iloc[-1].month, df["date"].iloc[-1].day, tzinfo=UTC
        )
        nxt = int((last + timedelta(days=1)).timestamp())
        if nxt <= start:
            break
        start = nxt
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _from_local(store: DataStore, spec: HistorySpec) -> pd.DataFrame:
    s = store.get_series(spec.symbol)
    if s.empty:
        raise MissingSeries(spec.symbol)
    if spec.symbol == "CDI":
        s = accumulate(s, base=100.0)
    elif spec.symbol == "IPCA" and spec.key == "IPCA12":
        s = ipca_12m(s)
    return pd.DataFrame(
        {"open": None, "high": None, "low": None, "close": s.astype(float)}, index=s.index
    )


def spec_for(key: str) -> HistorySpec:
    """Spec do indicador; qualquer ticker da B3 fora do catálogo vira um spec do COTAHIST."""
    if key in HISTORY:
        return HISTORY[key]
    return HistorySpec(key, key, "b3", f"{key}.SA", "BRL", True)


def b3_history(key: str, spec: HistorySpec, store: DataStore) -> History | None:
    split_adj = store.get_b3_adjusted(key)
    if split_adj.empty:
        return None
    events = store.get_b3_events(key)
    cash = events[events["kind"] == "cash"] if not events.empty else events
    splits = 0 if events.empty else int((events["kind"] == "split").sum())
    tr = None
    note = "preços oficiais da B3"
    note += f", ajustados por {splits} desdobramento(s)/grupamento(s)" if splits else ""
    if not cash.empty:
        tr = store.get_b3_adjusted(key, total_return=True)[["open", "high", "low", "close"]]
        note += (
            f"; proventos conhecidos desde {min(cash['date_prior']):%m/%Y} "
            "(botão Proventos = retorno total)"
        )
    elif key.endswith("11"):
        note += "; ETFs como DIVO11 e BOVA11 já reinvestem os proventos na cota"
    b3spec = replace(spec, provider="b3", ohlc=True)
    cols = ["open", "high", "low", "close"]
    return History(b3spec, split_adj[cols], "B3 COTAHIST (base local)", note, tr)


def b3_live_symbol(key: str, hist: History) -> str | None:
    """Código para a cotação ao vivo da B3, se o histórico for de um ativo/índice da B3."""
    from polinvest.quotes.catalog import INDICATORS

    ind = INDICATORS.get(key)
    if ind is not None and ind.provider == "b3":
        # histórico substituto (ex.: ETF de renda fixa mostrado pelo índice que replica): o preço
        # ao vivo do ETF está em outra escala e não pode ser emendado
        if hist.spec.provider == "local" and hist.spec.symbol not in (key, ind.symbol):
            return None
        return ind.symbol
    if hist.spec.provider == "b3":
        return key
    return None


LiveFetch = Callable[[str], "pd.DataFrame | None"]


def with_live_today(key: str, hist: History, fetch: LiveFetch | None = None) -> History:
    """Acrescenta o candle provisório de hoje (B3 ao vivo) se a base ainda não tem o dia.

    Não grava na base: o dado oficial chega no COTAHIST depois do fechamento.
    """
    symbol = b3_live_symbol(key, hist)
    if symbol is None or hist.frame.empty:
        return hist
    if fetch is None:
        from polinvest.quotes.service import fetch_b3_today

        fetch = fetch_b3_today
    today = fetch(symbol)
    if today is None or today.empty or today.index[-1] <= hist.frame.index[-1]:
        return hist
    jump = float(today["close"].iloc[-1]) / float(hist.frame["close"].iloc[-1])
    if not 0.5 < jump < 2.0:
        return hist  # escala incompatível com a série: melhor não emendar
    frame = pd.concat([hist.frame, today[hist.frame.columns.intersection(today.columns)]])
    tr = hist.total_return
    if tr is not None:
        tr = pd.concat([tr, today[tr.columns.intersection(today.columns)]])
    note = (hist.note + "; " if hist.note else "") + (
        f"{today.index[-1]:%d/%m}: candle provisório (B3 ao vivo, atualiza ao reabrir)"
    )
    return replace(
        hist, frame=frame, total_return=tr, note=note, spec=replace(hist.spec, ohlc=True)
    )


def load_history(
    key: str,
    store: DataStore,
    *,
    enable_yahoo: bool = False,
    refresh: bool = True,
    downloader: Downloader | None = None,
    live: bool = False,
) -> History:
    """Histórico completo; com ``live``, inclui o pregão de hoje (B3 ao vivo, provisório)."""
    hist = _load_history(
        key, store, enable_yahoo=enable_yahoo, refresh=refresh, downloader=downloader
    )
    return with_live_today(key, hist) if live else hist


def _load_history(
    key: str,
    store: DataStore,
    *,
    enable_yahoo: bool = False,
    refresh: bool = True,
    downloader: Downloader | None = None,
) -> History:
    spec = spec_for(key)
    if spec.provider == "local" and spec.yahoo and enable_yahoo:
        # com Yahoo ativo, prefere a série com candles; cai para a oficial se falhar
        try:
            yspec = replace(spec, provider="yahoo", symbol=spec.yahoo, ohlc=True, note="")
            return _load_remote(key, yspec, store, refresh, downloader)
        except Exception:
            pass
    if spec.provider == "local":
        frame = _from_local(store, spec)
        etf = INDEX_PROXY_ETF.get(key)
        if etf:
            with_ohlc = candles_from_etf(frame, store.get_b3_adjusted(etf))
            if with_ohlc is not None:
                note = (
                    f"fechamento oficial do índice; abertura, máxima e mínima estimadas pelo "
                    f"{etf} (ETF que replica o índice), na proporção de cada dia"
                )
                return History(replace(spec, ohlc=True), with_ohlc, "base local (B3)", note)
        return History(spec, frame, "base local (fonte oficial)", spec.note)
    if spec.symbol.endswith(".SA"):
        # ativo da B3: OHLC oficial do COTAHIST, já pré-carregado (sem ir à web)
        hist = b3_history(key, spec, store)
        if hist is not None:
            return hist
        if spec.provider == "b3":
            raise MissingSeries(key)  # ticker da B3 ainda sem cotações na base (COTAHIST)
    if spec.provider == "cross":
        return _cross(spec, store, enable_yahoo=enable_yahoo, refresh=refresh,
                      downloader=downloader)  # fmt: skip
    if spec.provider == "yahoo" and not enable_yahoo:
        if spec.fallback_local:
            local = replace(spec, provider="local", symbol=spec.fallback_local, ohlc=False)
            note = (
                f"mostrando o índice {spec.fallback_local}, que o ETF replica (sem taxas nem "
                f"diferenças de preço); para o preço do ETF, ative o Yahoo"
            )
            try:
                frame = _from_local(store, local)
            except MissingSeries:
                # nem o ETF (COTAHIST) nem o índice chegaram ainda: o que falta é o próprio ETF
                raise MissingSeries(key) from None
            return History(local, frame, "base local (índice replicado)", note)
        raise ProviderDisabled(
            f"{spec.label} vem do provedor opcional Yahoo: ative-o no painel 'Mercado hoje'."
        )
    return _load_remote(key, spec, store, refresh, downloader)


def _cross(
    spec: HistorySpec,
    store: DataStore,
    *,
    enable_yahoo: bool,
    refresh: bool,
    downloader: Downloader | None,
) -> History:
    """Par em moeda estrangeira × câmbio local (ex.: BTCUSD × PTAX = BTCBRL), dia a dia. O par
    negocia todo dia; o câmbio só em dia útil: vale a última cotação conhecida."""
    pair_key, fx_id = spec.symbol.split("*")
    fx = store.get_series(fx_id)
    if fx.empty:
        raise MissingSeries(fx_id)
    pair = _load_history(pair_key, store, enable_yahoo=enable_yahoo, refresh=refresh,
                         downloader=downloader).frame  # fmt: skip
    fx = fx.astype(float).sort_index()
    rate = fx.reindex(fx.index.union(pair.index)).ffill().reindex(pair.index)
    frame = pair[["open", "high", "low", "close"]].mul(rate, axis=0).dropna(subset=["close"])
    return History(spec, frame, "Bitstamp × PTAX (Banco Central)", spec.note)


def _load_remote(
    key: str, spec: HistorySpec, store: DataStore, refresh: bool, downloader: Downloader | None
) -> History:

    note = spec.note
    last = store.ohlc_last_date(key)
    stale = last is None or last < date.today() - timedelta(days=1)
    if refresh and stale:
        since = None if last is None else last - timedelta(days=REFRESH_OVERLAP_DAYS)
        dl = downloader or Downloader(store.raw_dir)
        try:
            fetch = _fetch_yahoo if spec.provider == "yahoo" else _fetch_bitstamp
            frame = fetch(dl, spec, since)
            store.upsert_ohlc(key, frame, spec.provider)
        except Exception as exc:
            if last is None:
                raise
            note = f"falha ao atualizar ({exc}); mostrando o histórico guardado"
        finally:
            if downloader is None:
                dl.close()
    source = {"yahoo": "Yahoo (opcional)", "bitstamp": "Bitstamp"}[spec.provider]
    return History(spec, store.get_ohlc(key), source, note)
