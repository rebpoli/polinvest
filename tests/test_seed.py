"""Base pronta: montar, baixar (conferindo o SHA-256) e carregar sem apagar o que já existe."""

import json
from pathlib import Path

import httpx
import pandas as pd
import pytest

from polinvest.data import seed
from polinvest.data.catalog import SERIES
from polinvest.data.store import DataStore


def _cdi(store: DataStore, start: str, n: int, value: float) -> None:
    store.register_series(SERIES["CDI"])
    days = pd.bdate_range(start, periods=n)
    store.upsert_observations("CDI", pd.DataFrame({"date": days, "value": value}), None)


def test_build_and_load_roundtrip_keeps_local_rows(tmp_path: Path) -> None:
    with DataStore(tmp_path / "src.duckdb") as src:
        _cdi(src, "2024-01-01", 50, 0.04)
        src.record_check("CDI", True)
        src.touch_assets(["FI:123"])  # tabela local: não vai na base pronta
        m = seed.build(src, tmp_path / "out", say=lambda _m: None)
    assert m.tables["observations"] == 50 and "asset_access" not in m.tables
    assert json.loads((tmp_path / "out" / "manifest.json").read_text())["sha256"] == m.sha256
    with DataStore(tmp_path / "cli.duckdb") as cli:
        _cdi(cli, "2024-01-01", 1, 9.99)  # baixado por um gráfico antes da base pronta chegar
        got = seed.load_into(cli, tmp_path / "out" / m.file, say=lambda _m: None)
        s = cli.get_series("CDI")
        assert len(s) == 50 and s.iloc[0] == pytest.approx(9.99)  # o local prevalece
        assert got["observations"] == 50 and "CDI" in cli.checks()
        assert cli.con.execute("SELECT count(*) FROM asset_access").fetchone() == (0,)


def test_download_checks_sha256(tmp_path: Path) -> None:
    with DataStore(tmp_path / "src.duckdb") as src:
        _cdi(src, "2024-01-01", 10, 0.04)
        m = seed.build(src, tmp_path / "out", say=lambda _m: None)
    body = (tmp_path / "out" / m.file).read_bytes()
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text())

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("manifest.json"):
            return httpx.Response(200, json=manifest)
        return httpx.Response(200, content=body if "ok" in str(req.url) else body[:-1] + b"x")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    got = seed.fetch_manifest("https://x/ok/manifest.json", client)
    path = seed.download(got, tmp_path / "dl" / m.file, lambda _m: None, "https://x/ok", client)
    assert path.read_bytes() == body
    with pytest.raises(ValueError, match="SHA-256"):
        seed.download(got, tmp_path / "dl2" / m.file, lambda _m: None, "https://x/bad", client)
    assert not list((tmp_path / "dl2").glob("*"))  # nada pela metade


def test_rejects_incompatible_format() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"format": seed.FORMAT + 1})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(ValueError, match="formato"):
        seed.fetch_manifest("https://x/manifest.json", client)


def test_download_resumes_after_dropped_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Conexão cai no meio (GitHub fecha arquivos grandes às vezes): continua de onde parou."""
    monkeypatch.setattr(seed.time, "sleep", lambda _s: None)
    with DataStore(tmp_path / "src.duckdb") as src:
        _cdi(src, "2024-01-01", 200, 0.04)
        m = seed.build(src, tmp_path / "out", say=lambda _m: None)
    body = (tmp_path / "out" / m.file).read_bytes()
    ranges: list[str] = []

    class Cut(httpx.SyncByteStream):
        def __init__(self, data: bytes) -> None:
            self.data = data

        def __iter__(self):  # type: ignore[no-untyped-def]
            yield self.data[: len(self.data) // 2]
            raise httpx.RemoteProtocolError("peer closed connection")

    def handler(req: httpx.Request) -> httpx.Response:
        r = req.headers.get("range", "")
        ranges.append(r)
        start = int(r.removeprefix("bytes=").rstrip("-")) if r else 0
        if not r:
            return httpx.Response(200, stream=Cut(body))
        return httpx.Response(206, content=body[start:])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    path = seed.download(m, tmp_path / "dl" / m.file, lambda _m: None, "https://x", client)
    assert path.read_bytes() == body
    assert ranges[0] == "" and ranges[1] == f"bytes={len(body) // 2}-"
