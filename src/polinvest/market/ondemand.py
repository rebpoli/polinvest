"""Busca sob demanda: a série que um gráfico pede e ainda não está na base é baixada na hora,
em paralelo com qualquer carga em andamento (o app funciona igual, só mais devagar).

Só dá para buscar sozinho o que a fonte entrega série a série (Banco Central, índices da B3,
Tesouro…). Cotações da B3 (COTAHIST) e fundos da CVM vêm em arquivos do mercado inteiro: esses
esperam a carga geral (:class:`WaitForLoad`)."""

from __future__ import annotations

from polinvest.data.catalog import SERIES
from polinvest.data.derived import DERIVED
from polinvest.data.store import DataStore
from polinvest.data.update import update_all
from polinvest.market.history import ETF_INDEX, MissingSeries
from polinvest.market.items import FUND_PREFIX, Item, load_item


class WaitForLoad(LookupError):
    """O item só chega com a carga geral da base (não há como buscá-lo sozinho)."""


def fetch_ids(key: str, missing: str | None) -> list[str]:
    """Séries a baixar para que ``key`` carregue (vazio: não dá para buscar sozinho)."""
    candidates = [missing or key, ETF_INDEX.get(key, "")]
    for sid in candidates:
        if sid in SERIES:
            deps = list(DERIVED[sid][0]) if sid in DERIVED else []
            return [*deps, sid]
    return []


def waiting_reason(key: str) -> str:
    if key.startswith(FUND_PREFIX):
        return "aguardando a carga dos fundos da CVM (aparece sozinho quando chegar)"
    return "aguardando a carga das cotações da B3 (aparece sozinho quando chegar)"


def load_or_fetch(key: str, store: DataStore, *, enable_yahoo: bool = False) -> Item:
    try:
        return load_item(key, store, enable_yahoo=enable_yahoo)
    except LookupError as exc:
        if "ainda não está na base" not in str(exc):
            raise
        ids = fetch_ids(key, exc.series_id if isinstance(exc, MissingSeries) else None)
        if not ids:
            raise WaitForLoad(waiting_reason(key)) from None
    update_all(store, ids)  # falha de rede fica no resultado; o load abaixo diz o que faltou
    try:
        return load_item(key, store, enable_yahoo=enable_yahoo)
    except LookupError:
        raise WaitForLoad(waiting_reason(key)) from None
