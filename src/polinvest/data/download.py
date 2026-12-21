"""Download com nova tentativa e arquivamento do arquivo original (camada RAW).

Todo arquivo baixado é guardado como veio, com SHA-256, para auditoria e reprocessamento offline.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from polinvest import __version__

USER_AGENT = f"polinvest/{__version__} (+open source; local app)"
RETRY_STATUS = {429, 500, 502, 503, 504}


class NotFound(Exception):
    """A fonte respondeu 404 (ex.: BCB quando o intervalo pedido não tem dados)."""


class InvalidContent(Exception):
    """Resposta 200 com conteúdo inesperado (ex.: página HTML de bloqueio temporário)."""


Check = Callable[[bytes], None]


def expect_json(content: bytes) -> None:
    """Rejeita respostas que não são JSON (o BCB às vezes devolve HTML com status 200)."""
    try:
        json.loads(content)
    except ValueError as exc:
        snippet = content[:80].decode("utf-8", "replace").replace("\n", " ")
        raise InvalidContent(f"resposta não é JSON: {snippet!r}") from exc


@dataclass(frozen=True)
class RawFile:
    source: str
    url: str
    fetched_at: datetime
    sha256: str
    path: Path
    content: bytes

    def json(self) -> Any:
        return json.loads(self.content)


class Downloader:
    """Cliente HTTP com tentativas, intervalo mínimo por servidor e arquivamento RAW."""

    def __init__(
        self,
        raw_dir: Path,
        *,
        retries: int = 4,
        backoff: float = 2.0,
        min_interval: float = 0.3,
        timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.raw_dir = raw_dir
        self.retries = retries
        self.backoff = backoff
        self.min_interval = min_interval
        self._last_call: dict[str, float] = {}
        self._lock = threading.Lock()
        self.client = httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> Downloader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _throttle(self, host: str) -> None:
        with self._lock:
            wait = self._last_call.get(host, 0.0) + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_call[host] = time.monotonic()

    def get(
        self,
        source: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        name: str = "",
        check: Check | None = None,
    ) -> RawFile:
        host = urlparse(url).netloc
        last_exc: Exception | None = None
        for attempt in range(self.retries + 1):
            self._throttle(host)
            try:
                resp = self.client.get(url, params=params)
                if resp.status_code == 404:
                    raise NotFound(f"{url} → 404")
                if resp.status_code in RETRY_STATUS:
                    raise httpx.HTTPStatusError(
                        f"HTTP {resp.status_code}", request=resp.request, response=resp
                    )
                resp.raise_for_status()
                if check is not None:
                    check(resp.content)
                return self._archive(source, str(resp.url), resp.content, name)
            except NotFound:
                raise
            except (httpx.TransportError, httpx.HTTPStatusError, InvalidContent) as exc:
                last_exc = exc
                if attempt < self.retries:
                    time.sleep(self.backoff * 2**attempt)
        assert last_exc is not None
        raise last_exc

    def _archive(self, source: str, url: str, content: bytes, name: str) -> RawFile:
        now = datetime.now(UTC)
        sha = hashlib.sha256(content).hexdigest()
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", name or Path(urlparse(url).path).name or "file")
        folder = self.raw_dir / source / f"{now:%Y}"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{stem}_{sha[:12]}"
        if not path.exists():  # mesmo conteúdo já arquivado: não duplica
            path.write_bytes(content)
        return RawFile(source, url, now, sha, path, content)
