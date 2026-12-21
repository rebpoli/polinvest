"""Histórico diário (OHLC quando disponível) de cada indicador do painel, com cache na base local.

Fontes por indicador (docs/adr/0004):
- Yahoo (opcional, ativado pelo usuário): índices, futuros, câmbio com candles.
- Bitstamp: BTC/USD diário desde 2011 (OHLC), API pública.
- Banco Central (base local): PTAX, CDI, Selic meta, IPCA (só fechamento).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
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
    provider: str  # yahoo | bitstamp | bcb_local
    symbol: str
    currency: str
    ohlc: bool  # se a fonte tem abertura/máxima/mínima (candles)
    note: str = ""


HISTORY: dict[str, HistorySpec] = {
    h.key: h
    for h in [
        HistorySpec("IBOV", "Ibovespa", "yahoo", "^BVSP", "BRL", True),
        HistorySpec("SPX", "S&P 500", "yahoo", "^GSPC", "USD", True),
        HistorySpec("NDX", "Nasdaq Composite", "yahoo", "^IXIC", "USD", True),
        HistorySpec("DXY", "Índice do dólar (DXY)", "yahoo", "DX-Y.NYB", "-", True),
        HistorySpec("GOLD", "Ouro (futuro)", "yahoo", "GC=F", "USD", True),
        HistorySpec("ES", "S&P 500 futuro (ES)", "yahoo", "ES=F", "USD", True,
                    "série contínua: mistura contratos nas rolagens de vencimento"),
        HistorySpec("UST10", "Treasury 10 anos (%)", "yahoo", "^TNX", "%", True),
        HistorySpec("EURBRL", "Euro (EUR/BRL)", "yahoo", "EURBRL=X", "BRL", True),
        HistorySpec("BTCBRL", "Bitcoin (BRL)", "yahoo", "BTC-BRL", "BRL", True),
        HistorySpec("BTCUSD", "Bitcoin (USD)", "bitstamp", "btcusd", "USD", True),
        HistorySpec("USDBRL", "Dólar PTAX (BRL por USD)", "bcb_local", "PTAX_USD", "BRL", False,
                    "PTAX oficial do Banco Central; antes de 07/1994 em moedas antigas"),
        HistorySpec("CDI", "CDI acumulado (índice)", "bcb_local", "CDI", "BRL", False),
        HistorySpec("SELIC", "Selic meta (% a.a.)", "bcb_local", "SELIC_META", "%", False),
        HistorySpec("IPCA12", "IPCA 12 meses (%)", "bcb_local", "IPCA", "%", False),
    ]
}  # fmt: skip


class ProviderDisabled(Exception):
    pass


@dataclass(frozen=True)
class History:
    spec: HistorySpec
    frame: pd.DataFrame  # índice DatetimeIndex; colunas open, high, low, close
    source: str
    note: str = ""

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
        raise LookupError(f"série {spec.symbol} vazia na base local: rode 'Atualizar dados'")
    if spec.key == "CDI":
        s = accumulate(s, base=100.0)
    elif spec.key == "IPCA12":
        s = ipca_12m(s)
    return pd.DataFrame(
        {"open": None, "high": None, "low": None, "close": s.astype(float)}, index=s.index
    )


def load_history(
    key: str,
    store: DataStore,
    *,
    enable_yahoo: bool = False,
    refresh: bool = True,
    downloader: Downloader | None = None,
) -> History:
    """Histórico completo de um indicador. Usa o cache local e baixa só o que falta."""
    spec = HISTORY[key]
    if spec.provider == "bcb_local":
        return History(spec, _from_local(store, spec), "Banco Central (base local)", spec.note)
    if spec.provider == "yahoo" and not enable_yahoo:
        raise ProviderDisabled(
            f"{spec.label} vem do provedor opcional Yahoo: ative-o no painel 'Mercado hoje'."
        )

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
