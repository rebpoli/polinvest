"""Conversão das respostas JSON de cada provedor em `Quote`. Funções puras, sem rede."""

from __future__ import annotations

from dataclasses import dataclass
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


# --- B3 (cotacao.b3.com.br/mds, atraso de ~15 min) ---------------------------------------------
B3_TZ = "America/Sao_Paulo"


def _b3_time(payload: dict[str, Any]) -> datetime | None:
    from zoneinfo import ZoneInfo

    text = (payload.get("Msg") or {}).get("dtTm")
    if not text:
        return None
    return (
        datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo(B3_TZ)).astimezone(UTC)
    )


def parse_b3_instrument(ind: Indicator, payload: dict[str, Any]) -> Quote:
    """instrumentQuotation/{símbolo}: último preço e variação do dia (%)."""
    if (payload.get("BizSts") or {}).get("cd") != "OK" or not payload.get("Trad"):
        raise ValueError(f"B3 sem cotação para {ind.symbol}")
    qtn = payload["Trad"][0]["scty"]["SctyQtn"]
    last = float(qtn["curPrc"])
    pct = qtn.get("prcFlcn")
    pct_f = float(pct) if pct is not None else None
    prev = last / (1 + pct_f / 100) if pct_f is not None else None
    return Quote(
        key=ind.key,
        label=ind.label,
        source="B3",
        value=last,
        change_pct=pct_f,
        change_abs=last - prev if prev is not None else None,
        timestamp=_b3_time(payload),
    )


@dataclass(frozen=True)
class DiCurve:
    """Curva de DI futuro: prazo em anos → taxa atual e ajuste do dia anterior (% a.a.)."""

    years: tuple[float, ...]
    rates: tuple[float, ...]
    previous: tuple[float, ...]
    timestamp: datetime | None
    contracts: tuple[str, ...] = ()

    def at(self, tenor: float) -> tuple[float, float]:
        import numpy as np

        if not self.years or tenor < self.years[0] or tenor > self.years[-1]:
            raise ValueError(f"curva DI1 não cobre {tenor} anos")
        return float(np.interp(tenor, self.years, self.rates)), float(
            np.interp(tenor, self.years, self.previous)
        )


def parse_b3_di1(payload: dict[str, Any], today: date) -> DiCurve:
    """DerivativeQuotation/DI1 → curva ordenada por prazo (contratos com posição em aberto).

    Usa o último negócio; sem negócio no dia, o ajuste anterior.
    """
    rows = []
    for s in payload.get("Scty") or []:
        qtn = s.get("SctyQtn") or {}
        summ = (s.get("asset") or {}).get("AsstSummry") or {}
        prev = qtn.get("prvsDayAdjstmntPric")
        if prev is None or not summ.get("mtrtyCode") or not summ.get("opnCtrcts"):
            continue
        mat = datetime.strptime(summ["mtrtyCode"], "%Y-%m-%d").date()
        years = (mat - today).days / 365.25
        if years <= 0:
            continue
        cur = qtn.get("curPrc")
        rows.append(
            (years, float(cur if cur is not None else prev), float(prev), s.get("symb", ""))
        )
    if len(rows) < 2:
        raise ValueError("curva DI1 vazia")
    rows.sort()
    return DiCurve(
        tuple(r[0] for r in rows),
        tuple(r[1] for r in rows),
        tuple(r[2] for r in rows),
        _b3_time(payload),
        tuple(r[3] for r in rows),
    )


def quote_from_di_contract(ind: Indicator, curve: DiCurve) -> Quote:
    if ind.symbol not in curve.contracts:
        raise ValueError(f"{ind.symbol} sem cotação na B3")
    i = curve.contracts.index(ind.symbol)
    rate, prev = curve.rates[i], curve.previous[i]
    return Quote(
        ind.key,
        ind.label,
        "B3 (DI1)",
        value=rate,
        change_abs=rate - prev,
        timestamp=curve.timestamp,
    )


def quote_from_di(ind: Indicator, curve: DiCurve) -> Quote:
    rate, prev = curve.at(float(ind.symbol))
    return Quote(
        ind.key,
        ind.label,
        "B3 (DI1)",
        value=rate,
        change_abs=rate - prev,
        timestamp=curve.timestamp,
    )


def parse_b3_today(payload: dict[str, Any]) -> tuple[date, float, float, float, float] | None:
    """instrumentQuotation → candle do pregão em andamento (data, abertura, máxima, mínima, último).

    Provisório: o oficial chega no COTAHIST do dia, publicado depois do fechamento.
    """
    try:
        if (payload.get("BizSts") or {}).get("cd") != "OK" or not payload.get("Trad"):
            return None
        q = payload["Trad"][0]["scty"]["SctyQtn"]
        day = datetime.strptime(payload["Msg"]["dtTm"][:10], "%Y-%m-%d").date()
        o, h, low, c = (float(q[k]) for k in ("opngPric", "maxPric", "minPric", "curPrc"))
    except (KeyError, ValueError, TypeError, IndexError):
        return None
    if min(o, h, low, c) <= 0:
        return None
    return day, o, max(h, o, c), min(low, o, c), c
