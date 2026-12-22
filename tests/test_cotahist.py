"""COTAHIST da B3: leitura do layout de posições fixas e atualização incremental."""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pytest

from polinvest.data.download import NotFound
from polinvest.data.sources import cotahist
from polinvest.data.store import DataStore
from polinvest.data.update import update_cotahist


def _line(
    ticker: str, d: date, close: float, *, bdi: str = "14", tpmerc: str = "010", fat: int = 1
) -> str:
    def p(v: float) -> str:
        return f"{round(v * 100):013d}"

    line = (
        "01" + f"{d:%Y%m%d}" + bdi + f"{ticker:<12}" + tpmerc + f"{'NOME':<12}" + f"{'CI':<10}"
        + "   " + "R$  " + p(close - 1) + p(close + 2) + p(close - 2) + p(close) + p(close)
        + p(0) + p(0) + f"{1234:05d}" + f"{1000:018d}" + f"{round(close * 1000 * 100):018d}"
        + p(0) + "0" + "99991231" + f"{fat:07d}" + p(0) + f"{'BRXXXXCTF000':<12}" + "100"
    )  # fmt: skip
    assert len(line) == 245
    return line


def _zip(lines: list[str], eol: str = "\n") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        body = ["00COTAHIST.2026BOVESPA 20261218".ljust(245), *lines, "99COTAHIST".ljust(245)]
        zf.writestr("COTAHIST.TXT", eol.join(body).encode("latin-1"))
    return buf.getvalue()


@pytest.mark.parametrize("eol", ["\n", "\r\n"])  # arquivos da B3 usam CRLF (bug no Windows)
def test_parse_fixed_width_keeps_only_spot_market(eol: str) -> None:
    d = date(2026, 12, 18)
    content = _zip([
        _line("DIVO11", d, 118.50),
        _line("PETR4", d, 4069.0, bdi="02", fat=100),  # fator de cotação 100
        _line("PETRA40", d, 1.0, tpmerc="070"),  # opção: descartada
    ], eol)  # fmt: skip
    df = cotahist.parse(content).set_index("ticker")
    assert set(df.index) == {"DIVO11", "PETR4"}
    assert df.loc["DIVO11", "close"] == pytest.approx(118.50)
    assert df.loc["DIVO11", "high"] == pytest.approx(120.50)
    assert df.loc["PETR4", "close"] == pytest.approx(40.69)
    assert df.loc["DIVO11", "trades"] == 1234 and df.loc["DIVO11", "bdi"] == "14"


@dataclass
class _Raw:
    content: bytes
    source: str = "b3_cotahist"
    url: str = ""
    sha256: str = "x"
    path: Path = Path("/dev/null")

    @property
    def fetched_at(self):  # type: ignore[no-untyped-def]
        from datetime import UTC, datetime

        return datetime.now(UTC)


class _FakeDl:
    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.calls: list[str] = []

    def get(self, source: str, url: str, **_kw: object) -> _Raw:
        name = url.rsplit("/", 1)[-1]
        self.calls.append(name)
        if name not in self.files:
            raise NotFound(name)
        return _Raw(self.files[name], url=url)


