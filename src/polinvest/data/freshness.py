"""O que precisa ser atualizado: o mesmo critério ao abrir o app, de tempos em tempos com ele
aberto e na primeira execução (que é só o caso extremo de "tudo desatualizado").

Uma série ou conjunto está desatualizado quando:
- não tem dados;
- está incompleto (B3 e CVM sem os anos mais antigos: carga interrompida);
- a última verificação falhou ou nunca foi feita;
- a última verificação passou do prazo do tipo de dado (diário: 6 h; o resto: 24 h).

A ordem é do mais leve ao mais pesado: o app fica útil logo e os arquivos do mercado inteiro
(B3, CVM) vêm por último."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from polinvest.data.catalog import SERIES
from polinvest.data.sources import cotahist, cvm
from polinvest.data.store import DataStore, SeriesStatus

# conjuntos pesados (arquivos do mercado inteiro), em grupos que rodam depois das séries
HEAVY_GROUPS: list[tuple[str, list[str]]] = [
    ("cotações da B3 (ETFs, FIIs, ações; do ano atual para trás)", ["COTAHIST", "PROVENTOS"]),
    ("fundos de investimento da CVM (cotas desde 2015, cadastro, lâminas)", ["FUNDOS"]),
]
LIGHT_TITLE = "índices, juros, inflação, câmbio e Tesouro"
LIGHT_DATASETS = ["TESOURO", "OHLC"]
# primeiro ano esperado de cada conjunto completo
FIRST_YEAR = {"COTAHIST": cotahist.DEFAULT_FIRST_YEAR, "FUNDOS": cvm.DEFAULT_FIRST_YEAR}
DAILY_TTL = timedelta(hours=6)
OTHER_TTL = timedelta(hours=24)


@dataclass
class Plan:
    groups: list[tuple[str, list[str]]] = field(default_factory=list)  # (título, ids) em ordem
    incomplete: set[str] = field(default_factory=set)  # sem dados ou sem anos antigos
    empty: bool = False  # base vazia (primeira execução): nenhuma série nem conjunto grande

    @property
    def needs_seed(self) -> bool:
        """Cotações da B3 ou fundos da CVM incompletos: vale baixar a base pronta (minutos) em vez
        de montar das fontes (uma hora ou mais). Não depende de a base estar vazia: o gráfico e o
        painel já gravam o OHLC dos indicadores segundos depois de abrir o app."""
        return bool(self.incomplete & set(FIRST_YEAR))

    @property
    def ids(self) -> list[str]:
        return [i for _t, ids in self.groups for i in ids]


def _ttl(item_id: str) -> timedelta:
    if item_id in SERIES:
        return DAILY_TTL if SERIES[item_id].frequency == "D" else OTHER_TTL
    return OTHER_TTL if item_id in ("FUNDOS", "PROVENTOS") else DAILY_TTL


def _incomplete(item_id: str, st: SeriesStatus | None) -> bool:
    if st is None or not st.n_obs or st.last_date is None:
        return True
    first = FIRST_YEAR.get(item_id)
    return first is not None and (st.first_date is None or st.first_date.year > first)


def plan(store: DataStore, now: datetime | None = None) -> Plan:
    now = now or datetime.now()
    statuses = {st.series_id: st for st in [*store.status(), *store.dataset_status()]}
    checks = store.checks()
    # vazia = sem nada além do OHLC dos indicadores (que o painel baixa sozinho ao abrir)
    out = Plan(empty=not any(st.n_obs for k, st in statuses.items() if k != "OHLC"))

    def stale(item_id: str) -> bool:
        if _incomplete(item_id, statuses.get(item_id)):
            out.incomplete.add(item_id)
            return True
        check = checks.get(item_id)
        return check is None or not check[1] or now - check[0] > _ttl(item_id)

    light = [i for i in [*SERIES, *LIGHT_DATASETS] if stale(i)]
    if light:
        out.groups.append((LIGHT_TITLE, light))
    for title, ids in HEAVY_GROUPS:
        due = [i for i in ids if stale(i)]
        if due:
            out.groups.append((title, due))
    return out
