"""Orquestração da atualização: baixar → arquivar → normalizar → validar."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date

from polinvest.data.catalog import SERIES, SeriesSpec
from polinvest.data.derived import DERIVED
from polinvest.data.download import Downloader
from polinvest.data.sources import anbima, b3, bcb, tesouro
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


FETCHERS = {"bcb": bcb.fetch, "b3": b3.fetch, "anbima": anbima.fetch}

# Conjuntos que não são uma série única (tabelas próprias)
DATASETS = {"TESOURO": "Tesouro Direto (taxas e preços)"}


def update_tesouro(store: DataStore, dl: Downloader, today: date) -> UpdateResult:
    raw, frame = tesouro.download(dl, today)
    store.record_raw(raw)
    new = store.replace_tesouro(frame)
    last = max(frame["date"]) if not frame.empty else None
    return UpdateResult("TESOURO", new, store.tesouro_count(), last, 0, 0)


def update_series(
    store: DataStore, dl: Downloader, spec: SeriesSpec, today: date, *, full: bool = False
) -> UpdateResult:
    store.register_series(spec)
    new = 0
    if spec.source == "derivado":
        # recalculada inteira a partir das séries de origem (pequena e determinística)
        _deps, compute = DERIVED[spec.series_id]
        frame = compute(store)
        before = store.count(spec.series_id)
        store.delete_observations(spec.series_id)  # método pode mudar: recalcula do zero
        store.upsert_observations(spec.series_id, frame, None)
        new = store.count(spec.series_id) - before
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
    ids = list(series_ids) if series_ids else [*SERIES, *DATASETS]
    unknown = [i for i in ids if i not in SERIES and i not in DATASETS]
    if unknown:
        raise KeyError(f"séries desconhecidas: {', '.join(unknown)}")
    # derivadas sempre depois das séries de origem
    ids.sort(key=lambda sid: sid in SERIES and SERIES[sid].source == "derivado")
    results: list[UpdateResult] = []
    dl = downloader or Downloader(store.raw_dir)
    try:
        for n, sid in enumerate(ids, 1):
            name = SERIES[sid].name if sid in SERIES else DATASETS[sid]
            source = SERIES[sid].source if sid in SERIES else "tesouro"
            if progress:
                progress(f"[{n}/{len(ids)}] {name} ({source})…")
            try:
                if sid in DATASETS:
                    res = update_tesouro(store, dl, today)
                else:
                    res = update_series(store, dl, SERIES[sid], today, full=full)
            except Exception as exc:  # falha isolada por série
                if sid in SERIES:
                    res = UpdateResult(
                        sid, 0, store.count(sid), store.last_date(sid), 0, 0, str(exc)
                    )
                else:
                    res = UpdateResult(sid, 0, store.tesouro_count(), None, 0, 0, str(exc))
            results.append(res)
            if progress:
                msg = res.failure or f"+{res.new_rows} novas, {res.total_rows} no total"
                progress(f"[{n}/{len(ids)}] {name}: {msg}")
    finally:
        if downloader is None:
            dl.close()
    return results
