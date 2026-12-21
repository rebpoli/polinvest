"""Painel "Sobre": descrição do ticker/série em foco, com explicações e números da base local.

É um QDockWidget: fica acoplado à janela principal ou solto como janela à parte (botão de
destacar no título), e pode ser fechado e reaberto pela barra "Exibir".
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDockWidget, QTextBrowser, QWidget

from polinvest import describe
from polinvest.data.catalog import SERIES, Kind
from polinvest.data.store import DataStore
from polinvest.data.transforms import accumulate
from polinvest.quotes.catalog import INDICATORS

WELCOME = (
    "<h2 style='margin:0'>Sobre</h2><p>Clique num indicador do painel <b>Mercado hoje</b>, "
    "numa série da tela <b>Dados</b> ou abra um gráfico: aqui aparece o que ele é, como ler, "
    "cuidados e números rápidos do histórico.</p><p style='color:#8b949e'>Este painel pode "
    "ser solto como janela à parte (botão no título) ou fechado; reabra pela barra "
    "<b>Exibir</b>.</p>"
)


def _local_series(store: DataStore, series_id: str) -> tuple[pd.Series, bool]:
    """Série local pronta para estatísticas e se é taxa (nível em %)."""
    spec = SERIES[series_id]
    s = store.get_series(series_id)
    if spec.currency == "BRL":
        s = s[s.index >= "1994-07-01"]  # antes do Real: moedas antigas e hiperinflação
    if spec.kind.compounds:
        return accumulate(s, base=100.0), False
    return s, spec.kind in (Kind.RATE_ANNUAL_PCT,)


def describe_key(key: str, db_path: Path | None = None) -> str:
    """HTML com a descrição de um indicador do painel, série da base ou 'CURVA'."""
    from polinvest.market.history import HISTORY

    if key == "CURVA":
        return describe.render("CURVA", "Curva de juros")
    title, meta, series_id = key, [], None
    if key in INDICATORS:
        ind = INDICATORS[key]
        title = ind.label
        meta = [
            ("Grupo", ind.group),
            ("Fonte da cotação", ind.provider.upper().replace("DI1C", "B3 (DI1)")),
        ]
        h = HISTORY.get(key)
        if h is not None:
            local = h.symbol if h.provider == "local" else h.fallback_local
            series_id = local if local in SERIES else None
            if h.provider == "yahoo":
                meta.append(("Histórico", f"Yahoo ({h.symbol}), opcional"))
    elif key in SERIES:
        spec = SERIES[key]
        title = spec.name
        series_id = key
        meta = [
            ("Fonte", f"{spec.source.upper()} · {spec.source_code}"),
            ("Unidade", spec.unit),
            ("Frequência", {"D": "diária", "M": "mensal"}.get(spec.frequency, spec.frequency)),
            ("Licença", spec.license),
        ]
    stats = None
    extra = ""
    if series_id:
        try:
            with DataStore(db_path) as store:
                s, is_rate = _local_series(store, series_id)
            stats = describe.compute_stats(s, is_rate=is_rate)
            if series_id != key:
                meta.append(("Números calculados com", f"{SERIES[series_id].name} (base local)"))
        except Exception:
            stats = None
        if key in SERIES and not describe._text_for(key):
            extra = SERIES[key].description
    elif key in INDICATORS and not describe._text_for(key):
        extra = INDICATORS[key].tip
    return describe.render(key, title, meta=meta, stats=stats, extra=extra)


class InfoDock(QDockWidget):
    def __init__(self, db_path: Path | None = None, parent: QWidget | None = None) -> None:
        super().__init__("Sobre o ativo", parent)
        self.setObjectName("infoDock")
        self._db_path = db_path
        self.key = ""
        self.view = QTextBrowser()
        self.view.setOpenExternalLinks(True)
        self.view.setHtml(WELCOME)
        self.setWidget(self.view)
        self.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea | Qt.DockWidgetArea.LeftDockWidgetArea
                             | Qt.DockWidgetArea.BottomDockWidgetArea)  # fmt: skip
        self.setMinimumWidth(280)

    def show_key(self, key: str) -> None:
        if not key or key == self.key:
            return
        self.key = key
        self.view.setHtml(describe_key(key, self._db_path))
