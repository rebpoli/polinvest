"""Conversão das respostas JSON de cada provedor em `Quote`. Funções puras, sem rede."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from polinvest.quotes.catalog import Indicator
from polinvest.quotes.model import Quote


def _pct(last: float, previous: float) -> float | None:
    return (last / previous - 1.0) * 100.0 if previous else None


def parse_awesome_last(ind: Indicator, payload: dict[str, Any]) -> Quote:
    """AwesomeAPI /json/last/USD-BRL → {"USDBRL": {...}}."""
    item = payload[ind.symbol.replace("-", "")]
    value = float(item["bid"])
    return Quote(
        key=ind.key,
        label=ind.label,
        source="AwesomeAPI",
        value=value,
        change_pct=float(item["pctChange"]),
        change_abs=float(item["varBid"]),
        timestamp=datetime.fromtimestamp(int(item["timestamp"]), UTC),
    )


def parse_awesome_daily(payload: list[dict[str, Any]]) -> tuple[float, ...]:
    """AwesomeAPI /json/daily/USD-BRL/N → lista do mais recente para o mais antigo."""
    return tuple(float(d["bid"]) for d in reversed(payload))


def parse_kraken_ticker(ind: Indicator, payload: dict[str, Any]) -> Quote:
    """Kraken /0/public/Ticker: 'c' = último negócio, 'o' = abertura do dia (00:00 UTC)."""
    if payload.get("error"):
        raise ValueError("; ".join(payload["error"]))
    (item,) = payload["result"].values()
    last = float(item["c"][0])
    opening = float(item["o"])
    return Quote(
        key=ind.key,
        label=ind.label,
        source="Kraken",
        value=last,
        change_pct=_pct(last, opening),
        change_abs=last - opening,
        timestamp=datetime.now(UTC),
        note="variação desde 00:00 UTC",
    )


def parse_kraken_ohlc(payload: dict[str, Any]) -> tuple[float, ...]:
    """Kraken /0/public/OHLC: [time, open, high, low, close, vwap, volume, count]."""
    result = {k: v for k, v in payload["result"].items() if k != "last"}
    (rows,) = result.values()
    return tuple(float(r[4]) for r in rows)


def parse_yahoo_day(ind: Indicator, payload: dict[str, Any]) -> Quote:
    """Yahoo /v8/finance/chart?range=1d: `chartPreviousClose` é o fechamento anterior."""
    meta = payload["chart"]["result"][0]["meta"]
    price = float(meta["regularMarketPrice"])
    prev_raw = meta.get("chartPreviousClose") or meta.get("previousClose")
    previous = float(prev_raw) if prev_raw else None
    return Quote(
        key=ind.key,
        label=ind.label,
        source="Yahoo (opcional)",
        value=price,
        change_pct=_pct(price, previous) if previous else None,
        change_abs=price - previous if previous else None,
        timestamp=datetime.fromtimestamp(int(meta["regularMarketTime"]), UTC),
    )


def parse_yahoo_closes(payload: dict[str, Any]) -> tuple[float, ...]:
    """Fechamentos diários de /v8/finance/chart?range=1mo (ignora lacunas)."""
    result = payload["chart"]["result"][0]
    closes: list[float | None] = result["indicators"]["quote"][0].get("close") or []
    return tuple(float(c) for c in closes if c is not None)


def parse_bcb_sgs(ind: Indicator, payload: list[dict[str, str]], today: date) -> Quote:
    """BCB SGS /dados/ultimos/N. Descarta datas futuras (a série 432 vem preenchida adiante)."""
    rows = []
    for r in payload:
        d = datetime.strptime(r["data"], "%d/%m/%Y").date()
        if d <= today:
            rows.append((d, float(r["valor"])))
    if not rows:
        raise ValueError("sem observações até hoje")
    rows.sort()
    d, v = rows[-1]
    prev = rows[-2][1] if len(rows) >= 2 else None
    return Quote(
        key=ind.key,
        label=ind.label,
        source="Banco Central (SGS)",
        value=v,
        change_abs=(v - prev) if prev is not None else None,
        timestamp=datetime(d.year, d.month, d.day, tzinfo=UTC),
        history=tuple(x for _, x in rows),
        note=f"referência {d:%d/%m/%Y}",
    )