def test_incremental_annual_then_daily(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(DataStore, "record_raw", lambda self, raw: 1)
    files = {
        "COTAHIST_A2025.ZIP": _zip([_line("BOVA11", date(2025, 12, 30), 150.0)]),
        "COTAHIST_A2026.ZIP": _zip([_line("BOVA11", date(2026, 12, 16), 160.0)]),
        "COTAHIST_D17122026.ZIP": _zip([_line("BOVA11", date(2026, 12, 17), 161.0)]),
        "COTAHIST_D18122026.ZIP": _zip([_line("BOVA11", date(2026, 12, 18), 162.3)]),
    }
    dl = _FakeDl(files)
    with DataStore(tmp_path / "c.duckdb") as store:
        res = update_cotahist(store, dl, date(2026, 12, 21), first_year=2025)  # type: ignore[arg-type]
        assert res.total_rows == 4 and res.last_date == date(2026, 12, 18)
        assert store.get_b3_ohlc("BOVA11")["close"].iloc[-1] == pytest.approx(162.3)
        # segunda execução: nada de anuais de novo; só tenta o dia que falta (21/12, ainda não publicado)
        dl.calls.clear()
        update_cotahist(store, dl, date(2026, 12, 21), first_year=2025)  # type: ignore[arg-type]
        assert dl.calls == ["COTAHIST_D21122026.ZIP"]


FIXTURES = Path(__file__).parent / "fixtures"


def test_events_parse_split_factors() -> None:
    from polinvest.data.sources import b3_events

    ev = b3_events.parse((FIXTURES / "b3_eventos_mglu.json").read_bytes())
    splits = ev[ev["kind"] == "split"].set_index("label")["value"]
    assert splits["DESDOBRAMENTO"] == pytest.approx(4.0)  # 300% → 1 vira 4
    assert splits["GRUPAMENTO"] == pytest.approx(0.1)  # 10 viram 1
    assert splits["BONIFICACAO"] == pytest.approx(1.05)
    assert b3_events.url("PETR").endswith(
        "eyJpc3N1aW5nQ29tcGFueSI6IlBFVFIiLCJsYW5ndWFnZSI6InB0LWJyIn0="
    )


def test_adjust_removes_split_jump_and_reinvests_cash() -> None:
    import pandas as pd

    from polinvest.data.sources import b3_events

    idx = pd.to_datetime(["2020-10-09", "2020-10-13", "2020-10-14", "2020-10-15"])
    px = pd.DataFrame({"open": [98.0, 104.0, 26.0, 25.5], "high": [99, 105, 26.5, 26], "low": [97, 103, 25, 25],
                       "close": [98.15, 104.0, 25.59, 25.51]}, index=idx)  # fmt: skip
    ev = pd.DataFrame({
        "date_prior": [date(2020, 10, 13), date(2020, 10, 14), date(2030, 1, 1)],
        "kind": ["split", "cash", "split"], "label": ["DESDOBRAMENTO", "DIVIDENDO", "DESDOBRAMENTO"],
        "value": [4.0, 0.2559, 2.0],
    })  # fmt: skip
    adj = b3_events.adjust(px, ev, total_return=False)
    assert adj["close"].iloc[1] == pytest.approx(26.0)  # 104 / 4: sem salto falso
    assert adj["close"].iloc[-1] == pytest.approx(
        25.51
    )  # preço atual intacto; evento futuro ignorado
    tr = b3_events.adjust(px, ev, total_return=True)
    assert tr["close"].iloc[2] == pytest.approx(25.59 * 0.99)  # 1% de provento reinvestido
    assert tr["close"].iloc[0] == pytest.approx(98.15 / 4 * 0.99)


def test_store_events_accumulate_and_any_ticker_history(tmp_path: Path) -> None:
    import pandas as pd

    from polinvest.market.history import load_history

    with DataStore(tmp_path / "e.duckdb") as store:
        rows = pd.DataFrame({
            "ticker": "MGLU3", "date": [date(2020, 10, 13), date(2020, 10, 14)], "open": [104.0, 26.0],
            "high": [105.0, 26.5], "low": [103.0, 25.0], "close": [104.0, 25.59], "avg": None, "trades": 1,
            "quantity": 1, "volume": 1.0, "bdi": "02", "especi": "ON", "name": "MAGAZ LUIZA", "isin": "BRMGLUACNOR2",
        })  # fmt: skip
        store.ingest_b3("D14102020", rows)
        ev = pd.DataFrame({"isin": ["BRMGLUACNOR2"], "date_prior": [date(2020, 10, 13)], "kind": ["split"],
                           "label": ["DESDOBRAMENTO"], "value": [4.0], "approved_on": [None],
                           "payment_date": [None]})  # fmt: skip
        assert store.add_b3_events(ev) == 1
        assert store.add_b3_events(ev) == 0  # acumulativa, sem duplicar
        assert store.b3_companies(date(2020, 1, 1)) == ["MGLU"]
        hist = load_history("MGLU3", store)  # fora do catálogo do painel
        assert hist.frame["close"].iloc[0] == pytest.approx(26.0)
        assert "desdobramento" in hist.note


def test_jump_check_flags_only_unexplained_jumps(tmp_path: Path) -> None:
    import pandas as pd

    from polinvest.data.b3_quality import suspicious_jumps

    def rows(ticker: str, isin: str, closes: list[float]) -> pd.DataFrame:
        days = pd.bdate_range("2024-01-01", periods=len(closes)).date
        return pd.DataFrame({
            "ticker": ticker, "date": days, "open": closes, "high": closes, "low": closes, "close": closes,
            "avg": None, "trades": 1, "quantity": 1, "volume": 1.0, "bdi": "02", "especi": "ON", "name": ticker,
            "isin": isin,
        })  # fmt: skip

    with DataStore(tmp_path / "q.duckdb") as store:
        store.ingest_b3(
            "A", rows("OKAY3", "BROKAYACNOR1", [40.0, 41.0, 10.3, 10.4])
        )  # desdobramento 1:4
        store.ingest_b3("B", rows("BADD3", "BRBADDACNOR1", [40.0, 41.0, 10.3, 10.4]))  # sem evento
        ev = pd.DataFrame({"isin": ["BROKAYACNOR1"], "date_prior": [date(2024, 1, 2)], "kind": ["split"],
                           "label": ["DESDOBRAMENTO"], "value": [4.0], "approved_on": [None],
                           "payment_date": [None]})  # fmt: skip
        store.add_b3_events(ev)
        jumps = suspicious_jumps(store, since=date(2024, 1, 1))
    assert list(jumps["ticker"]) == ["BADD3"]


def test_nice_ratio_and_unconfirmed_listed_event() -> None:
    import pandas as pd

    from polinvest.data.b3_quality import nice_ratio
    from polinvest.data.sources import b3_events

    assert (
        nice_ratio(9.86) == 10 and nice_ratio(2.93) == 3 and nice_ratio(0.101) == pytest.approx(0.1)
    )
    assert nice_ratio(1.9) == 2 and nice_ratio(1.15) is None
    # B3 lista "grupamento 100:1" que não mudou a cotação (ITUB 2011): não pode ser aplicado
    idx = pd.to_datetime(["2011-10-28", "2011-10-31", "2011-11-01", "2011-11-03"])
    px = pd.DataFrame({"close": [33.10, 32.73, 32.13, 32.50]}, index=idx)
    ev = pd.DataFrame({"date_prior": [date(2011, 10, 31)], "kind": ["split"], "label": ["GRUPAMENTO"],
                       "value": [0.01]})  # fmt: skip
    assert (b3_events.adjust(px, ev, total_return=False)["close"] == px["close"]).all()
