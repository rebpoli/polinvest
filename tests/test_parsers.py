"""Parsers de cotação contra respostas reais capturadas em 21/12/2026 (tests/fixtures)."""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from polinvest.quotes import INDICATORS
from polinvest.quotes import parsers as p

FIX = Path(__file__).parent / "fixtures"


def load(name: str) -> Any:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def test_awesome_last() -> None:
    q = p.parse_awesome_last(INDICATORS["USDBRL"], load("awesome_last_usdbrl.json"))
    assert q.value == pytest.approx(5.6836)
    assert q.change_pct == pytest.approx(0.100392)
    assert q.change_abs == pytest.approx(0.0057)
    assert q.timestamp == datetime.fromtimestamp(1797872498, UTC)
    assert q.ok


def test_awesome_daily_is_oldest_first() -> None:
    hist = p.parse_awesome_daily(load("awesome_daily_usdbrl.json"))
    assert hist == (5.7707, 5.7828, 5.7615, 5.6698, 5.6779)


def test_kraken_ticker_change_since_open() -> None:
    q = p.parse_kraken_ticker(INDICATORS["BTCUSD"], load("kraken_ticker.json"))
    assert q.value == pytest.approx(45124.7)
    assert q.change_abs == pytest.approx(45124.7 - 46404.9)
    assert q.change_pct == pytest.approx((45124.7 / 46404.9 - 1) * 100)


def test_kraken_error_raises() -> None:
    with pytest.raises(ValueError, match="EQuery"):
        p.parse_kraken_ticker(INDICATORS["BTCUSD"], {"error": ["EQuery:Unknown asset pair"]})


def test_kraken_ohlc_closes() -> None:
    closes = p.parse_kraken_ohlc(load("kraken_ohlc.json"))
    assert len(closes) >= 3
    assert all(c > 1000 for c in closes)


def test_yahoo_day_uses_chart_previous_close() -> None:
    """Após rolagem de futuros, a variação deve vir do fechamento do contrato atual."""
    payload = load("yahoo_1d_es.json")
    meta = payload["chart"]["result"][0]["meta"]
    q = p.parse_yahoo_day(INDICATORS["ES"], payload)
    assert q.value == pytest.approx(7391.25)
    prev = meta["chartPreviousClose"]
    assert q.change_abs == pytest.approx(7391.25 - prev)
    assert q.change_pct == pytest.approx(meta["regularMarketChangePercent"], abs=0.01)


def test_yahoo_closes() -> None:
    closes = p.parse_yahoo_closes(load("yahoo_5d_spx.json"))
    assert closes[0] == pytest.approx(6893.46, abs=0.01)
    assert closes[-1] == pytest.approx(7329.35, abs=0.01)


def test_bcb_ignores_future_dates() -> None:
    """A série 432 (meta Selic) vem preenchida até a próxima reunião do Copom."""
    payload = load("bcb_432.json")
    assert any(r["data"].endswith("2027") for r in payload)
    q = p.parse_bcb_sgs(INDICATORS["SELIC"], payload, today=date(2026, 12, 21))
    assert q.value == pytest.approx(13.75)
    assert q.timestamp == datetime(2026, 12, 21, tzinfo=UTC)


def test_bcb_without_past_data_raises() -> None:
    with pytest.raises(ValueError):
        p.parse_bcb_sgs(
            INDICATORS["SELIC"], [{"data": "01/01/2030", "valor": "1"}], date(2026, 1, 1)
        )
