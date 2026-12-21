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


def _zip(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        body = ["00COTAHIST.2026BOVESPA 20261218".ljust(245), *lines, "99COTAHIST".ljust(245)]
        zf.writestr("COTAHIST.TXT", "\n".join(body).encode("latin-1"))
    return buf.getvalue()


def test_parse_fixed_width_keeps_only_spot_market() -> None:
    d = date(2026, 12, 18)
    content = _zip([
        _line("DIVO11", d, 118.50),
        _line("PETR4", d, 4069.0, bdi="02", fat=100),  # fator de cotação 100
        _line("PETRA40", d, 1.0, tpmerc="070"),  # opção: descartada
    ])  # fmt: skip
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
