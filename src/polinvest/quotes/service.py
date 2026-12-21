"""Busca das cotações na rede. Cada indicador falha de forma isolada: um provedor fora do ar
não derruba o painel."""

from __future__ import annotations

import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta

import httpx
import pandas as pd

from polinvest import __version__
from polinvest.quotes import parsers
from polinvest.quotes.catalog import INDICATORS, Indicator
from polinvest.quotes.model import Quote, unavailable

USER_AGENT = f"polinvest/{__version__} (+open source; local app)"
TIMEOUT = httpx.Timeout(15.0)
B3_MDS = "https://cotacao.b3.com.br/mds/api/v1"


def _fetch_one(client: httpx.Client, ind: Indicator) -> Quote:
    if ind.provider == "awesome":
        last = client.get(f"https://economia.awesomeapi.com.br/json/last/{ind.symbol}")
        last.raise_for_status()
        quote = parsers.parse_awesome_last(ind, last.json())
        try:
            daily = client.get(f"https://economia.awesomeapi.com.br/json/daily/{ind.symbol}/30")
            daily.raise_for_status()
            history = parsers.parse_awesome_daily(daily.json())
        except (httpx.HTTPError, ValueError, KeyError):
            history = ()
        return replace(quote, history=history)

    if ind.provider == "kraken":
        tick = client.get("https://api.kraken.com/0/public/Ticker", params={"pair": ind.symbol})
        tick.raise_for_status()
        quote = parsers.parse_kraken_ticker(ind, tick.json())
        try:
            since = int(time.time()) - 31 * 86400
            ohlc = client.get(
                "https://api.kraken.com/0/public/OHLC",
                params={"pair": ind.symbol, "interval": 1440, "since": since},
            )
            ohlc.raise_for_status()
            history = parsers.parse_kraken_ohlc(ohlc.json())
        except (httpx.HTTPError, ValueError, KeyError):
            history = ()
        return replace(quote, history=history)

    if ind.provider == "bcb":
        # Intervalo explícito até hoje: algumas séries (ex.: 432, meta Selic) vêm preenchidas
        # com datas futuras, e "últimos N" retornaria só o futuro.
        today = date.today()
        url = f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{ind.symbol}/dados"
        params = {
            "formato": "json",
            "dataInicial": (today - timedelta(days=400)).strftime("%d/%m/%Y"),
            "dataFinal": today.strftime("%d/%m/%Y"),
        }
        # o CDN do BC às vezes responde "304 Not Modified" sem ter recebido cabeçalho de cache:
        # repete pedindo resposta nova
        for _attempt in range(3):
            resp = client.get(url, params=params, headers={"Cache-Control": "no-cache"})
            if resp.status_code != 304:
                break
        resp.raise_for_status()
        return parsers.parse_bcb_sgs(ind, resp.json(), today)

    if ind.provider == "yahoo":
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ind.symbol}"
        # range=1d: fechamento anterior do contrato/ativo atual (correto mesmo após rolagem de
        # futuros); range=1mo: só para o mini-gráfico.
        day = client.get(url, params={"range": "1d", "interval": "1d"})
        day.raise_for_status()
        quote = parsers.parse_yahoo_day(ind, day.json())
        try:
            month = client.get(url, params={"range": "1mo", "interval": "1d"})
            month.raise_for_status()
            history = parsers.parse_yahoo_closes(month.json())
        except (httpx.HTTPError, ValueError, KeyError, IndexError):
            history = ()
        return replace(quote, history=history)

    if ind.provider == "b3":
        resp = client.get(f"{B3_MDS}/instrumentQuotation/{ind.symbol}")
        resp.raise_for_status()
        quote = parsers.parse_b3_instrument(ind, resp.json())
        try:
            intraday = client.get(f"{B3_MDS}/DailyFluctuationHistory/{ind.symbol}")
            intraday.raise_for_status()
            pts = intraday.json()["TradgFlr"]["scty"]["lstQtn"]
            history = tuple(float(p["closPric"]) for p in pts)[-120:]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            history = ()
        return replace(quote, history=history)

    raise ValueError(f"provedor desconhecido: {ind.provider}")


def fetch_b3_today(symbol: str, client: httpx.Client | None = None) -> pd.DataFrame | None:
    """Candle provisório de hoje (B3 ao vivo) para ações, FIIs, ETFs e índices da B3."""
    own = client is None
    cli = client or httpx.Client(timeout=10.0, headers={"User-Agent": USER_AGENT})
    try:
        resp = cli.get(f"{B3_MDS}/instrumentQuotation/{symbol}")
        resp.raise_for_status()
        today = parsers.parse_b3_today(resp.json())
    except (httpx.HTTPError, ValueError):
        return None
    finally:
        if own:
            cli.close()
    if today is None:
        return None
    day, o, h, low, c = today
    return pd.DataFrame(
        {"open": [o], "high": [h], "low": [low], "close": [c]},
        index=pd.DatetimeIndex([pd.Timestamp(day)]),
    )


def fetch_di_curve(client: httpx.Client) -> parsers.DiCurve:
    resp = client.get(f"{B3_MDS}/DerivativeQuotation/DI1")
    resp.raise_for_status()
    return parsers.parse_b3_di1(resp.json(), date.today())


def fetch_quotes(keys: Iterable[str], *, enable_yahoo: bool = False) -> list[Quote]:
    """Busca os indicadores em paralelo, preservando a ordem de `keys`."""
    inds = [INDICATORS[k] for k in keys if k in INDICATORS]

    curve: parsers.DiCurve | None = None
    curve_error = ""

    def task(client: httpx.Client, ind: Indicator) -> Quote:
        if ind.provider in ("di1", "di1c"):
            if curve is None:
                return unavailable(
                    ind.key, ind.label, "B3 (DI1)", f"curva DI1 indisponível: {curve_error}"[:120]
                )
            try:
                if ind.provider == "di1c":
                    return parsers.quote_from_di_contract(ind, curve)
                return parsers.quote_from_di(ind, curve)
            except ValueError as exc:
                return unavailable(ind.key, ind.label, "B3 (DI1)", str(exc))
        if ind.provider == "yahoo" and not enable_yahoo:
            return unavailable(
                ind.key, ind.label, "Yahoo (opcional)", "provedor opcional desativado"
            )
        try:
            return _fetch_one(client, ind)
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            return unavailable(ind.key, ind.label, ind.provider, f"indisponível: {exc}"[:120])

    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    with (
        httpx.Client(headers=headers, timeout=TIMEOUT, follow_redirects=True) as client,
        ThreadPoolExecutor(max_workers=8) as pool,
    ):
        if any(i.provider in ("di1", "di1c") for i in inds):
            try:  # uma consulta serve para todos os prazos
                curve = fetch_di_curve(client)
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                curve_error = str(exc)
        return list(pool.map(lambda i: task(client, i), inds))
