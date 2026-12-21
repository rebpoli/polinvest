"""Orquestração da atualização: baixar → arquivar → normalizar → validar."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date

from polinvest.data.catalog import SERIES, SeriesSpec
from polinvest.data.derived import DERIVED
from polinvest.data.download import Downloader
from polinvest.data.sources import bcb
from polinvest.data.store import DataStore
from polinvest.data.validate import validate

Progress = Callable[[str], None]


@dataclass(frozen=True)
class UpdateResult:
    series_id: str
    new_rows: int
    total_rows: int
    last_date: date | None
    errors: int
    warnings: int
    failure: str = ""


FETCHERS = {"bcb": bcb.fetch}


def update_series(
    store: DataStore, dl: Downloader, spec: SeriesSpec, today: date, *, full: bool = False
) -> UpdateResult:
    store.register_series(spec)
    new = 0
    if spec.source == "derivado":
        # recalculada inteira a partir das séries de origem (pequena e determinística)
        _deps, compute = DERIVED[spec.series_id]
        new = store.upsert_observations(spec.series_id, compute(store), None)
    else:
        since = None if full else store.last_date(spec.series_id)
        for raw, frame in FETCHERS[spec.source](dl, spec, since, today):
            file_id = store.record_raw(raw)
            new += store.upsert_observations(spec.series_id, frame, file_id)
    store.touch(spec.series_id)

    issues = validate(spec, store.get_series(spec.series_id), today)
    store.replace_issues(spec.series_id, issues)
    return UpdateResult(
        spec.series_id,
        new,
        store.count(spec.series_id),
        store.last_date(spec.series_id),
        errors=sum(1 for i in issues if i[2] == "error"),
        warnings=sum(1 for i in issues if i[2] == "warning"),
    )


def update_all(
    store: DataStore,
    series_ids: Iterable[str] | None = None,
    *,
    progress: Progress | None = None,
    full: bool = False,
    downloader: Downloader | None = None,
) -> list[UpdateResult]:
    """Atualiza as séries pedidas (padrão: todas). Uma falha não interrompe as demais."""
    today = date.today()
    ids = list(series_ids) if series_ids else list(SERIES)
    # derivadas sempre depois das séries de origem
    ids.sort(key=lambda sid: SERIES[sid].source == "derivado")
    results: list[UpdateResult] = []
    dl = downloader or Downloader(store.raw_dir)
    try:
        for n, sid in enumerate(ids, 1):
            spec = SERIES[sid]
            if progress:
                progress(f"[{n}/{len(ids)}] {spec.name} ({spec.source})…")
            try:
                res = update_series(store, dl, spec, today, full=full)
            except Exception as exc:  # falha isolada por série
                res = UpdateResult(sid, 0, store.count(sid), store.last_date(sid), 0, 0, str(exc))
            results.append(res)
            if progress:
                msg = res.failure or f"+{res.new_rows} novas, {res.total_rows} no total"
                progress(f"[{n}/{len(ids)}] {spec.name}: {msg}")
    finally:
        if downloader is None:
            dl.close()
    return results
